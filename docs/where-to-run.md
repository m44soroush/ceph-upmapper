# Where to run it

ceph-upmapper runs `ceph` commands, so it needs the `ceph` command with the admin key, and Python 3.9 or newer. Any
host where `ceph -s` works is fine. These are the usual places.

## A host with the admin key

- **cephadm:** hosts with the `_admin` label get `/etc/ceph/ceph.conf` and the admin keyring; the first host has
  it from bootstrap ([Ceph docs](https://docs.ceph.com/en/reef/cephadm/operations/#client-keyrings-and-configs)).
  The `ceph` command comes from the `ceph-common` package.
- **Clusters from packages** (for example ceph-ansible): usually the mon hosts.

```bash
ceph-upmapper recovery-status
```

The system Python of RHEL 8 is 3.6. Run the file with a newer one (`python3.9 ceph-upmapper -h`), or use
`cephadm shell` below.

## Inside cephadm shell

The Ceph container has Python 3.9 and the admin key. Mount the file, and a host folder for the files the tool
writes:

```bash
cephadm shell -m /usr/local/bin/ceph-upmapper /var/tmp:/var/tmp -e TMPDIR=/var/tmp
alias ceph-upmapper='python3 /mnt/ceph-upmapper'    # inside the shell
ceph-upmapper recovery-status
```

Or one command at a time (no colors, because it has no terminal):

```bash
cephadm shell -m /usr/local/bin/ceph-upmapper /var/tmp:/var/tmp -e TMPDIR=/var/tmp -- python3 /mnt/ceph-upmapper recovery-status
```

- `-m FILE` mounts the file at `/mnt/` and its name.
- **Keep `/var/tmp:/var/tmp -e TMPDIR=/var/tmp`.** Each `--apply` writes its undo file to `$TMPDIR`, and `remove`
  keeps its resume file there. Without it they go to the container's `/tmp`, which is gone when the shell exits.

Tested on Ceph 18.2.7 with cephadm: `recovery-status`, `recovery-speed`, a `drain` plan, and the question of
`--apply`.

## Rook

Copy the file into the toolbox pod and run it there. The toolbox of current Rook versions uses the Ceph image, which
has Python 3.9 or newer.

```bash
kubectl -n rook-ceph exec -i deploy/rook-ceph-tools -- sh -c 'cat > /tmp/ceph-upmapper' < ceph-upmapper
kubectl -n rook-ceph exec -it deploy/rook-ceph-tools -- python3 /tmp/ceph-upmapper recovery-status
```

`/tmp` in the pod is gone when the pod restarts: copy the undo file out after an `--apply`. Not tested by us on Rook
yet; reports are welcome.
