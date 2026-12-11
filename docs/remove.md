# remove

Empties OSDs for good, so that each PG moves only once. After it, `ceph orch osd rm --zap` moves no data.

```bash
ceph-upmapper remove node37 --device-class ssd  # dry run: read the steps first
ceph-upmapper remove node37 --device-class ssd --apply
ceph-upmapper recovery-status --osds node37     # watch the moves
ceph orch osd rm 6 7 --zap                             # any time, by hand
```

![remove: the dry run with its steps, --apply, then recovery-status of the host](demo/remove.gif)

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
2. **Flags.** `ceph osd set norebalance` and `norecover`: nothing moves from now on. A flag that was set before
   stays set at the end.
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

The dry run shows these steps, the number of moves, and about how long the flags stay set.

## Ctrl-C and resume

Ctrl-C while it works pauses and asks:

- `c`: go on (Ctrl-C was a mistake).
- `s`: stop the normal way: pin what is done, unset the flags.
- `k`: stop now and keep the flags set (nothing moves).

No answer in 2 minutes (or no terminal) means `s`. Ctrl-C again means `k`. An error also pins first.

It writes a state file in `$TMPDIR` after every step. After `k` or `kill -9`, run the same command again on the
same host: it finds the file, pins every PG and unsets the flags. It does not resume when the file is more than 1
hour old, when the flags are gone, when an OSD has its weight back, or with `--yes` (it must ask).

## Options

- `OSDS` (argument): the OSDs to empty: ids, ranges, host or other bucket names.
- `--to`, `--to-host-ids`: only these targets. `--exclude-osds`, `--exclude-host-ids`: never these.
- `--device-class`: only targets of this device class.
- `--max-use PCT`: skip a target at PCT %USE after the moves (default 85).
- `--step N`, `--step-sleep SEC`: OSDs per reweight (0 = all at once) and the wait between reweights.
- `--force`: run even when PGs are degraded, some PGs find no target, or pg_num is changing.
- Pacing for the pins: `--batch`, `--concurrency`, `--sleep`.

## Special cases

- An OSD that is already at weight 0 or out, and that no PG maps to (removed before), is skipped. Its old copies
  still move off by themselves.
- An OSD that is down, out or at weight 0 but still in up sets stops the run: remove must run before
  `ceph orch osd rm` or a reweight.
- PGs that find no target (`--max-use`, `--to`, failure domain) stop `--apply` unless `--force`; with `--force`
  they go where CRUSH puts them.
- Empty PGs may go where CRUSH puts them (they hold no data).

## Undo

The undo file sets the old crush weights and the old pairs back. Run it with `sh FILE`. If you run it while the
moves are still waiting, nothing has moved yet; after they finish, undoing moves the data back.

## Limits

- Pools whose CRUSH rule has more than one choose or take step are not planned: their PGs go where CRUSH puts
  them.
- It does not run while the mgr balancer is on in upmap mode.
- During steps 2 to 5 no backfill or recovery runs in the whole cluster (the flags), also for degraded PGs. Keep
  the run short: it prints how long the flags stay set.
