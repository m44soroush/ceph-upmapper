# Test stages, run INSIDE the multi-ceph container: bash -s <A|B|C|D|E|F> < test-stages.sh
# A data+snapshot, B out osd.0 and tools, C cancel/restore, D balance/drain/remove, E unit tests, F extra check
export NO_COLOR=1
U="python3 /repo/dist/ceph-upmapper"
R="$U recovery-status"
run(){ echo; echo "##### \$ $*"; "$@" 2>&1 | head -${LINES_MAX:-60}; echo "##### exit=${PIPESTATUS[0]}"; }
runu(){ echo; echo "##### \$ $*"; "$@" 2>&1 | head -${LINES_MAX:-60}; echo "##### exit=${PIPESTATUS[0]}"; }
case "$1" in
A) # setup
 ceph osd crush reweight osd.5 2 >/dev/null
 ceph osd pool create rep 32 32 replicated >/dev/null
 ceph osd erasure-code-profile set ec21 k=2 m=1 crush-failure-domain=host >/dev/null
 ceph osd pool create ec 16 16 erasure ec21 >/dev/null
 ceph osd pool application enable rep rados >/dev/null; ceph osd pool application enable ec rados >/dev/null
 until ceph pg stat | grep -qE "^[0-9]+ pgs: [0-9]+ active\+clean;"; do sleep 2; done
 rados bench -p rep 20 write --no-cleanup -b 4096 -t 4 --max-objects 8000 2>&1 | tail -4
 rados bench -p ec 20 write --no-cleanup -b 4096 -t 4 --max-objects 8000 2>&1 | tail -4
 ceph df; ceph osd df tree
 run $U snapshot /tmp/snap.json
 ;;
S) run $U snapshot /tmp/snap.json
 ;;
B) # backfill + tools
 ceph osd out 0; sleep 6
 ceph -s | head -20
 run $R
 run $R --no-pgs
 run $R --osds 0-2
 run $R --pool rep
 run $R --pool ec --tier hdd --eta 10
 run $R --osds h0,h1 --all
 run $U check --to 1-5
 run $U check --to none
 run $U check --to-host-ids 1-2 --pool rep
 run $U cancel-backfill
 run $U cancel-backfill --include-osds 0 -v
 run $U keep --help
 ;;
C) # moves between in OSDs, then cancel and restore
 ceph osd in 0; sleep 2
 until ceph pg stat | grep -qE "^[0-9]+ pgs: [0-9]+ active\+clean;"; do sleep 3; done
 ceph osd crush reweight osd.3 3 >/dev/null; ceph osd crush reweight osd.5 1 >/dev/null; sleep 5
 ceph pg stat
 LINES_MAX=25 run $R --no-pgs
 run $U check --to 3
 run $U cancel-backfill
 run $U cancel-backfill --include-osds 3 --target -v
 run $U keep --to 3
 run $U cancel-backfill --apply --yes
 sleep 3; ceph pg stat
 run $U restore /tmp/snap.json
 run $U restore /tmp/snap.json --apply --yes
 sleep 3; ceph pg stat
 ;;
D) # balance / drain / remove
 ceph osd in 0; sleep 2
 until ceph pg stat | grep -qE "^[0-9]+ pgs: [0-9]+ active\+clean;"; do sleep 3; done
 ceph osd df
 run $U balance --tier hdd
 run $U balance --tier hdd --band 1 -v
 run $U drain --from 5
 run $U drain --usage-ge 1 --goal 1
 run $U remap --help
 run $U remove 4
 run $U remove 4 --apply --yes
 sleep 5; ceph osd df; ceph -s | head -20
 ;;
E) cd /repo
 for t in tests/test_upmap.py tests/test_status.py tests/test_cli.py; do
  python3 $t > /tmp/t.out 2>&1; echo "== $t exit=$?  ok=$(grep -c '^ok' /tmp/t.out)  other=$(grep -vc '^ok' /tmp/t.out)"; grep -v '^ok' /tmp/t.out | head -${LINES_MAX:-40}
 done
 ;;
F) # settled moves: wait until peering is over, then compare plans
 ceph tell 'osd.*' injectargs '--osd_recovery_sleep_hdd=0 --osd_recovery_sleep=0 --osd_max_backfills=4' >/dev/null 2>&1
 until ceph pg stat | grep -qE "^[0-9]+ pgs: [0-9]+ active\+clean;"; do sleep 3; done
 ceph tell 'osd.*' injectargs '--osd_recovery_sleep_hdd=2 --osd_recovery_sleep=2 --osd_max_backfills=1' >/dev/null 2>&1
 ceph osd crush reweight osd.2 0.2 >/dev/null; ceph osd crush reweight osd.4 2 >/dev/null
 for i in $(seq 40); do sleep 2; ceph pg stat | grep -qE "peering|unknown|activating" || break; done
 ceph pg stat
 run $R --no-pgs
 run $R --osds 2,4 --eta 10
 run $U check --to 4
 run $U cancel-backfill
 run $U cancel-backfill --include-osds 4 --target -v
 run $U cancel-backfill --apply --yes
 sleep 3; ceph pg stat
 ;;
esac
