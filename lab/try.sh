#!/usr/bin/env bash
# A lab with PG moves running, to try ceph-upmapper by hand (6 OSDs on 6 hosts, all in RAM).
#   lab/try.sh          build, start the lab, start some moves (about 3 min)
#   lab/try.sh shell    a shell in the lab: ceph and ceph-upmapper work there
#   lab/multi.sh down   remove it
# env as multi.sh: MULTI_VM (a Lima VM with docker; empty = docker here), TAG or IMAGE
set -euo pipefail
cd "$(dirname "$0")/.."
d() { if [ -n "${MULTI_VM-}" ]; then limactl shell --workdir / "$MULTI_VM" sudo docker "$@"; else docker "$@"; fi; }
if [ "${1:-}" = shell ]; then
  [ -n "${MULTI_VM-}" ] && exec limactl shell --workdir / "$MULTI_VM" sudo docker exec -it multi-ceph bash
  exec docker exec -it multi-ceph bash
fi
./build.sh
if [ -n "${MULTI_VM-}" ]; then   # the lab mounts the repo from the VM, so copy what it needs there
  export REPO_DIR=/tmp/ceph-upmapper
  limactl shell "$MULTI_VM" -- sh -c "rm -rf $REPO_DIR && mkdir -p $REPO_DIR"
  COPYFILE_DISABLE=1 tar --no-xattrs -cf - dist lab src 2>/dev/null | limactl shell "$MULTI_VM" -- tar xf - -C "$REPO_DIR" 2>/dev/null
fi
lab/demo.sh lab
d exec multi-ceph ln -sf /repo/dist/ceph-upmapper /usr/local/bin/ceph-upmapper
echo "ready: lab/try.sh shell, then for example: ceph-upmapper recovery-status --eta"
