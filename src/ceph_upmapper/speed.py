import argparse, configparser, math, os, sys, time
from . import NAME, status, upmap

HELP = f"""examples:
  {NAME} recovery-speed                              # the speed settings of every OSD
  {NAME} recovery-speed slow --device-class hdd      # what profile slow would change (dry run)
  {NAME} recovery-speed slow --device-class hdd --apply
  {NAME} recovery-speed fast --osds node13 --apply   # no recovery sleep: Ceph's own limits
  {NAME} recovery-speed set --osds 3,5 --max-backfills 3 --apply
  {NAME} recovery-speed reset --osds node13 --apply  # remove the runtime speed values of these OSDs

Built-in profiles: slow (backfills 1, max active 1, sleep 0.4, mclock high_client_ops) and fast (sleep 0, mclock
high_recovery_ops). Add or change profiles in an INI file, the first one found of $CEPH_UPMAPPER_SPEED,
~/.config/{NAME}/speed.ini, /etc/{NAME}/speed.ini. [PROFILE:CLASS] changes keys for one device class:
  [slow]
  max_backfills = 1
  max_active = 1
  sleep = 0.4
  mclock_profile = high_client_ops
  [slow:ssd]
  sleep = 0.1
A profile is an exact state: it also removes the speed keys it does not set. set only adds or changes.
Values are runtime, like injectargs (ceph tell osd.N config set): gone when the OSD restarts. --persist writes
ceph config set osd.N: it stays, but ceph.conf or a runtime value wins over it (then it says so).
wpq OSDs get the sleep, mclock OSDs the mclock profile.
More: https://github.com/m44soroush/ceph-upmapper/blob/main/docs/recovery-speed.md
"""
KEYS = ["osd_mclock_override_recovery_settings", "osd_max_backfills", "osd_recovery_max_active",
        "osd_recovery_sleep", "osd_recovery_sleep_hdd", "osd_recovery_sleep_ssd", "osd_recovery_sleep_hybrid",
        "osd_recovery_sleep_degraded", "osd_recovery_sleep_degraded_hdd", "osd_recovery_sleep_degraded_ssd",
        "osd_recovery_sleep_degraded_hybrid", "osd_mclock_profile"]       # everything speed may write
VALUES = ("max_backfills", "max_active", "sleep", "mclock_profile")       # profile keys and set options
PROFILES = ("balanced", "high_client_ops", "high_recovery_ops")
RESERVED = ("show", "set", "reset")
BUILTIN = {"slow": {"max_backfills": "1", "max_active": "1", "sleep": "0.4", "mclock_profile": "high_client_ops"},
           "fast": {"sleep": "0", "mclock_profile": "high_recovery_ops"}}   # an INI section of the same name replaces one


def paths():
    return [os.environ.get("CEPH_UPMAPPER_SPEED") or "", f"~/.config/{NAME}/speed.ini", f"/etc/{NAME}/speed.ini"]


def value(key, s):
    """A profile or option value as the string speed writes; ValueError when it is not valid."""
    s = str(s).strip()
    if key == "mclock_profile":
        if s not in PROFILES:
            raise ValueError(f"must be one of {', '.join(PROFILES)}")
        return s
    if key == "sleep":
        f = float(s)
        if not 0 <= f < math.inf:
            raise ValueError("must be 0 or more seconds")
        return status.jnum(f)
    if not s.isdigit() or int(s) < 1:    # 0 = no backfill at all, or (max active) "use _hdd/_ssd"
        raise ValueError("must be a whole number, 1 or more")
    return str(int(s))


def profile(name):
    """(values, {class: values}) of a profile: [name] of the first profile file found, else the built-in one, and
    its [name:CLASS] sections; exits with the files and names when there is no such profile."""
    path = next((os.path.expanduser(p) for p in paths() if p and os.path.isfile(os.path.expanduser(p))), None)
    cp = configparser.ConfigParser(interpolation=None)
    try:
        cp.read(path or [])
    except (configparser.Error, OSError, UnicodeDecodeError) as e:
        status.die(f"{path}: {e}")
    for sec in cp.sections():
        base, _, cls = sec.partition(":")
        if base in RESERVED:
            status.die(f"{path}: [{sec}] is a command name, not a profile name")
        if ":" in sec and not (base and cls):
            status.die(f"{path}: [{sec}]: a class section is [PROFILE:CLASS]")
        for k, v in cp[sec].items():
            if k not in VALUES:
                status.die(f"{path} [{sec}]: unknown key {k} (keys: {', '.join(VALUES)})")
            try:
                value(k, v)
            except ValueError as e:
                status.die(f"{path} [{sec}] {k} = {v}: {e or 'not a number'}")
    read = lambda sec: {k: value(k, v) for k, v in cp[sec].items()}
    if ":" not in name and name in cp.sections():
        values = read(name)
    elif name in BUILTIN:
        values = dict(BUILTIN[name])
    else:
        looked = ", ".join(p or "$CEPH_UPMAPPER_SPEED (not set)" for p in paths())
        own = [x for x in cp.sections() if ":" not in x and x not in BUILTIN]
        found = f"in {path}: {', '.join(own) or 'none'}" if path else "no profile file found"
        status.die(f"unknown command or profile: {name} (built in: {', '.join(BUILTIN)}; {found}; files: {looked})")
    return values, {sec.partition(":")[2]: read(sec) for sec in cp.sections() if sec.startswith(name + ":")}


def same(a, b):          # a value from config dump (the mon writes 0.4 as 0.400000) and ours
    try:
        return a is not None and (a == b or float(a) == float(b))
    except ValueError:
        return False


def disk(rot):           # the sleep key type Ceph reads for an OSD (OSD::get_osd_recovery_sleep); "" = unknown
    r, j = rot
    return "" if r == "null" else "ssd" if r == "0" and j == "0" else "hybrid" if r == "1" and j == "0" else "hdd"


def changes(mode, sched, now, degraded, given, kind=""):
    """(to_set {key: value}, to_rm [keys]) at osd.N of one OSD. mode = set, profile or reset; now = our KEYS set at
    osd.N; degraded = the OSD knows osd_recovery_sleep_degraded (19+); given = {max_backfills, ...} as strings;
    kind = hdd, ssd or hybrid (see disk), "" = all three."""
    if mode == "reset":
        return {}, [k for k in KEYS if k in now]
    want = {}
    if "max_backfills" in given:
        want["osd_max_backfills"] = given["max_backfills"]
    if "max_active" in given:
        want["osd_recovery_max_active"] = given["max_active"]
    if sched == "mclock" and want:   # mclock drops these two without the override
        want = {"osd_mclock_override_recovery_settings": "true", **want}
    if "sleep" in given and sched != "mclock":
        for n in ["osd_recovery_sleep"] + ["osd_recovery_sleep_degraded"] * degraded:
            if float(given["sleep"]) > 0:
                want[n] = given["sleep"]
            else:            # 0 means "use _hdd/_ssd/_hybrid" (hdd default 0.1): zero those, and write the plain 0
                types = [kind] if kind else ["hdd", "ssd", "hybrid"]   # the plain 0 at osd.N: a sleep at osd cannot win
                want.update({n: "0", **{f"{n}_{t}": "0" for t in types}})
    if "mclock_profile" in given and sched == "mclock":
        want["osd_mclock_profile"] = given["mclock_profile"]
    to_set = {k: v for k, v in want.items() if not same(now.get(k), v)}
    return to_set, [k for k in KEYS if k in now and k not in want] if mode == "profile" else []


def command(persist, o, op, k, v=None):   # op = set or rm, of one key of osd.o
    if persist:
        return ["ceph", "config", op, f"osd.{o}", k] + [v] * (v is not None)
    return ["ceph", "tell", f"osd.{o}", "config", "set" if op == "set" else "unset", k] + [v] * (v is not None)


def op_key(cmd):         # (set or rm, key) of a command made by command()
    return ("set" if cmd[4] == "set" else "rm", cmd[5]) if cmd[1] == "tell" else (cmd[2], cmd[4])


def span(ids):           # [0, 1, 2, 5] -> "osd.0-2,5 (4)"
    runs = []
    for i in sorted(ids):
        if runs and i == runs[-1][1] + 1:
            runs[-1][1] = i
        else:
            runs.append([i, i])
    return "osd." + ",".join(f"{a}-{b}" if b > a else str(a) for a, b in runs) + f" ({len(ids)})"


def parse(argv):
    fmt = lambda prog: argparse.RawDescriptionHelpFormatter(prog, max_help_position=30)
    ap = argparse.ArgumentParser(prog=f"{NAME} recovery-speed", formatter_class=fmt, epilog=HELP,
                                 description="Show or set the recovery speed of OSDs (backfills, recovery max active, "
                                             "sleep, mclock profile). Nothing changes without --apply.")
    ap.add_argument("action", nargs="?", default="show", metavar="show|set|reset|PROFILE",
                    help="show (default), set the values given below, reset, or the name of a profile")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--device-class", "--tier", dest="tier", metavar="CLASS", help="the OSDs of a CRUSH device class or a CEPH_TIERS name")
    g.add_argument("--osds", metavar="OSDS", help="OSD ids, ranges (1,2,10-19), CRUSH bucket names (node13, rack1 ...)")
    g.add_argument("--all", action="store_true", help="every OSD (the default of show)")
    ap.add_argument("--max-backfills", metavar="N", help="set: osd_max_backfills")
    ap.add_argument("--max-active", metavar="N", help="set: osd_recovery_max_active")
    ap.add_argument("--sleep", metavar="SEC", help="set: the recovery sleep of wpq OSDs")
    ap.add_argument("--mclock-profile", metavar="P", help=f"set: the profile of mclock OSDs ({'|'.join(PROFILES)})")
    ap.add_argument("--persist", action="store_true",
                    help="write with ceph config set osd.N: stays after an OSD restart (default: ceph tell, a runtime value)")
    ap.add_argument("--apply", action="store_true", help="make the change (default: only show the plan)")
    ap.add_argument("--yes", action="store_true", help="do not ask before --apply")
    ap.add_argument("--concurrency", type=upmap.count(int), default=16, metavar="N",
                    help="ceph commands at the same time (default 16)")
    ap.add_argument("-v", "--verbose", action="store_true", help="also show each ceph command")
    ap.add_argument("--no-color", action="store_true", help="no colors (also when not a terminal, or NO_COLOR is set)")
    a = ap.parse_args(argv)
    a.given = {}
    for k in VALUES:
        if getattr(a, k) is not None:
            if a.action != "set":
                ap.error(f"--{k.replace('_', '-')} is only for set")
            try:
                a.given[k] = value(k, getattr(a, k))
            except ValueError as e:
                ap.error(f"--{k.replace('_', '-')} {getattr(a, k)}: {e or 'not a number'}")
    if a.action == "set" and not a.given:
        ap.error("set needs --max-backfills, --max-active, --sleep or --mclock-profile")
    if a.action == "show" and a.apply:
        ap.error("show changes nothing: --apply is for set, reset or a profile")
    if a.action != "show" and not (a.tier or a.osds or a.all):
        ap.error(f"{a.action} needs --device-class, --osds or --all")
    return a


def main(argv):
    try:
        run(parse(argv))
    except KeyboardInterrupt:
        sys.exit(130)


def run(a):
    mode = a.action if a.action in RESERVED else "profile"
    given, by_class = profile(a.action) if mode == "profile" else (a.given, {})
    upmap.COLOR = upmap.COLOR and not a.no_color
    c = upmap.c
    tree = status.ceph("osd", "tree") or status.die("ceph osd tree failed")
    st = upmap.State.__new__(upmap.State)    # only the tree: resolve, tier_of and host_osds read st.nodes
    st.nodes = nodes = {n["id"]: n for n in tree["nodes"]}
    ids = sorted(upmap.tier_of(st, a.tier) if a.tier else st.resolve(a.osds) if a.osds
                 else {i for i, n in nodes.items() if n["type"] == "osd"})
    given_of = {}        # OSD -> its values, for the OSDs of a [PROFILE:CLASS] section
    for cls, extra in by_class.items():      # a class no OSD has is skipped: one INI file serves many clusters
        for o in [i for i, n in nodes.items() if n["type"] == "osd" and n.get("device_class") == upmap.ALIAS.get(cls, cls)]:
            if o in given_of:
                status.die(f"osd.{o} is in two class sections of [{a.action}]; one of them must go")
            given_of[o] = {**given, **extra}
    down = [o for o in ids if (nodes[o].get("status") or "up") != "up"]
    dump = status.ceph("config", "dump")
    if not isinstance(dump, list):
        status.die("ceph config dump failed")
    rot = status.rotational(status.ceph("osd", "metadata") or [])

    def read(o):         # show-with-defaults lists every option (plain "config show" skips the defaults)
        cfg = status.ceph("config", "show-with-defaults", f"osd.{o}", timeout=30)
        return (o, cfg) if isinstance(cfg, list) else None
    status.status(f"reading the settings of {len(ids) - len(down)} OSDs ...")
    raw = dict(status.parallel(read, [o for o in ids if o not in down]))
    cfg = {o: {x.get("name"): x.get("value") for x in v} for o, v in raw.items()}
    sched = {o: "mclock" if (x.get("osd_op_queue") or "mclock_scheduler") == "mclock_scheduler" else x["osd_op_queue"]
             for o, x in cfg.items()}
    # set with ceph tell (or injectargs): gone at the next restart. mclock OSDs set their recovery sleeps to 0 at this
    # level themselves (OSD::maybe_override_sleep_options_for_qos): those are not ours, and an unset would bring a sleep back
    runtime = {o: {x.get("name"): x.get("value") for x in v if x.get("source") == "override" and x.get("name") in KEYS
                   and not (sched[o] == "mclock" and x.get("name", "").startswith("osd_recovery_sleep"))}
               for o, v in raw.items()}
    status.status()
    parent = {ch: n["id"] for n in tree["nodes"] for ch in n.get("children", [])}

    who = lambda e: e["section"] + (f"/{e['mask']}" if e.get("mask") else "")

    def found(o):        # our keys in config dump that apply to this OSD
        anc, n = set(), o
        while n in parent:
            n = parent[n]
            anc.add((nodes[n]["type"], nodes[n]["name"]))
        return [e for e in dump if e.get("name") in KEYS and e.get("section") in ("global", "osd", f"osd.{o}")
                and e.get("device_class", nodes[o].get("device_class")) == nodes[o].get("device_class")
                and (not e.get("location_type") or (e["location_type"], e.get("location_value")) in anc)]

    def set_at(o):       # runtime, and the config sections that hold our keys for this OSD
        return ",".join(["runtime"] * bool(runtime.get(o)) + list(dict.fromkeys(
            who({**e, "section": "osd.N"} if e["section"] == f"osd.{o}" else e) for e in found(o)))) or "-"

    groups = {}
    for o, x in cfg.items():
        eff = status.effective(x, rot[o]) if o in rot else ("?", "?")
        mc = sched[o] == "mclock"
        key = (sched[o], x.get("osd_mclock_profile", "?") if mc else "-",
               x.get("osd_mclock_override_recovery_settings", "?") if mc else "-", x.get("osd_max_backfills", "?"),
               eff[0], "-" if mc else eff[1], set_at(o))
        groups.setdefault(key, []).append(o)
    rows = [("OSDS", "SCHED", "PROFILE", "OVERRIDE", "BACKFILLS", "ACTIVE", "SLEEP", "SET AT")] + \
        [(span(v),) + k for k, v in sorted(groups.items(), key=lambda kv: kv[1][0])]
    w = [max(len(r[i]) for r in rows) for i in range(len(rows[0]))]
    line = lambda r: "  ".join(f"{x:<{w[i]}}" for i, x in enumerate(r)).rstrip()
    if groups:
        print(c("1", line(rows[0])))
        print("\n".join(line(r) for r in rows[1:]))
    if down:
        print(c("33", f"# skipped, down: {span(down)}"))
    if set(ids) - set(down) - set(cfg):
        print(c("33", f"# skipped, no answer to config show-with-defaults: {span(set(ids) - set(down) - set(cfg))}"))
    if any(k[1] == "custom" for k in groups):
        print(c("2", "# PROFILE custom: the osd_mclock_scheduler_* values decide the speed share; speed does not change them"))
    if mode == "show":
        return

    plan, jobs, want = {}, [], {}
    for o, x in sorted(cfg.items()):
        now = {e["name"]: e.get("value") for e in dump if e.get("section") == f"osd.{o}" and not e.get("mask")
               and e.get("name") in KEYS} if a.persist else runtime[o]
        to_set, to_rm = changes(mode, sched[o], now, "osd_recovery_sleep_degraded" in x, given_of.get(o, given), disk(rot.get(o, ("null", "null"))))
        plan.setdefault((sched[o], tuple(to_set.items()), tuple(to_rm)), []).append(o)
        jobs += [(f"osd.{o}", command(a.persist, o, "set", k, v)) for k, v in to_set.items()]
        jobs += [(f"osd.{o}", command(a.persist, o, "rm", k)) for k in to_rm]
        if to_set or to_rm:
            want[o] = to_set
    # the override first (mclock removes osd_max_backfills without it), its rm last
    ov = KEYS[0]
    phases = [[j for j in jobs if op_key(j[1]) == ("set", ov)], [j for j in jobs if op_key(j[1])[1] != ov],
              [j for j in jobs if op_key(j[1]) == ("rm", ov)]]
    cmds = [j[1] for p in phases for j in p]
    print()
    for (s, to_set, to_rm), osds in sorted(plan.items(), key=lambda kv: kv[1][0]):
        what = "; ".join(x for x in ("set " + ", ".join(f"{k} {v}" for k, v in to_set) if to_set else "",
                                     "rm " + ", ".join(to_rm) if to_rm else "") if x)
        print(f"{s} {span(osds)}: {what or 'no change'}")
    if mode == "set" and "sleep" in given and "mclock" in sched.values():     # a profile is made for both
        print(c("2", "# sleep is not written to mclock OSDs: mclock does not use sleeps"))
    if mode == "set" and "mclock_profile" in given and set(sched.values()) - {"mclock"}:
        print(c("2", "# mclock_profile is not written to wpq OSDs"))
    if a.verbose:
        print("\n".join(" ".join(x) for x in cmds))
    print(c("1", f"# {upmap.plural(len(cmds), 'command')}"))
    other = dict.fromkeys(f"ceph config rm {who(e)} {e['name']}" for o in cfg for e in found(o)
                          if mode == "reset" and (who(e) != f"osd.{o}" or not a.persist))
    if other:
        print(c("33", "# still in the config database, not removed (" + ("speed writes only osd.N; other OSDs may use these"
                if a.persist else "reset --persist removes those at osd.N") + "), to remove them by hand:"))
        print("\n".join(other))
    if cmds and not a.apply:
        print(c("33", "# dry run: add --apply to run it (-v shows each command)"))
    if not cmds or not a.apply:
        return
    a.yes or upmap.ask(f"run {upmap.plural(len(cmds), 'command')} now?")
    upmap.WORKERS = max(1, a.concurrency)
    failed = set()
    for i, (p, label) in enumerate(zip(phases, ("override", "values", "override rm"))):
        p = [j for j in p if j[0] not in failed]     # an OSD whose earlier phase failed gets nothing more
        if p:
            failed |= {o for o, _ in upmap.run_all(p, label, a.verbose)}
            if i == 0 and a.persist:     # ceph config reaches the OSD a moment later; ceph tell is done when it returns
                time.sleep(5)
    if not a.persist:            # ceph tell answers after the OSD has the value: nothing to wait for or check
        print(c("2", "# done: the OSDs use the new values now (show may print the old ones for about 5 s)"))
        sys.exit(1 if failed else 0)

    def check(o):        # (o, [problems]): a value not as wanted, or a real backfill limit not as config says
        cf, res = status.ceph("config", "show-with-defaults", f"osd.{o}", timeout=30), \
            status.ceph("tell", f"osd.{o}", "dump_recovery_reservations", timeout=30)
        if not isinstance(cf, list) or not isinstance(res, dict):
            return o, ["no answer to config show-with-defaults or dump_recovery_reservations"]
        x, src = {e.get("name"): e.get("value") for e in cf}, {e.get("name"): e.get("source") for e in cf}
        bad = [f"{k} is {x.get(k)}" + (f" (source: {src[k]})" if src.get(k) not in (None, "mon") and not (src[k] == "override" and not a.persist) else "")
               + f", wanted {v}" for k, v in want[o].items() if not same(x.get(k), v)]
        mx = [(res.get(f"{s}_reservations") or {}).get("max_allowed") for s in ("local", "remote")]
        if not all(same(str(m), x.get("osd_max_backfills")) for m in mx):
            bad.append(f"the real backfill limit (dump_recovery_reservations max_allowed) is local {mx[0]}, "
                       f"remote {mx[1]}, but osd_max_backfills is {x.get('osd_max_backfills')}")
        return o, bad
    status.status("waiting 10 s, then checking the values ...")
    time.sleep(10)
    bad = [(o, b) for o, b in status.parallel(check, sorted(want)) if b]
    status.status()
    for o, b in bad:
        print(c("31", f"# osd.{o}: {'; '.join(b)}"))
    print(c("31", f"# verify: {len(bad)} of {upmap.plural(len(want), 'OSD')} not as wanted") if bad else
          c("32", f"# verify: ok, {span(want)} have the wanted values"))
    if bad or failed:
        sys.exit(1)
