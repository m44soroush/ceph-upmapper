#!/usr/bin/env bash
# Records the demo GIFs in docs/demo/ on the multi.sh lab. Needs asciinema 3 and agg.
#   lab/demo.sh hero|drain|remove|speed|speed-mclock|degraded   (env as multi.sh: MULTI_VM, IMAGE, REPO_DIR, TAG)
# Each demo makes the lab again, so it removes the multi-ceph container first.
set -euo pipefail
cd "$(dirname "$0")/.."
export MEMSTORE_BYTES=67108864 RECOVERY_SLEEP=none   # small OSDs: a normal %USE with little RAM
lab() { ./lab/multi.sh "$@"; }
q() { lab ceph "$@" >/dev/null 2>&1; }
if [ -n "${MULTI_VM-}" ]; then DOCKER=(limactl shell --workdir / "$MULTI_VM" sudo docker); else DOCKER=(docker); fi
d() { "${DOCKER[@]}" "$@"; }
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

goal() { # GE GOAL for the N fullest OSDs: they drain to about the mean (the data differs a little on each run)
  lab ceph osd df -f json | python3 -c 'import json,sys
u=sorted(n["utilization"] for n in json.load(sys.stdin)["nodes"])
print(int(u[-'"$1"']), round(sum(u)/len(u)))'
}

# --- inside the recording ---
type_() { local i; for ((i = 0; i < ${#1}; i++)); do printf '%s' "${1:i:1}"; sleep "0.$(printf %02d $(($2 + RANDOM % ($3 - $2 + 1))))"; done; }  # TEXT MIN MAX: 1/100 s per key
PROMPT=""   # set while an empty "$ " waits, like a shell after a command
prompt() { printf '\033[1;32m$\033[0m '; PROMPT=1; }
say() { [ -z "$PROMPT" ] || printf '\r\033[K'; PROMPT=""; printf '\n\033[1;36m▶ '; type_ "$1" 2 4; printf '\033[0m\n'; sleep 0.8; }   # not "#": the tool prints those
run() { [ -n "$PROMPT" ] || prompt; sleep 0.5; type_ "$1" 7 13; sleep 0.8; echo; eval "$1"; prompt; pause "${2:-6}"; }
pause() { local i; for ((i = 0; i < $1; i++)); do sleep 1; printf '\033[0m'; done; }  # output each second: agg cuts only idle time
cls() { printf '\033[2J\033[H'; PROMPT=""; }

play_hero() {   # the moves already run (setup started a drain)
  say "Which PGs move where, how far each copy really is, and why a PG waits."
  run "ceph-upmapper recovery-status" 12
  cls
  say "With --eta: the time left (it measures the speed for 20 seconds)."
  run "ceph-upmapper recovery-status --eta 20" 2
}

play_drain() {
  say "Move data off every hdd OSD at $GE% or more, until it is below $GOAL%. It shows the plan and asks first."
  run "ceph-upmapper drain --device-class hdd --usage-ge $GE --goal $GOAL --apply" 2
}

play_remove() {
  say "Remove the host osd-node6 for good. Plain Ceph moves its data twice and also shuffles PGs between the other OSDs."
  say "Here each of its PGs moves once, straight to its final OSD, and no other PG moves. Then 'ceph orch osd rm' has nothing left to move."
  run "ceph-upmapper remove osd-node6 --apply" 8
  cls
  say "Watch the PGs move off osd-node6."
  run "ceph-upmapper recovery-status --osds osd-node6" 2
}

play_speed() {
  say "The recovery speed of each OSD: backfill slots, max active and sleep."
  run "ceph-upmapper recovery-speed" 8
  say "Your own speed profiles, in an INI file."
  run "cat /etc/ceph-upmapper/speed.ini" 6
  say "Make all hdd OSDs recover fast. It asks first. Runtime values: an OSD restart brings back the old speed."
  run "ceph-upmapper recovery-speed fast --device-class hdd --apply" 7
  run "ceph-upmapper recovery-speed" 2
}

play_speed-mclock() {
  say "Some OSDs use wpq and some mclock: they need different settings."
  run "ceph-upmapper recovery-speed" 8
  say "One profile works for both: wpq OSDs get the slots and sleep, mclock OSDs the mclock profile."
  run "cat /etc/ceph-upmapper/speed.ini" 6
  run "ceph-upmapper recovery-speed fast --device-class hdd --apply" 7
  run "ceph-upmapper recovery-speed" 2
}

play_degraded() {
  say "A disk died. Most rebuilds of its missing copies wait for one OSD (the IN column)."
  run "ceph-upmapper recovery-status --no-pgs" 9
  cls
  say "Spread them: keep a few on each OSD, move the others to OSDs on other hosts."
  run "ceph-upmapper balance-degraded --apply" 8
  cls
  say "Now osd.1 gets fewer moves (+IN) and ends less full (AFTER): the others take the rest."
  run "ceph-upmapper recovery-status --no-pgs" 2
}

case "${1:-}" in
  play)
    ceph-upmapper() {   # in a terminal; answer-yes.py types y at the --apply question
      python3 lab/answer-yes.py "${DOCKER[@]}" exec -it -e COLUMNS="$(tput cols)" multi-ceph python3 /repo/dist/ceph-upmapper "$@"; }
    cat() { d exec multi-ceph cat "$@"; }
    "play_$2" ;;
  hero | drain | remove | speed | speed-mclock | degraded)
    [ "$1" != speed-mclock ] || export MCLOCK_OSDS="4 5"   # two mclock OSDs, the others wpq (the lab default)
    setup
    case $1 in
      hero)   # moves already running when the recording starts: the 3 fullest OSDs drain (not filmed)
        read -r GE GOAL < <(goal 3)
        lab sh python3 /repo/dist/ceph-upmapper drain --device-class hdd --usage-ge "$GE" --goal "$GOAL" --apply --yes >/dev/null
        sleep 15
        size=186x38 ;;
      drain)
        read -r GE GOAL < <(goal 2)
        export GE GOAL
        size=150x30 ;;
      remove) size=176x32 ;;
      speed | speed-mclock)
        ini=$'[slow]\nmax_backfills = 1\nmax_active = 1\nsleep = 0.5\n'
        [ "$1" = speed ] || ini+=$'mclock_profile = high_client_ops\n'
        ini+=$'\n[fast]\nmax_backfills = 3\nmax_active = 3\nsleep = 0\n'
        [ "$1" = speed ] || ini+=$'mclock_profile = high_recovery_ops\n'
        printf '%s' "$ini" | d exec -i multi-ceph sh -c 'mkdir -p /etc/ceph-upmapper && cat > /etc/ceph-upmapper/speed.ini'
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
    agg --theme github-dark --font-size 14 --idle-time-limit 2 --last-frame-duration 15 "docs/demo/$1.cast" "docs/demo/$1.gif" >/dev/null 2>&1
    ;;
  lab)   # for lab/try.sh: the hero lab, no recording: the 3 fullest OSDs drain, slowly
    setup
    read -r GE GOAL < <(goal 3)
    lab sh python3 /repo/dist/ceph-upmapper drain --device-class hdd --usage-ge "$GE" --goal "$GOAL" --apply --yes >/dev/null ;;
  *) echo "usage: lab/demo.sh hero | drain | remove | speed | speed-mclock | degraded" >&2; exit 1 ;;
esac
