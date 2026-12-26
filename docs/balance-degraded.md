# balance-degraded

Spreads the rebuilds of missing copies over more OSDs. Existing copies never move: only the OSD that gets the
missing copy changes.

```bash
ceph-upmapper balance-degraded                                     # dry run: every rebuild of a missing copy
ceph-upmapper balance-degraded --osds node11 --max-in 2 --apply    # only the rebuilds that go to node11
```

![balance-degraded: rebuilds wait for one OSD; --apply spreads them to OSDs on other hosts](demo/degraded.gif)

## The problem it solves

When a disk dies, each degraded PG makes its missing copy again on one new OSD that CRUSH picks. Usually these
rebuilds spread well. Sometimes many of them go to the same few OSDs:

- `ceph osd purge` of the dead OSD lowers the weight of its host. CRUSH then wants some PGs to leave that host,
  and `cancel-backfill` pins them back, so the rebuilds of the dead OSD land on the other OSDs of the same host.
- A small failure domain (a rack with few hosts) leaves few places for a copy.

Each OSD copies its rebuilds one by one (`osd_max_backfills`), so a crowded OSD makes the PGs stay degraded much
longer, and it can get too full (backfill_toofull). Waiting does not help, and `balance` or `drain` cannot help:
they move only clean PGs, and their moves wait behind the rebuilds.

## How it works

1. **Find the rebuilds.** A degraded PG with exactly one missing copy and exactly one new OSD:
   - replicated: the OSD in up but not in acting, when acting has one OSD less than the pool size;
   - EC: the up OSD in the slot where acting has no OSD (NONE).
2. **Keep or move, per OSD.** Running rebuilds (backfilling or recovering) always stay: moving them would lose the
   copied part. Then waiting rebuilds stay while the OSD has at most `--max-in` incoming moves in all (default 2;
   backfills count too) and stays below `--max-use` (default 85%). The other waiting rebuilds are to move.
3. **Pick a new OSD**, the most crowded OSD first, one rebuild at a time. The new OSD:
   - has the same device class and CRUSH root, is up and in with crush weight above 0;
   - is on another host than the old one (the point is to leave the crowded host);
   - keeps the failure domain and the rule's take bucket;
   - stays below `--max-use` with the new rebuild;
   - ends with at most `--max-in` incoming moves, **or** with fewer incoming moves than the old OSD had. So every
     move evens things out, also when all OSDs are busy (for example during a big recovery);
   - among those: the fewest incoming moves, then the most free space.
4. **Write the pin.** If the rebuild target came from a pin `x -> old` (for example from cancel-backfill), the
   pin becomes `x -> new`; otherwise a pair `old -> new` is added. Other pins of the PG stay.

The plan counts its own moves, so one dry run gives the whole plan.

## Output

```text
# 16 rebuilds of a missing copy to 4 OSDs: 13 move to another OSD, the others stay
  OSD       USE% → AFTER   IN → AFTER  IN: incoming moves, rebuilds and backfills
  osd.1      1.5 → 2.8     28 → 20
  osd.3      1.8 → 2.1      7 → 9
  osd.2      1.9 → 2.1     14 → 9
  osd.4      1.9 → 2.0      4 → 9
  osd.5      1.7 → 1.7      2 → 8
# 10 degraded PGs skipped: more than one new OSD or missing copy
# 3 rebuilds found no other OSD (--max-in, --max-use, failure domain, --to): they stay
```

(From the lab test below.) `-v` adds each PG with its old and new OSD, the commands and the undo commands.

Degraded PGs that are skipped are counted with the reason:

- recovering in place (acting = up): the copy is made on an OSD that already has the PG; nothing to move;
- no OSD for the missing copy: a down OSD that is still in, or no CRUSH place;
- more than one new OSD or missing copy: for example a rebuild plus a normal move in the same PG;
- peering, unknown, stale, incomplete or down;
- a CRUSH rule with more than one choose or take step.

## On --apply

It reads the cluster again and drops a planned move when the PG changed: other up set or pins, the rebuild is
done, or it **started copying** since the plan (so no copied part is lost). It also drops a move when the new OSD
would now go above `--max-use`. Then batches, the undo file, and the check of the up sets.

A rebuild adds no misplaced objects (the copy is missing anyway), so the misplaced estimate does not change.

## Options

- `--osds OSDS`: only the rebuilds that go to these OSDs now (default: all).
- `--to`, `--to-host-ids`: only these new OSDs. `--exclude-osds`, `--exclude-host-ids`: never these.
- `--device-class`: only PGs whose OSDs are all in this device class. `--pool`: only this pool.
- `--max-in N` (default 2), `--max-use PCT` (default 85): see above.
- `--apply`, `--yes`, `-v`, pacing.

## Tested

Lab on Ceph 18.2.7, 6 OSDs on 6 hosts, a replicated pool (size 3) and an EC 2+1 pool. With `nobackfill` set,
osd.1 was given 4 times the weight of the others and osd.0 was stopped and marked out, so most rebuilds went
to osd.1 (27 incoming moves). The plan moved 13 rebuilds (10 replicated, 3 EC) to osd.3, osd.4 and osd.5. After
`--apply`, all 13 PGs had the planned up set and the same acting set as before (no existing copy moved). After
`nobackfill` was unset, all 13 rebuilds finished on their new OSDs and all PGs were active+clean.

## Limits

- It does not move a rebuild that has started; lower the speed or wait.
- A crowded OSD that has only running rebuilds stays crowded.
- It does not run while the mgr balancer is on in upmap mode.
- It is better to avoid the problem than to fix it after a purge: `ceph osd destroy` keeps the OSD's weight and id
  (best when the disk is replaced soon), or run [`remove`](remove.md) on the dead OSD before the purge.
