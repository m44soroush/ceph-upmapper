# balance

Evens out the real %USE of the OSDs of one device class, by moving clean PG shards off the fullest OSDs. With the
same moves it also evens out [the primaries](#primaries).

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

`balance` repeats one small step: take a PG from the fullest OSD and put it on the OSD where it helps most, usually
the emptiest one. It stops when every OSD is close to the average.

Example: 4 OSDs of the same size, average 70%, `--band 1`, so the goal is 69% to 71%. Each PG is 1% of an OSD.

| %USE | osd.1 | osd.2 | osd.3 | osd.4 |
|---|---|---|---|---|
| start | 76 | 72 | 71 | 61 |
| after 4 moves | 72 | 72 | 71 | 65 |
| after 6 moves | 71 | 71 | 71 | 67 |
| after 8 moves | 71 | 70 | 70 | 69 |

First it empties the OSDs that are too full (osd.1 and osd.2). Then it fills the one that is still too empty (osd.4).

Often many moves help the same. Then it takes, in this order:

1. the one that adds the fewest upmap entries;
2. one that can start now (its primary has a free backfill slot);
3. the one that evens [the primaries](#primaries) most.

## Primaries

One OSD of every PG is its primary. Clients talk only to the primary, so an OSD with too many primaries works more
than the others, even when its %USE is the same.

The fair share of an OSD is its PGs divided by the number of copies (k + m on EC pools), counted per pool. With 3
copies, an OSD with 90 PGs should be primary for about 30 of them.

- `balance` moves PGs for %USE only. The primaries just decide between moves that are equal in everything else (3 in
  the list above). So when %USE is already even, the primaries do not change.
- To see them: `ceph-upmapper recovery-status --device-class hdd --all`, column `PGS (PRI)`.
- Ceph can also change the primary without moving data, but only on replicated pools and with Reef or newer clients
  (no kernel clients): see [its read balancer](https://docs.ceph.com/en/latest/rados/operations/read-balancer/).

## Details

- **The mean** is the average %USE of the up+in OSDs of the device class (a bigger OSD counts more). Each CRUSH root
  has its own mean, and moves never cross roots.
- **Running moves** count as done. On a source, old PGs that are still being deleted count as freed.
- **The goal** is every OSD within the mean plus or minus `--band` (default 1).
- **Too full:** while an OSD is above the band, it takes the fullest one and looks at every clean PG on it and every
  target.
- **Too empty:** when none is above, it takes the emptiest OSD below the band and looks at PGs from any OSD above the
  mean.
- **The score** of a move is how much it lowers the sum of `size * (use - mean)^2` over the two OSDs. Moves within 5%
  of the best score count as equal.
- **Limits:** no target goes above mean + band or `--max-use`, and no source goes below mean - band. `--max-moves`,
  `--per-target`, `--max-in`, `--max-out` and `--max-misplaced` cap the run.
- **The end:** every OSD is in the band, or no valid move is left.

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
