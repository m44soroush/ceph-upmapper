# snapshot and restore

Save the up set of every PG before a CRUSH change, and put PGs back after it, so the change moves no data (or
only the data you want).

```bash
ceph-upmapper snapshot before.json               # before the CRUSH change
# ... change CRUSH: move a host, change weights, ceph osd purge, add a bucket ...
ceph-upmapper restore before.json                # plan
ceph-upmapper restore before.json --apply        # undo the moves of the change
```

## When to use them

- Before `ceph osd purge` of a dead OSD: the purge lowers the host weight and CRUSH moves data. Snapshot before,
  restore after: the PGs stay where they are, and only the rebuild of the dead OSD's copies runs.
  [`remove`](remove.md) does this for you in one command.
- Before moving a host in the CRUSH tree, changing CRUSH weights, or adding buckets.
- With `drain` or `balance` after it, you can then move the data in small, controlled steps.

## How it works

`snapshot` reads `pg dump` once and writes `{"time": ..., "up": {pgid: [osds]}}` to the file. It refuses to
overwrite a file. It warns about PGs with a down OSD, a short up set, or an unknown or stale state: restore
skips them.

`restore` reads the snapshot and, for each PG whose up set differs from it now, plans the pins that put back the
OSDs of the snapshot:

- When the new move already finished (acting = up, and no recovery runs), the PG is left alone: undoing it would
  move the data again. It is counted as "new move already finished".
- A move off an OSD that is now out or has crush weight 0 cannot be undone (the mon would drop the PG's whole
  entry), so that part is left alone.
- Each pin must keep the failure domain and the rule's take bucket; otherwise the PG is skipped with the reason.

On `--apply` it works like `cancel-backfill`: it reads the cluster again, runs only commands that are still the
same, checks the up sets after 10 s, and tries again up to 4 passes. The undo file has the old pairs.

## Options

- `snapshot FILE`.
- `restore FILE`: `--device-class`, `--pool`, `--apply`, `--yes`, `-v`, pacing.

## Limits

- It does not work for a failure-domain change (for example from host to rack): the old up sets break the new
  rule, so those PGs are skipped and still move.
- PGs that were split or merged (pg_num changed) after the snapshot are not in it.
- `remove` takes its own snapshot inside; you do not need one for it.
