#!/usr/bin/env bash
# Records the demo GIFs in docs/demo/ on the multi.sh lab. Needs asciinema 3 and agg.
#   lab/demo.sh hero|remove|speed|degraded   (env as multi.sh: MULTI_VM, IMAGE, REPO_DIR, TAG)
# Each demo makes the lab again, so it removes the multi-ceph container first.
set -euo pipefail
cd "$(dirname "$0")/.."
export MEMSTORE_BYTES=67108864 RECOVERY_SLEEP=none   # small OSDs: a normal %USE with little RAM
lab() { ./lab/multi.sh "$@"; }
q() { lab ceph "$@" >/dev/null 2>&1; }
d() { if [ -n "${MULTI_VM-}" ]; then limactl shell --workdir / "$MULTI_VM" sudo docker "$@"; else docker "$@"; fi; }
clean() { until lab ceph pg stat | grep -qE '^[0-9]+ pgs: [0-9]+ active\+clean;'; do sleep 2; done; }

setup() { # 6 hosts, class hdd, a 32 PG pool with 44 MB in 16K objects (more than the PG log: backfill), slow backfill
  lab up >/dev/null
  local i
  for i in 0 1 2 3 4 5; do q osd crush rename-bucket h$i osd-node$((i + 1)); q osd crush set-device-class hdd osd.$i; done
  q config set osd osd_recovery_sleep 2
  q osd pool create rbd 32 32 replicated
  q osd pool application enable rbd rbd
  lab sh rados -p rbd bench 120 write -b 16384 -t 8 --no-cleanup --max-objects 2800 >/dev/null
  clean
}

# --- inside the recording ---
type_() { local i; for ((i = 0; i < ${#1}; i++)); do printf '%s' "${1:i:1}"; sleep "0.$(printf %02d $(($2 + RANDOM % ($3 - $2 + 1))))"; done; }  # TEXT MIN MAX: 1/100 s per key
say() { printf '\033[90m'; type_ "# $1" 2 4; printf '\033[0m\n'; sleep 0.8; }
run() { printf '\033[1;32m$\033[0m '; sleep 0.5; type_ "$1" 7 13; sleep 0.8; echo; eval "$1"; pause "${2:-6}"; }
pause() { local i; for ((i = 0; i < $1; i++)); do sleep 1; printf '\033[0m'; done; }  # output each second: agg cuts only idle time
cls() { printf '\033[2J\033[H'; }

play_hero() {
  say "Some hdd OSDs are fuller than others. First a plan: nothing changes without --apply."
  run "ceph-upmapper drain --device-class hdd --usage-ge $GE --goal $GOAL" 10
  say "Run it. It reads the cluster again, applies, checks, and writes an undo file."
  run "ceph-upmapper drain --device-class hdd --usage-ge $GE --goal $GOAL --apply --yes"
  cls
  say "Watch every move: how far each PG really is, the backfill slots, and why a PG waits."
  run "ceph-upmapper recovery-status" 12
  cls
  say "Again, with the time left (LEFT): --eta measures the speed for 20 seconds."
  run "ceph-upmapper recovery-status --eta 20" 15
}

play_remove() {
  say "Remove a host for good. Each PG moves once, and no PG moves between the other OSDs."
  run "ceph-upmapper remove osd-node6" 10
  run "ceph-upmapper remove osd-node6 --apply --yes"
  cls
  run "ceph-upmapper recovery-status --osds osd-node6 --no-balance" 14
}

play_speed() {
  say "The recovery speed of each OSD, for wpq and mclock OSDs."
  run "ceph-upmapper recovery-speed" 8
  say "Your own speed profiles, in an INI file."
  run "cat /etc/ceph-upmapper/speed.ini" 6
  run "ceph-upmapper recovery-speed fast --device-class hdd --apply --yes" 7
  run "ceph-upmapper recovery-speed" 12
}

play_degraded() {
  say "A disk died, and most rebuilds of its missing copies wait for one OSD."
  run "ceph-upmapper recovery-status --no-pgs --no-balance" 9
  say "Spread them: keep a few per OSD, move the others to OSDs on other hosts."
  run "ceph-upmapper balance-degraded" 10
  run "ceph-upmapper balance-degraded --apply --yes"
  cls
  run "ceph-upmapper recovery-status --no-pgs --no-balance" 14
}

case "${1:-}" in
  play)
    ceph-upmapper() { d exec -t -e COLUMNS="$(tput cols)" multi-ceph python3 /repo/dist/ceph-upmapper "$@"; }
    cat() { d exec multi-ceph cat "$@"; }
    "play_$2" ;;
  hero | remove | speed | degraded)
    [ "$1" != speed ] || export MCLOCK_OSDS="4 5"   # two mclock OSDs, the others wpq
    setup
    case $1 in
      hero)
        # the two fullest OSDs drain to about the mean (the data differs a little on each run)
        read -r GE GOAL < <(lab ceph osd df -f json | python3 -c 'import json,sys
u=sorted(n["utilization"] for n in json.load(sys.stdin)["nodes"])
print(int(u[-2]), round(sum(u)/len(u)))')
        export GE GOAL
        size=186x30 ;;
      remove) size=176x32 ;;
      speed)
        d exec -i multi-ceph sh -c 'mkdir -p /etc/ceph-upmapper && cat > /etc/ceph-upmapper/speed.ini' <<'EOF'
[slow]
max_backfills = 1
max_active = 1
sleep = 0.5
mclock_profile = high_client_ops

[fast]
max_backfills = 3
max_active = 3
sleep = 0
mclock_profile = high_recovery_ops
EOF
        size=150x34 ;;
      degraded)
        q osd set nobackfill
        q osd crush reweight osd.1 4
        lab stop-osd 0 >/dev/null; q osd out 0
        sleep 15
        size=176x30 ;;
    esac
    mkdir -p docs/demo
    asciinema rec --headless --window-size "$size" -i 2 -q --overwrite -c "$0 play $1" "docs/demo/$1.cast"
    agg --theme github-dark --font-size 14 --idle-time-limit 2 --last-frame-duration 3 "docs/demo/$1.cast" "docs/demo/$1.gif" >/dev/null 2>&1
    ;;
  *) echo "usage: lab/demo.sh hero | remove | speed | degraded" >&2; exit 1 ;;
esac
