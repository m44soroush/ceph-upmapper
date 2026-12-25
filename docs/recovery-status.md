# recovery-status

Read-only. Shows, per OSD, the PGs that move in and out, how far each copy really is, which backfill slots are
used, and why a PG waits.

```bash
ceph-upmapper recovery-status                                   # every OSD that has a move
ceph-upmapper recovery-status --osds 142,147 --eta              # two OSDs, with the time left
ceph-upmapper recovery-status --osds node19 --no-pgs            # one host, only the OSD lines
ceph-upmapper recovery-status --device-class ssd --usage-le 20  # new, empty ssd OSDs
ceph-upmapper recovery-status --pool default.rgw.buckets.data --device-class hdd
```

![recovery-status: each moving PG, from where to where, how far it is and why it waits; then --eta for the time left](demo/hero.gif)

## When to use it

- During any backfill: after you add or remove OSDs, after a CRUSH change, after a disk failure, after a
  `drain`, `remove` or `balance`.
- To answer "which OSD is slow?", "why does this PG not start?", "how full will this OSD be at the end?".
- `ceph -s` shows only cluster totals; this shows each OSD and each PG.

## What it shows

### The OSD line

| Column | Meaning |
|---|---|
| `USE% → AFTER` | %USE now, and when its moves finish (old PGs still being deleted are not counted) |
| `PGS (PRI) → AFTER` | PGs on the OSD (the PGS of `ceph osd df`) and how many it is primary of, now and after |
| `SIZE` | the OSD size |
| `-OUT run/wait` | data it gives away; PGs copying now / waiting |
| `+IN run/wait` | data it gets; PGs copying now / waiting; `toofull` when PGs wait in backfill_toofull |
| `DONE` | how far its incoming copies are, weighted by size |
| `LEFT` | with `--eta`: the time until its slowest PG is done; `?` = unknown |
| `SLOTS` | backfill slots used/max as primary (`pri`) and as target (`tgt`); `+2` = 2 PGs queued; red = full |
| `ACTIVE/SLEEP` | the recovery max active and sleep the OSD really uses; `mclock` when the scheduler ignores them |

The HOST column drops the start that all host names share, so long names fit. `(down)` and `(out)` follow the
host name when the OSD is down or out.

### The PG lines

Under each OSD, one line per moving PG: `← 3` (it comes from osd.3), `→ 7` (it goes to osd.7), or `← rebuild`
(a missing copy is made again, there is no source). Then the state (running, waiting, toofull, stale, peering),
the size, the primary, DONE, and the slots of the primary.

A waiting PG says which slot queue it waits in: `waits: target 188 3/3 +5` means osd.188 uses all 3 of its
backfill slots and 5 PGs wait in its queue. `waits: ?` means the PG is in no queue now (for example it was just
remapped).

A replicated PG that has two copies moving at once shows one target per line. Ceph does not say which new copy
replaces which old one, so they are paired in number order.

### The BALANCE block

For each device class: the lowest and highest %USE now and after the moves, the spread, and how many OSDs are at 85% or
more and at 90% or more. Then the fullest OSDs. It groups by device class only: two CRUSH roots with the same
class are one line. The block is hidden with `--no-balance`, and when a pick filter
is used (see below), because then it would show only part of the device class.

### The TOTAL lines

The number of OSDs and moves in the list, then PGs that are not listed per OSD because they have no target:
PGs that recover in place (same OSDs), degraded PGs with nothing to copy to (a down OSD that is still in, or no
CRUSH place), PGs that are not active, and stale PGs. When PGs wait for a slot, it prints the
`recovery-speed set ... --max-backfills N` command that would start them.

## How it works

### DONE: the real position of a backfill

Ceph's own numbers (misplaced and degraded objects) count objects that are not in place yet. They jump when a
client writes, and they say nothing about a PG that waits.

A backfill goes through the objects of a PG in hash order. Each target remembers how far it is in
`last_backfill`, which `ceph pg PG query` shows per peer. The tool turns that hash into a position from 0 to 1
inside the PG: the PG fixes the first bits of the (bit-reversed) hash, depending on `pg_num`, and the other bits
grow from 0 to the end while the backfill goes on. That position is DONE. When the query has no position (for
example on a PG that does log recovery), DONE comes from the object counts instead.

The query runs only for PGs that copy or wait for backfill, 16 at a time.

### LEFT: the time to finish (--eta)

With `--eta SEC` (default 60) it reads the positions, waits SEC seconds, reads them again, and divides what is
left by the speed it saw. Only PGs that copy now get a time. An OSD is done when its slowest PG is done. A longer
wait gives a better number on a slow cluster.

### AFTER: %USE when the moves finish

AFTER = (used now - size of each outgoing move + the part of each incoming move that is not copied yet) / size.
The used space of a target already holds the copied part of its incoming PGs, so that part is not counted twice.

### SLOTS, ACTIVE/SLEEP and the waits

For the OSDs in the list, the primaries of their PGs, and the targets of waiting PGs, it asks each OSD:
`ceph tell osd.N dump_recovery_reservations` for the slots and queues, and `config show-with-defaults` for the
recovery settings. ACTIVE/SLEEP is picked the way Ceph does it: `osd_recovery_sleep` and
`osd_recovery_max_active` when they are not 0, otherwise the `_hdd`, `_ssd` or `_hybrid` value for that OSD's
disk type. These settings matter on the PG primary only. `--no-settings` skips all of this, which is much faster
on a big cluster.

## Filters

Narrow filters make the list smaller, and show only OSDs that have a move:

- `--device-class TIER`: only OSDs of this device class (or `CEPH_TIERS` name).
- `--pool POOL`: only the moves of this pool.

Pick filters show the OSDs they pick, also without a move (and hide the BALANCE block):

- `--osds OSDS`: ids, ranges, CRUSH bucket names.
- `--host-ids IDS`: host numbers.
- `--usage-ge PCT`, `--usage-le PCT`, `--usage PCT` (%USE from PCT to below PCT+1).

`--all` shows also the OSDs without a move, with any filter.

## Output options

- `--sort use|size|after`: biggest first by %USE now (default), by data moving, or by %USE after.
- `--no-pgs`: only the OSD lines.
- `--no-balance`, `--no-settings`, `--no-color`.

## Limits

- It reads `ceph pg ls`, `osd df`, `pg dump osds`, `osd tree`, `osd pool ls detail` once, so a big cluster takes a
  few seconds, plus the PG queries and the OSD questions (use `--no-settings` and `--no-pgs` to make it fast).
- If the mgr has no PG stats yet (just after a mgr failover), the result may be empty; it warns.
- Sizes are PG bytes scaled by the pool's on-disk / logical ratio (allocation units, padding, compression; see
  [how it works](how-it-works.md)). It is one ratio per pool, so one PG can be a little bigger or smaller.
