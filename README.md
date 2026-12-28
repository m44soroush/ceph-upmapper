<p align="center">
  <img src="docs/logo.svg" alt="ceph-upmapper logo: an octopus moving a PG" width="120">
</p>

<h1 align="center">ceph-upmapper</h1>

<p align="center">
  <b>See how far every Ceph backfill really is. Move data only where you want it.</b>
</p>

<p align="center">
  <a href="https://github.com/m44soroush/ceph-upmapper/actions/workflows/tests.yml"><img src="https://github.com/m44soroush/ceph-upmapper/actions/workflows/tests.yml/badge.svg" alt="tests"></a>
  <a href="https://pypi.org/project/ceph-upmapper/"><img src="https://img.shields.io/pypi/v/ceph-upmapper?label=pypi" alt="PyPI"></a>
  <img src="https://img.shields.io/badge/ceph-18%20to%2021-blue" alt="Ceph 18 to 21">
  <img src="https://img.shields.io/badge/python-3.9%2B-blue" alt="Python 3.9+">
  <img src="https://img.shields.io/badge/dependencies-none-brightgreen" alt="no dependencies">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-Apache--2.0-blue" alt="Apache-2.0"></a>
</p>

<p align="center">
  <img src="docs/demo/hero.gif" alt="recovery-status: each moving PG, from which OSD to which, how far it really is, why it waits, and with --eta the time left" width="100%">
</p>

A command line tool for Ceph operators. It shows every OSD and every moving PG: how far the copy really is, which
backfill slots are used, why a PG waits, and the %USE when the moves end. It plans PG moves with
`pg-upmap-items` and shows the plan first: **nothing changes until you add `--apply`**.

One Python file. No dependencies. Ceph 18 to 21.

## Why

| You see this | ceph-upmapper |
|---|---|
| `ceph -s` says "4% misplaced". Which PGs move, from which OSD to which? Why does one wait? When does it end? | **`recovery-status`** shows each moving PG: from where to where, how far it really is, why it waits, and with `--eta` the time left |
| Removing a host moves data twice, and also between the OSDs that stay | **`remove`** moves each PG once, with no side moves |
| One OSD is at 90% while the others are at 60% | **`drain`** and **`balance`** move data by real %USE, not by PG count |
| wpq and mclock OSDs need different recovery settings | **`recovery-speed`** writes the right keys for each OSD, and shows what each one really uses |
| Your cluster is 85% full and a disk dies. Its rebuilds crowd onto a few OSDs. They copy only a few at a time, fill up to 90% and stop with `backfill_toofull`, and your data stays one copy short for much longer | **`balance-degraded`** moves the waiting rebuilds to quiet OSDs on other hosts, below the %USE limit you set |

## Install

```bash
pipx install ceph-upmapper
```

Or download the single file:

```bash
curl -LO https://github.com/m44soroush/ceph-upmapper/releases/latest/download/ceph-upmapper
chmod +x ceph-upmapper && sudo mv ceph-upmapper /usr/local/bin/
```

Tab completion: add `eval "$(ceph-upmapper completion bash)"` to `~/.bashrc` (or `zsh` to `~/.zshrc`).

Run it where `ceph -s` works: a host with the admin key, `cephadm shell`, or the Rook toolbox. See
[where to run it](docs/where-to-run.md).

## Quick start

```bash
ceph-upmapper recovery-status --eta                           # what moves where, how far it is, the time left (read-only)
ceph-upmapper drain --device-class hdd --usage-ge 90          # a plan for the OSDs at 90% or more: nothing changes
ceph-upmapper drain --device-class hdd --usage-ge 90 --apply  # run the plan
ceph-upmapper recovery-speed slow --device-class hdd --apply  # slow down recovery on hdd OSDs (asks first)
```

## Commands

| Command | What it does |
|---|---|
| [`recovery-status`](docs/recovery-status.md) | every moving PG: progress, slots, waits, %USE after, time left (read-only) |
| [`remove`](docs/remove.md) | empty OSDs or hosts for good, also a dead OSD; each PG moves once; safe Ctrl-C and resume |
| [`drain`](docs/drain.md) | move clean PGs off full OSDs, or off a host |
| [`balance`](docs/balance.md) | even out the %USE of a device class, and its primaries with no extra data moved |
| [`balance-degraded`](docs/balance-degraded.md) | spread the rebuilds of missing copies |
| [`recovery-speed`](docs/recovery-speed.md) | show, set or reset the recovery speed per OSD, for wpq and mclock |
| [`cancel-backfill`, `keep`](docs/cancel-backfill-and-keep.md) | stop the moves you do not want now |
| [`snapshot`, `restore`](docs/snapshot-and-restore.md) | undo the data moves of a CRUSH change |
| [`remap`, `check`](docs/remap-and-check.md) | move one shard of one PG; count the moves into a set of OSDs |

Every command has `-h` with all options and examples. OSD lists take ids, ranges (`10-19`) and CRUSH bucket
names (host, rack, root).

## More demos

<details>
<summary><b>drain</b>: move data off the fullest OSDs, plan first</summary>
<br>
<img src="docs/demo/drain.gif" alt="drain --apply: the plan, the question, then it applies, checks, and writes an undo file" width="100%">
</details>

<details>
<summary><b>remove</b>: take a host out for good, each PG moves once</summary>
<br>
<img src="docs/demo/remove.gif" alt="remove --apply: the steps, the question, then recovery-status of the removed host" width="100%">
</details>

<details>
<summary><b>recovery-speed</b>: show and set the recovery speed, with your own profiles</summary>
<br>
<img src="docs/demo/speed.gif" alt="recovery-speed: the speed of each OSD, a profile file, apply with its check, and the new values" width="100%">
</details>

<details>
<summary><b>recovery-speed</b> on a cluster with wpq and mclock OSDs: one profile for both</summary>
<br>
<img src="docs/demo/speed-mclock.gif" alt="recovery-speed with wpq and mclock OSDs: each gets the right settings from one profile" width="100%">
</details>

<details>
<summary><b>balance-degraded</b>: a disk died, spread its rebuilds</summary>
<br>
<img src="docs/demo/degraded.gif" alt="balance-degraded: rebuilds wait for one OSD; --apply spreads them to OSDs on other hosts" width="100%">
</details>

## Safe by default

- **Plan first.** Without `--apply`, a command only shows what it would do.
- **Checked twice.** With `--apply` it reads the cluster again, runs only the commands that are still valid, and
  then checks that each PG has the planned OSDs.
- **Undo file.** Every `--apply` writes one. Run it with `sh` to put the old upmaps back.
- **Ceph's rules.** A target keeps the failure domain, the CRUSH root and the device class. It refuses to run
  while the mgr balancer is on in upmap mode.
- **Gentle.** Commands go out in small batches, and it waits until no PG is peering. Ctrl-C stops cleanly.

## Compared with other tools

| | ceph-upmapper | [pgremapper](https://github.com/digitalocean/pgremapper) | [TheJJ ceph-balancer](https://github.com/TheJJ/ceph-balancer) | [mgr balancer](https://docs.ceph.com/en/latest/rados/operations/balancer/) |
|---|---|---|---|---|
| Remove a host, each PG moves once | yes | partly, by hand | no | no |
| Drain full OSDs by real %USE | yes | by PG count | yes | no |
| How far each backfill is, why a PG waits | yes | no | partly | no |
| Recovery speed for wpq and mclock | yes | no | no | no |
| Long-term balance | simple | no | yes, its main job | yes |
| Throttle by backfill reservations | no | yes | no | no |
| CRUSH rules with many steps (rack, then host) | no, refused | not checked | yes | yes |

For long-term balance, use the mgr balancer or TheJJ's ceph-balancer. ceph-upmapper is for planned work: turn the
mgr balancer off, do the job, turn it on again. [The full comparison](docs/comparison.md).

## Learn more

- [How it works](docs/how-it-works.md): upmap basics, how a plan is made, and the Ceph facts it relies on.
- [Docs for each command](docs/README.md), with supported versions and when not to use it.

## Contributing

Issues and pull requests are welcome; see [CONTRIBUTING.md](CONTRIBUTING.md).

## Thanks

Built with the help of Claude Opus 5.5 by Anthropic: code, tests, docs and lab runs. Every Ceph fact was checked in
the Ceph source and tested on a lab cluster before it went in.

## License

Apache License 2.0, see [LICENSE](LICENSE). Copyright 2026 Mohammad Soroushzadeh.
