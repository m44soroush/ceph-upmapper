#!/usr/bin/env bash
# Throw-away Ceph in one container: 1 mon, 1 mgr, 6 memstore OSDs (osd.0-5, one CRUSH host each), no cephadm.
# All data is in RAM (tmpfs + memstore), so nothing is written to disk. Slow recovery, for testing ceph-upmapper.
# RAM: data x 3; keep rados bench --max-objects 8000.
# The PG log is kept short (20), so a new or empty OSD needs backfill, not log recovery.
set -euo pipefail

TAG="${TAG:-v18.2.7}" # Ceph version tag, for example v19.2.7 or v20.2.5
MULTI_VM="${MULTI_VM-}" # Lima VM whose docker is used; empty = docker on this machine
IMAGE="${IMAGE:-quay.io/ceph/ceph:$TAG}"
RECOVERY_SLEEP="${RECOVERY_SLEEP:-1}" # none = no recovery values in ceph.conf (the file wins over ceph config set)
OP_QUEUE="${OP_QUEUE:-wpq}"   # osd op queue of all OSDs
MCLOCK_OSDS="${MCLOCK_OSDS-}" # "3 4 5": these OSDs use mclock_scheduler
MEMSTORE_BYTES="${MEMSTORE_BYTES:-536870912}" # size of each OSD; smaller = higher %USE with less RAM
REPO_DIR="${REPO_DIR:-$(cd "$(dirname "$0")/.." && pwd)}" # mounted read-only at /repo
NAME=multi-ceph

d() {
  if [ -n "$MULTI_VM" ]; then limactl shell --workdir / "$MULTI_VM" sudo docker "$@"; else docker "$@"; fi
}

# Runs inside the container as PID 1.
inner() {
  cat <<'EOF'
set -e
FSID=22222222-3333-4444-5555-666666666666
cat > /etc/ceph/ceph.conf <<CONF
[global]
fsid = $FSID
mon host = 127.0.0.1
mon initial members = a
public addr = 127.0.0.1
keyring = /var/lib/ceph/keyring
log file = /var/log/ceph/\$name.log
osd pool default size = 3
osd pool default min size = 2
osd pool default pg num = 1
osd pool default pgp num = 1
osd pool default pg autoscale mode = off
mon osd down out interval = 99999999
mon allow pool delete = true
auth allow insecure global id reclaim = false
[osd]
osd objectstore = memstore
memstore device bytes = $MEMSTORE_BYTES
osd crush initial weight = 1
osd memory target = 939524096
osd op queue = $OP_QUEUE
osd recovery sleep = $RECOVERY_SLEEP
osd recovery sleep hdd = $RECOVERY_SLEEP
osd recovery sleep ssd = $RECOVERY_SLEEP
osd recovery sleep hybrid = $RECOVERY_SLEEP
osd recovery max active = 1
osd max backfills = 1
osd min pg log entries = 20
osd max pg log entries = 20
osd pg log trim min = 1
CONF
[ "$RECOVERY_SLEEP" != none ] || sed -i '/^osd recovery sleep\|^osd recovery max active\|^osd max backfills/d' /etc/ceph/ceph.conf
for i in 0 1 2 3 4 5; do
  printf '[osd.%s]\ncrush location = root=default host=h%s\n' $i $i >> /etc/ceph/ceph.conf
  case " $MCLOCK_OSDS " in *" $i "*) echo 'osd op queue = mclock_scheduler' >> /etc/ceph/ceph.conf ;; esac
done

# OSD start: fresh memstore with the same id/uuid/key each time, so a killed OSD rejoins empty.
cat > /osd.sh <<'OSD'
set -e
i=$1
U=/var/lib/ceph/uuid-$i
[ -e $U ] || { cat /proc/sys/kernel/random/uuid > $U; ceph osd new "$(cat $U)" $i >/dev/null; }
rm -rf /var/lib/ceph/osd/ceph-$i
mkdir -p /var/lib/ceph/osd/ceph-$i
ceph-osd -i $i --mkfs --osd-uuid "$(cat $U)" >/dev/null 2>&1
exec ceph-osd -f -i $i
OSD

mkdir -p /var/lib/ceph/mon/ceph-a /var/lib/ceph/mgr/ceph-x
K=/var/lib/ceph/keyring
ceph-authtool --create-keyring $K --gen-key -n mon. --cap mon 'allow *'
ceph-authtool $K --gen-key -n client.admin --cap mon 'allow *' --cap osd 'allow *' --cap mgr 'allow *' --cap mds 'allow *'
ceph-authtool $K --gen-key -n mgr.x --cap mon 'allow profile mgr' --cap osd 'allow *' --cap mds 'allow *'
for i in 0 1 2 3 4 5; do
  ceph-authtool $K --gen-key -n osd.$i --cap mon 'allow profile osd' --cap mgr 'allow profile osd' --cap osd 'allow *'
done
monmaptool --create --addv a '[v2:127.0.0.1:3300,v1:127.0.0.1:6789]' --fsid $FSID /tmp/monmap
ceph-mon --mkfs -i a --monmap /tmp/monmap --keyring $K
trap 'kill $(jobs -p) 2>/dev/null; wait; exit 0' TERM
ceph-mon -f -i a &
ceph-mgr -f -i x &
ceph osd set-require-min-compat-client reef
ceph osd set noautoscale
for i in 0 1 2 3 4 5; do bash /osd.sh $i & done
# ceph-osd segfaults when started by docker exec, so start-osd asks PID 1 through this pipe.
mkfifo /osdq
while :; do read -r n < /osdq; bash /osd.sh "$n" & done &
wait
EOF
}

cmd_up() {
  local t0=$SECONDS
  d rm -f "$NAME" >/dev/null 2>&1 || true
  d run -d --name "$NAME" --hostname ceph-admin --tmpfs /var/lib/ceph:size=2g --tmpfs /var/log/ceph:size=512m \
    -v "$REPO_DIR:/repo:ro" -e "RECOVERY_SLEEP=$RECOVERY_SLEEP" -e "OP_QUEUE=$OP_QUEUE" -e "MCLOCK_OSDS=$MCLOCK_OSDS" -e "MEMSTORE_BYTES=$MEMSTORE_BYTES" \
    -e "INNER=$(inner | base64 | tr -d '\n')" \
    --entrypoint bash "$IMAGE" -c 'echo "$INNER" | base64 -d | bash' >/dev/null
  until d exec "$NAME" bash -c 'ceph --connect-timeout 5 osd stat 2>/dev/null | grep -q "6 osds: 6 up.*6 in"'; do sleep 2; done
  until d exec "$NAME" ceph balancer off >/dev/null 2>&1; do sleep 2; done
  until d exec "$NAME" bash -c 'ceph pg stat | grep -qE "^[0-9]+ pgs: [0-9]+ active\+clean;"'; do sleep 2; done
  echo "$NAME is healthy after $((SECONDS - t0)) s. Next: ./multi.sh ceph -s"
}

cmd_osd() {
  local n="${2:?usage: multi.sh $1-osd <N>}"
  if [ "$1" = stop ]; then
    d exec "$NAME" bash -c "for p in /proc/[0-9]*; do tr '\0' ' ' < \$p/cmdline 2>/dev/null | grep -q '^ceph-osd -f -i $n \$' && kill -9 \${p#/proc/}; done; ceph osd down $n"
  else
    d exec "$NAME" bash -c "echo $n > /osdq"
  fi
}

case "${1:-}" in
  up) cmd_up ;;
  ceph) shift; d exec "$NAME" ceph "$@" ;;
  sh) shift; d exec "$NAME" "$@" ;;
  stop-osd) cmd_osd stop "${2:-}" ;;
  start-osd) cmd_osd start "${2:-}" ;;
  down) d rm -f "$NAME" >/dev/null 2>&1 || true; echo "removed $NAME and its data" ;;
  *) echo "usage: multi.sh up | ceph <args...> | sh <command...> | stop-osd N | start-osd N | down  (env: TAG, IMAGE, RECOVERY_SLEEP, OP_QUEUE, MCLOCK_OSDS, MEMSTORE_BYTES, MULTI_VM, REPO_DIR)" >&2; exit 1 ;;
esac
