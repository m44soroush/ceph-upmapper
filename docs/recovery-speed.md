# recovery-speed

Shows or sets the recovery and backfill speed of OSDs, for both schedulers (wpq and mclock), and checks that the
OSDs really use the new values.

```bash
ceph-upmapper recovery-speed                              # the speed settings of every OSD
ceph-upmapper recovery-speed slow --device-class hdd      # what profile slow would change (dry run)
ceph-upmapper recovery-speed slow --device-class hdd --apply
ceph-upmapper recovery-speed fast --osds node13 --apply   # no recovery sleep: Ceph's own limits
ceph-upmapper recovery-speed set --osds 3,5 --max-backfills 3 --apply
ceph-upmapper recovery-speed reset --osds node13 --apply  # remove the runtime speed values of these OSDs
ceph-upmapper recovery-speed slow --device-class hdd --persist --apply   # with ceph config: stays after a restart
```

![recovery-speed: show, a profile file, --apply with its check, show again](demo/speed.gif)

On a cluster with wpq and mclock OSDs, one profile sets the right keys for each:

![recovery-speed with wpq and mclock OSDs](demo/speed-mclock.gif)

## Why it exists

- **wpq and mclock need different keys.** On wpq, `osd_recovery_sleep*` slows recovery down. On mclock, every
  sleep is forced to 0 and the speed comes from `osd_mclock_profile`.
- **mclock removes `osd_max_backfills`.** Without `osd_mclock_override_recovery_settings true`, an mclock OSD
  drops a `ceph config set` value of `osd_max_backfills` and logs "did not take effect". So the override must be
  set first.
- **`osd_recovery_sleep 0` does not mean "no sleep".** It means "use `osd_recovery_sleep_hdd`" (0.1 s by default),
  `_ssd` or `_hybrid`, by the disk type of the OSD. A real 0 needs that typed key set to 0 too.
- **`config dump` is not what the OSD uses.** A value in `ceph.conf` wins over `ceph config set`, and a mask or a
  value at `osd` can hide the one at `osd.N`. The only truth is what the OSD itself reports.

A cluster with both schedulers (for example after an upgrade) needs both kinds of keys. This command writes the
right ones for each OSD.

## Runtime values (default) or --persist

| | default: runtime | `--persist` |
|---|---|---|
| How | `ceph tell osd.N config set` (like `injectargs`) | `ceph config set osd.N` |
| OSD restart | the values are gone: the OSD is back to normal | the values stay |
| Wins over | everything: `ceph.conf`, `ceph config`, masks | nothing above it: a runtime value, `ceph.conf`, or a value at `osd` or a mask can win |
| Seen in `ceph config dump` | no; `show` marks it `runtime` in SET AT | yes |
| `reset` | `ceph tell osd.N config unset` | `ceph config rm osd.N` |

Runtime is the right choice for a change for the next hours (a drain, a recovery). Use `--persist` for a value
that must stay. While a runtime value is set, a `ceph config set` of the same key does nothing on that OSD:
`reset` it first. Both tested on Ceph 18.2.7 (set, reset, an OSD restart).

## Modes

| Mode | What it does |
|---|---|
| `show` (default) | prints the settings each OSD really uses; OSDs with the same settings share one line |
| `PROFILE` | `slow`, `fast`, or a profile from your INI file: sets its keys and removes the other speed keys (runtime, or at `osd.N` with `--persist`) |
| `set` | sets only the values given (`--max-backfills`, `--max-active`, `--sleep`, `--mclock-profile`); never removes |
| `reset` | removes the runtime speed values of the chosen OSDs (with `--persist`: every speed key at `osd.N`) |

Choose the OSDs with `--device-class`, `--osds` or `--all` (the default of `show`). Down OSDs are skipped.

`show` prints one line per group of OSDs with the same settings: OSDS (for example `osd.0-11,14 (13)`), SCHED
(wpq or mclock), PROFILE (the mclock profile), OVERRIDE (`osd_mclock_override_recovery_settings`, mclock only),
BACKFILLS, ACTIVE and SLEEP (what the OSD really uses; `mclock` when mclock decides, `-` when it does not apply), and
SET AT: `runtime` when a speed value was set with `ceph tell`, and
the config sections that hold speed keys for these OSDs (`osd.N`, `osd`, `global`, a mask). All values come from each OSD (`config show-with-defaults`), not from
`config dump`. The other modes print the same table first, then the plan.

## Profiles

Two profiles are built in:

| Profile | wpq OSDs | mclock OSDs |
|---|---|---|
| `slow` | backfills 1, max active 1, sleep 0.4 | backfills 1, max active 1, `high_client_ops` |
| `fast` | sleep 0 (backfills and max active: your config, or Ceph's default) | `high_recovery_ops` |

`fast` does not set max active: Ceph's default is 3 on hdd and 10 on ssd, and one number for both would slow the
ssd OSDs down.

Add your own, or change these, in an INI file, the first one found of `$CEPH_UPMAPPER_SPEED`,
`~/.config/ceph-upmapper/speed.ini`, `/etc/ceph-upmapper/speed.ini`. A section with the name of a built-in profile
replaces it:

```ini
[slow]
max_backfills = 1
max_active = 1
sleep = 0.4
mclock_profile = high_client_ops

[fast]
max_backfills = 1
max_active = 3
sleep = 0
```

A `[PROFILE:CLASS]` section changes some keys for the OSDs of one device class (or a `CEPH_TIERS` name). The
OSDs of that class get the keys of `[PROFILE]` with these on top; the other OSDs get `[PROFILE]`:

```ini
[setup]
max_backfills = 1
max_active = 1
sleep = 0.4

[setup:nvme]
sleep = 1.0
```

`recovery-speed setup --all --apply` gives the nvme OSDs a sleep of 1.0 and all others 0.4. A class section works on a
built-in profile too (`[fast:ssd]`). A class that no OSD has is skipped, so one file can serve many clusters. An OSD
in two class sections (a class and a `CEPH_TIERS` name of it) is an error.

All keys are optional. `max_backfills` and `max_active` are whole numbers, 1 or more. `sleep` is seconds, 0 or
more. `mclock_profile` is `balanced`, `high_client_ops` or `high_recovery_ops`. A section may not be called `show`,
`set` or `reset`. The numbers above are only an example.

A profile is an **exact state**: after `slow --apply`, the OSDs have exactly the keys of `[slow]` (as runtime
values, or at `osd.N` with `--persist`), and no other speed key there. `set` only adds or changes.

## What it writes, per OSD

Only the keys that OSD really reads:

- `osd_max_backfills` and `osd_recovery_max_active` when given.
- wpq OSDs: the sleep. A sleep above 0 goes to `osd_recovery_sleep`. A sleep of 0 goes to `osd_recovery_sleep 0`
  and the typed key of the OSD's disk (`_hdd`, `_ssd` or `_hybrid`, picked the way Ceph does from `ceph osd
  metadata`), so a sleep set at `osd` or at a mask cannot win. When the disk type is unknown, all three. On Ceph 19
  and newer the same for `osd_recovery_sleep_degraded*`.
- mclock OSDs: `osd_mclock_profile` (they ignore sleeps), and `osd_mclock_override_recovery_settings true` when
  backfills or max active are set (first, then a 5 s wait). An mclock OSD sets its own recovery sleeps to 0 as
  runtime values (`OSD::maybe_override_sleep_options_for_qos`); speed does not count those as its own and never
  removes them, or the sleep from the config would come back.

For example, `fast` (sleep 0) on a wpq hdd OSD writes 4 keys: backfills, max active, `osd_recovery_sleep 0`,
`osd_recovery_sleep_hdd 0`. With a sleep above 0 it writes 3.

It writes **only per OSD** (a runtime value, or `osd.N`), never at `osd` or a mask. So new OSDs do not get the
values, and you can see per OSD what was set. `reset` removes the override last. `reset` prints, but does not
remove, speed keys in the config database that it did not write.

## The check after --apply (--persist only)

A runtime value needs no check: `ceph tell` answers only after the OSD has the value, so `--apply` ends right away.
`show` may print the old value for about 5 s more: `ceph config show` is answered by the mgr, from what each OSD
sends it every `mgr_stats_period` (5 s).
`ceph config set` reaches the OSD a moment later, and a runtime value or `ceph.conf` can win over it. So with
`--persist`, 10 s after the change it reads each OSD again (`config show`) and also asks for its real backfill limit
(`dump_recovery_reservations`, which shows `max_allowed`). Each OSD whose value is not the wanted one is printed,
with where the value comes from; a value from `ceph.conf` shows as "source: file". Then it exits with code 1.

## Cost

Each `ceph` call takes about 0.1 s (it starts a Python process). 1000 OSDs with 4 keys are about 7000 calls:
about 1 minute at 16 at a time (`--concurrency`, default 16) on a host with enough free CPUs, about 7 minutes on
a host with 2 CPUs.

## Limits

- On mclock, a "slow" profile such as `high_client_ops` gives recovery a smaller share. It is not a hard limit
  like the wpq sleep.
- On EC pools with mclock before Ceph 20.2.5, EC recovery reads do not go through mclock
  ([tracker 71655](https://tracker.ceph.com/issues/71655)), so a slow profile cannot slow them. Use wpq there.
- A change of `osd_op_queue` (the scheduler) needs an OSD restart; this command does not change it.
