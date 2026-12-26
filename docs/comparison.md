# Compared with other tools

Good tools already exist for upmap work. ceph-upmapper does not replace them; use the one that fits the job.

| Task | ceph-upmapper | [pgremapper](https://github.com/digitalocean/pgremapper) | [TheJJ ceph-balancer](https://github.com/TheJJ/ceph-balancer) | [upmap-remapped](https://github.com/cernceph/ceph-scripts) | [mgr balancer](https://docs.ceph.com/en/latest/rados/operations/balancer/) |
|---|---|---|---|---|---|
| Remove a host with no side moves | yes: `remove` | partly: `drain` + reweight by hand | no | partly: weight 0 and flags by hand; CRUSH picks targets | no |
| Drain full OSDs | yes: by bytes | partly: by PG count, you list targets | yes: by bytes | no | no |
| Show how far each backfill is | yes: `recovery-status` | no | partly | no | partly: `ceph -s` |
| Set recovery speed | yes: `recovery-speed` | no | no | no | no |
| Cancel backfill | yes | yes | yes | yes | no |
| Spread the rebuilds of missing copies | yes: `balance-degraded` | partly: `remap` one PG by hand | no | no | no |
| Undo a CRUSH change | partly: `snapshot`/`restore` | partly: export/import | no | partly | no |
| Balance by bytes | yes (simple) | no | yes: its main job | no | no |
| Balance by PG count | no | partly | partly | no | yes |
| Balance primaries | partly: `balance` picks the better of equal moves | no | no | no | replicated pools only, Ceph 19+ |
| Throttle by backfill reservations | no: batches and limits | yes | no | no | no |
| Rules with many steps | no: refused | not checked | yes | partly | yes |
| Applies its own commands | yes, checks after | yes | no: prints them | no: prints them | yes, by itself |

In short:

- For long-term balance, use the **mgr balancer**, or **TheJJ's ceph-balancer** when bytes matter more than PG
  counts. ceph-upmapper is for planned work: turn the mgr balancer off, do the work, turn it on again.
- **pgremapper** throttles by backfill reservations, which ceph-upmapper does not do. ceph-upmapper picks targets
  by real %USE, removes hosts without side moves, and shows how far each backfill is.
- **upmap-remapped** is a small script for one job: pin every remapped PG back. `cancel-backfill` does the same,
  and also keeps the moves you want.
