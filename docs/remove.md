# remove

Empties OSDs for good, so that each PG moves only once. After it, `ceph orch osd rm --zap` moves no data.

```bash
ceph-upmapper remove node37 --device-class ssd  # dry run: read the steps first
ceph-upmapper remove node37 --device-class ssd --apply
ceph-upmapper recovery-status --osds node37     # watch the moves
ceph orch osd rm 6 7 --zap                             # any time, by hand
```

![remove --apply: the steps, the question, then recovery-status of the host](demo/remove.gif)

## The problem it solves

The usual way to remove a host moves data twice:

1. `ceph osd out` (or reweight 0) moves the PGs off the OSDs. CRUSH picks the targets, and because the host
   weight in the CRUSH tree did not change, CRUSH also moves PGs between OSDs that stay (side moves).
2. When the OSDs leave the CRUSH map (`ceph orch osd rm`, `ceph osd purge`), the host weight changes, and CRUSH
   moves data again.

## How it works

1. **Plan.** Like `drain --from`: every PG on the OSDs gets a target, the emptiest first, never above `--max-use`
   (default 85%), keeping the failure domain, device class and CRUSH root. Only active+clean PGs are planned. A
   PG that is degraded, undersized, not active, unknown, stale, peering or incomplete stops the run (`--force`
   runs anyway).
2. **Flags.** `ceph osd set nobackfill`, `norebalance` and `norecover`: nothing moves from now on. A flag that was
   set before stays set at the end.
3. **Crush weight 0**, `--step` OSDs at a time (default 1), with `--step-sleep` seconds between steps (10 s for
   ssd, 0 for others). After each step it waits until no PG has these OSDs in its up set and none is peering (at
   least 20 s; after 2 minutes it stops, pins what is done and unsets the flags). It also stops when new slow ops
   (SLOW_OPS) come.
4. **Pin.** Every PG is pinned back to the up set it had before (a "restore" to the snapshot it took), or to its
   planned target. So the side moves never happen, and each PG of the removed OSDs goes to the planned OSD. This
   runs in batches, up to 4 passes, until nothing changes.
5. **Unset** the flags: the planned moves start as normal backfill.

Weight 0 means CRUSH never picks the OSD again. So when you later run `ceph orch osd rm --zap`, it waits until
the OSD is empty, and taking it out of the CRUSH map changes no mapping: no data moves. The tool never runs
`orch osd rm` itself, because zap cannot be undone.

The dry run shows these steps, the number of moves, and about how long the flags stay set. That time counts one pin for
each PG on the removed OSDs. The side moves need a pin too, and how many there are is known only after the reweights: it
can be more than the planned ones.

## Several hosts in one run

```bash
ceph-upmapper remove node37,node38 --device-class ssd
```

- A PG with copies on more than one of these hosts gets a new place for each copy, all in one pin, on hosts that stay.
  The old copies stay until the new ones are complete, so the PG never has fewer copies.
- It is less work than one host after the other: no data goes to a host that leaves next. If you do go one by one, give
  the next hosts to `--exclude-osds`.
- The hosts that stay must have a place for every copy: enough of them for the failure domain, and below `--max-use`.
  If not, `--apply` stops, and the plan says which one it is:

```
# 12 PG copies found no target (no free host left for it: failure domain, --to, --exclude-osds): CRUSH picks the place
# 3 PG copies found no target (--max-use 85: every OSD that can take it is too full): CRUSH picks the place
```

- If you stop it in the middle, only the copies on the OSDs that already have weight 0 move. Run `remove` again for the
  others.

## A dead OSD (out, but still in the CRUSH map)

A disk dies, for example in the middle of a long backfill, and Ceph marks its OSD down and out. No PG maps to it any
more, but it still has its crush weight. `ceph osd purge` lowers the weight of its host, so CRUSH moves other PGs too,
and backfills and rebuilds that run now can get a new target.

```bash
ceph-upmapper remove 42            # dry run
ceph-upmapper remove 42 --apply    # weight 0, and the PGs keep their targets
ceph orch osd rm 42                # when its PGs are rebuilt (without cephadm: ceph osd purge)
```

The steps are the same as above, but there is nothing to plan: each PG is pinned back to where it goes now, also the
ones that move or rebuild. Then the purge moves no data. A running backfill goes on from where it was. Only when CRUSH
sends a moving PG back to its old OSDs for that short time, Ceph can drop the copied part, and the move starts again.

- Degraded PGs are normal here and do not stop it. A PG that is not active, or is unknown, stale, peering or
  incomplete, does (`--force`).
- An OSD that is down but still in stops the run: `ceph osd out` it first.
- A PG that misses another OSD (also down), or whose CRUSH rule is not supported, cannot be pinned. The dry run counts
  them: CRUSH can give them a new target.
- An OSD that is up but marked out works the same way.
- With a host name, dead and live OSDs go together in one run. The live ones need a healthy cluster, or `--force`.
- It does not undo the moves from the moment Ceph marked the OSD out. When the rebuilds go to too few OSDs, run
  [`balance-degraded`](balance-degraded.md) after it.
- You get a new disk soon? Keep the weight: `ceph orch osd rm 42 --replace` (or `ceph osd destroy`), not `remove`.

Tested in a lab (6 OSDs, replicated and EC pools, 49 PGs): one OSD was killed and marked out in the
middle of a backfill. A plain purge gave about 15 PGs a new target, most of them were moving or rebuilding. With
`remove` first it was 0, and 0 again at the purge. In a harder test the dead OSD was on the host that was being
filled: 19 of the 21 PGs that CRUSH changed were pinned back, the other 2 were EC PGs with a swap.

## Ctrl-C and resume

Ctrl-C while it works pauses and asks:

- `c`: go on (Ctrl-C was a mistake).
- `s`: stop the normal way: pin what is done, unset the flags.
- `k`: stop now and keep the flags set (nothing moves).

No answer in 2 minutes (or no terminal) means `s`. Ctrl-C again means `k`. An error also pins first.

It writes a state file in `$TMPDIR` after every step. After `k` or `kill -9`, run the same command again on the
same host: it finds the file, pins every PG and unsets the flags. It does not resume when the last reweight was
more than 24 hours ago, when the flags are gone, when an OSD has its weight back, or with `--yes` (it must ask).

## Options

- `OSDS` (argument): the OSDs to empty: ids, ranges, host or other bucket names.
- `--to`, `--to-host-ids`: only these targets. `--exclude-osds`, `--exclude-host-ids`: never these.
- `--device-class`: only targets of this device class.
- `--max-use PCT`: skip a target at PCT %USE after the moves (default 85).
- `--step N`, `--step-sleep SEC`: OSDs per reweight (0 = all at once) and the wait between reweights.
- `--force`: run even when PGs are degraded, some PGs find no target, or pg_num is changing.
- Pacing for the pins: `--batch`, `--concurrency`, `--sleep`.

## Special cases

- An OSD that is already at weight 0, and that no PG maps to (removed before), is skipped. Its old copies
  still move off by themselves.
- An OSD at weight 0 that is still in up sets stops the run: remove must run before `ceph orch osd rm` or a
  reweight.
- PG copies that find no target (`--max-use`, `--to`, failure domain) stop `--apply` unless `--force`; with `--force`
  they go where CRUSH puts them.
- An EC PG whose OSDs would swap places (the same OSDs in another order) cannot be pinned: `pg-upmap-items` has no
  swap. It goes where CRUSH puts it. The report at the end shows each PG that could not be pinned, with the reason.
  This is more likely when few hosts stay.

## Undo

The undo file sets the old crush weights and the old pairs back. Run it with `sh FILE`. If you run it while the
moves are still waiting, nothing has moved yet; after they finish, undoing moves the data back.

## Limits

- Pools whose CRUSH rule has more than one choose or take step are not planned: their PGs go where CRUSH puts
  them.
- It does not run while the mgr balancer is on in upmap mode.
- During steps 2 to 5 no backfill or recovery runs in the whole cluster (the flags), also for degraded PGs. Keep
  the run short: it prints how long the flags stay set.
