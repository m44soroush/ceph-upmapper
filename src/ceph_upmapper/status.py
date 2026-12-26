# Shows the PGs that are moving (backfill, recovery, or remapped and waiting), one line per
# OSD with what it sends and receives, fullest first, and its moving PGs under it with
# how much of each is done. Read-only.
#
# Incoming = the OSD is in the PG's up set but not in its acting set (a target).
# Outgoing = the OSD is in the acting set but not in the up set (a source).
# Sizes are what the OSD really gains or frees: on EC pools one chunk (PG bytes / k), times the pool's
# on-disk / logical ratio from "pg dump osds" (allocation units, stripe padding, compression).
# DONE of a backfilling PG = the target's real position, from its last_backfill in "pg query":
#   backfill copies objects in the order of their (bit-reversed) hash, so the hash of the last
#   copied object shows how far it is. Ceph's own object count (primary - target) can be wrong:
#   a target that comes back with an old partial copy keeps an old count and shows 100% early.
#   Other moving PGs (log recovery, waiting) use 1 - (misplaced + degraded) / objects from the PG stats,
#   minus the copies nobody rebuilds (no OSD for them in the up set).
# LEFT (--eta) = what is left / speed, measured over a short wait (two queries).
import math, os, re, socket, subprocess, sys, time
from concurrent.futures import ThreadPoolExecutor
from itertools import zip_longest
from . import NAME
from .common import ALIAS, NONE, loads, on_disk, resolve

HELP = """Usage: {0} [filters] [--all] [--sort use|size|after] [--no-pgs] [--no-balance] [--eta [SEC]] [--no-settings] [--no-color]

Shows the PG moves of each OSD: in and out, how far they are, and why a PG waits. Read-only.

Examples:
  {0} --usage-ge 90
  {0} --osds 142,147 --eta
  {0} --host-ids 18-20 --no-pgs
  {0} --device-class ssd --usage-le 20 --no-pgs
  {0} --pool default.rgw.buckets.data --device-class hdd

Filters (combine them). Narrow filters make the list smaller: only OSDs that have a move.
  --device-class C  a CRUSH device class (hdd, ssd ...) or a name from CEPH_TIERS; also --tier
  --pool POOL       only the moves of this pool (name or id)
Pick filters show the OSDs they pick, also without a move (and no BALANCE block):
  --osds OSDS       OSD ids, ranges (142,147 or 126-135), CRUSH bucket names (node19,rack2 ...)
  --host-ids IDS    host numbers, the last number in the host name (18,19 or 18-20)
  --usage-ge PCT    %USE >= PCT
  --usage-le PCT    %USE <= PCT (finds empty new disks; skips out OSDs)
  --usage PCT       %USE from PCT to below PCT+1 (90 = 90.0 to 90.9)
  --all             show also the OSDs without a move, with any filter (idle OSDs show no settings)

Output:
  --sort KEY        use (default), size (data moving) or after: biggest first
  --no-pgs          only the OSD lines
  --no-balance      hide the BALANCE block (%USE spread of all OSDs of each device class, now and after the moves)
  --eta [SEC]       add LEFT, the time to finish: measures the speed over SEC seconds (default 60)
  --no-settings     hide SLOTS and ACTIVE/SLEEP and the waits (faster: it asks no OSD)
  --no-color        no colors (also when not a terminal, or NO_COLOR is set)
  -h, --help        this help

Columns:
  USE% → AFTER       %USE now and when its moves finish (old PGs still being deleted are not counted)
  PGS (PRI) → AFTER  PGs on the OSD (the PGS of ceph osd df) and how many it is primary of, now and after
  -OUT / +IN         data it frees / gains (EC: one chunk per PG); run/wait = PGs copying / waiting
  DONE, LEFT         how far the copy is (the target's last_backfill); LEFT only with --eta, "?" = unknown
  SLOTS              backfill slots used/max as primary (pri) and as target (tgt), "+2" = 2 PGs queued;
                     red = full. A PG starts when its primary and each target give it a slot.
  ACTIVE/SLEEP       recovery max active / sleep the OSD really uses; they matter on the primary only
                     ("mclock" = the mClock scheduler ignores them)
PG lines: "waits: target 188 3/3 +5" = the slot queue it waits in; "waits: ?" = in no queue now.
"peering" = not active yet, right after a CRUSH or upmap change. A replicated PG with two copies moving shows
one target per line (paired in number order: Ceph does not say which copy replaces which).
BALANCE: ├ lowest, ┤ highest, ═ the middle half of the OSDs, ● the middle OSD. Needs a wide terminal for the line.
HOST drops the start that all host names share. %USE: red >= 90, yellow >= 85.
CEPH_TIERS="fast=ssd,big=hdd": --device-class fast is ssd, and CLASS shows fast.
"""
TIER = {v: k for k, v in ALIAS.items()}      # device class -> the name shown
STATUS_TTY = sys.stderr.isatty()
NARROW = ("tier", "pool")    # filters that only make the list smaller
PICK = ("osds", "host_ids", "ge", "le", "lt")   # filters that list the OSDs they pick, idle ones too


def status(msg=""):      # one status line on stderr that each step overwrites (silent when piped)
    if STATUS_TTY:
        sys.stderr.write(f"\r\033[K{msg}")
        sys.stderr.flush()


def die(msg):
    status()
    sys.stderr.write(f"Error: {msg}\n")
    sys.exit(1)


def ceph(*args, timeout=120):
    """JSON of a ceph call, or None when it fails. Mon/mgr calls give up after 120 s (a down mgr
    makes ceph wait forever), calls to one OSD after 30 s (a stuck OSD can hang)."""
    try:
        r = subprocess.run(["ceph", *args, "-f", "json"], capture_output=True, text=True, timeout=timeout)
        return loads(r.stdout) if r.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return None


def parallel(fn, items):  # 16 at a time, like xargs -P 16
    with ThreadPoolExecutor(16) as ex:
        return [r for r in ex.map(fn, items) if r is not None]


def c_round(x):           # round half away from zero, like jq and C
    f = math.floor(x)
    return f + 1 if x - f >= 0.5 else f


def quant(v, f):          # quantile f (0-1) of a sorted list, between the two nearest values
    i = (len(v) - 1) * f
    return v[int(i)] + (v[min(int(i) + 1, len(v) - 1)] - v[int(i)]) * (i - int(i))


def r1(u):                # %USE as shown (one decimal)
    return c_round(u * 10) / 10


def term_width():         # COLUMNS, else the real terminal (also when stdout is piped), else 200
    try:
        return int(os.environ["COLUMNS"])
    except (KeyError, ValueError):
        pass
    for fd in (sys.stderr.fileno, lambda: os.open("/dev/tty", os.O_RDONLY)):
        try:
            return os.get_terminal_size(fd()).columns or 200
        except (OSError, ValueError):
            pass
    return 200


def jnum(x):              # a number written the way jq writes it (1, 0.4)
    return str(int(x)) if x == int(x) else repr(x)


def stats(pgs):
    return pgs if isinstance(pgs, list) else (pgs or {}).get("pg_stats") or []


def expand(ids):          # "126-128,130" -> "126,127,128,130"
    out = []
    for r in ids.split(",") if ids else []:
        a, _, b = r.partition("-")
        out += [str(i) for i in range(int(a), int(b or a) + 1)]
    return ",".join(out)


def parse(argv):
    o = dict(osds="", host_ids="", tier="", pool="", ge="", le="", lt="", sort="use",
             pglist="all", eta=0, settings=1, color=1, all=0, balance=1)
    prog = f"{NAME} recovery-status"
    def need(i):
        if i + 1 >= len(argv) or not argv[i + 1] or argv[i + 1].startswith("--"):
            die(f"{argv[i]} needs a value")
        return argv[i + 1]
    keys = {"--osds": "osds", "--host-ids": "host_ids", "--tier": "tier", "--device-class": "tier",
            "--pool": "pool", "--usage-ge": "ge", "--usage-le": "le", "--sort": "sort"}
    i = 0
    while i < len(argv):
        a = argv[i]
        if a in keys:
            o[keys[a]] = need(i); i += 2
        elif a == "--usage":
            v = need(i)
            if not re.fullmatch(r"[0-9]+", v):
                die("--usage needs a whole number")
            o["ge"], o["lt"] = v, str(int(v) + 1); i += 2
        elif a == "--no-pgs":
            o["pglist"] = "none"; i += 1
        elif a == "--all":
            o["all"] = 1; i += 1
        elif a == "--no-balance":
            o["balance"] = 0; i += 1
        elif a == "--eta":
            o["eta"] = 60; i += 1
            if i < len(argv) and re.fullmatch(r"[0-9]+", argv[i]):
                o["eta"] = int(argv[i]); i += 1
        elif a == "--no-settings":
            o["settings"] = 0; i += 1
        elif a == "--show-settings":   # the default now; kept so old commands still work
            o["settings"] = 1; i += 1
        elif a == "--no-color":
            o["color"] = 0; i += 1
        elif a in ("-h", "--help"):
            sys.stdout.write(HELP.format(prog)); sys.exit(0)
        else:
            sys.stderr.write(f"Unknown option: {a}\n" + HELP.format(prog)); sys.exit(1)
    rng = r"[0-9]+(-[0-9]+)?(,[0-9]+(-[0-9]+)?)*"
    if o["host_ids"] and not re.fullmatch(rng, o["host_ids"]):
        die("--host-ids must look like 18,19 or 18-20")
    o["host_ids"] = expand(o["host_ids"])
    for v in (o["ge"], o["le"]):
        if v and not re.fullmatch(r"[0-9]+(\.[0-9]+)?", v):
            die("--usage-ge / --usage-le need a number")
    if not (o["eta"] == 0 or o["eta"] >= 10):
        die("--eta needs at least 10 seconds (PG stats are updated every few seconds)")
    if o["sort"] not in ("use", "size", "after"):
        die("--sort must be use, size or after")
    if not (sys.stdout.isatty() and not os.environ.get("NO_COLOR")):
        o["color"] = 0
    return o


def query_pgs(pgs):
    """last_backfill of the targets of every copying or waiting PG (a waiting one may have a partial copy):
    {pgid: {t: time, lb: {"177(0)": hash}}} (MIN = "0"). Read-only, 16 queries at a time."""
    todo = [p["pgid"] for p in stats(pgs) if p["up"] != p["acting"] and "backfill" in p["state"]
            and not re.search("toofull|stale", p["state"])]
    status(f"querying {len(todo)} moving PGs for their progress ...")
    def one(pg):
        t = int(time.time())
        q = ceph("pg", pg, "query", timeout=30)
        if not isinstance(q, dict):
            return None
        lb = {}
        for i in q.get("peer_info") or []:
            v = i.get("last_backfill")
            if v != "MAX":       # MIN = nothing copied yet; a value without a hash is skipped, as jq does
                lb[i.get("peer")] = "0" if v == "MIN" else (v.split(":")[1] if isinstance(v, str) and ":" in v else None)
        return pg, {"t": t, "lb": lb}
    return dict(parallel(one, todo))


def report(o, df, tree, pgs, pgs0, k, pools, q0, q, pool_id, ratio):
    """Rows in print order: an ("osd", ...) row, then its ("pg", ...) rows; the %USE of every OSD for the
    BALANCE block (None when it is not shown); and how many OSDs without a move are hidden."""
    pgnum = {str(p["pool_id"]): p["pg_num"] for p in pools}
    psize = {str(p["pool_id"]): p["size"] for p in pools}
    eta = o["eta"]

    def left(p):   # objects not yet in place, minus the copies nobody rebuilds (no OSD in up)
        pl, s = p["pgid"].split(".")[0], p.get("stat_sum") or {}
        miss = p["up"].count(NONE) if pl in k else max(psize.get(pl, len(p["up"])) - len(p["up"]), 0)
        return max(s.get("num_objects_misplaced", 0) + s.get("num_objects_degraded", 0) - s.get("num_objects", 0) * miss, 0)

    def pos(pgid, h):
        # position (0-1) of a last_backfill hash in its PG: the PG fixes the first nb bits of the
        # bit-reversed hash (nb from pg_num, one bit less for some PGs when pg_num is not a power of 2),
        # the other bits grow from 0 to the end while the backfill goes through the PG
        n, ps = pgnum.get(pgid.split(".")[0], 1), int(pgid.split(".")[1], 16)
        b = next(i for i in range(33) if 2 ** i >= n)
        nb = b - 1 if b > 0 and ps < 2 ** (b - 1) and ps + 2 ** (b - 1) >= n else b
        m = 2 ** (32 - nb)
        return (int(h, 16) % m) / m

    hostof = {str(c): n["name"] for n in tree["nodes"] if n["type"] == "host" for c in n.get("children", [])}
    hosts = sorted({n["name"] for n in tree["nodes"] if n["type"] == "host"})
    pre = os.path.commonprefix(hosts) if len(hosts) > 1 else ""
    pre = pre[:pre.rfind("-") + 1]           # the start all host names share, cut at a "-"
    left0 = {p["pgid"]: left(p) for p in stats(pgs0)}
    pri, pri_move = {}, {}    # primary PGs per OSD now, and the change from the listed moves
    for p in stats(pgs):
        pri[p["acting_primary"]] = pri.get(p["acting_primary"], 0) + 1
    by_osd = {}
    for p in stats(pgs):
        if p["up"] == p["acting"]:
            continue
        pl, s, up, act = p["pgid"].split(".")[0], p.get("stat_sum") or {}, p["up"], p["acting"]
        if p["up_primary"] != p["acting_primary"] and (not pool_id or pl == pool_id):
            pri_move[p["acting_primary"]] = pri_move.get(p["acting_primary"], 0) - 1
            pri_move[p["up_primary"]] = pri_move.get(p["up_primary"], 0) + 1
        nbytes = (s.get("num_bytes", 0) * ratio.get(int(pl), 1) + s.get("num_omap_bytes", 0)) / k.get(pl, 1)   # like upmap
        st = "stale" if "stale" in p["state"] else "toofull" if "toofull" in p["state"] \
            else "run" if re.search("backfilling|recovering", p["state"]) \
            else "wait" if re.search(r"(^|\+)active(\+|$)", p["state"]) else "peer"
        ec = pl in k
        slots = [i for i in range(min(len(up), len(act))) if up[i] != act[i]] if ec else []
        nmove = max(sum(up[i] != NONE for i in slots) if ec else len([x for x in up if x not in act]), 1)
        lp = left(p)
        # 0 objects left on a PG that does not copy = stats from before the move (peering or just remapped)
        done = 0 if st == "stale" or st != "run" and lp == 0 \
            else max(0, 1 - lp / (s.get("num_objects", 0) * nmove)) if s.get("num_objects", 0) > 0 else 1
        # seconds left = remaining objects / objects copied per second during the wait; only copying PGs get
        # a time (a waiting PG can lose a few objects to client deletes, which would look like a slow copy);
        # left == 0 while still copying: -2 = "at least" (shown as the slowest other PG + "+")
        rate = (left0.get(p["pgid"], lp) - lp) / max(eta, 1)
        secs = None if eta == 0 or st != "run" else -2 if lp == 0 else lp / rate if rate > 0 else None
        # a degraded slot has no source (acting = NONE): it is rebuilt from the other chunks;
        # keys = the target peers in "pg query" ("177(0)" on EC, "177" on replicated)
        if ec:
            moves = []
            for i in slots:
                key = f"{up[i]}({i})"
                moves += [dict(osd=up[i], dir="in", peer=[act[i]], keys=[key]),
                          dict(osd=act[i], dir="out", peer=[up[i]], keys=[key])]
        else:
            # Ceph does not say which new copy replaces which old one (the primary sends to all new ones):
            # pair them in number order, like upmap, so each line shows one OSD
            moves = []
            for a, b in zip_longest(sorted(set(act) - set(up)), sorted(set(up) - set(act)), fillvalue=NONE):
                moves += [dict(osd=b, dir="in", peer=[a], keys=[str(b)]), dict(osd=a, dir="out", peer=[b], keys=[str(b)])]
        for m in moves:
            m["peer"] = [x for x in m["peer"] if x != NONE]
            if m["osd"] == NONE or m["dir"] == "out" and not m["peer"]:   # a source with no target frees nothing
                continue
            # real position of the target(s) now (f) and before the wait (f0)
            f = [pos(p["pgid"], h) for key in m["keys"] if (h := q.get(p["pgid"], {}).get("lb", {}).get(key)) is not None]
            f0 = [pos(p["pgid"], h) for key in m["keys"] if (h := q0.get(p["pgid"], {}).get("lb", {}).get(key)) is not None]
            if not f:
                d, sec = done, secs
            else:
                d = sum(f) / len(f)
                sec = None
                if eta != 0 and len(f0) == len(f):
                    df_ = d - sum(f0) / len(f0)
                    sec = (1 - d) * (q[p["pgid"]]["t"] - q0[p["pgid"]]["t"]) / df_ if df_ > 0 else None
            by_osd.setdefault(m["osd"], []).append(dict(dir=m["dir"], peer=m["peer"], done=d, secs=sec, st=st,
                                                        bytes=nbytes, pg=p["pgid"], primary=p["acting_primary"], pool=pl))
    idlist = o["osds"]                     # a set from resolve(), or ""
    hostidlist = [int(x) for x in o["host_ids"].split(",") if x]
    pick = any(o[x] for x in PICK)
    # kb_used of a target already holds the copied part of its incoming PGs
    after_of = lambda n, ms: (n["kb_used"] * 1024 - sum(x["bytes"] for x in ms if x["dir"] == "out")
                              + sum(x["bytes"] * (1 - x["done"]) for x in ms if x["dir"] == "in")) / (n["kb"] * 1024) * 100 if n["kb"] > 0 else 0
    want_bal = o["balance"] and not pick
    out, bal, hidden = [], [], 0
    if want_bal or pool_id:
        dcls = {n["id"]: n.get("device_class") or "" for n in df["nodes"]}
        parent = {c: n["id"] for n in tree["nodes"] for c in n.get("children", [])}
        def root(i):                         # the CRUSH root (top bucket) of an OSD
            while i in parent:
                i = parent[i]
            return i
        # the pool's OSDs: same device class and CRUSH root as the OSDs in the up sets of its PGs
        pset = {(dcls.get(x), root(x)) for p in stats(pgs) if pool_id and p["pgid"].split(".")[0] == pool_id for x in p["up"]}
    for n in df["nodes"]:
        ma = by_osd.get(n["id"], [])                                       # all moves of the OSD
        m = [x for x in ma if not pool_id or x["pool"] == pool_id]         # the moves in the list
        b = lambda d: sum(x["bytes"] for x in m if x["dir"] == d)
        size = n["kb"] * 1024
        after = after_of(n, m)
        inpool = not pool_id or (dcls[n["id"]], root(n["id"])) in pset
        if want_bal and size > 0 and (not o["tier"] or dcls[n["id"]] == ALIAS.get(o["tier"], o["tier"])) and inpool:
            bal.append(dict(id=n["id"], cls=dcls[n["id"]], use=n["utilization"], after=max(after_of(n, ma), 0), moved=bool(ma),
                            zero=n.get("crush_weight", 1) == 0))     # zero = being drained, not counted
        h = hostof.get(str(n["id"]), "")
        hn = re.search(r"([0-9]+)[^0-9]*$", h)
        if (idlist and n["id"] not in idlist) \
                or (hostidlist and not (hn and int(hn[1]) in hostidlist)) \
                or (o["tier"] and n.get("device_class") != ALIAS.get(o["tier"], o["tier"])) \
                or (o["ge"] and not r1(n["utilization"]) >= float(o["ge"])) \
                or (o["le"] and not (n["kb"] > 0 and r1(n["utilization"]) <= float(o["le"]))) \
                or (o["lt"] and not (n["kb"] > 0 and r1(n["utilization"]) < float(o["lt"]))):
            continue
        if not (pick or o["all"] or m):
            hidden += inpool                         # OSDs without a move that the list leaves out
            continue
        cnt = lambda d, s: sum(1 for x in m if x["dir"] == d and (x["st"] == s or s == "wait" and x["st"] in ("stale", "peer")))
        # the OSD is done when its slowest PG is done; unknown while a PG waits;
        # "at least" (shown as value + "+") when a PG has secs -2
        secs = (max([x["secs"] for x in m if x["secs"] >= 0], default=0)
                if m and all(x["secs"] is not None for x in m) else None)
        name = hostof.get(str(n["id"]), "?")
        flags = (["down"] if (n.get("status") or "up") != "up" else []) + (["out"] if n.get("reweight") == 0 else [])
        tb = sum(x["bytes"] for x in m)
        done = (sum(x["bytes"] * x["done"] for x in m) / tb if tb else sum(x["done"] for x in m) / len(m)) if m else -1
        out.append(dict(
            use=n["utilization"], moving=b("out") + b("in"),
            pgs=n.get("pgs", 0), pgs_after=n.get("pgs", 0) - sum(x["dir"] == "out" for x in m) + sum(x["dir"] == "in" for x in m),
            pri=pri.get(n["id"], 0), pri_after=pri.get(n["id"], 0) + pri_move.get(n["id"], 0),
            after=after,
            row=dict(id=n["id"], nm=len(m), host=(name[len(pre):] or name) + (f" ({','.join(flags)})" if flags else ""),
                     tier=TIER.get(n.get("device_class"), n.get("device_class") or ""), size=size,
                     ob=b("out"), orun=cnt("out", "run"), owait=cnt("out", "wait"), otf=cnt("out", "toofull"),
                     ib=b("in"), irun=cnt("in", "run"), iwait=cnt("in", "wait"), itf=cnt("in", "toofull"),
                     done=done, secs=-1 if secs is None else secs, atleast=any(x["secs"] == -2 for x in m)),
            m=m))
    key = {"after": "after", "size": "moving"}.get(o["sort"], "use")
    rows = []
    for x in sorted(out, key=lambda x: -x[key]):
        rows.append(("osd", dict(x["row"], use=x["use"], after=x["after"], pgs=x["pgs"], pgs_after=x["pgs_after"],
                                 pri=x["pri"], pri_after=x["pri_after"])))
        if o["pglist"] == "all":
            for m in sorted(x["m"], key=lambda m: -m["done"]):
                rows.append(("pg", dict(pg=m["pg"], dir=m["dir"], st=m["st"], bytes=m["bytes"], done=m["done"] * 100,
                                        peer=",".join(map(str, m["peer"])) or "rebuild", primary=m["primary"],
                                        secs=-1 if m["secs"] is None else m["secs"])))
    return rows, bal if o["balance"] and not pick else None, hidden


def counts(pgs):
    """PGs not listed per OSD (whole cluster): recovering in place, degraded with no new OSD, not active, stale"""
    rec = deg = inact = stale = 0
    for p in stats(pgs):
        s = p["state"]
        st, act = "stale" in s, bool(re.search(r"(^|\+)active(\+|$)", s))
        same = p["up"] == p["acting"]
        rec += same and act and not st and "recover" in s
        deg += same and act and not st and "recover" not in s and bool(re.search("degraded|undersized", s))
        inact += not act and not st
        stale += st
    return rec, deg, inact, stale


def rotational(meta):     # {osd id: (rotational, journal_rotational)} as strings, from ceph osd metadata
    rot = {}
    for x in meta:
        rot.setdefault(x.get("id"), tuple("null" if x.get(k) is None else str(x.get(k)) for k in ("rotational", "journal_rotational")))
    return rot


def effective(c, rot):
    """Recovery max active and sleep the OSD really uses, as strings, picked the way Ceph does:
    osd_recovery_sleep / osd_recovery_max_active when not 0, otherwise the _ssd/_hybrid/_hdd value;
    ("mclock", "mclock") when mClock ignores them. c = {option: value} of config show-with-defaults,
    rot = (rotational, journal_rotational) of the OSD."""
    v = lambda n: c_round(float(c.get(n) or "0") * 1000) / 1000
    r, j = rot
    if (c.get("osd_op_queue") or "mclock_scheduler") == "mclock_scheduler" \
            and (c.get("osd_mclock_override_recovery_settings") or "false") != "true":
        return "mclock", "mclock"
    act = v("osd_recovery_max_active") if v("osd_recovery_max_active") > 0 else \
        v("osd_recovery_max_active_hdd") if r == "1" else v("osd_recovery_max_active_ssd")
    slp = v("osd_recovery_sleep") if v("osd_recovery_sleep") > 0 else \
        v("osd_recovery_sleep_ssd") if r == "0" and j == "0" else \
        v("osd_recovery_sleep_hybrid") if r == "1" and j == "0" else v("osd_recovery_sleep_hdd")
    return jnum(act), jnum(slp)


def settings_and_slots(rows, skip_idle):
    """Effective speed settings (they matter on the PG primary, see effective) and the slots in use,
    their max and the PGs queued for one, from each OSD itself."""
    ids = set()
    for kind, r in rows:     # OSD lines, PG primaries, and the targets of waiting PGs (for the "waits:" reason)
        if kind == "osd":
            if r["nm"] or not skip_idle:
                ids.add(r["id"])
        elif r["st"] != "stale":
            ids.add(r["primary"])
            if r["st"] == "wait" and r["dir"] == "out":
                ids |= {int(t) for t in r["peer"].split(",") if t.isdigit()}
    ids = sorted(ids)
    rot = rotational(ceph("osd", "metadata") or [])
    status(f"reading settings and slots of {len(ids)} OSDs ...")

    def one_setting(o):      # show-with-defaults lists every option (plain "config show" skips the defaults)
        if o not in rot:
            return None
        cfg = ceph("config", "show-with-defaults", f"osd.{o}", timeout=30)
        if not isinstance(cfg, list):
            return None
        return str(o), effective({x.get("name"): x.get("value") for x in cfg}, rot[o])

    def one_slot(o):         # local = as primary, remote = as target
        d = ceph("tell", f"osd.{o}", "dump_recovery_reservations", timeout=30)
        if not isinstance(d, dict):
            return None
        def side(x):
            x = x or {}
            queued = ",".join(re.sub(r"s[0-9]+$", "", i.get("item", "")) for qq in x.get("queues") or []
                              for i in qq.get("items") or [])
            mx = x.get("max_allowed")
            return len(x.get("in_progress") or []), queued, "?" if mx is None or mx is False else jnum(mx)
        lo, re_ = side(d.get("local_reservations")), side(d.get("remote_reservations"))
        return str(o), dict(loc=str(lo[0]), rem=str(re_[0]), lq=lo[1], rq=re_[1], lmax=lo[2], rmax=re_[2])

    with ThreadPoolExecutor(2) as ex:   # both at the same time, so one stuck OSD costs 30s, not 60s
        a, b = ex.submit(parallel, one_setting, ids), ex.submit(parallel, one_slot, ids)
        return dict(a.result()), dict(b.result())


def show(o, rows, cnts, sets_, slots, filtered, bal, hidden):
    color, eta, settings = o["color"], o["eta"], o["settings"]
    c = lambda code, s: f"\033[{code}m{s}\033[0m" if color and code else s
    pl = lambda n, w: f"{n} {w}" + ("" if n == 1 else "s")

    def human(b):            # 1000-1023G shows as 1.0T, not 1009G
        u, i = "BKMGTP", 0
        while b >= 1000 and i < 5:
            b /= 1024; i += 1
        return f"{int(b)}{u[i]}" if b >= 100 or i == 0 else f"{b:.1f}{u[i]}"

    def hot(p):              # color of a %USE: red >= 90, yellow >= 85 (as shown, one decimal)
        return "31" if float(f"{p:.1f}") >= 90 else "33" if float(f"{p:.1f}") >= 85 else ""

    def pct(p, w=5, end=""):  # padded first and colored after, so colors never move columns
        return c(hot(p), f"{p:{w}.1f}{end}")

    def balance():
        W = 50                                 # width of the line
        tname = lambda x: TIER.get(x["cls"], x["cls"]) or "-"
        full = [x for x in bal if not x["zero"]]      # OSDs at CRUSH weight 0 are being drained: not counted
        names = sorted({tname(x) for x in full})
        if not names:
            return []
        nw = max(len(t) for t in names)
        num = lambda v: f"{min(v):5.1f}% … {max(v):5.1f}%  spread {max(v) - min(v):4.1f}%" + "".join(
            f"  ≥{t}%: {sum(float(f'{u:.1f}') >= t for u in v)}" for t in (85, 90))
        rws = []                               # (head, label, sorted %USE or None, note)
        for t in names:
            xs = [x for x in full if tname(x) == t]
            z = sum(tname(x) == t for x in bal) - len(xs)
            head = f"{t:<{nw}} {len(xs):>4}  "
            rws += [(head, "now", sorted(r1(x["use"]) for x in xs), f"  ({z} at weight 0 not counted)" if z else ""),
                    (" " * len(head), "after", sorted(r1(x["after"]) for x in xs) if any(x["moved"] for x in xs) else None, "")]
        ind = nw + 7 + 6
        legend = "├─── all OSDs, emptiest to fullest ───┤   ═══ half of the OSDs are here   ● the middle OSD"
        drawn = [v for _, _, v, _ in rws if v and len(v) >= 5]
        if drawn:
            lo, hi = math.floor(min(v[0] for v in drawn) / 5) * 5, math.ceil(max(v[-1] for v in drawn) / 5) * 5
            hi = max(hi, lo + 5)
        need = max([ind + W + 2 + len(num(v)) + len(nt) for _, _, v, nt in rws if v] + [len(legend) + 16])
        draw = bool(drawn) and term_width() >= need
        lines = ["BALANCE  %USE of the whole OSD, not only this pool" if o["pool"] else "BALANCE  %USE"
                 + (f"   {c('2', legend)}" if draw else "")]
        if o["pool"] and draw:
            lines.append(" " * 9 + c("2", legend))
        x = lambda u: c_round((u - lo) / (hi - lo) * (W - 1))
        if draw:
            for pc in ("%", ""):       # the smallest step that leaves a space between labels; "%" only up to step 10
                step = next((st for st in (5, 10, 20, 25, 50) if st * (W - 1) / (hi - lo) >= len(str(hi)) + len(pc) + 1), hi - lo)
                if step <= 10:
                    break
            lab = [" "] * (W + 4)
            for t in range(lo, hi + 1, step):
                i = max(0, x(t) - 1)
                if "".join(lab[max(i - 1, 0):i + len(f"{t}{pc}")]).strip():     # never write over another label
                    continue
                for k, ch in enumerate(f"{t}{pc}"):
                    lab[i + k] = c({85: "33", 90: "31"}.get(t, ""), ch)
            lines.append(f"{'' if pc else '%USE':<{ind}}" + "".join(lab).rstrip())
        for head, label, v, note in rws:
            if v is None:
                lines.append(f"{head}{label} (no moves)")
                continue
            bar = ""
            if draw:
                bar = " " * W
                if len(v) >= 5:
                    a, b1, mid, b2, z = (x(quant(v, f)) for f in (0, .25, .5, .75, 1))
                    cells = [" "] * W
                    cells[a:z + 1] = ["─"] * (z - a + 1)
                    cells[b1:b2 + 1] = [c("36", "═")] * (b2 - b1 + 1)
                    cells[a], cells[z], cells[mid] = c(hot(v[0]), "├"), c(hot(v[-1]), "┤"), "●"
                    bar = "".join(cells)
                bar += "  "
            lines.append(f"{head}{label:<6}{bar}{num(v)}{note}")
        top = sorted(full, key=lambda x: -x["use"])[:3]
        lines.append("fullest: " + "  ".join(f"osd.{x['id']} {pct(x['use'], 0, '%')}" for x in top))
        return lines + [""]

    def bar(f):
        n = int(f * 10 + 0.5)
        s = "".join("#" if i <= n else "." for i in range(1, 11))
        return "[" + c("32", s[:max(n, 0)]) + s[max(n, 0):] + "]"

    def moves(b, r, w, t, col):
        if col == "31" and not anyout or col == "32" and not anyin:
            return ""
        if r + w + t == 0:
            return f"{'-':<24} "
        s = f"{(('-' if col == '31' else '+') + human(b)):>6} {r}/{w}" + (f" +{t} toofull" if t else "")
        s = f"{s:<24} "
        s = re.sub(r"^ *[-+][0-9.]+[BKMGTP]", lambda x: c(col, x[0]), s, count=1)
        return re.sub(r"\+[0-9]+ toofull", lambda x: c("31", x[0]), s, count=1) if t else s

    def left(s, plus=False):
        if not eta:
            return ""
        if s < 0:
            return f"  {'?':>6}"
        t = "<1m" if s < 60 else f"{int(s / 60)}m" if s < 3600 else f"{s / 3600:.1f}h" if s < 172800 else f"{s / 86400:.1f}d"
        return f"  {t + ('+' if plus else ''):>6}"

    # SLOTS "pri used/max +queued  tgt used/max +queued" (max from the OSD; red on OSD lines when full), then
    # ACTIVE/SLEEP. A PG line (pg) shows only the "pri" side of its primary, or "self" when its primary is the OSD above.
    def stext(name, used, mx, queued):
        return f"{name} {int(float(used or 0))}/{mx}" + (f" +{len(queued.split(','))}" if queued else "")

    sw = max([9] + [len(stext("pri", x[u], x[m], x[q])) + 2 for x in slots.values()
                    for u, m, q in (("loc", "lmax", "lq"), ("rem", "rmax", "rq"))])   # 2 spaces after the longest

    def side(name, used, mx, queued, pg):
        s = f"{stext(name, used, mx, queued):<{sw}}"
        return c("31", s) if not pg and re.fullmatch(r"[0-9]+", mx) and float(used or 0) >= float(mx) else s

    def sets(osd, pg=False):
        if not settings:
            return ""
        if osd in ("self", "-"):      # "-" = an idle OSD listed with --all (not asked)
            return f"   {osd:<{2 * sw + 1}}" + (" -" if osd == "-" else "")
        sl = slots.get(osd)
        mid = (side("pri", sl["loc"], sl["lmax"], sl["lq"], pg) + " "
               + (f"{'':<{sw}}" if pg else side("tgt", sl["rem"], sl["rmax"], sl["rq"], False))) if sl else f"{'?':<{2 * sw + 1}}"
        st = sets_.get(osd)
        return "   " + mid + " " + ("?" if not st else "mclock" if st[0] == "mclock" else f"{st[0]}/{st[1]}")

    inq = lambda lst, pg: f",{pg}," in f",{lst},"
    wq = {}

    def why(pg, p, tg):      # it is in the slot queue of its primary or of a target (noted in wq for the summary)
        if not settings:
            return ""
        sp = slots.get(p, {})
        if inq(sp.get("lq", ""), pg):
            wq[pg] = p
            return "   " + c("33", "waits: " + stext(f"primary {p}", sp.get("loc"), sp.get("lmax", ""), sp.get("lq")))
        for t in tg.split(","):
            stt = slots.get(t, {})
            if inq(stt.get("rq", ""), pg):
                wq[pg] = t
                return "   " + c("33", "waits: " + stext(f"target {t}", stt.get("rem"), stt.get("rmax", ""), stt.get("rq")))
        return "   waits: ?"

    # column widths of HOST, CLASS and PGS (PRI) -> AFTER from all rows
    hw = tw = 0
    pw = aw = 9
    anyout = anyin = False
    ptxt = lambda n, p: f"{n} ({p})"
    for kind, r in rows:
        if kind == "osd":
            hw, tw = max(hw, len(r["host"])), max(tw, len(r["tier"]))
            pw, aw = max(pw, len(ptxt(r["pgs"], r["pri"]))), max(aw, len(ptxt(r["pgs_after"], r["pri_after"])))
            anyout |= r["orun"] + r["owait"] + r["otf"] > 0
            anyin |= r["irun"] + r["iwait"] + r["itf"] > 0
        else:
            hw, tw = max(hw, len(r["pg"])), max(tw, len(r["peer"]) + 2)
    hw, tw = max(hw, 4), max(tw, 5)

    lines = balance() if bal else []
    held, n, cur = None, 0, ""
    tot_ob = tot_oc = tot_ib = tot_ic = tot_tf = 0
    for kind, r in rows:
        if kind == "osd":
            if held is not None:
                lines.append("    └─  " + held); held = None
            if not n:
                fmt = (f"  {'OSD':<5} {'HOST':<{hw}} {'CLASS':<{tw}}   USE% → AFTER   {'PGS (PRI)':<{pw}} → {'AFTER':<{aw}}  {'SIZE':>6}  "
                       + (f"{'-OUT  run/wait':<25}" if anyout else "") + (f"{'+IN   run/wait':<25}" if anyin else "")
                       + f"{'DONE':<17}" + ("    LEFT" if eta else "") + (f"   {'SLOTS':<{2 * sw + 1}} ACTIVE/SLEEP" if settings else ""))
                lines.append(c("1", fmt))
            n += 1
            tot_ob += r["ob"]; tot_oc += r["orun"] + r["owait"] + r["otf"]
            tot_ib += r["ib"]; tot_ic += r["irun"] + r["iwait"] + r["itf"]; tot_tf += r["otf"] + r["itf"]
            done = f"{'':<17}" if r["done"] < 0 else f"{bar(r['done'])} {int(r['done'] * 100):3d}%"
            lines.append(f"  {str(r['id']):<5} {r['host']:<{hw}} {r['tier']:<{tw}}  {pct(r['use'])} → {pct(r['after'])}   {ptxt(r['pgs'], r['pri']):<{pw}} → {ptxt(r['pgs_after'], r['pri_after']):<{aw}}  "
                         f"{human(r['size']):>6}  {moves(r['ob'], r['orun'], r['owait'], r['otf'], '31')}"
                         f"{moves(r['ib'], r['irun'], r['iwait'], r['itf'], '32')}{done}{left(r['secs'], r['atleast'])}"
                         f"{sets('-' if o['all'] and not r['nm'] else str(r['id']))}")
            cur = str(r["id"])
        else:
            if held is not None:
                lines.append("    ├─  " + held)
            label = {"run": "running", "wait": "waiting", "peer": "peering"}.get(r["st"], r["st"])
            st = f"{label:<37}"
            for word, code in (("toofull", "31"), ("waiting", "2"), ("peering", "2"), ("stale", "33")):
                st = st.replace(word, c(code, word), 1)
            prim = str(r["primary"])
            extra = why(r["pg"], prim, cur if r["dir"] == "in" else r["peer"]) if r["st"] == "wait" else \
                "" if r["st"] in ("stale", "peer") else sets("self" if prim == cur else prim, True)
            held = (f"{r['pg']:<{hw}} {'←' if r['dir'] == 'in' else '→'} {r['peer']:<{tw - 2}}  {st}  "
                    f"{('+' if r['dir'] == 'in' else '-') + human(r['bytes']):>6}  {'primary ' + prim:<25}"
                    + (f"{'':<25}" if anyout and anyin else "")
                    + f"{bar(r['done'] / 100)} {int(r['done']):3d}%{left(r['secs'])}{extra}")
    if held is not None:
        lines.append("    └─  " + held)
    if n:
        lines += ["", f"{c('1', 'TOTAL')}  {pl(n, 'OSD')}   out: {pl(tot_oc, 'PG')} ({human(tot_ob)})   "
                      f"in: {pl(tot_ic, 'PG')} ({human(tot_ib)})   toofull: {c('31', tot_tf) if tot_tf else 0}"]
    else:
        lines.append("no moving PGs match" if filtered else "no moving PGs")
    if hidden:
        lines.append(c("2", f"# {pl(hidden, 'OSD')} without moves{' of this pool' if o['pool'] else ''} not shown (--all)"))
    # PGs that are not listed per OSD; counted on the whole cluster, also with filters
    n_rec, n_deg, n_inact, n_stale = cnts
    if n_rec:
        lines.append(f"       + {pl(n_rec, 'PG')} recovering in place (same OSDs, whole cluster)")
    if n_deg:
        lines.append(f"       + {pl(n_deg, 'PG')} degraded, nothing to copy to (a down OSD still in, or no CRUSH place; whole cluster)")
    if n_inact:
        lines.append(f"       + {pl(n_inact, 'PG')} {c('31', 'not active')} (whole cluster)")
    if n_stale:
        lines.append(f"       + {pl(n_stale, 'PG')} {c('33', 'stale')} (no OSD reported them lately; whole cluster)")
    # waiting PGs shown above, by the OSD whose slots are full, and the command that starts them
    if wq:
        cnt = {}
        for osd in wq.values():
            cnt[osd] = cnt.get(osd, 0) + 1
        num = lambda s: float(s) if re.fullmatch(r"-?[0-9]+(\.[0-9]+)?", s or "") else 0
        lst, ids = [], {}
        for osd in sorted(cnt, key=int):          # number order, like gawk on the mons
            lst.append(f"osd.{osd} ({cnt[osd]})")
            sl = slots.get(osd, {})
            # new max = the higher current max + 1, never lower; no hint when the max is unknown
            mx = sl.get("lmax", "") if num(sl.get("lmax", "")) >= num(sl.get("rmax", "")) else sl.get("rmax", "")
            if not re.fullmatch(r"[0-9]+", mx):
                continue
            ids.setdefault(int(mx) + 1, []).append(osd)
        nw = len(wq)
        lines.append(f"       {c('33', 'waiting:')} {pl(nw, 'PG')}{' waits' if nw == 1 else ' wait'} for a slot on: {', '.join(lst)}")
        for v in sorted(ids):
            lines.append(f"       to start them: {NAME} recovery-speed set --osds {','.join(ids[v])} --max-backfills {v} --apply")
        lines.append("       (for an EC PG check the disk of its source first; the primary only forwards the data)")
    return lines


def main(argv=None):
    try:
        _main(sys.argv[1:] if argv is None else argv)
    except KeyboardInterrupt:
        status()
        sys.exit(130)
    finally:
        status()


def _main(argv):
    o = parse(argv)
    status("reading the OSD tree and PG stats ...")
    tree = ceph("osd", "tree") or die("ceph osd tree failed")
    if o["osds"]:
        o["osds"] = resolve({n["id"]: n for n in tree["nodes"]}, o["osds"])
    pgs0 = ceph("pg", "ls")
    if pgs0 is None:
        die("ceph pg ls failed")
    if isinstance(pgs0, dict) and pgs0.get("pg_ready") is False:
        status()
        sys.stderr.write("Warning: the mgr has no PG stats yet (pg_ready=false), the result may be empty\n")
    q0 = {}
    if o["eta"] > 0:
        q0 = query_pgs(pgs0)
        status(f"measuring the copy speed for {o['eta']}s ...")
        time.sleep(o["eta"])
    status("reading OSD usage and pools ...")
    df = ceph("osd", "df") or die("ceph osd df failed")
    disk = ceph("pg", "dump", "osds") or die("ceph pg dump osds failed")
    pools = ceph("osd", "pool", "ls", "detail")
    if pools is None:
        die("ceph osd pool ls detail failed")
    cls = ALIAS.get(o["tier"], o["tier"])
    if cls and not any(n.get("device_class") == cls for n in df["nodes"]):
        names = sorted({n.get("device_class") for n in df["nodes"] if n.get("device_class")} | set(ALIAS))
        die(f"unknown --device-class {o['tier']}: no OSD has that device class (use one of: {', '.join(names)})")
    pool_id = ""
    if o["pool"]:
        pool_id = next((str(p["pool_id"]) for p in pools if str(p["pool_id"]) == o["pool"] or p["pool_name"] == o["pool"]), "")
        if not pool_id:
            die(f"unknown pool: {o['pool']}")
    pgs = pgs0
    if o["eta"] > 0:
        pgs = ceph("pg", "ls")
        if pgs is None:
            die("ceph pg ls failed")
    q = query_pgs(pgs)
    # k of every EC pool (data chunks); replicated pools move the whole PG to each target
    k = {}
    for p in pools:
        if p.get("erasure_code_profile"):
            kv = str((ceph("osd", "erasure-code-profile", "get", p["erasure_code_profile"]) or {}).get("k", ""))
            if not re.fullmatch(r"[0-9]+", kv):
                die(f"cannot read k of erasure code profile {p['erasure_code_profile']}")
            k[str(p["pool_id"])] = int(kv)
    ratio = on_disk(disk, stats(pgs), {int(i): v for i, v in k.items()})
    rows, bal, hidden = report(o, df, tree, pgs, pgs0, k, pools, q0, q, pool_id, ratio)
    sets_, slots = settings_and_slots(rows, o["all"]) if o["settings"] else ({}, {})
    status()
    head = f"{socket.gethostname().split('.')[0]}  {time.strftime('%Y-%m-%d %H:%M')}"   # so saved outputs can be compared
    print(f"\033[2m{head}\033[0m" if o["color"] else head)
    filtered = any(o[x] for x in NARROW + PICK)
    print("\n".join(show(o, rows, counts(pgs), sets_, slots, filtered, bal, hidden)))


if __name__ == "__main__":
    main()
