# ceph-upmapper

[![tests](https://github.com/m44soroush/ceph-upmapper/actions/workflows/tests.yml/badge.svg)](https://github.com/m44soroush/ceph-upmapper/actions/workflows/tests.yml)
[![license](https://img.shields.io/badge/license-Apache--2.0-blue)](LICENSE)
![python](https://img.shields.io/badge/python-3.9%2B-blue)
![ceph](https://img.shields.io/badge/ceph-18%20to%2021-blue)

A command line tool for Ceph operators. It plans and applies PG moves with `ceph osd pg-upmap-items`, shows how
far each backfill is, and sets the recovery speed on wpq and mclock OSDs. It is one Python file with no
dependencies.

`ceph-upmapper recovery-status` on a test cluster (some PG lines cut):

```text
BALANCE  %USE
disks          4  now    45.0% …  91.2%  spread 46.2%  ≥85%: 2  ≥90%: 1
                  after  47.8% …  92.0%  spread 44.2%  ≥85%: 1  ≥90%: 1
hdd_archive    2  now    60.0% …  85.0%  spread 25.0%  ≥85%: 1  ≥90%: 0
                  after  60.7% …  84.8%  spread 24.1%  ≥85%: 0  ≥90%: 0

  OSD   HOST                TIER          USE% → AFTER   PGS (PRI) → AFTER        SIZE  -OUT  run/wait           +IN   run/wait           DONE                SLOTS                     ACTIVE/SLEEP
  0     x-osd1              disks         91.2 →  92.0   4 (3)     → 7 (4)       16.0T   -280G 0/1                +490G 1/3               [#.........]   9%   pri 1/3      tgt 2/3      3/0.1
    ├─  1.a                 ← 1          running                                 +300G  primary 1                                         [###.......]  25%   pri 1/1                   3/0.1
    ├─  1.b                 → 3          waiting                                 -280G  primary 0                                         [..........]   0%   waits: target 3 1/1 +1
    └─  1.1d                ← 1          waiting                                +90.0G  primary 5                                         [..........]   0%   waits: primary 5 2/2 +1
  3     x-osd2              disks         45.0 →  47.8   5 (0)     → 7 (2)       12.0T  -                         +340G 1/1               [..........]   0%   pri 0/2      tgt 1/1 +1   3/0.1
    ├─  1.b                 ← 0          waiting                                 +280G  primary 0                                         [..........]   0%   waits: target 3 1/1 +1
    └─  2.0                 ← 2          running                                +60.0G  primary 2                                         [..........]   0%   pri 2/2                   3/0.4
```

## The problem

- **Removing a host moves data twice.** `ceph osd out` moves the PGs away. When the OSDs later leave the CRUSH
  map, the host weight changes and CRUSH moves data again. Each time, CRUSH also moves PGs between OSDs that stay
  (side moves).
- **Full OSDs.** The mgr balancer evens out PG counts, not bytes. One OSD can be at 90 %USE while others are at 60.
- **`ceph -s` does not show how far a backfill is.** It shows misplaced objects for the whole cluster. It does not
  show which OSD is slow, how far each PG is, or why a PG waits.
- **wpq and mclock need different speed settings.** On mclock, the OSD ignores the recovery sleep, and it removes
  `osd_max_backfills` unless an override is set. A cluster with both schedulers needs both kinds of settings.

## What it does

1. Removes OSDs so that each PG moves once: `remove` sets crush weight 0 and pins every other PG in place, so
   `ceph orch osd rm` later moves no data.
2. Drains full OSDs by real %USE, not PG count. Moves that already run, and old PGs that are still being
   deleted, count as done.
3. Changes nothing without `--apply`. Then it reads the cluster again, runs only the commands that are still
   valid, checks the result, and writes an undo file.
4. `recovery-status` shows, per OSD, what moves in and out and how far each backfill really is, from the target's
   own position (`last_backfill`), not from Ceph's object count.
5. `recovery-speed` writes the right keys for each OSD's scheduler, from profiles that you define, and checks that
   the OSDs really use them.
6. It is not a replacement for the mgr balancer. Use it for planned work, then turn the mgr balancer back on.

## Install and quick start

It needs Python 3.9 or newer and the `ceph` CLI with an admin key: run it on a host where `ceph -s` works.

```bash
curl -LO https://github.com/m44soroush/ceph-upmapper/releases/latest/download/ceph-upmapper
chmod +x ceph-upmapper
sudo mv ceph-upmapper /usr/local/bin/

ceph-upmapper recovery-status                        # what moves now, and how far it is (read-only)
ceph-upmapper drain --tier hdd --usage-ge 90         # a plan for the OSDs at 90 %USE or more: nothing changes
ceph-upmapper drain --tier hdd --usage-ge 90 --apply # run the plan
```

If the default `python3` is older (for example 3.6 on RHEL 8), run it with a newer one: `python3.9 ceph-upmapper -h`.
To build the file from source: `./build.sh` (it writes `dist/ceph-upmapper`).
With pip instead: `pip install git+https://github.com/m44soroush/ceph-upmapper@v0.1.0` (in a venv or with `pipx`).

## Commands

Every command has `-h` with all options, notes and examples. The [docs](docs/README.md) explain each command in
depth: how it works, its output and its limits. `--tier` (or `--device-class`, like pgremapper) is a
CRUSH device class, or a name from `CEPH_TIERS`. OSD lists (`--osds`, `--from`, `--to`, ...) take ids, ranges
(`10-19`) and any CRUSH bucket name: host, rack, root.

### recovery-status: what moves, and how far it is (read-only)

```bash
ceph-upmapper recovery-status --osds 142,147 --eta
```

One line per OSD: %USE now and after the moves, data that goes out and comes in, DONE (from the target's
`last_backfill`), backfill slots used/max, and the recovery settings the OSD really uses. Under each OSD, one line
per PG, with the slot queue it waits in. `--eta` measures the speed and adds the time left. A BALANCE block shows
the %USE spread of each tier, now and after the moves.

### remove: empty OSDs for good, each PG moves once

```bash
ceph-upmapper remove node37 --tier ssd            # dry run: read the steps first
ceph-upmapper remove node37 --tier ssd --apply
ceph-upmapper recovery-status --osds 6,7          # watch the moves
ceph orch osd rm 6 7 --zap                        # any time, by hand
```

With `--apply`:

1. `ceph osd set norebalance` and `norecover`: nothing moves from now on.
2. Crush weight 0 for the OSDs, `--step` OSDs at a time (default 1), `--step-sleep` between them (10 s for ssd).
   After each step it waits until no PG is peering. It stops on new slow ops.
3. Every PG is pinned back to where it was, or to its planned target (in batches).
4. `ceph osd unset norebalance` and `norecover`: the planned moves start as normal backfill.

The dry run shows these steps, the number of moves and how long the flags stay set. `ceph orch osd rm --zap` waits
until the OSD is empty and moves no data, so you can run it any time. The tool never runs it: zap cannot be undone.

**Ctrl-C** pauses and asks: `c` go on, `s` stop (pin what is done, unset the flags), `k` stop now and keep the
flags. After `k` or `kill -9`, run the same command again on the same host: it finds its state file in `$TMPDIR`,
pins every PG and unsets the flags. It does not resume when the file is more than 1 hour old, the flags are gone,
an OSD has its weight back, or you pass `--yes`.

### drain: move data off full OSDs, or off a host

```bash
ceph-upmapper drain --tier hdd --usage-ge 90 --goal 88             # every OSD >= 90% until it is below 88%
ceph-upmapper drain --tier hdd --from node13 --exclude-osds 130    # a whole host, never to osd.130
```

Only active+clean PGs move. The emptiest targets go first, and no target goes above `--max-use` (default 85).
PGs whose primary has a free backfill slot go first.

### recovery-speed: show or set the recovery speed

```bash
ceph-upmapper recovery-speed                               # the speed settings of every OSD
ceph-upmapper recovery-speed slow --tier hdd               # what profile [slow] would change (dry run)
ceph-upmapper recovery-speed slow --tier hdd --apply
ceph-upmapper recovery-speed reset --tier hdd --apply      # remove every speed key at osd.N of these OSDs
```

There are no built-in profiles. You write them in an INI file: the first one found of `$CEPH_UPMAPPER_SPEED`,
`~/.config/ceph-upmapper/speed.ini`, `/etc/ceph-upmapper/speed.ini`. An example file (these numbers are only an
example):

```ini
[slow]
max_backfills = 1
max_active = 1
sleep = 0.4
mclock_profile = high_client_ops

[fast]
max_backfills = 1
max_active = 3
sleep = 0
```

- A profile is an exact state: it sets its keys and removes the other speed keys at `osd.N`. `set` only adds.
- It writes only at `osd.N`, never at `osd` or a mask, so new OSDs do not get the values. Down OSDs are skipped.
- wpq OSDs get the sleep. mclock OSDs get the mclock profile (mclock ignores sleeps). Each change also sets
  `osd_mclock_override_recovery_settings true`, before the values.
- After `--apply` it reads the OSDs again and prints each OSD whose value, or real backfill limit
  (`dump_recovery_reservations`), is not the wanted one (exit 1). A value in `ceph.conf` wins over
  `ceph config set`: it shows as "source: file".
- Cost: each `ceph` call takes about 0.1 s. 1000 OSDs with 4 keys are about 7000 calls: about 1 minute at 16 at a
  time on a host with enough free CPUs, about 7 minutes on a host with 2 CPUs.

### cancel-backfill and keep: stop moves

```bash
ceph-upmapper cancel-backfill --include-osds 194,195 --apply   # stop the moves from or to osd.194/195
ceph-upmapper keep --to node18,node19                          # plan: stop the moves that do not go to these hosts
```

Use them after you add OSDs or change CRUSH, to stop the moves you do not want now. A missing copy (degraded) is
always rebuilt, never stopped. A PG that is backfilling now loses its copied part: `--exclude-backfilling` leaves
those PGs alone and stops only the waiting ones. When a replicated PG has two new OSDs at once (for example after
a failed disk), `cancel-backfill` asks the primary (`ceph pg query`, read-only) how much each new OSD already
holds, and keeps the move that is the furthest along.

### snapshot and restore: undo the moves of a CRUSH change

```bash
ceph-upmapper snapshot before.json               # before the CRUSH change ...
ceph-upmapper restore before.json --apply        # ... and after it: undo its moves
```

Only PGs whose up set differs from the snapshot change. Moves that already finished stay. It does not work for a
failure-domain change.

### remap: move one shard of one PG

```bash
ceph-upmapper remap 12.4c 81 190 --apply         # the shard on osd.81 goes to osd.190
ceph-upmapper remap 12.4c 81                     # no TO: it picks one (also for a rebuild)
```

Without TO it picks an OSD of the same class and root, on another host, that keeps the failure domain and stays
below 85 %USE: the one with the fewest incoming moves, then the emptiest.

### check: count moves into and outside a set of OSDs (read-only)

```bash
ceph-upmapper check --to node18,node19
```

### balance: even out the %USE of a tier

```bash
ceph-upmapper balance --tier hdd --max-moves 10
```

It moves clean PG shards off the fullest OSDs until every OSD is within the root mean plus or minus `--band`
(default 2). It is simple. [TheJJ's ceph-balancer](https://github.com/TheJJ/ceph-balancer) is better at this job:
it knows about compression, supports rules with many steps, and keeps PG counts near the mgr balancer's target.

### balance-degraded: spread the rebuilds of missing copies

```bash
ceph-upmapper balance-degraded                                # dry run: every rebuild of a missing copy
ceph-upmapper balance-degraded --osds node11 --max-in 2 --apply
```

When a disk dies, each degraded PG rebuilds its missing copy on one new OSD. Sometimes many rebuilds go to the same
few OSDs, for example after `ceph osd purge` lowers a host's weight, or after `cancel-backfill`. Then each OSD
copies them one by one, and some OSDs get too full. `balance-degraded` keeps the running rebuilds and a few waiting
ones on each OSD (`--max-in`, default 2 incoming moves; `--max-use`, default 85%), and moves the other waiting
rebuilds to OSDs on other hosts, the most crowded OSD first. A new OSD ends with fewer incoming moves than the old
one had, so every move evens out; among those it takes the fewest incoming moves, then the most free space.
Existing copies never move; only the OSD that gets the missing copy changes, and the PG's other pins stay.

## Safety model

- **Dry run by default.** Without `--apply` a command only shows the plan.
- **Read again before apply.** With `--apply` it asks (skip with `--yes`), reads the cluster again, and runs only
  the commands that are still valid.
- **Check after.** It reads the PGs again and prints how many have the planned up set.
- **Undo file.** It writes an undo file to `$TMPDIR` (default `/tmp`), one line per PG. Run it with `sh` to put the
  old pins back.
- **Rules for targets.** A target is up and in, has crush weight > 0, and has the same device class and CRUSH root
  as the source. The failure domain and the rule's `take` bucket are kept. PGs with a missing OSD in the up set
  are skipped.
- **mgr balancer.** Commands that write upmaps refuse to run while the mgr balancer is on in upmap mode: it can
  change the pins later. Turn it off with `ceph balancer off`.
- **Pacing.** Commands go out `--concurrency` at a time, `--batch` per batch. Before the next batch it sleeps
  `--sleep` seconds and waits until no PG is peering (2 minutes at most). Defaults: `--batch 50 --concurrency 5
  --sleep 0`; when the change touches ssd OSDs `--batch 10 --concurrency 1 --sleep 10`. Before it starts it prints
  the lowest time this takes; from batch 2 on it shows about how long is left.
- **Too fast?** Press Ctrl-C once. The commands already sent stay (each one is a valid pin), the rest do not start.
  Run the same command again with gentler values: the new plan has only what is left. `remove` resumes after
  Ctrl-C (see above).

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
  buckets of the same root, both `ssd`): `balance --tier ssd` uses one mean for both (the mean is per root), and
  the BALANCE block of `recovery-status` always groups by device class only. Give each group its own device class
  (any name works: `ceph osd crush set-device-class`), or limit the run with `--pool` and `--to`.

## Compared with other tools

| Task | ceph-upmapper | [pgremapper](https://github.com/digitalocean/pgremapper) | [TheJJ ceph-balancer](https://github.com/TheJJ/ceph-balancer) | [upmap-remapped](https://github.com/cernceph/ceph-scripts) | [mgr balancer](https://docs.ceph.com/en/latest/rados/operations/balancer/) |
|---|---|---|---|---|---|
| Remove a host with no side moves | yes: `remove` | partly: `drain` + reweight by hand | no | partly: weight 0 and flags by hand; CRUSH picks targets | no |
| Drain full OSDs | yes: by bytes | partly: by PG count, you list targets | yes: by bytes | no | no |
| Show how far each backfill is | yes: `recovery-status` | no | partly | no | partly: `ceph -s` |
| Set recovery speed | yes: `recovery-speed` | no | no | no | no |
| Cancel backfill | yes | yes | yes | yes | no |
| Spread the rebuilds of missing copies | yes: `balance-degraded` | partly: `remap` one PG by hand | no | no | no |
| Undo a CRUSH change | partly: `snapshot`/`restore` | partly: export/import | no | partly | no |
| Balance by bytes | yes (simple) | no | yes: its main job | no | no |
| Balance by PG count | no | partly | partly | no | yes |
| Throttle by backfill reservations | no: batches and limits | yes | no | no | no |
| Rules with many steps | no: refused | not checked | yes | partly | yes |
| Applies its own commands | yes, checks after | yes | no: prints them | no: prints them | yes, by itself |

## Tested versions

- Ceph 18.2.7, 19.2.7, 20.2.5 (and 20.2.4 for `recovery-speed`), 21.2.0 (a development build). Tests run in a
  small lab cluster (6 OSDs, memstore), not on a big cluster.
- Python 3.9 to 3.13.

## Ceph facts we rely on

Each fact has the version where we checked it in the lab, or "source" when we only read the Ceph code.

- The mon drops the **whole** `pg_upmap_items` entry of a PG when one target is outside the rule's `take`
  bucket. The good pairs of that PG are lost too, and data moves. (18.2.7)
- The mon also drops the whole entry when a pin points to an OSD that is out or has crush weight 0. (18.2.7)
- Without `osd_mclock_override_recovery_settings`, an mclock OSD removes a `ceph config set` value of
  `osd_max_backfills` and logs "did not take effect". (18.2.7 and 20.2.4; the source shows it removes the value
  from both `osd.N` and the `osd` section.) With the override set first at `osd.N`, the value is used and stays
  after an OSD restart. (18.2.7, 20.2.4)
- mclock forces every recovery sleep to 0. (source, 18.2.7 to 21.2.0)
- `osd_recovery_sleep 0` means "use `osd_recovery_sleep_hdd`" (0.1 by default), so a sleep of 0 needs the typed
  keys `_hdd`, `_ssd`, `_hybrid` set to 0. (source, 18.2.7)
- Ceph 19 and newer have `osd_recovery_sleep_degraded*`; 18 does not. (18.2.7, 20.2.4)
- A value in `ceph.conf` beats `ceph config set`. (18.2.7)
- A change of `osd_op_queue` needs an OSD restart; `ceph config show` shows the running scheduler until then.
  (18.2.7)
- `pg-upmap-items` cannot swap two OSDs that are both in a PG's up set. (source, 18.2.7 and 19.2.7)
- `ceph balancer status` has the same JSON keys on 18.2.7 and 20.2.4; `osd dump` shows a changing `pg_num` as
  `pg_num != pg_num_target`. (18.2.7, 20.2.4)
- Ceph 18.2.0-18.2.4 and 19.2.0-19.2.6 can write `inf` or `nan` in JSON (`osd dump`, `osd pool ls detail`).
  The tool reads them as null. (source; fixed in 18.2.5, 19.2.7 and 20.2.0)
- The JSON keys the tool reads are the same on 18.2.7, 19.2.7, 20.2.5 and 21.2.0. (all four)

## Shell completion and environment

- Completion: `completions/ceph-upmapper.bash` (source it, or copy it to bash-completion's completions folder)
  and `completions/_ceph-upmapper` (put it in a folder of `$fpath`, then run `compinit`). Both need
  `ceph-upmapper` in `PATH`.
- `CEPH_TIERS="fast=ssd,big=hdd"`: your own names for device classes. `--tier fast` is `--tier ssd`.
- `NO_COLOR`: no colors (the same as `--no-color`). There are no colors when the output is not a terminal.
- `TMPDIR`: where the undo files and the `remove` state file go (default `/tmp`).
- `CEPH_UPMAPPER_SPEED`: the path of the speed profile file.

## Build and test

```bash
./build.sh                                               # writes dist/ceph-upmapper
for t in tests/test_*.py; do python3 -B "$t" || exit 1; done
```

The tests use a fake cluster and need no Ceph.

## Contributing

Issues and pull requests are welcome. For a bug, add the command you ran, its output, and `ceph versions`. Run the
tests before a pull request. The code uses only the Python standard library; please keep it that way.

## License

Apache License 2.0, see [LICENSE](LICENSE).

Copyright 2026 Mohammad Soroushzadeh
