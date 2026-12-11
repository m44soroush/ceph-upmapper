# cancel-backfill and keep

Stop moves: put PGs back on the OSDs that hold their data now.

```bash
ceph-upmapper cancel-backfill                                 # plan: stop every move
ceph-upmapper cancel-backfill --include-osds 194,195 --apply  # only the moves from or to osd.194/195
ceph-upmapper cancel-backfill --device-class ssd --exclude-backfilling --apply
ceph-upmapper keep --to node18,node19                         # plan: stop the moves that do not go to these
ceph-upmapper keep --to-host-ids 18-19 --apply
```

## When to use them

- After you add OSDs or hosts: CRUSH moves data to the new OSDs, but also between old OSDs. `keep --to NEW`
  keeps only the moves to the new OSDs.
- After a CRUSH change, or when the cluster moves more than you want now: `cancel-backfill` stops it all, and you
  can then move data in small steps with `drain` or `balance`.
- During an incident: stop the backfill that competes with client I/O, without setting cluster flags.

## How it works

For each PG whose up set differs from its acting set, it looks at each move (old OSD -> new OSD):

- **EC:** the moves are per slot.
- **Replicated:** Ceph does not say which new copy replaces which old one. When a PG has more than one new OSD
  and it matters (for example only some moves are stopped), `cancel-backfill` asks the primary
  (`ceph pg query`, read-only) how much each new OSD already holds, and keeps the move that is the furthest
  along. Otherwise the new OSDs are paired with the old ones in number order.

A stopped move gets a pin that puts the PG back on the old OSD. Then:

- `cancel-backfill` stops every move, or with `--include-osds` only the moves from or to these OSDs, and with
  `--exclude-osds` leaves those alone. `--source` and `--target` match only the old or only the new OSD (like
  pgremapper).
- `keep --to OSDS` stops every move whose new OSD is **not** in OSDS. `--to none` stops all moves.

If keeping a good move would break the failure domain, the whole PG is stopped instead.

## What is never stopped

- **A missing copy (degraded)** is always rebuilt, never stopped. Use [balance-degraded](balance-degraded.md) to
  change where it is rebuilt.
- **A move off an out or weight-0 OSD** (for example after `ceph orch osd rm`): a pin back to such an OSD would
  make the mon drop the PG's whole upmap entry. The other moves of that PG are still stopped.

## --exclude-backfilling

A PG that is backfilling now loses its copied part when it is stopped. The plan says how many such PGs it would
stop. `--exclude-backfilling` leaves them alone and stops only the waiting ones (`backfill_wait`), like
pgremapper.

## On --apply

It reads the cluster again and runs only the commands that are still the same as in the plan. After each pass
it waits 10 s and checks the up sets; a PG that does not have the planned up set is tried again (up to 4
passes). The undo file has the old pairs of every PG it changed.

## Options

- `cancel-backfill`: `--include-osds`, `--include-host-ids`, `--exclude-osds`, `--exclude-host-ids`, `--source`,
  `--target`.
- `keep`: `--to` or `--to-host-ids` (one is needed).
- Both: `--exclude-backfilling`, `--device-class` (only PGs whose OSDs are all in this device class), `--pool`, `--apply`, `--yes`,
  `-v`, pacing.

## Limits

- An EC PG whose shards would have to swap places is skipped: `pg-upmap-items` cannot express a swap.
- PGs with a full `pg_upmap` entry, or whose pairs cannot be undone safely, are skipped with the reason.
- Pools whose CRUSH rule has more than one choose or take step are not changed.
- They do not run while the mgr balancer is on in upmap mode.
