# balance

Evens out the real %USE of the OSDs of one device class, by moving clean PG shards off the fullest OSDs.

```bash
ceph-upmapper balance --device-class hdd  # plan
ceph-upmapper balance --device-class hdd --max-moves 10 --apply
ceph-upmapper balance --device-class hdd --exclude-osds 130 --max-misplaced 0.5 --max-moves 10 --apply
```

## When to use it

- After planned work (adding hosts, a drain), to even out %USE, with the mgr balancer off.
- When the mgr balancer has even PG counts but uneven bytes (PGs of different sizes, a few big pools).

It is simple. [TheJJ's ceph-balancer](https://github.com/TheJJ/ceph-balancer) is better at this job: it
supports rules with many steps, and keeps PG counts near the mgr balancer's target. Use `balance` for small,
controlled steps; then turn the mgr balancer back on.

## How it works

1. **The mean.** For each CRUSH root that holds the device class's PGs, it takes the mean %USE of the device class's up+in OSDs
   (moves never cross roots). Running moves count as done. On sources, old PGs still being deleted count as freed.
   The goal is every OSD within the mean plus or minus `--band` (default 1).
2. **Pick the next move**, one at a time:
   - while an OSD is above the band, take the fullest one, and look at every clean PG shard on it and every target;
   - when none is above, take the emptiest OSD below the band, and look at shards from any OSD above the mean.
3. **Score.** A move of size b from s to t is scored by how much it lowers the sum of
   `size * (use - mean)^2` over the two OSDs. Moves within 5% of the best score count as equal; among those it
   takes the one that needs the fewest new pairs, then the one whose primary has a free backfill slot.
4. **Limits.** No target goes above mean + band or `--max-use`; no source goes below mean - band.
   `--max-moves`, `--per-target`, `--max-in`, `--max-out` and `--max-misplaced` cap the run.
5. It repeats until every OSD is in the band, or no valid move is left.

The plan prints the mean and band per root, how the spread changes (OSDs over and under the band, max, min,
standard deviation), the SOURCE and TARGET tables, and for the OSDs still outside the band, the reason
(`--max-moves`, targets full, no valid clean PG).

## Options

- `--device-class CLASS` (required): the OSDs to even out and the PGs to move.
- `--band PCT`: the goal around the mean (default 1). When one PG is bigger than the whole band (2 x `--band`
  percent of an OSD: small OSDs with few PGs), some OSDs cannot get inside it and balance lists them; use a larger
  `--band` there.
- `--max-moves N`: at most N new moves in this run.
- `--usage-ge PCT`: only sources at PCT %USE or more.
- `--max-out N`: at most N outgoing moves per source in all.
- `--to`, `--to-host-ids`, `--exclude-osds`, `--exclude-host-ids`: limit the targets.
- `--per-target`, `--max-in`, `--max-use`, `--max-misplaced`, `--pool`, `--apply`, pacing.
- `--force`: run even when PGs are degraded or not active, or a pool's pg_num changes.

## Limits

- It stops while PGs are degraded or not active, or a pool's pg_num changes (`--force` runs anyway). On `--apply`
  it checks this again.
- The size of a move uses the pool's average on-disk ratio ([how it works](how-it-works.md)), so AFTER and the
  `--max-use` check can be a little off when OSDs or PGs of one pool differ a lot.
- The mean is per CRUSH root. Two groups of OSDs in **one** root that share a device class (for example two
  rules that take different buckets under the same root) get one mean. Give each group its own device class, or
  limit the run with `--pool` and `--to`.
- Its moves have normal backfill priority, so they wait behind rebuilds of degraded PGs.
- It does not run while the mgr balancer is on in upmap mode.
