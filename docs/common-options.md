# Common options

## OSD lists

Options that take OSDs (`--osds`, `--from`, `--to`, `--exclude-osds`, `--include-osds`, and the OSD argument of
`remove`) accept a comma list of:

- OSD ids: `130`
- ranges: `126-135`
- any CRUSH bucket name from `ceph osd tree`: a host (`node13`), a rack (`rack2`), a root (`default`). A bucket means
  every OSD under it.
- the pgremapper style `bucket:node13` (the prefix is ignored).

Example: `--osds 130,140-145,node13,rack2`. A name that is not a bucket or OSD stops the command with
"unknown CRUSH bucket or OSD". Shadow buckets such as `default~hdd` are not accepted; use `--device-class` for a device
class.

### Host numbers

Many commands also have a `--...-host-ids` twin (`--to-host-ids`, `--exclude-host-ids`, `--include-host-ids`,
`--from-host-ids`, and `--host-ids` in `recovery-status`). It takes host **numbers**: the last number in the host
name. `--to-host-ids 18-20` means the hosts whose names end in 18, 19 and 20. When two hosts share a number (for
example `ssd-node3` and `hdd-node3`), add `--device-class`, or use the full host names in the OSD list instead.

## --device-class (also --device-class)

A CRUSH device class: `hdd`, `ssd`, `nvme`, or any class you made with `ceph osd crush set-device-class`. It is
never a pool; use `--pool` for that.

You can give your device classes your own names with the `CEPH_TIERS` environment variable:

```bash
export CEPH_TIERS="fast=ssd,big=hdd"
ceph-upmapper balance --device-class big  # the same as --device-class hdd
```

What `--device-class` limits depends on the command: the PGs (all their OSDs must be in the device class), the targets, or both.
Each command's `-h` says which.

## --pool

A pool name or id. Only PGs of that pool are planned or shown.

## --apply, --yes, -v

- Without `--apply` nothing changes: the command prints the plan.
- `--apply` asks before it starts; `--yes` skips the question (for scripts).
- `-v` also prints each PG with its old and new set, the `ceph` command, and the undo command.

## Pacing: --batch, --concurrency, --sleep

See [how it works: pacing](how-it-works.md#pacing). Defaults: `--batch 50 --concurrency 5 --sleep 0`; when the
change touches ssd OSDs `--batch 10 --concurrency 10 --sleep 20`. On a busy cluster use
`--batch 10 --concurrency 10 --sleep 30`.

## Limits for targets: --max-use, --max-in, --per-target

- `--max-use PCT`: a target must stay below PCT %USE after its new moves (default 85).
- `--max-in N`: skip a target that has N incoming moves in all; running moves count. In `balance-degraded` it
  means a little more, see that page.
- `--per-target N`: at most N new moves to one target in this run.

## Environment

| Variable | Meaning |
|---|---|
| `CEPH_TIERS` | your own names for device classes: `fast=ssd,big=hdd` |
| `NO_COLOR` | no colors (the same as `--no-color`); there are no colors when the output is not a terminal |
| `TMPDIR` | where undo files and the `remove` state file go (default `/tmp`) |
| `CEPH_UPMAPPER_SPEED` | the path of the `recovery-speed` profile file |
| `COLUMNS` | the width `recovery-status` uses for its lines |

## Shell completion

The completion scripts are inside the tool (the single file and the pip package). It completes commands, options
with their help, and values from the cluster: host names, device classes and pools.

```bash
eval "$(ceph-upmapper completion bash)"    # bash: add this line to ~/.bashrc
eval "$(ceph-upmapper completion zsh)"     # zsh: add this line to ~/.zshrc, after compinit
```

In zsh you can also save the script once: `ceph-upmapper completion zsh > DIR/_ceph-upmapper`, with DIR in
`$fpath`. Host names and device classes need `jq`.

## Exit codes

- 0: done (or a dry run).
- 1: an error, a refused run (for example the mgr balancer is on), or `recovery-speed` found an OSD that does
  not use the wanted value after `--apply`.
- 2: wrong options (argparse).
