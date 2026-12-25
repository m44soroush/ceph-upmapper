#!/usr/bin/env python3
"""ceph-upmapper recovery-status against a crafted cluster (fixtures/status: toofull, stale, rebuild, waits on a primary
and on a target, mClock, down / out OSDs, a pg_num that is not a power of 2, ...). After a wanted output change,
check the new output by eye and save it in fixtures/status/expected.
Run: python3 tests/test_status.py"""
import os, re, subprocess, sys, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
CMD = [sys.executable, "-B", "-m", "ceph_upmapper", "recovery-status"]
FX = os.path.join(HERE, "fixtures", "status")
FAKE = f"""#!{sys.executable}
import sys
a, fx = sys.argv[1:], {FX!r}
import os
files = {{"osd tree -f json": os.environ.get("FX_TREE", "tree"), "pg ls -f json": os.environ.get("FX_PGLS", "pgls1"), "osd df -f json": os.environ.get("FX_DF", "df"),
          "osd pool ls detail -f json": "pools", "osd metadata -f json": "metadata",
          "pg dump osds -f json": os.environ.get("FX_DISK", "pg-osds")}}
f = files.get(" ".join(a))
if not f and a[:3] == ["osd", "erasure-code-profile", "get"]: f = "ecp-" + a[3]
if not f and a[0] == "pg" and a[2:3] == ["query"]: f = "q1-" + a[1]
if not f and a[:2] == ["config", "show-with-defaults"]: f = "cfg-" + a[2][4:]
if not f and a[0] == "tell" and a[2:3] == ["dump_recovery_reservations"]: f = "res-" + a[1][4:]
try:
    s = open(f"{{fx}}/{{f}}.json").read()
    if f == "pools" and os.environ.get("FX_INF"): s = s.replace('"size"', '"read_balance": {{"score_acting": inf, "raw": -nan}}, "size"')
    sys.stdout.write(s)
except (OSError, TypeError):
    sys.exit(2)
"""

def run(*args, env=None, tty=False):
    """Only the fake ceph in PATH; our tier names unless env changes them.
    tty=True: stdout is a terminal (a pty), so the output has colors."""
    with tempfile.TemporaryDirectory() as d:
        with open(os.path.join(d, "ceph"), "w") as fh:
            fh.write(FAKE)
        os.chmod(os.path.join(d, "ceph"), 0o755)
        env = dict({"PATH": d, "CEPH_TIERS": "flash=ssd,disks=hdd", "COLUMNS": "200", "PYTHONPATH": os.path.join(HERE, "..", "src")}, **(env or {}))
        if tty:
            m, sl = os.openpty()
            r = subprocess.Popen([*CMD, *args], stdout=sl, stderr=subprocess.PIPE, text=True, env=env, start_new_session=True)
            os.close(sl)
            out = b""
            try:
                while chunk := os.read(m, 4096):     # a pty holds little: read while it runs
                    out += chunk
            except OSError:                          # the child closed its end
                pass
            return r.wait(), out.decode(), r.stderr.read()
        r = subprocess.run([*CMD, *args], capture_output=True, text=True, env=env, start_new_session=True)
        return r.returncode, r.stdout, r.stderr

failed = False
def check(name, ok, info=""):
    global failed
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else "\n" + info))
    failed |= not ok

CASES = {"default": [], "no-pgs": ["--no-pgs"], "pool-rep": ["--pool", "rep"], "usage-ge": ["--usage-ge", "85"],
         "host-ids": ["--host-ids", "1-2"], "sort-size": ["--sort", "size"], "no-settings": ["--no-settings"],
         "tier": ["--tier", "hdd_archive"]}
for name, args in CASES.items():
    rc, out, err = run(*args)
    want = open(os.path.join(FX, "expected", name + ".txt")).read()
    got = "".join(out.splitlines(keepends=True)[1:])      # without the first line (host and time)
    diff = "\n".join(f"  want: {w!r}\n  got:  {g!r}" for w, g in zip(want.splitlines(), got.splitlines()) if w != g)[:2000]
    check(f"same output as expected/{name}.txt: {' '.join(args)}", rc == 0 and got == want, diff or err)

# pg-osds-ec: the EC pool (2) takes 1.5 times its PG bytes on disk (more on osd.0-3: they receive PGs of it); no numbers
# for the replicated pool (1)
rc, out, err = run(env={"FX_DISK": "pg-osds-ec"})
size = lambda pg: {t[1:] for l in out.splitlines() if f" {pg} " in l for t in l.split() if t[0] in "+-" and t[-1] == "G"}
check("the size of a move is its size on disk (pg dump osds): EC 100G -> 150G, 60G -> 90.0G, replicated 90.0G stays",
      rc == 0 and size("2.1f") == {"150G"} and size("2.0") == {"90.0G"} and size("1.1d") == {"90.0G"}, out + err)

rc, out, err = run("--no-pgs", env={"FX_INF": "1"})
rc2, out2, _ = run("--no-pgs")
check("inf / -nan in osd pool ls detail (18.2.0-18.2.4): status starts, same output",
      rc == 0 and out.splitlines()[1:] == out2.splitlines()[1:], err)
rc, out, err = run("--no-pgs", env={"CEPH_TIERS": ""})
check("no CEPH_TIERS: TIER shows the device class", " hdd " in out and " ssd " in out and "disks" not in out)
rc, out, err = run("--tier", "hdd", "--no-pgs")
rc2, out2, _ = run("--tier", "disks", "--no-pgs")
check("--tier takes the device class or its CEPH_TIERS name", rc == 0 and out.splitlines()[1:] == out2.splitlines()[1:])
rc, out, err = run("--tier", "nvme")
check("--tier with no such device class: error that lists them", rc == 1 and "unknown --device-class nvme" in err
      and "disks, flash, hdd, hdd_archive, ssd" in err)
rc, out, err = run()
check("hint is speed set (it sets the mClock override), no mClock note for the mclock osd.5",
      "to start them: ceph-upmapper recovery-speed set --osds 3,5 --max-backfills 3 --apply" in out and "mClock on" not in out)
rc, out, err = run(env={"FX_TREE": "tree-lab"})
check("HOST: the start all host names share (lab-) is cut off",
      out.splitlines()[1:] == open(os.path.join(FX, "expected", "default.txt")).read().splitlines())
rc, out, err = run("--eta", "5")
check("--eta below 10 s is refused", rc == 1 and "--eta needs at least 10 seconds" in err)
rc, out, err = run("--bogus")
check("unknown option: message, help on stderr, exit 1", rc == 1 and err.startswith("Unknown option: --bogus") and "Usage:" in err)
rc, out, err = run("--pool", "nope")
check("unknown pool is an error", rc == 1 and "Error: unknown pool: nope" in err)
rc, out, err = run(env={"FX_PGLS": "pgls-peering"})     # 1.b peering, 1.1d waiting with stats from before the move
rows = [l for l in out.splitlines() if " 1.b " in l or " 1.1d " in l]
check("a peering PG shows peering at 0%, no waits; a waiting PG with 0 misplaced shows 0%, not 100%",
      len(rows) == 4 and all(" 0%" in l for l in rows) and sum("peering" in l and "waits" not in l for l in rows) == 2, out)
rc, out, err = run("--osds", "0,2,3,5", "--no-settings", env={"FX_PGLS": "pgls-two"})   # 1.b: [0,2,4] -> [3,5,4]
rows = sorted(l.split("1.b")[1].split()[:2] for l in out.splitlines() if " 1.b " in l)
check("replicated PG with two copies moving: one target per line, paired in number order (0->3, 2->5)",
      rows == [["←", "0"], ["←", "2"], ["→", "3"], ["→", "5"]], out)
rc, out, err = run("--osds", "126-128,7", "--no-settings")
check("--osds: an OSD that does not exist is an error (like the other commands)", rc != 0 and "unknown OSD: 7" in err, out + err)
rc, out, err = run("--osds", "x-osd1,x-osd2")
rc2, out2, _ = run("--host-ids", "1-2")
check("--osds with host names = --host-ids of the same hosts", rc == 0 and out.splitlines()[1:] == out2.splitlines()[1:], err)
rc, out, err = run("--osds", "nohost")
check("--osds: an unknown bucket is an error", rc != 0 and "unknown CRUSH bucket or OSD: nohost" in err, out + err)
rc, out, err = run("--device-class", "hdd_archive")
rc2, out2, _ = run("--tier", "hdd_archive")
check("--device-class is --tier", rc == 0 and out.splitlines()[1:] == out2.splitlines()[1:], err)

# narrow filters (--tier, --pool) keep only OSDs with a move; pick filters list the picked OSDs, idle ones too.
# df-bal: 31 disks (hdd) OSDs at 60..90 %USE (0-6 have moves), 5 flash (ssd) OSDs at 10..14 with no moves.
BAL = {"FX_DF": "df-bal"}
ids = lambda out: [int(l.split()[0]) for l in out.splitlines() if re.match(r"  [0-9]+ ", l)]
top = lambda out: out.split("\n\n")[0].splitlines()[1:]      # the BALANCE block (after the host and time line)
rc, out, err = run("--tier", "disks", "--no-pgs", env=BAL)
check("--tier: only OSDs with a move, and a dim line with how many are hidden (within the tier)",
      sorted(ids(out)) == list(range(7)) and "# 24 OSDs without moves not shown (--all)" in out, out)
rc, out, err = run("--tier", "disks", "--no-pgs", "--all", env=BAL)
check("--all with --tier: also the idle OSDs, no hidden line", len(ids(out)) == 31 and "not shown" not in out, out)
rc, out, err = run("--osds", "20,40", "--no-pgs", env={**BAL, "FX_TREE": "tree-bal"})
check("--osds is a pick filter: idle OSDs shown, no hidden line, no BALANCE",
      sorted(ids(out)) == [20, 40] and "not shown" not in out and "BALANCE" not in out, out)
rc, out, err = run("--usage-ge", "89", "--no-pgs", env=BAL)
check("--usage-ge is a pick filter: idle OSDs shown, no BALANCE", sorted(ids(out)) == [29, 30] and "BALANCE" not in out, out)
rc, out, err = run("--no-pgs", env=BAL)
check("no filter: only OSDs with a move; the hidden count is the whole cluster (24 + 5)",
      sorted(ids(out)) == list(range(7)) and "# 29 OSDs without moves not shown (--all)" in out, out)
rc, out, err = run("--no-pgs", "--all", "--host-ids", "1", env=BAL)
check("--all with a pick filter: still the picked OSDs only", ids(out) == [1, 0], out)

# BALANCE block
bal = top(run("--tier", "disks", "--no-pgs", env=BAL)[1])
now = next(l for l in bal if l.startswith("disks"))
bar = now[18:68]                       # the line starts after the tier name, count, and "now"
check("BALANCE line, values 60..90: ├ at the first column, ┤ at the last, ● in the middle",
      bar[0] == "├" and bar[49] == "┤" and bar[25] == "●" and bar[1] == "─" and bar[48] == "─", now)
check("BALANCE line: ═ is the middle half (67.5 to 82.5 = columns 12 to 37)",
      bar[11] == "─" and bar[12] == "═" and bar[37] == "═" and bar[38] == "─" and bar.count("═") == 25, now)
check("BALANCE numbers: min, max, spread with %, and the counts", "60.0% …  90.0%  spread 30.0%  ≥85%: 6  ≥90%: 1" in now, now)
check("BALANCE scale: one shared scale, labels every 5 with %", bal[1].split() == ["60%", "65%", "70%", "75%", "80%", "85%", "90%"], bal[2])
check("BALANCE: the after row, and the 3 fullest OSDs", any(l.startswith("            after ├") for l in bal)
      and bal[-1] == "fullest: osd.30 90.0%  osd.29 89.0%  osd.28 88.0%", "\n".join(bal))
rc, out, err = run("--no-pgs", env=BAL)
bal = top(out)
check("BALANCE without a filter: every tier, one scale (10..90), a tier with no move says (no moves)",
      sum(l.startswith(("disks", "flash")) for l in bal) == 2 and any(l.strip() == "after (no moves)" for l in bal)
      and bal[1].split()[0] == "10%" and bal[1].split()[-1] == "90%", "\n".join(bal))
rc, out, err = run("--no-pgs", "--tier", "flash", env=BAL)
check("BALANCE with --tier: only that tier", "disks" not in top(out)[1:4] and sum(l.startswith("flash") for l in top(out)) == 1, out)
rc, out, err = run("--pool", "rep", "--no-pgs", env=BAL)
check("BALANCE with --pool: the device classes of the pool, and a note that %USE is of the whole OSD",
      "of the whole OSD, not only this pool" in out and "disks" in top(out)[3] and "flash" not in out, out)
rc, out, err = run("--no-pgs", "--no-settings", "--tier", "disks", "--no-balance", env=BAL)
check("--no-balance: no BALANCE block", "BALANCE" not in out and "fullest:" not in out, out)
rc, out, err = run("--no-pgs", "--no-settings", env={"FX_PGLS": "pgls-two", "FX_DF": "df-bal", "FX_TREE": "tree"})
check("BALANCE is shown with --no-pgs", "BALANCE" in out and "fullest:" in out, out)
rc, out, err = run("--no-pgs", "--tier", "disks", env=dict(BAL, COLUMNS="90"))
check("narrow terminal: no line and no scale, the numbers stay",
      not any(ch in out for ch in "├┤●═") and "60.0% …  90.0%  spread 30.0%" in out and "60%  " not in out, out)
rc, out, err = run("--tier", "disks", "--no-pgs")
check("BALANCE of a tier with fewer than 5 OSDs: numbers only, no line", not any(ch in top(out)[0] + "".join(top(out)) for ch in "├┤●═")
      and "45.0% …  91.2%" in out, out)
rc, out, err = run("--no-pgs", env={"FX_DF": "df-wide"})
check("BALANCE scale too crowded for %: plain numbers every 10, %USE at the start",
      top(out)[1].split()[:3] == ["%USE", "0", "10"] and "%" not in top(out)[1].replace("%USE", ""), out)
rc, out, err = run("--no-pgs", "--tier", "disks", "--all", env=dict(BAL, COLUMNS="150"), tty=True)
check("colors: ═ cyan, 85 label yellow, 90 label red, ┤ red (>= 90), fullest OSD red",
      "\033[36m═\033[0m" in out and "\033[33m8\033[0m\033[33m5\033[0m" in out and "\033[31m9\033[0m\033[31m0\033[0m" in out
      and "\033[31m┤\033[0m" in out and "osd.30 \033[31m90.0%\033[0m" in out, repr(out[:900]))

# OSDs at CRUSH weight 0 (draining) are not counted; "after" is not below 0
W0 = {"FX_DF": "df-w0", "FX_TREE": "tree-bal"}
rc, out, err = run("--no-pgs", "--no-settings", env=W0)
bal = top(out)
check("weight 0 OSDs: not in the numbers, the scale or fullest; a short note on the row",
      "60.0% …  89.0%  spread 29.0%  ≥85%: 5  ≥90%: 0  (1 at weight 0 not counted)" in bal[2]
      and any(l.startswith("flash    4") and "(1 at weight 0 not counted)" in l for l in bal)
      and bal[-1] == "fullest: osd.29 89.0%  osd.28 88.0%  osd.27 87.0%", "\n".join(bal))
rc, out, err = run("--no-pgs", "--no-settings", env={"FX_DF": "df-neg"})
check("BALANCE after is never below 0 (the estimate of OSD 1 would be negative)", "after   0.0% …  92.0%" in out, out)

# --pool: the OSDs are those with the device class and CRUSH root of the pool's OSDs; "after" counts the moves of all pools
rc, out, err = run("--no-pgs", "--no-settings", "--pool", "rep", env={"FX_TREE": "tree-bal2", "FX_DF": "df-bal"})
check("--pool: only OSDs of the same device class and CRUSH root (20 disks, not the 11 in root 'other', not flash)",
      "disks   20  now" in out and "flash" not in out and top(out)[-1].startswith("fullest: osd.19 79.0%"), out)
after = lambda out: next(l for l in out.splitlines() if l.startswith("                  after") and "92.0%" in l)
check("--pool: BALANCE after has the moves of all pools, like without --pool",
      after(run("--no-pgs", "--no-settings", "--pool", "rep")[1]) == after(run("--no-pgs", "--no-settings")[1]))
rc, out, err = run("--no-pgs", "--no-settings", "--pool", "rep")
check("--pool: the hidden line says it is about this pool", "# 1 OSD without moves of this pool not shown (--all)" in out, out)

# terminal width: COLUMNS, else the real terminal, else 200
rc, out, err = run("--no-pgs", "--tier", "disks", env=dict(BAL, COLUMNS="80"))
check("COLUMNS=80 with a pipe: no line, the numbers stay", "├─" not in out and "60.0% …  90.0%" in out, out)
rc, out, err = run("--no-pgs", "--tier", "disks", env=dict(BAL, COLUMNS=""))
check("no COLUMNS and no terminal: width 200, the line is drawn", "├───" in out and "●" in out, out)

# the scale: labels never touch each other, also on a range of 100
rc, out, err = run("--no-pgs", "--no-settings", env={"FX_DF": "df-wide"})
lab = top(out)[1].split()
check("BALANCE scale of 0 to 100: plain numbers 0, 10 ... 100, none glued together",
      lab == ["%USE"] + [str(i) for i in range(0, 101, 10)], top(out)[1])

# --all asks no settings of idle OSDs; they show "-"
rc, out, err = run("--no-pgs", "--tier", "disks", "--all", env={"FX_DF": "df-bal", "FX_TREE": "tree-bal"})
rows = {int(l.split()[0]): l for l in out.splitlines() if re.match(r"  [0-9]+ ", l)}
check("--all: an idle OSD shows - for slots and settings (no question marks); an OSD with moves shows them",
      rows[20].rstrip().endswith("-") and "?" not in rows[20] and rows[0].rstrip().endswith("3/0.1"), out)
sys.exit(1 if failed else 0)
