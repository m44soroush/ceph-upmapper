# drain

Moves clean PGs off full OSDs, or off chosen OSDs and hosts, to the emptiest OSDs, by real %USE.

```bash
ceph-upmapper drain --device-class hdd --usage-ge 90 --goal 88           # every OSD >= 90% until it is below 88%
ceph-upmapper drain --device-class hdd --from node13 --exclude-osds 130  # a whole host, never to osd.130
ceph-upmapper drain --device-class hdd --from-host-ids 13 --to node18,node19
ceph-upmapper drain --pool 12 --from 52:4,49:3 --apply                   # 4 and 3 outgoing moves in all
```

![drain --apply: the plan, the question, then it applies, checks, and writes an undo file](demo/drain.gif)

## When to use it

- Some OSDs are close to full (85, 90%) while others have room. The mgr balancer evens out PG counts, not bytes,
  so it does not fix this.
- You want to empty a host or some OSDs, but keep them in the cluster (to remove them for good, use
  [remove](remove.md)).

## Choosing the sources

One of:

- `--usage-ge PCT`: every OSD at PCT %USE or more. Each one gets the moves it needs to go below `--goal` (default:
  2 below `--usage-ge`, so `--usage-ge 90` goes to 88), counting its running moves and old PGs still being deleted as done. `--max-out N` caps the outgoing moves per
  source (running ones count).
- `--from OSDS`: `130` = every clean PG of osd.130; `node13` or `126-135` = every OSD in it; `52:4` = 4 outgoing
  moves in all for osd.52 (running ones count).
- `--from-host-ids IDS`: every OSD of these hosts, by host number.

## How it works

1. It reads the cluster with `osd df`, and asks each source how many old PGs it still deletes
   (`numpg_removing`): their space comes back by itself, so they count as freed.
2. It finds the clean (active+clean) PGs on the sources. Very small PGs (less than a tenth of a typical PG of the
   device class) are left out: moving them frees nothing. With `--from OSD` (all of it), empty and tiny PGs move too
   (RGW index and log PGs keep their data in omap), spread by PG count.
3. It asks the primaries for their free backfill slots (`dump_recovery_reservations`). PGs whose primary has a
   free slot go first, so the moves start at once.
4. Round robin over the targets, the emptiest first: each target gets the best PG that fits, until every source
   has its moves, or the targets are full. Limits: no target goes above `--max-use` (default 85),
   `--per-target N` new moves per target, `--max-in N` incoming moves in all (running ones count).
5. Each move keeps the failure domain, the device class, the CRUSH root and the rule's take bucket. If the PG
   reached the source through a pin `x -> source`, the pin becomes `x -> target`; otherwise a pair
   `source -> target` is added. Other pins of the PG stay.

The plan shows a SOURCE table and a TARGET table: %USE now and after, PGs now and after, running and new moves,
and for sources the moves still wanted (LEFT). A line explains why moves are left (targets full, no valid PG,
`--max-misplaced` reached).

## Options

- `--to`, `--to-host-ids`: only these targets (default: the emptiest of the device class).
- `--exclude-osds`, `--exclude-host-ids`: never move data to these.
- `--device-class`: only PGs and targets of this device class.
- `--goal PCT`, `--max-out N`: see above.
- `--per-target N`, `--max-in N`, `--max-use PCT`: limits for targets.
- `--max-misplaced PCT`: stop planning when misplaced objects would go above PCT % (an estimate).
- `--pool`, `--apply`, `--yes`, `-v`, pacing.

## On --apply

It reads the cluster again and drops a move when the PG changed, is not clean any more, has other pairs, when
the target has more incoming moves or data now (`--max-in`, `--max-use`), or when misplaced is higher now
(`--max-misplaced`). Then batches, undo file, and the check.

## Limits

- Only active+clean PGs move. With `--from`, the PGs on the sources that are moving, degraded or inconsistent
  are counted in a line, not moved.
- Pools whose CRUSH rule has more than one choose or take step are not changed.
- The moves have normal backfill priority. If many rebuilds run at the same time, drain moves wait behind them;
  see [balance-degraded](balance-degraded.md) for rebuilds that pile up.
- It does not run while the mgr balancer is on in upmap mode.
