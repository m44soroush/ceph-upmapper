#!/usr/bin/env python3
"""ceph-upmapper recovery-speed: the plan table, profile files, targets, down OSDs, with a fake ceph. Run: python3 tests/test_speed.py"""
import contextlib, io, os, sys, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))
sys.dont_write_bytecode = True
os.environ["CEPH_TIERS"] = "fast=ssd,disks=hdd"     # read when the modules load
import ceph_upmapper.speed as sp
from ceph_upmapper import status

failed = False
def check(name, ok, info=""):
    global failed
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else "\n" + str(info)))
    failed |= not ok

SLOW = {"max_backfills": "1", "max_active": "1", "sleep": "0.4", "mclock_profile": "high_client_ops"}
FAST = {"max_backfills": "1", "max_active": "3", "sleep": "0"}
OV = "osd_mclock_override_recovery_settings"
ch = sp.changes

# 1. the table of PLAN section 3: set / PROFILE / reset on wpq and mclock, with and without the degraded options
s, r = ch("profile", "wpq", {}, False, SLOW)
check("wpq slow (18): backfills, active, sleep 0.4; no override, no profile, no degraded",
      s == {"osd_max_backfills": "1", "osd_recovery_max_active": "1", "osd_recovery_sleep": "0.4"} and r == [], s)
s, r = ch("profile", "wpq", {}, True, SLOW)
check("wpq slow (19+): also osd_recovery_sleep_degraded 0.4", s.get("osd_recovery_sleep_degraded") == "0.4" and len(s) == 4, s)
s, r = ch("profile", "wpq", {}, False, FAST)
check("wpq fast (18), disk type unknown: all typed zeros and a plain osd_recovery_sleep 0 (a sleep at osd would win otherwise)",
      {k: v for k, v in s.items() if "sleep" in k} == {f"osd_recovery_sleep{t}": "0" for t in ("", "_hdd", "_ssd", "_hybrid")}, s)
s, r = ch("profile", "wpq", {}, True, FAST)
check("wpq fast (19+), disk type unknown: zeros for the degraded keys too", sum("sleep" in k for k in s) == 8
      and all(f"osd_recovery_sleep_degraded_{t}" in s for t in ("hdd", "ssd", "hybrid")), s)
for kind in ("hdd", "ssd", "hybrid"):
    s, r = ch("profile", "wpq", {}, True, FAST, kind)
    check(f"wpq fast (19+) on {kind}: only the {kind} sleep keys, no override",
          s == {"osd_max_backfills": "1", "osd_recovery_max_active": "3", "osd_recovery_sleep": "0", f"osd_recovery_sleep_{kind}": "0",
                "osd_recovery_sleep_degraded": "0", f"osd_recovery_sleep_degraded_{kind}": "0"}, s)
check("disk type: hdd, ssd, hybrid, unknown", [sp.disk(x) for x in (("1", "1"), ("0", "0"), ("1", "0"), ("null", "null"))] == ["hdd", "ssd", "hybrid", ""])
for deg in (False, True):
    s, r = ch("profile", "mclock", {}, deg, SLOW)
    check(f"mclock slow (degraded {deg}): override, backfills, active, profile; no sleep",
          s == {OV: "true", "osd_max_backfills": "1", "osd_recovery_max_active": "1", "osd_mclock_profile": "high_client_ops"}, s)
s, r = ch("set", "wpq", {}, True, {"sleep": "0.4"})
check("set --sleep 0.4 on wpq 19+: both sleeps, no override", s == {"osd_recovery_sleep": "0.4", "osd_recovery_sleep_degraded": "0.4"}, s)
s, r = ch("set", "mclock", {}, False, {"sleep": "0.4"})
check("set --sleep on mclock: nothing (mclock ignores sleeps)", s == {} and r == [], s)
s, r = ch("set", "wpq", {}, False, {"mclock_profile": "high_recovery_ops"})
check("set --mclock-profile on wpq: nothing", s == {}, s)
s, r = ch("set", "mclock", {}, False, {"mclock_profile": "high_recovery_ops"})
check("set only the profile on mclock: no override (it is only for backfills and max active)", s == {"osd_mclock_profile": "high_recovery_ops"}, s)
s, r = ch("set", "mclock", {}, False, {"mclock_profile": "high_recovery_ops", "max_backfills": "3"})
check("set on mclock: profile and backfills", s == {OV: "true", "osd_mclock_profile": "high_recovery_ops", "osd_max_backfills": "3"}, s)
now_all = {k: "1" for k in sp.KEYS}
for sch in ("wpq", "mclock"):
    for deg in (False, True):
        s, r = ch("reset", sch, now_all, deg, {})
        check(f"reset {sch} degraded {deg}: remove every key at osd.N, set nothing", s == {} and r == sp.KEYS)
s, r = ch("reset", "wpq", {"osd_max_backfills": "3"}, False, {})
check("reset removes only what is set at osd.N", r == ["osd_max_backfills"], r)
s, r = ch("set", "wpq", {"osd_recovery_sleep_hdd": "0", "osd_max_backfills": "3"}, False, {"max_active": "2"})
check("set never removes", r == [] and s == {"osd_recovery_max_active": "2"}, (s, r))
s, r = ch("profile", "wpq", {"osd_mclock_profile": "custom", "osd_max_backfills": "3"}, False, {"max_backfills": "2"})
check("profile on wpq removes a left-over mclock profile (zombie)", r == ["osd_mclock_profile"] and s["osd_max_backfills"] == "2", (s, r))
s, r = ch("profile", "mclock", {"osd_recovery_sleep": "0.400000"}, False, SLOW)
check("profile on mclock removes a left-over sleep", r == ["osd_recovery_sleep"], r)

# 2. a profile equal to now sends nothing; the mon's 0.400000 equals our 0.4
now = {"osd_max_backfills": "1", "osd_recovery_max_active": "1", "osd_recovery_sleep": "0.400000"}
check("wpq slow again: no change", ch("profile", "wpq", now, False, SLOW) == ({}, []))
check("profile on wpq removes a left-over override", ch("profile", "wpq", {**now, OV: "true"}, False, SLOW) == ({}, [OV]))
s, r = ch("profile", "wpq", {}, True, FAST)
check("wpq fast again: no change", ch("profile", "wpq", s, True, FAST) == ({}, []))

# 3. sleep 0.4 after sleep 0: the typed zeros go; sleep 0 after 0.4 removes the plain sleep (profile) or zeroes it (set)
after_fast = s
s, r = ch("profile", "wpq", after_fast, True, SLOW)
check("slow after fast: typed zeros removed, sleeps 0.4 set",
      sorted(r) == sorted(k for k in sp.KEYS if k.endswith(("_hdd", "_ssd", "_hybrid")))
      and s.get("osd_recovery_sleep") == "0.4" and s.get("osd_recovery_sleep_degraded") == "0.4", (s, r))
s, r = ch("profile", "wpq", now, False, FAST)
check("fast after slow: osd_recovery_sleep set to 0", r == [] and s.get("osd_recovery_sleep") == "0" and s["osd_recovery_max_active"] == "3", (s, r))
s, r = ch("set", "wpq", now, False, {"sleep": "0"})
check("set --sleep 0 after slow: osd_recovery_sleep set to 0 (set does not remove), typed zeros",
      r == [] and s.get("osd_recovery_sleep") == "0" and s.get("osd_recovery_sleep_hdd") == "0", (s, r))
s, r = ch("set", "wpq", {}, False, {"sleep": "0"})
check("set --sleep 0 with no plain sleep at osd.N: osd_recovery_sleep 0 all the same", s.get("osd_recovery_sleep") == "0", s)

# 4. values
check("values: 0.40 -> 0.4, 1.0 -> 1, 007 -> 7", (sp.value("sleep", "0.40"), sp.value("sleep", "1.0"), sp.value("max_active", "007")) == ("0.4", "1", "7"))
for k, v in (("sleep", "-1"), ("sleep", "nan"), ("sleep", "x"), ("max_backfills", "0"), ("max_active", "1.5"), ("mclock_profile", "custom")):
    try:
        sp.value(k, v)
        check(f"value {k} {v} is an error", False)
    except ValueError:
        check(f"value {k} {v} is an error", True)

# 5. profile files: $CEPH_UPMAPPER_SPEED, ~/.config/ceph-upmapper/speed.ini, /etc/ceph-upmapper/speed.ini, first found
def prof(name, env=None, home=None):
    old = dict(os.environ)
    os.environ.pop("CEPH_UPMAPPER_SPEED", None)
    os.environ.update(env or {})
    os.environ["HOME"] = home or tempfile.mkdtemp()
    err = io.StringIO()
    try:
        with contextlib.redirect_stderr(err):
            return sp.profile(name), ""
    except SystemExit:
        return None, err.getvalue()
    finally:
        os.environ.clear(); os.environ.update(old)

d = tempfile.mkdtemp()
def ini(name, text):
    p = os.path.join(d, name)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, "w").write(text)
    return p
home = os.path.join(d, "home")
ini("home/.config/ceph-upmapper/speed.ini", "[slow]\nmax_backfills = 1\nsleep = 0.40\n[fast]\nmax_active = 3\nsleep = 0\n")
envf = ini("env.ini", "[slow]\nmax_backfills = 2\n")
check("paths in order", sp.paths()[1:] == ["~/.config/ceph-upmapper/speed.ini", "/etc/ceph-upmapper/speed.ini"])
check("~/.config file is read, values normalized; its [slow] replaces the built-in one",
      prof("slow", home=home)[0] == ({"max_backfills": "1", "sleep": "0.4"}, {}))
check("$CEPH_UPMAPPER_SPEED comes first", prof("slow", {"CEPH_UPMAPPER_SPEED": envf}, home)[0] == ({"max_backfills": "2"}, {}))
check("$CEPH_UPMAPPER_SPEED missing: the next file is used", prof("fast", {"CEPH_UPMAPPER_SPEED": d + "/nope.ini"}, home)[0]
      == ({"max_active": "3", "sleep": "0"}, {}))
check("no file: the built-in slow and fast", prof("slow")[0] == (sp.BUILTIN["slow"], {}) and prof("fast")[0] == (sp.BUILTIN["fast"], {}))
cls = ini("cls.ini", "[slow]\nmax_backfills = 2\n[slow:ssd]\nsleep = 0.10\n[fast:hdd]\nmax_active = 5\n[slower]\nsleep = 1\n")
check("[slow:ssd] gives the ssd values; [slower] is not a class section of slow",
      prof("slow", {"CEPH_UPMAPPER_SPEED": cls})[0] == ({"max_backfills": "2"}, {"ssd": {"sleep": "0.1"}}))
check("a class section on a built-in profile", prof("fast", {"CEPH_UPMAPPER_SPEED": cls})[0] == (sp.BUILTIN["fast"], {"hdd": {"max_active": "5"}}))
p, err = prof("slow:ssd", {"CEPH_UPMAPPER_SPEED": cls})
check("a class section is not a profile name", p is None and "unknown command or profile: slow:ssd" in err and "slower" in err, err)
p, err = prof("medium", home=home)
check("unknown profile: error lists the profiles and the files", p is None and "slow, fast" in err and "/etc/ceph-upmapper/speed.ini" in err
      and "$CEPH_UPMAPPER_SPEED (not set)" in err, err)
p, err = prof("medium")
check("no file: error lists the built-in profiles and the files", p is None and "no profile file found" in err
      and "built in: slow, fast" in err and "~/.config/ceph-upmapper/speed.ini" in err, err)
for text, want in (("[reset]\nmax_backfills = 1\n", "[reset] is a command name"), ("[slow]\nbackfills = 1\n", "unknown key backfills"),
                   ("[slow]\nsleep = fast\n", "sleep = fast"), ("max_backfills = 1\n", "no section headers"),
                   ("[slow]\nmclock_profile = custom\n", "must be one of"), ("[reset:ssd]\nsleep = 1\n", "[reset:ssd] is a command name"),
                   ("[:ssd]\nsleep = 1\n", "a class section is [PROFILE:CLASS]"), ("[slow:]\nsleep = 1\n", "a class section is")):
    p, err = prof("slow", {"CEPH_UPMAPPER_SPEED": ini("bad.ini", text)})
    check(f"bad file ({want}): error", p is None and want in err, err)

# 6. fake cluster: h0 = osd.0,1 (hdd, wpq; osd.1 knows the degraded sleep), h1 = osd.2,3 (hdd, osd.3 down),
#    h2 = osd.4,5 (ssd, mclock); osd.0 has backfills 3 at osd.0 and a class mask, osd.4 custom profile
TREE = {"nodes": [{"id": -1, "name": "default", "type": "root", "children": [-2, -3, -4]},
                  {"id": -2, "name": "h0", "type": "host", "children": [0, 1]},
                  {"id": -3, "name": "h1", "type": "host", "children": [2, 3]},
                  {"id": -4, "name": "h2", "type": "host", "children": [4, 5]}]
        + [{"id": o, "name": f"osd.{o}", "type": "osd", "device_class": "ssd" if o > 3 else "hdd",
            "status": "down" if o == 3 else "up"} for o in range(6)]}
META = [{"id": o, "rotational": "0" if o > 3 else "1", "journal_rotational": "0" if o > 3 else "1"} for o in range(6)]
DUMP = [{"section": "global", "name": "mon_max_pg_per_osd", "value": "500", "mask": ""},     # the mon's order: global, osd, osd.N
        {"section": "osd", "name": "osd_max_backfills", "value": "2", "mask": "host:h2", "location_type": "host", "location_value": "h2"},
        {"section": "osd", "name": "osd_recovery_sleep_hdd", "value": "0.200000", "mask": "class:hdd", "device_class": "hdd"},
        {"section": "osd.0", "name": "osd_max_backfills", "value": "3", "mask": ""}]
def cfg(o):
    base = {"osd_op_queue": "mclock_scheduler" if o > 3 else "wpq", "osd_mclock_profile": "custom" if o == 4 else "balanced",
            OV: "false", "osd_max_backfills": "3" if o == 0 else "1", "osd_recovery_max_active": "0",
            "osd_recovery_max_active_hdd": "3", "osd_recovery_max_active_ssd": "10", "osd_recovery_sleep": "0.000000",
            "osd_recovery_sleep_hdd": "0.200000", "osd_recovery_sleep_ssd": "0.000000", "osd_recovery_sleep_hybrid": "0.025000"}
    if o == 1:
        base["osd_recovery_sleep_degraded"] = "0.000000"
    src = lambda k: "file" if k == "osd_recovery_max_active" else \
        "override" if o > 3 and k.startswith("osd_recovery_sleep") else "default"    # mclock sets its sleeps to 0 itself
    return [{"name": k, "value": "0.000000" if src(k) == "override" else v, "source": src(k)} for k, v in base.items()]
asked, applied, limit = [], {}, {}       # applied: {osd: {key: value}} by the fake run_all; limit: a forced max_allowed
def fake(*a, timeout=120):
    a = " ".join(a)
    if a.startswith("config show-with-defaults osd."):
        asked.append(int(a.rsplit(".", 1)[1]))
        return cfg(asked[-1]) + [{"name": k, "value": v, "source": src} for k, (v, src) in applied.get(asked[-1], {}).items()]
    if a.startswith("tell osd.") and a.endswith(" dump_recovery_reservations"):
        o = int(a.split()[1][4:])
        mx = limit.get(o, int({x["name"]: x["value"] for x in fake("config", "show-with-defaults", f"osd.{o}")}["osd_max_backfills"]))
        return {"local_reservations": {"max_allowed": mx, "in_progress": []}, "remote_reservations": {"max_allowed": mx}}
    return {"osd tree": TREE, "osd metadata": META, "config dump": DUMP}[a]
status.ceph = fake
status.STATUS_TTY = False
sp.upmap.COLOR = False

def run(*argv, env=None):
    asked.clear()
    old = dict(os.environ)
    os.environ.update(env or {})
    out, err, code = io.StringIO(), io.StringIO(), 0
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            sp.main(list(argv))
    except SystemExit as e:
        code = e.code
    finally:
        os.environ.clear(); os.environ.update(old)
    return code, out.getvalue(), err.getvalue()

code, o, e = run()
check("speed alone = show --all: down osd.3 skipped and never asked", code == 0 and sorted(asked) == [0, 1, 2, 4, 5]
      and "# skipped, down: osd.3 (1)" in o, o + e)
rows = o.splitlines()
check("show: header and one line per group; OVERRIDE and SLEEP are - where they do not apply",
      rows[0].split() == ["OSDS", "SCHED", "PROFILE", "OVERRIDE", "BACKFILLS", "ACTIVE", "SLEEP", "SET", "AT"]
      and rows[1].split() == ["osd.0", "(1)", "wpq", "-", "-", "3", "3", "0.2", "osd/class:hdd,osd.N"]
      and rows[2].split() == ["osd.1-2", "(2)", "wpq", "-", "-", "1", "3", "0.2", "osd/class:hdd"]
      and rows[3].split() == ["osd.4", "(1)", "mclock", "custom", "false", "1", "mclock", "-", "osd/host:h2"]
      and rows[4].split() == ["osd.5", "(1)", "mclock", "balanced", "false", "1", "mclock", "-", "osd/host:h2"], o)
check("show: note for the custom profile", "PROFILE custom" in o)

def ids(*argv, env=None):
    run(*argv, env=env)
    return sorted(asked)
check("--osds ids and ranges", ids("--osds", "0,4-5") == [0, 4, 5])
check("--osds host names", ids("--osds", "h0,h2") == [0, 1, 4, 5])
check("--tier hdd (down osd.3 not asked)", ids("--tier", "hdd") == [0, 1, 2])
check("--tier fast with CEPH_TIERS fast=ssd", ids("--tier", "fast") == [4, 5])
check("--device-class is --tier", ids("--device-class", "hdd") == [0, 1, 2])
check("--all", ids("--all") == [0, 1, 2, 4, 5])
code, o, e = run("--tier", "nvme")
check("--tier with no such class: error lists the classes and names", code and "unknown --device-class nvme" in str(code) and "fast" in str(code), (code, e))
code, o, e = run("--osds", "h9")
check("unknown host: error", code and "unknown CRUSH bucket or OSD: h9" in str(code), (code, e))
code, o, e = run("--osds", "3")
check("only a down OSD: listed as skipped, nothing asked, no empty table", code == 0 and asked == [] and o.startswith("# skipped, down: osd.3"), o + e)

code, o, e = run("set", "--all", "--sleep", "0.4", "--max-backfills", "2", "-v", "--persist")
check("set dry run: wpq groups set the sleeps (degraded on osd.1) with no override, mclock skips them",
      code == 0 and "wpq osd.1 (1): set osd_max_backfills 2, osd_recovery_sleep 0.4, osd_recovery_sleep_degraded 0.4" in o
      and "wpq osd.0,2 (2): set osd_max_backfills 2, osd_recovery_sleep 0.4" in o
      and "mclock osd.4-5 (2): set osd_mclock_override_recovery_settings true, osd_max_backfills 2" in o
      and "sleep is not written to mclock OSDs" in o and "# 11 commands" in o
      and "ceph config set osd.1 osd_recovery_sleep_degraded 0.4" in o and "dry run" in o, o + e)
code, o, e = run("reset", "--osds", "0-1", "--persist")
check("reset dry run: rm at osd.0, no change at osd.1, 1 command", code == 0 and "wpq osd.0 (1): rm osd_max_backfills" in o
      and "wpq osd.1 (1): no change" in o and "# 1 command\n" in o, o + e)
code, o, e = run("slow", "--osds", "0", "--persist", env={"CEPH_UPMAPPER_SPEED": ini("p.ini", "[slow]\nmax_backfills = 3\nmax_active = 1\n")})
check("profile dry run: backfills 3 already at osd.0, only active", "wpq osd.0 (1): set osd_recovery_max_active 1\n" in o, o + e)
code, o, e = run("slow", "--all", "--persist", env={"CEPH_UPMAPPER_SPEED": ini("c.ini",
                 "[slow]\nmax_backfills = 1\n[slow:hdd]\nmax_backfills = 2\n[slow:nvme]\nmax_backfills = 9\n")})
check("class sections: hdd OSDs get 2, the others 1; [slow:nvme] (no such OSD) is skipped",
      code == 0 and "wpq osd.0-2 (3): set osd_max_backfills 2\n" in o and f"mclock osd.4-5 (2): set {OV} true, osd_max_backfills 1\n" in o, o + e)
code, o, e = run("slow", "--all", env={"CEPH_UPMAPPER_SPEED": ini("c2.ini", "[slow]\nsleep = 1\n[slow:ssd]\nsleep = 2\n[slow:fast]\nsleep = 3\n")})
check("an OSD in two class sections (ssd and its CEPH_TIERS name fast): error", code == 1 and "osd.4 is in two class sections" in e, (code, o, e))
code, o, e = run("slow", "--all", "--persist")
check("built-in slow on wpq and mclock: no 'not written' notes (they are for set)", code == 0
      and "not written" not in o and "mclock osd.4-5 (2): set " in o, o + e)
code, o, e = run("fast", "--osds", "0", "--persist")
check("built-in fast with no file: sleep 0 and the hdd typed key", code == 0
      and "wpq osd.0 (1): set osd_recovery_sleep 0, osd_recovery_sleep_hdd 0; rm osd_max_backfills" in o, o + e)

# 7. apply: phases, asking, verify, the reset report of other sections
calls, fail = [], set()
def fake_run_all(jobs, label, show=False):
    calls.append((label, [" ".join(j[1][2:]) for j in jobs]))
    for o, cmd in jobs:
        op, k = sp.op_key(cmd)
        if o not in fail and op == "set":
            applied.setdefault(int(o[4:]), {})[k] = (cmd[-1], "override" if cmd[1] == "tell" else "mon")
        elif o not in fail:
            applied.get(int(o[4:]), {}).pop(k, None)
    return [(o, "failed") for o, _ in jobs if o in fail]
sp.upmap.run_all = fake_run_all
sp.time.sleep = lambda s: None
answers = []
sp.upmap.input = lambda q: answers.pop(0)     # ask() reads input() in upmap
def go(*argv, answer=None, lim=None, persist=True):
    calls.clear(); applied.clear(); limit.clear(); limit.update(lim or {})
    answers[:] = [answer] if answer else []
    return run(*argv, *["--persist"] * persist)

code, o, e = go("set", "--osds", "0,4", "--max-backfills", "2", "--apply", "--yes")
check("set --apply: the override of the mclock OSD first, then the values; verify ok, exit 0",
      code == 0 and calls == [("override", [f"set osd.4 {OV} true"]),
                              ("values", [f"set osd.{n} osd_max_backfills 2" for n in (0, 4)])]
      and "# verify: ok, osd.0,4 (2) have the wanted values" in o, (calls, o, e))
check("--concurrency sets upmap.WORKERS", sp.upmap.WORKERS == 16)
code, o, e = go("set", "--osds", "0", "--max-backfills", "2", "--apply", answer="n")
check("--apply without --yes asks; no: nothing runs", code == "aborted" and calls == [], (code, calls))
code, o, e = go("set", "--osds", "0", "--max-backfills", "2", "--apply", "--concurrency", "3", answer="y")
check("--apply without --yes asks; y: it runs", code == 0 and len(calls) == 1 and sp.upmap.WORKERS == 3, (code, calls))
code, o, e = go("reset", "--osds", "1", "--apply")
check("nothing to change: no question, nothing runs", code == 0 and calls == [] and "# 0 commands" in o, (code, o))
fail.add("osd.4")
code, o, e = go("set", "--osds", "0,4", "--max-backfills", "2", "--apply", "--yes")
fail.clear()
check("the override fails on osd.4: osd.4 gets no values (mclock would drop them), exit 1",
      code == 1 and calls[1] == ("values", ["set osd.0 osd_max_backfills 2"]) and "osd.4: " in o, (calls, o))
code, o, e = go("set", "--osds", "0", "--max-backfills", "2", "--apply", "--yes", lim={0: 1})
check("verify: config says 2 but max_allowed is 1: printed, exit 1", code == 1
      and "# osd.0: the real backfill limit (dump_recovery_reservations max_allowed) is local 1, remote 1, but osd_max_backfills is 2" in o
      and "# verify: 1 of 1 OSD not as wanted" in o, o)
sp.upmap.run_all = lambda jobs, label, show=False: calls.append(label) or []     # the commands do nothing
code, o, e = go("set", "--osds", "0", "--max-active", "2", "--apply", "--yes")
check("verify: a value that did not stick is printed with its source (ceph.conf wins over the mon), exit 1", code == 1
      and "osd_recovery_max_active is 0 (source: file), wanted 2" in o, o)
sp.upmap.run_all = fake_run_all

DUMP.append({"section": "osd.0", "name": OV, "value": "true", "mask": ""})
code, o, e = go("reset", "--osds", "0,4", "--apply", "--yes")
check("reset --apply: the values first, the override rm last, no override phase",
      code == 0 and calls == [("values", ["rm osd.0 osd_max_backfills"]), ("override rm", [f"rm osd.0 {OV}"])], (calls, o, e))
check("reset prints our keys at other sections with the rm command, and does not run them",
      "ceph config rm osd/class:hdd osd_recovery_sleep_hdd\nceph config rm osd/host:h2 osd_max_backfills\n" in o
      and "not removed" in o and "ceph config rm osd.0 " not in o and all("osd/" not in x for _, c in calls for x in c), o)
code, o, e = go("reset", "--osds", "5")
check("reset dry run with nothing at osd.N: still prints the other sections", "ceph config rm osd/host:h2 osd_max_backfills" in o
      and "# 0 commands" in o and calls == [], o)
DUMP.pop()

# 8. the default: runtime values with ceph tell (like injectargs); --persist above writes ceph config
code, o, e = go("set", "--osds", "0", "--max-backfills", "2", "-v", persist=False)
check("dry run: ceph tell osd.N config set, not ceph config", "ceph tell osd.0 config set osd_max_backfills 2" in o
      and "ceph config set" not in o and calls == [], o)
code, o, e = go("set", "--osds", "0,4", "--max-backfills", "2", "--apply", "--yes", persist=False)
check("--apply: the override of the mclock OSD first, all with ceph tell; no wait, no verify (ceph tell is done when it returns)",
      code == 0 and calls == [("override", [f"osd.4 config set {OV} true"]),
                              ("values", ["osd.0 config set osd_max_backfills 2", "osd.4 config set osd_max_backfills 2"])]
      and "verify" not in o, (calls, o))
code, o, e = run("--osds", "0")
check("show: SET AT says runtime when a speed value came from ceph tell", o.splitlines()[1].split()[-1] == "runtime,osd/class:hdd,osd.N", o)
code, o, e = run("reset", "--osds", "0", "-v")
check("reset: ceph tell config unset of the runtime values; the config database values are listed, not removed",
      "ceph tell osd.0 config unset osd_max_backfills" in o and "reset --persist removes those at osd.N" in o
      and "ceph config rm osd.0 osd_max_backfills" in o, o)
code, o, e = run("reset", "--osds", "5", "-v")
check("mclock's own sleep overrides are not runtime values: reset unsets nothing, SET AT has no runtime",
      "mclock osd.5 (1): no change" in o and "config unset" not in o and "runtime" not in o, o)
code, o, e = run("slow", "--osds", "5")
check("a profile on mclock does not remove mclock's own sleeps", "rm" not in o.split("mclock osd.5 (1):")[1].split("\n")[0], o)
code, o, e = run("set", "--osds", "0", "--max-backfills", "2")
check("set to the runtime value it already has: no change", "wpq osd.0 (1): no change" in o, o)
fail.add("osd.0")
code, o, e = go("set", "--osds", "0", "--max-backfills", "2", "--apply", "--yes", persist=False)
check("runtime --apply with a failed ceph tell: exit 1", code == 1, (code, o))
fail.discard("osd.0")
applied.clear()
for argv, want in ((["set", "--all"], "set needs --max-backfills"), (["reset"], "reset needs --device-class"),
                   (["--sleep", "1"], "--sleep is only for set"), (["set", "--all", "--max-active", "0"], "1 or more"),
                   (["--apply"], "show changes nothing"), (["--tier", "hdd", "--all"], "not allowed with")):
    code, o, e = run(*argv)
    check(f"{' '.join(argv)}: error ({want})", code == 2 and want in e, e)
sys.exit(1 if failed else 0)
