# How it works

## Words used in these pages

- **up set**: the OSDs a PG should be on, from CRUSH and the upmap entries. The first one is the up primary.
- **acting set**: the OSDs that serve the PG now. When up and acting differ, the PG moves: the OSDs in up but
  not in acting get a copy (backfill), the OSDs in acting but not in up give theirs away.
- **raw set**: what CRUSH alone gives, before any upmap entry.
- **upmap entry** (`pg_upmap_items`): a list of pairs `from -> to` for one PG. The mon applies them to the raw set
  in order: each `from` in the set is replaced by its `to`.
- **move**: one copy (replicated) or one shard (EC) that goes from one OSD to another.
- **rebuild**: a missing copy that is made again on a new OSD (the PG is degraded).
- **slot**: a backfill reservation. A PG copies only when its primary and every target give it a slot
  (`osd_max_backfills` per OSD).

## The one tool: `ceph osd pg-upmap-items`

Every command that moves data writes upmap entries, and nothing else. It never changes CRUSH weights (except
`remove`, which sets crush weight 0 on purpose), never marks OSDs out, and never sets `pg_upmap` (full sets).

To get a wanted up set, the tool:

1. Undoes the current pairs of the PG on its up set, to find the raw set. If the pairs do not give the up set
   back exactly (for example a `from` that appears twice), it does not touch the PG.
2. Compares raw and wanted, slot by slot (EC) or as sets (replicated).
3. Orders the pairs so that no `to` is already in the set when the mon applies it. If no order works, the shards
   must swap places, which `pg-upmap-items` cannot express: the PG is skipped with that reason.
4. Writes the whole new pair list in one command: `ceph osd pg-upmap-items PG f1 t1 f2 t2 ...`, or
   `ceph osd rm-pg-upmap-items PG` when no pair is needed.

Pairs that the PG had before stay when they are still needed. So a `drain` after a `cancel-backfill` keeps the
cancel pins, and a `balance-degraded` keeps them too.

## Rules for a target OSD

A new OSD for a move must:

- be up and in, with crush weight above 0 (the mon drops an upmap that points to an out or weight-0 OSD);
- have the same device class and the same CRUSH root as the OSD it replaces;
- be inside the CRUSH rule's `take` bucket (see the Ceph facts below);
- keep the failure domain: after the change, no two OSDs of the PG are in the same host (or rack, or whatever
  the rule's `chooseleaf` type is).

Pools whose CRUSH rule has more than one `choose` or `take` step are never changed: the tool cannot check the
failure domain of such rules.

## Plan, then apply

Every command first reads the cluster once (`osd dump`, `osd tree`, `osd crush rule dump`, `pg dump`, and for
most commands `osd df` and `pg dump osds`), and makes a plan from that one read. Without `--apply` it prints the plan
and stops.

With `--apply`:

1. It asks (skip with `--yes`).
2. It reads the cluster **again** and keeps only the planned changes that are still valid: the PG has the same
   up set and the same pairs as in the plan, and the target still passes the rules. Others are dropped with a
   line that says why.
3. It writes an **undo file** with the old pairs of every PG it will change.
4. It sends the commands in **batches** (see pacing below).
5. It waits 10 s for the new OSD map, reads the PGs again, and prints how many have the planned up set.

`cancel-backfill`, `keep`, `restore` and `remap` repeat steps 2 to 5 up to 4 times, for PGs whose command did
not give the planned up set (for example because the mon dropped a pair).

## Pacing

Each `pg-upmap-items` makes a PG peer once. Many at once can make many PGs peer at the same time, and client
I/O waits for a peering PG. So commands go out in batches:

- `--concurrency N`: commands at the same time (default 5). A low number is not gentler: the mons put changes that
  come within about a second into one new osdmap, so one command at a time makes one osdmap per PG, and every OSD and
  client gets all of them. Limit the PGs that peer together with `--batch`, and give `--concurrency` the same number.
- `--batch N`: commands per batch (default 50; 0 = all in one batch).
- `--sleep SEC`: also wait SEC seconds between batches (default 0).
- Between batches it always waits until no PG is peering, activating or unknown (2 minutes at most, then it goes
  on with a warning).

When the change touches ssd OSDs the defaults are gentler: `--batch 10 --concurrency 10 --sleep 20`. Before it
starts it prints the lowest time this takes; from batch 2 on it shows about how long is left.

Ctrl-C stops sending: the commands already sent stay (each one is a valid upmap entry), the rest do not start.
Run the same command again with gentler values: the new plan has only what is left.

## The undo file

`$TMPDIR/ceph-upmapper-undo-<command>-<date>-<time>.sh` (default `/tmp`). One line per PG: the
`pg-upmap-items` command with the PG's old pairs, or `rm-pg-upmap-items` when it had none. `remove` also adds the
`ceph osd crush reweight` lines that put the weights back. Run it with `sh FILE` to put everything back. Like any
upmap change, undoing a move that already finished moves the data again.

## Other things that move PGs

- **The mgr balancer** in upmap mode (`upmap`, and `upmap-read` on Ceph 19+) rewrites upmap entries on its own
  and can undo a plan. Every command that writes upmaps refuses to run while it is on. `check` and `snapshot`
  only warn. Turn it off with `ceph balancer off`, and on again after your work.
- **A pg_num or pgp_num change** splits or merges PGs, and they move. `remove` and `balance` stop (`--force`
  runs anyway); the other commands warn.

## How sizes and %USE are estimated

- The size of a move is the PG's bytes plus its omap bytes (RGW index and log PGs keep their data in omap). For
  EC it is divided by k: one shard.
- The PG's bytes (not omap) are first scaled by the pool's ratio of bytes on disk to logical bytes: allocation
  units, EC stripe padding and compression make the two differ. The tool works out this ratio on every OSD
  (`allocated` in `pg dump osds`) and takes the middle one. OSDs that receive PGs of the pool are left out (their
  half copied PGs would count), and so are dead OSDs (Ceph keeps their last numbers until they are purged). It is one
  ratio per pool, so OSDs with different allocation units are not told apart.
- AFTER (%USE after the moves) counts running moves as done: a source loses the size of each outgoing move, a
  target gains the part of each incoming move that is not copied yet (its `kb_used` already holds the copied
  part).
- Old PGs that an OSD still deletes after a move (`numpg_removing`) free space later by themselves. `drain` and
  `balance` count them as freed on sources; `recovery-status` does not count them.

## Ceph facts the tool relies on

Each fact was checked in a lab, or has "source" when it was only read in the Ceph code.

- The mon drops the **whole** `pg_upmap_items` entry of a PG when one target is outside the rule's `take` bucket.
  The good pairs of that PG are lost too, and data moves.
- The mon also drops the whole entry when a pair points to an OSD that is out or has crush weight 0.
- `pg-upmap-items` cannot swap two OSDs that are both in a PG's up set. (source)
- A degraded PG accepts a new upmap entry for its rebuild target, and the rebuild then goes to the new OSD; the
  existing copies stay (replicated and EC, see [balance-degraded](balance-degraded.md)).
- Without `osd_mclock_override_recovery_settings`, an mclock OSD removes a `ceph config set` value of
  `osd_max_backfills` and logs "did not take effect". With the override set first at `osd.N`, the value is used
  and stays after an OSD restart.
- mclock forces every recovery sleep to 0. (source)
- `osd_recovery_sleep 0` means "use `osd_recovery_sleep_hdd`" (0.1 by default), so a sleep of 0 needs the typed
  keys `_hdd`, `_ssd`, `_hybrid` set to 0. (source)
- A value in `ceph.conf` beats `ceph config set`.
- Ceph 19 and newer have `osd_recovery_sleep_degraded*`; 18 does not.
- A change of `osd_op_queue` needs an OSD restart; `ceph config show` shows the running scheduler until then.
- `osd dump` shows a changing `pg_num` as `pg_num != pg_num_target`.
- Ceph 18.2.0-18.2.4 and 19.2.0-19.2.6 can write `inf` or `nan` in JSON (`osd dump`, `osd pool ls detail`). The
  tool reads them as null. (source; fixed in 18.2.5, 19.2.7 and 20.2.0)
- The JSON keys the tool reads are the same on Ceph 18 to 21.
