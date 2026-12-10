# ceph-upmapper docs

The [main README](../README.md) is the short tour. These pages explain each command in depth: what it is for,
how it works inside, its options, its output, and its limits.

Start here:

- [How it works](how-it-works.md): upmap basics, how a plan is made and applied, the safety checks, the undo
  file, and the Ceph facts the tool relies on.
- [Common options](common-options.md): OSD lists, `--tier`, `--pool`, `--apply`, pacing, environment variables.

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
