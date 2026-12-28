# Changelog

## 0.5.0 - 2026-12-28

- `remove` of several hosts in one run: a PG with copies on more than one of them now gets a target for every copy, set
  in one pin. Before, only one copy per PG was planned, the others "found no target", and `--apply` stopped (#6).
- `remove` says why a copy found no target: no free host left (failure domain), or every possible OSD is above `--max-use`.
- A stopped `remove` can be resumed for 24 hours after the last reweight (before: 1 hour). With many PGs the pins after
  it can take longer than an hour.
- The default `--concurrency` for ssd OSDs is now 10 (was 1), the same as `--batch`. One command at a time made one new
  osdmap for each PG; now a batch goes into one or two. A change that touches ssd and other OSDs still uses the ssd values.
- The default `--sleep` for ssd OSDs is now 20 s (was 10), so a busy cluster has more time between two batches.
- The time in the dry run of `remove` was too low. It now counts the time to send the pins, and says for how many pins it
  is: the other PGs that CRUSH moves need a pin too and add to it.
- `remove` can use a target that is the old OSD of another upmap pair of the PG. Before, it skipped it.

## 0.4.0 - 2026-12-26

- `remove` works for a dead OSD: one that is out but still has its crush weight. It sets the weight to 0 and pins
  every PG to its target, also a backfill or rebuild that runs now, so the purge after it moves no data. Before, it said
  "nothing to do", and the purge then moved other PGs. A host with dead and live OSDs goes in one run.
- `remove` stops when an OSD is down but still in, and says to mark it out first.
- `remove` also sets `nobackfill` while it works: `norebalance` does not stop the backfill of a degraded PG (`--force`).
- `remove` with `--force` while PGs move: a move that CRUSH takes back after the reweight is pinned to its target again.
  Before, it was counted as "already moved" and was lost.
- `remove` shows the PGs that it could not pin, with the reason. Empty PGs are pinned too.
- A stopped `remove` is not resumed when an OSD has its weight again but is down or out.

## 0.3.0 - 2026-12-26

- Fix: the size of a shard was the PG's logical bytes (on EC pools, divided by k), but on disk it can be bigger
  (allocation units, EC padding) or smaller (compression, holes). A new empty host filled by one big `balance` plan
  ended several points of %USE above the plan. All plans, their %USE AFTER and the sizes of `recovery-status` now use
  the pool's on-disk / logical ratio, measured on its OSDs (`ceph pg dump osds`).
- `balance`: the default of `--band` is now 1 (was 2), so a plan evens %USE more closely and can have more moves.
  `--band 2` gives the old goal.
- `balance` also evens out the primaries: of moves that help %USE equally, it takes the one that brings the
  primaries of the pool closer to the fair share. The amount of data moved and the final %USE stay the same.

## 0.2.0 - 2026-12-21

- `balance`: a live progress line while it plans (moves so far, OSDs over and under the band, max and min %USE),
  so a long plan without `--max-moves` does not look stuck.
- `balance`: plans more than 3 times faster and makes the same plan. A full plan for one new host on about 200
  OSDs went from 10 minutes to under 3. Answers that cannot change during a plan are now worked out once:
  the upmap pairs of each candidate move (on equal OSDs thousands of moves tie and were worked out again on
  every move), each target check and each PG's shard size. Targets and sources that cannot take part are left
  out once per move, and every primary is asked for its backfill slots at once, in parallel.

## 0.1.0 - 2026-12-11

First public version. One file, Python 3.9+ standard library only. Also on PyPI: `pip install ceph-upmapper`.

Commands:
- `recovery-status`: the PG moves of each OSD, how far each backfill is (from `last_backfill`), slots, waits, `--eta`.
- `remove`: empty OSDs for good, each PG moves once; Ctrl-C menu and resume after `kill -9`.
- `drain`: move clean PGs off full OSDs (`--usage-ge`, `--goal`) or off `--from` OSDs and hosts, by real %USE.
- `recovery-speed`: show, set or reset the recovery speed per OSD, for wpq and mclock. Built-in profiles `slow` and
  `fast`; your own in an INI file, with other values per device class (`[slow:ssd]`).
- `cancel-backfill`, `keep`: stop moves; `--exclude-backfilling` leaves running backfills alone.
- `snapshot`, `restore`: save every PG's up set and put PGs back after a CRUSH change.
- `remap`: move one shard of one PG; without TO it picks the target.
- `check`: count moves into and outside `--to`.
- Common: `--device-class` (also `--tier`) is a CRUSH device class or a `CEPH_TIERS` name; OSD lists (`--osds`,
  `--from`, `--to`, ...) take ids, ranges and any CRUSH bucket name.
- `balance`: even out the %USE of a device class.
- `balance-degraded`: move waiting rebuilds of missing copies off crowded OSDs; existing copies never move.
- Bash and zsh completion, printed by `ceph-upmapper completion bash|zsh` (install: `eval "$(ceph-upmapper completion bash)"`).
  `recovery-speed` completes its modes and the profile names.
- Docs: `docs/` has one page per command (how it works, output, limits), plus how-it-works and common options.

Fixes and changes from the old private scripts:
- Output: one style for all commands: `#` lines are messages, lines without `#` are tables, PG lines or commands; `→`
  everywhere; shorter lines; the question in yellow and the results in green (red on failures). `recovery-status`:
  the TIER column is now CLASS. `drain --usage-ge` without `--goal` goes 2 below it (was a fixed 88).
- `recovery-speed` sets runtime values by default (`ceph tell osd.N config set`, like `injectargs`: they win over
  everything and are gone after an OSD restart); `--persist` writes `ceph config set osd.N` instead.
- `recovery-speed` writes only the keys each OSD reads: the sleep key of its disk type, and the mclock override only on
  mclock OSDs (`fast` on a wpq hdd OSD: 4 keys, was 7).
- `recovery-speed`: a sleep of 0 also writes `osd_recovery_sleep 0` at `osd.N`; before, a sleep set at `osd` still
  won (found while recording the demo).
- `recovery-speed`: the recovery sleeps that mclock OSDs set to 0 themselves are not taken as runtime values; a
  profile or `reset` removed them before, so the sleep from the config came back on those OSDs.
- `recovery-speed` show: ACTIVE and SLEEP are two columns; OVERRIDE is `-` on wpq OSDs.
- Never pick a target outside the CRUSH rule's `take` bucket (the mon would drop the PG's whole upmap entry).
- Stop when the mgr balancer is on in upmap mode; `remove` and `balance` stop while a pool's pg_num changes,
  the other commands warn.
- `cancel-backfill` and `keep` print how many running backfills they stop; `--exclude-backfilling` keeps them.
- Read `inf` and `nan` that Ceph 18.2.0-18.2.4 and 19.2.0-19.2.6 write in JSON.
- A clear skip message when the shards of an EC PG must swap places.
- `--apply` paces the commands in batches and shows the time left; `remove` waits for the new map after each
  reweight; `balance` ignores old PGs still being deleted on targets.
