# ceph-upmapper docs

The [main README](../README.md) is the short tour. These pages explain each command in depth: what it is for,
how it works inside, its options, its output, and its limits.

Start here:

- [Where to run it](where-to-run.md): a host with the admin key, `cephadm shell`, or the Rook toolbox.
- [How it works](how-it-works.md): upmap basics, how a plan is made and applied, the safety checks, the undo
  file, and the Ceph facts the tool relies on.
- [Common options](common-options.md): OSD lists, `--device-class`, `--pool`, `--apply`, pacing, environment variables, shell
  completion.
- [Compared with other tools](comparison.md): pgremapper, TheJJ's ceph-balancer, upmap-remapped, the mgr balancer.

Commands:

| Command | Page | Changes the cluster |
|---|---|---|
| `recovery-status` | [recovery-status.md](recovery-status.md) | no |
| `recovery-speed` | [recovery-speed.md](recovery-speed.md) | with `--apply` (config keys only) |
| `remove` | [remove.md](remove.md) | with `--apply` |
| `drain` | [drain.md](drain.md) | with `--apply` |
| `balance` | [balance.md](balance.md) | with `--apply` |
| `balance-degraded` | [balance-degraded.md](balance-degraded.md) | with `--apply` |
| `cancel-backfill`, `keep` | [cancel-backfill-and-keep.md](cancel-backfill-and-keep.md) | with `--apply` |
| `snapshot`, `restore` | [snapshot-and-restore.md](snapshot-and-restore.md) | `restore` with `--apply` |
| `remap`, `check` | [remap-and-check.md](remap-and-check.md) | `remap` with `--apply` |

Every command also has `ceph-upmapper COMMAND -h` with all options, notes and examples. When a page and `-h`
disagree, `-h` is right (it comes from the code); please open an issue.

## Tested versions

- Ceph 18.2.7, 19.2.7, 20.2.5 (and 20.2.4 for `recovery-speed`), 21.2.0 (a development build). The tests run in a
  small lab cluster (6 OSDs, memstore): see [lab/](../lab/).
- Python 3.9 to 3.13, in CI on every push. The unit tests use a fake cluster and need no Ceph.

## When not to use it

- While the mgr balancer is on. Turn it off first; turn it on again after your work.
- Pools whose CRUSH rule has more than one choose or take step: the tool does not change them.
- Failure-domain changes (for example host to rack): the PGs that break the new rule are skipped, so they still
  move.
- `balance` on compressed pools: the size of a move ignores compression, so AFTER and the `--max-use` check can
  be wrong.
- `recovery-speed` on EC pools with mclock before Ceph 20.2.5: EC recovery reads do not go through mclock
  ([tracker 71655](https://tracker.ceph.com/issues/71655)), so a "slow" profile cannot slow them. Use wpq there.
- On mclock, a "slow" profile such as `high_client_ops` gives recovery a smaller share. It is not a hard limit like
  the wpq sleep.
- An EC PG whose shards must swap places is skipped: `pg-upmap-items` cannot express a swap.
- Two groups of OSDs in one CRUSH root that share one device class (for example two rules that take different
  buckets of the same root, both `ssd`): `balance --device-class ssd` uses one mean for both (the mean is per root), and
  the BALANCE block of `recovery-status` always groups by device class only. Give each group its own device class
  (any name works: `ceph osd crush set-device-class`), or limit the run with `--pool` and `--to`.
