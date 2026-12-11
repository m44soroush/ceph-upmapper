# remap and check

## remap: move one shard of one PG

```bash
ceph-upmapper remap 12.4c 81 190                 # plan: the shard on osd.81 goes to osd.190
ceph-upmapper remap 12.4c 81 190 --apply
ceph-upmapper remap 12.4c 81 --apply             # no TO: it picks one
```

### When to use it

- One PG is a problem: it waits for a full OSD (backfill_toofull), or its target is a slow disk.
- One rebuild goes to the wrong place (for many, use [balance-degraded](balance-degraded.md)).
- To test what the mon accepts, one PG at a time.

### How it works

FROM must be in the PG's up set and TO must not. TO must pass the target rules (up and in, weight above 0, same
device class and CRUSH root as FROM), and the new set must keep the failure domain and the take bucket. The tool
writes the PG's full new pair list (its other pins stay).

Without TO it picks one: same class and root, on another host than FROM, keeps the failure domain, and stays
below 85% after the move; of those, the one with the fewest incoming moves, then the emptiest. The pick counts
the moves already in the cluster, so run it again for the next PG and it sees the move you just added. It is
picked once: the re-read after `--apply` checks the same TO.

If the PG already has TO in its up set and not FROM, it says there is nothing to do (so a second run is safe).

### Options

`--apply`, `--yes`, `-v`, pacing. There is no `--pool` or `--device-class`: the PG decides.

## check: count moves into and outside a set of OSDs (read-only)

```bash
ceph-upmapper check --to node18,node19
ceph-upmapper check --to-host-ids 18-19 --pool rep
ceph-upmapper check --to none                    # every move is "outside"
```

It counts the moving chunks (one per new OSD of each moving PG): how many go into the given OSDs, and how many
go elsewhere, and lists up to 50 PGs with moves outside. Use it after you add hosts, to see how much of the
backfill is side moves, before `keep --to`.

Options: `--to` or `--to-host-ids` (one is needed), `--pool`, `--device-class`. It runs while the mgr balancer is on,
with a warning.
