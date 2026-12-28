from . import NAME, __version__

__doc__ = f"""Plan and apply PG moves with ordered pg-upmap-items. An alternative to pgremapper.
Nothing changes without --apply. Run `{NAME} COMMAND -h` for the options and notes of one command."""

MAIN = f"""examples:
  {NAME} remove  940 --device-class hdd                      # empty osd.940 for good, then ceph orch osd rm --zap
  {NAME} drain   --device-class hdd --usage-ge 90 --goal 88  # move data off the full OSDs
  {NAME} drain   --device-class hdd --from node13            # move every PG off a host, to the emptiest OSDs
  {NAME} balance --device-class hdd                          # even out %USE
  {NAME} balance-degraded --osds node11                      # spread the rebuilds that pile up on node11
  {NAME} cancel-backfill --include-osds 194,195              # stop the moves from or to osd.194/195
  {NAME} snapshot before.json                                # before a CRUSH change ...
  {NAME} restore before.json --apply                         # ... and after it: undo its moves

--device-class (or --tier): a CRUSH device class, or your own name for one from CEPH_TIERS="fast=ssd,big=hdd".
"""

COMMON = """
Without --apply it only shows the plan. With --apply it asks, reads the cluster again, runs only what is
still valid, and writes an undo file to the temp folder ($TMPDIR, default /tmp). Commands go out --concurrency at a time, --batch per batch,
and it waits until no PG is peering before the next batch. Defaults: --batch 50 --concurrency 5 --sleep 0; when the
change touches ssd OSDs --batch 10 --concurrency 10 --sleep 20 (busy cluster: --batch 10 --concurrency 10 --sleep 30).
OSD lists: ids, ranges (126-135), CRUSH bucket names (host, rack, root ...); --...-host-ids takes host numbers (13 or 18-20).
A target is up+in, has crush weight > 0, and has the same device class and CRUSH root as the source.
Pools whose CRUSH rule has more than one choose or take step are not changed.
--device-class (or --tier): a CRUSH device class, or your own name for one from CEPH_TIERS="fast=ssd,big=hdd".
"""

STOP = """
notes:
A good move is kept only if the failure domain still holds; otherwise the PG stays where its data is.
A missing copy (degraded) is always rebuilt, never stopped. A move off an out or weight-0 OSD (after
ceph orch osd rm) is never stopped: the mon would drop the pin with the PG's whole upmap entry; the other
moves of that PG are still stopped. A PG that is backfilling now loses its copied part.
"""
EXCLUDE = "--exclude-backfilling leaves those alone and stops only the waiting ones (like pgremapper).\n"

NOTES = {
    "drain": f"""examples:
  {NAME} drain --device-class hdd --usage-ge 90 --goal 88           # every OSD >= 90% until it is below 88%
  {NAME} drain --device-class hdd --from node13 --exclude-osds 130  # a whole host, never to osd.130
  {NAME} drain --device-class hdd --from-host-ids 13 --to node18,node19
  {NAME} drain --pool 12 --from 52:4,49:3 --apply                   # 4 and 3 outgoing moves in all

notes:
--from OSD = all of it; OSD:N = N outgoing moves in all (running ones count); a host or range = all of every OSD
in it. --usage-ge PCT: every OSD at >= PCT gets the moves it needs to go below --goal (--max-out N caps it).
Only active+clean PGs move; PGs whose primary has a free slot go first; the emptiest targets first, never above
--max-use. --from OSD (all of it) also moves empty and tiny PGs (RGW index/log), spread by PG count.
Old PGs that a source still deletes count as freed. --max-misplaced PCT stops planning at that misplaced %.
""",
    "balance": f"""examples:
  {NAME} balance --device-class hdd  # plan
  {NAME} balance --device-class hdd --exclude-osds 130 --max-misplaced 0.5 --max-moves 10 --apply

notes:
Evens out the real %USE (Ceph's balancer evens out PG counts). Running moves count as done. It moves clean PG
shards off the fullest OSD above the root mean + --band, each to the target where it helps most; no target goes
above mean + band, no source below mean - band. Old PGs being deleted count as freed.
Of moves that help %USE equally, it takes the one that also evens the primaries. It never moves data only for that.
It stops while PGs are degraded or not active, or a pool's pg_num changes (--force to run anyway).
It does not run while the mgr balancer is on in upmap mode.
""",
    "balance-degraded": f"""examples:
  {NAME} balance-degraded                                     # plan: every rebuild of a missing copy
  {NAME} balance-degraded --osds node11 --max-in 2 --apply    # only the rebuilds that go to node11

notes:
A degraded PG rebuilds its missing copy on one new OSD. When many rebuilds go to the same OSDs (for example after
ceph osd purge, or a cancel-backfill), each OSD copies them one by one and can get too full. This moves the waiting
rebuilds to other OSDs. Existing copies never move: only the OSD that gets the missing copy changes.
Each OSD keeps its running rebuilds, then waiting ones up to --max-in incoming moves in all (backfills count)
and below --max-use. The most crowded OSD goes first. The new OSD has the same class and root, is on another host
than the old one, keeps the failure domain, stays below --max-use, and ends with at most --max-in incoming moves or
with fewer than the old OSD had (so every move evens out); of those, the fewest incoming moves, then the most free
space. The PG's existing pins stay. Tested in a lab (replicated and EC).
Skipped (counted in the plan): PGs that recover in place, have more than one new OSD, or have no OSD for the copy.
It does not run while the mgr balancer is on in upmap mode.
""",
    "remove": f"""examples:
  {NAME} remove 940 --device-class hdd                                      # plan
  {NAME} remove node81,866 --device-class hdd --exclude-host-ids 82 --max-use 80 --apply
  {NAME} remove node37 --device-class ssd --step 2 --step-sleep 30 --apply  # 2 OSDs per reweight, 30 s between
  {NAME} remove node37,node38 --device-class ssd                            # 2 hosts in one run
  then, any time: ceph orch osd rm 940 --zap      # it waits until the OSD is empty, moves no data, so it is fast
  {NAME} remove 42 --apply                                  # osd.42 died and is out: now its purge moves no data

notes:
Plans like drain --from. Then it sets nobackfill, norebalance and norecover, sets the crush weight of the OSDs to 0
one group at a time (--step OSDs, default 1; --step-sleep between them: 10 s for ssd, 0 for others; it waits until no
PG is peering and stops on new slow ops), pins every PG back to where it was or to its planned target (in batches, see below),
and unsets the flags. Ctrl-C asks: c = go on, s = stop (pin first, unset the flags),
k = stop now and keep the flags. After k or kill -9 run the same command again, on the same host (the state file is
in the temp folder): it pins and unsets the flags. An error also pins first. The dry run shows each step and how long the flags
stay set. Only the planned PGs move, once (a PG that cannot be pinned goes where CRUSH puts it; the end report shows it).
Several hosts in one run: a PG with copies on more than one of them gets a new place for each copy.
The undo file sets the weight and the old pairs back. An OSD at weight 0 that no PG maps to (removed before) is
skipped; one that PGs still map to stops it, and so do degraded PGs, PGs with no target and pg_num changes (--force).
An OSD that is out but still has weight (a dead disk): it has no PG to move, and its rebuilds and every other running
move keep their targets if a pin can do it. Degraded PGs are fine then, but a PG that is not active stops it (--force).
It does not run while the mgr balancer is on in upmap mode: it can change the pins later.
""",
    "cancel-backfill": f"""examples:
  {NAME} cancel-backfill                                 # plan: stop every move
  {NAME} cancel-backfill --include-osds 194,195 --apply  # only the moves from or to osd.194/195
  {NAME} cancel-backfill --device-class ssd --apply      # only the moves of one device class
""" + STOP + EXCLUDE,
    "keep": f"""examples:
  {NAME} keep --to node18,node19                              # plan: stop the moves to other OSDs
  {NAME} keep --to-host-ids 18-19 --apply
""" + STOP + EXCLUDE,
    "check": f"""example:
  {NAME} check --to node18,node19                             # moves into the targets and outside them
""",
    "remap": f"""example:
  {NAME} remap 12.4c 81 190 --apply                           # the shard on osd.81 goes to osd.190
  {NAME} remap 12.4c 81                                       # no TO: it picks one (also for a rebuild)
It checks the failure domain, device class and weight of the new OSD. Without TO it picks an OSD of the same
class and root on another host than FROM, that keeps the failure domain and stays below 85%: the one with the
fewest incoming moves, then the emptiest. Run it again for the next PG: the pick counts the moves you added.
""",
    "snapshot": f"""example:
  {NAME} snapshot before.json                                 # then make the CRUSH change
""",
    "restore": f"""example:
  {NAME} restore before.json --apply                          # after the CRUSH change
Only PGs whose up set differs from the snapshot change. Moves that already finished stay.
""" + STOP,
}
for k in NOTES:
    NOTES[k] += COMMON if k not in ("check", "snapshot") else ""

import argparse, functools, glob, json, math, os, re, select, signal, subprocess, sys, tempfile, threading, time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from itertools import zip_longest
from types import SimpleNamespace
from .common import ALIAS, NONE, loads, on_disk, resolve

WORKERS = 5                                      # parallel ceph commands, --concurrency (pgremapper: 5)
BATCH = 50                                       # commands per batch, --batch; peering ends before the next
SLEEP = 0                                        # seconds to wait between batches, --sleep (on top of the peering wait)
# --batch, --concurrency, --sleep defaults per device class. ssd: a whole batch at once, so the mons put it in one osdmap
# (one command at a time = one new osdmap for each PG, and every client and OSD gets all of them)
PACE = {"ssd": (10, 10, 20), None: (BATCH, WORKERS, SLEEP)}
PACED = ""                                       # "default for ssd; " when pace() used a class default
QUIET = {"active", "clean", "scrubbing", "deep"}
# remove: (OSDs per step, seconds between steps) by device class of the OSDs; the most careful one wins
STEP = {"ssd": (1, 10), None: (1, 0)}           # remove defaults per device class: OSDs per reweight, s between them
MAP_WAIT = 120                                   # remove: max seconds to wait for a new map and the peering after a reweight
MAP_SETTLE = 20                                  # remove: min wait after a reweight; pg dump shows the new up sets only after OSDs report (~5 s)
FLAGS = ("nobackfill", "norebalance", "norecover")   # remove: norebalance alone does not stop backfill of degraded PGs
BAD = ("degraded", "undersized", "unknown", "stale", "peering", "incomplete")

COLOR = sys.stdout.isatty() and not os.environ.get("NO_COLOR")

def c(code, s):                                  # color only on a terminal; pad before coloring
    return f"\033[{code}m{s}\033[0m" if COLOR else s

def pct_c(p, w=">5"):                               # %USE like status: red >= 90 (backfillfull), yellow >= 85
    s = f"{p:{w}.1f}"
    return c("31", s) if float(s) >= 90 else c("33", s) if float(s) >= 85 else s

def ceph(*args):                                 # stderr ("dumped pgs") only shown on failure
    try:
        r = subprocess.run(["ceph", *args, "-f", "json"], capture_output=True, text=True, timeout=60)
        if r.returncode == -signal.SIGINT:       # Ctrl-C hit the ceph child first: the same as Ctrl-C for us
            raise KeyboardInterrupt
        if r.returncode == 0:
            return loads(r.stdout)
        err = r.stderr.strip()
    except (OSError, subprocess.TimeoutExpired, ValueError) as e:
        err = e
    sys.exit(f"ceph {' '.join(args)} failed: {err}")

def apply_items(raw, items):                     # same logic as OSDMap::_apply_upmap
    r = list(raw)
    for f, t in items:
        if t not in r and f in r:
            r[r.index(f)] = t
    return r

def pool_of(pg):
    return int(pg.split(".")[0])

class State:
    """One consistent read of the cluster."""
    def __init__(self, full=False, df=False):
        progress("# reading the cluster (osd dump, osd tree, pg dump ...)")
        calls = [("osd", "dump"), ("osd", "tree"), ("osd", "crush", "rule", "dump"),
                 ("pg", "dump", "pgs" if full else "pgs_brief")] + ([("osd", "df"), ("pg", "dump", "osds")] if df else [])
        with ThreadPoolExecutor(len(calls)) as ex:      # the mon calls overlap; the mgr runs pg dump and osd df one at a time
            dump, tree, rules, pgs, *more = (f.result() for f in [ex.submit(ceph, *a) for a in calls])
        self.df_json, self.disk_json = more or (None, None)
        progress()
        self.pgs = pgs["pg_stats"] if isinstance(pgs, dict) else pgs
        self.nodes = {n["id"]: n for n in tree["nodes"]}
        self.parent = {c: n["id"] for n in tree["nodes"] for c in n.get("children", [])}
        def top(n):
            while n in self.parent:
                n = self.parent[n]
            return n
        self.root = {i: top(i) for i in self.nodes}
        fd, take, ids = {}, {}, {n["name"]: i for i, n in self.nodes.items()}
        for r in rules:                          # failure domain type; None = more than one choose or take step
            types = [s.get("type") for s in r["steps"] if s["op"].startswith("choose")]
            takes = [s.get("item_name", "").partition("~") for s in r["steps"] if s["op"] == "take"]
            fd[r["rule_id"]] = None if len(types) > 1 or len(takes) > 1 else (types or ["osd"])[0]
            take[r["rule_id"]] = (ids.get(takes[0][0]), takes[0][2]) if takes else (None, "")  # default~hdd: default, hdd
        self.pools = {p["pool"]: p for p in dump["pools"]}
        self.fd = {i: fd.get(p["crush_rule"], "host") for i, p in self.pools.items()}
        self.take = {i: take.get(p["crush_rule"], (None, "")) for i, p in self.pools.items()}
        self.items = {p["pgid"]: [(m["from"], m["to"]) for m in p["mappings"]] for p in dump.get("pg_upmap_items", [])}
        self.full = {p["pgid"] for p in dump.get("pg_upmap", [])}
        self.out = {o["osd"] for o in dump.get("osds", []) if not (o["up"] and o["in"])}    # down or out
        self.marked_out = {o["osd"] for o in dump.get("osds", []) if not o["in"]}
        self.has = {}                            # cancel: what new OSDs hold, see held()
        stats = [p.get("stat_sum", {}) for p in self.pgs]    # pgs_brief has none: 0
        self.misplaced = sum(x.get("num_objects_misplaced", 0) for x in stats)
        self.copies = sum(x.get("num_object_copies", 0) for x in stats)

    def resolve(self, spec):
        return resolve(self.nodes, spec)

    def fd_ok(self, pg, osds):
        typ = self.fd.get(pool_of(pg), "host")
        def dom(o):
            n = o
            while n in self.parent:
                n = self.parent[n]
                if self.nodes[n]["type"] == typ:
                    return n
            return ("osd", o)
        return len({dom(o) for o in osds}) == len(osds)

    def in_take(self, pg, osds):                 # the mon drops the PG's whole entry for an OSD outside the take bucket
        b, cls = self.take.get(pool_of(pg), (None, ""))
        def inside(o):
            n = o
            while n != b and n in self.parent:
                n = self.parent[n]
            return o == NONE or n == b and cls in ("", self.nodes.get(o, {}).get("device_class"))   # NONE: a missing shard
        return all(map(inside, osds))

    def weight(self, o):
        return self.nodes[o].get("crush_weight", 1)

    def usable(self, o):                         # the mon drops upmaps to out or weight-0 OSDs
        return o in self.nodes and o not in self.out and self.weight(o) > 0

    def target_ok(self, s, t):
        """t may take a shard from s: usable, same device class and CRUSH root."""
        return self.usable(t) and self.root[t] == self.root.get(s) \
            and self.nodes[t].get("device_class") == self.nodes.get(s, {}).get("device_class")

    def raw(self, pg, up):
        """CRUSH set before the pg_upmap_items, or None."""
        raw, old = list(up), self.items.get(pg, [])
        if len({f for f, _ in old}) != len(old):  # a from twice: cannot undo it safely
            return None
        for f, t in reversed(old):               # undo only the pairs that really applied
            if t in raw and f not in raw:
                raw[raw.index(t)] = f
        return raw if apply_items(raw, old) == up else None

    def command(self, pg, up, want):
        """ceph command that turns `up` into `want`, or (None, reason)."""
        size = self.pools[pool_of(pg)].get("size", len(up))
        if NONE in up or len(up) != size:
            return None, "degraded: up is missing an OSD (down or no CRUSH place)"
        if NONE in want or len(want) != size:
            return None, "degraded or size mismatch"
        if not all(map(self.usable, want)):
            return None, "target is down, out or has crush weight 0 (the mon drops the upmap)"
        if self.fd.get(pool_of(pg), "") is None:
            return None, "rule not supported"
        if pg in self.full:
            return None, "has a full pg_upmap"
        if not self.fd_ok(pg, want):
            return None, "target set breaks the failure domain"
        if not self.in_take(pg, want):
            return None, "target outside the rule's take bucket"
        raw = self.raw(pg, up)
        if raw is None:
            return None, "cannot rebuild the raw CRUSH set"
        todo, order = [(r, w) for r, w in zip(raw, want) if r != w], []
        while todo:
            cur = apply_items(raw, order)
            nxt = [p for p in todo if p[1] not in cur]
            if not nxt:                          # every target is still in the set: a swap (cycle) of positions
                return None, "EC shards swap places: pg-upmap-items cannot express a swap"
            order.append(nxt[0]); todo.remove(nxt[0])
        return upmap_cmd(pg, order), None

def diff(st, pg, old, new):
    """[(old OSD, new OSD)] where the lists differ (NONE = no OSD): EC by position, replicated by set.
    Replicated: the new OSDs that hold least (st.has, from held()) pair with the old ones, the rest are rebuilds."""
    if st.pools[pool_of(pg)].get("type") == 3:
        return [(o, n) for o, n in zip(old, new) if o != n]
    news = sorted(set(new) - set(old), key=lambda o: (st.has.get(pg, {}).get(o, 0), o))
    return list(zip_longest(sorted(set(old) - set(new)), news, fillvalue=NONE))

def held(pgs):
    """{pg: {osd: what it holds}} from `ceph pg PG query`: 0 nothing, 1-2 part of a backfill (the last_backfill
    key: compare only inside one PG, not a percent), 2 a full copy. Empty info says MAX too: last_update 0'0 = nothing."""
    def get(q):
        out = {}
        for i in q.get("peer_info") or []:
            try:
                lb, o = i.get("last_backfill"), int(str(i["peer"]).split("(")[0])
                out[o] = 0 if lb == "MIN" or i.get("last_update", "0'0") == "0'0" else \
                    2 if lb == "MAX" else 1 + int(lb.split(":")[1], 16) / 2 ** 32
            except (KeyError, ValueError, IndexError, AttributeError):
                pass
        return out
    return parallel(pgs, lambda pg: ["ceph", "pg", pg, "query"], get,
                    f"asking {plural(len(pgs), 'PG')} what their new OSDs hold (pg query)")

def swap(up, pairs):                             # up with each pair's new OSD put back to its old one
    back = {n: o for o, n in pairs}
    return [back.get(u, u) for u in up]

def same_up(st, pg, a, b):                       # replicated: the order can change (primary affinity)
    return not diff(st, pg, a or [], b) if len(a or []) == len(b) else False

def remap_want(st, pg, f, t):
    p = next((p for p in st.pgs if p["pgid"] == pg), None) or sys.exit(f"unknown PG: {pg}")
    up = p["up"]
    if t in up and f not in up:                  # done (also on the re-read after --apply)
        return print(f"# {pg}: up is {up}: osd.{t} is in it, osd.{f} is not: nothing to do")
    if f not in up or t in up:
        sys.exit(f"{pg}: up is {up}: osd.{f} must be in it and osd.{t} must not")
    if not st.target_ok(f, t):
        sys.exit(f"osd.{t} cannot take a shard from osd.{f}: down or out, weight 0, other device class or CRUSH root")
    yield pg, up, [t if o == f else o for o in up]

def remap_target(st, pg, f, max_use=85):
    """TO for remap: same class and root, not FROM's host, keeps the failure domain; fewest incoming moves, then emptiest."""
    p = next((p for p in st.pgs if p["pgid"] == pg), None) or sys.exit(f"unknown PG: {pg}")
    up = p["up"]
    if f not in up:
        sys.exit(f"{pg}: up is {up}: osd.{f} is not in it (give TO to check a remap that is done)")
    df, chunk, _, in_now, _, out_b, in_b, _ = load(st)
    use = lambda o: 100 * (df[o]["kb_used"] * 1024 - out_b[o] + in_b[o] + chunk(p)) / (df[o]["kb"] * 1024)
    cands = [o for o in df if o not in up and df[o].get("kb") and st.target_ok(f, o) and st.parent.get(o) != st.parent.get(f)
             and st.fd_ok(pg, [o if x == f else x for x in up]) and use(o) < max_use]
    if not cands:
        sys.exit(f"{pg}: no OSD can take the shard of osd.{f} (same class and root, other host, failure domain, "
                 f"below {max_use:g}% after): give TO")
    t = min(cands, key=lambda o: (in_now[o], use(o)))
    print(f"# TO: osd.{t}, {plural(in_now[t], 'incoming move')}, {use(t):.1f}% after (same class and root, other host than osd.{f})")
    return t

def wanted(st, mode, arg, pool, tier=None, skip_backfilling=False):
    """Yield (pg, up, want) for every PG that must change."""
    if mode == "remap":
        yield from remap_want(st, *arg)
        return
    snap = keep = None
    if mode == "cancel-backfill":
        inc, exc = (st.resolve(arg[k]) if arg[k] else None for k in ("include", "exclude"))
        def hit(o, n):                           # like pgremapper; --source = the old OSD, --target = the new one
            side = [x for x, on in ((o, arg["source"]), (n, arg["target"])) if on] or [o, n]
            return (inc is None or any(x in inc for x in side)) and not (exc and any(x in exc for x in side))
        def unsure(p):                           # replicated, and which new OSD is the move is not clear from up/acting
            old, new = set(p["acting"]) - set(p["up"]), set(p["up"]) - set(p["acting"])
            return st.pools[pool_of(p["pgid"])].get("type") != 3 and old and len(new) > 1 \
                and (len(new) > len(old) or inc or exc) and any(st.usable(o) and hit(o, n) for o in old for n in new) \
                and pool in (None, pool_of(p["pgid"])) and not (tier and not (set(p["up"]) | set(p["acting"])) - {NONE} <= tier)
        st.has = held([p["pgid"] for p in st.pgs if unsure(p)])
    elif mode == "restore":
        try:
            snap = arg if isinstance(arg, dict) else json.load(open(arg))["up"]
        except (OSError, ValueError, KeyError) as e:
            sys.exit(f"cannot read snapshot {arg}: {e}")
    else:
        keep = st.resolve(arg)
        hit = lambda o, n: n not in keep
    for p in st.pgs:
        pg, up, act = p["pgid"], p["up"], p["acting"]
        if pool not in (None, pool_of(pg)) or tier and not (set(up) | set(act)) - {NONE} <= tier:
            continue
        if snap is not None:
            # a move off an out or weight-0 OSD cannot be undone (the mon drops the PG's whole entry): left alone
            back = [m for m in diff(st, pg, snap.get(pg, up), up) if NONE in m or st.usable(m[0])]
            if not back:
                continue
            if not isinstance(arg, dict) and not diff(st, pg, act, up) \
                    and not {"degraded", "recovering", "recovery_wait"} & set(p["state"].split("+")):
                # the new move already finished (log-based recovery has acting = up while it still copies). Not for
                # remove (a dict): its flags let no move finish, so there CRUSH took a running move back
                yield pg, up, None
                continue
            want = swap(up, back)
        else:
            if skip_backfilling and "backfilling" in p["state"].split("+"):
                continue
            run = [m for m in diff(st, pg, act, up) if NONE not in m and st.usable(m[0])]   # as in restore
            stop = [m for m in run if hit(*m)]
            if not stop:
                continue
            want = swap(up, stop)
            if not st.fd_ok(pg, want):
                want = swap(up, run)             # cannot keep the good move here: stop the whole PG
        yield pg, up, want

def plan(st, mode, arg, pool, tier=None, skip_backfilling=False):
    todo, skipped = [], []
    for pg, up, want in wanted(st, mode, arg, pool, tier, skip_backfilling):
        if want is None:
            skipped.append(f"{pg}: new move already finished, left alone")
            continue
        cmd, why = st.command(pg, up, want)
        if cmd:
            todo.append((pg, up, want, cmd))
        else:
            skipped.append(f"{pg}: {why}  up={up} want={want}")
    return todo, skipped

def run_cmd(cmd):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        if r.returncode == -signal.SIGINT:
            raise KeyboardInterrupt
        return r.returncode == 0, r.stderr.strip()
    except subprocess.TimeoutExpired:
        return False, "no answer in 60 s (it may still be applied)"
    except OSError as e:
        return False, str(e)

def progress(msg=""):
    """one status line that is rewritten in place on a terminal; progress() clears it"""
    if sys.stdout.isatty():
        print(f"\r\033[K{msg}", end="", flush=True)

def say(msg):
    """a step of a long command: a line that stays, with the time"""
    progress()                                   # clear the live line first
    print(f"# {time.strftime('%H:%M:%S')} {msg}", flush=True)

def run_all(jobs, label, show=False):
    """Run [(pg, cmd)] in parallel, return [(pg, error)] of the failed ones."""
    lock, sent = threading.Lock(), [0]
    def one(job):
        if show:
            print(" ".join(job[1]), flush=True)
        r = (job[0], *run_cmd(job[1]))
        with lock:
            sent[0] += 1
            show or progress(f"# {label}: {sent[0]}/{len(jobs)} sent")
        return r
    ex = ThreadPoolExecutor(WORKERS)
    try:
        results = list(ex.map(one, jobs))
    finally:
        ex.shutdown(cancel_futures=True)         # Ctrl-C: do not start the rest
    failed = [(pg, err) for pg, ok, err in results if not ok]
    progress()
    print(c("31" if failed else "32", f"# {label}: {len(results) - len(failed)} ok, {len(failed)} failed"), flush=True)
    for pg, err in failed:
        print(c("31", f"#   FAILED {pg}: {err}"))
    return failed

BUSY = ("peering", "activating", "unknown")

def busy_pgs(pgs=None):
    pgs = pgs or ceph("pg", "dump", "pgs_brief")
    return sum(any(x in p["state"] for x in BUSY) for p in (pgs["pg_stats"] if isinstance(pgs, dict) else pgs))

def apply_jobs(jobs, label, show):
    """run_all in batches of BATCH; before the next batch sleep SLEEP s, then wait (max 2 min) until no PG is peering."""
    n = BATCH or len(jobs)
    print(c("2", f"# {plural(len(jobs), 'command')}: {n} per batch, {WORKERS} at a time, then "
                 + (f"sleep {SLEEP:g} s and " if SLEEP else "") + f"wait until no PG is peering ({PACED}--batch, --concurrency, --sleep)"))
    failed, batches, start = [], -(-len(jobs) // n), time.time()
    for b, i in enumerate(range(0, len(jobs), n), 1):
        per = i and (time.time() - start + SLEEP) / (b - 1)   # one batch and its sleep; batch 1 had no sleep
        left = lambda: f", about {dur(max(0, start + per * batches - SLEEP - time.time()))} left" if i else ""
        for k in range(math.ceil(SLEEP) if i else 0):
            progress(f"# batch {b}/{batches}: sleeping, {SLEEP - k:.0f} s left (--sleep){left()}")
            time.sleep(min(1, SLEEP - k))
        t0 = time.time()
        while i and (busy := busy_pgs()):
            if time.time() - t0 > 120:
                print(c("33", f"# still {plural(busy, 'PG')} peering after 2 min: sending batch {b} anyway"))
                break
            progress(f"# batch {b}/{batches}: waiting, {plural(busy, 'PG')} peering ({time.time() - t0:.0f} s){left()}")
            time.sleep(3)
        progress()
        failed += run_all(jobs[i:i + n], f"batch {b}/{batches}, {label} {min(i + n, len(jobs))}/{len(jobs)}{left()}", show)
    return failed

def write_undo(cmd, olds, first=()):
    """<NAME>-undo-<cmd>-<time>.sh in the temp folder: one command per PG that sets its old pairs back"""
    undo = os.path.join(tempfile.gettempdir(), f"{NAME}-undo-{cmd}-{time.strftime('%Y%m%d-%H%M%S')}.sh")
    try:
        with open(undo, "w") as f:
            f.write("".join(x + "\n" for x in first) + "".join(" ".join(upmap_cmd(pg, old)) + "\n" for pg, old in olds))
        print(f"# undo commands (one line per PG): {os.path.abspath(undo)}")
    except OSError as e:
        print(c("33", f"# cannot write {undo}: {e}"))

def pace(args, st, osds):
    """--batch, --concurrency, --sleep: as given, else the most careful default of the OSDs' device classes (PACE)."""
    global BATCH, WORKERS, SLEEP, PACED
    classes = {st.nodes.get(o, {}).get("device_class") for o in osds} & set(PACE) or {None}
    cls = min(classes, key=lambda x: (PACE[x][0] or math.inf, -PACE[x][2]))   # the smallest batch, then the longest sleep
    b, w, s = PACE[cls]
    given = [getattr(args, k, None) for k in ("batch", "concurrency", "sleep")]
    BATCH = b if given[0] is None else given[0]
    WORKERS = w if given[1] is None else max(1, given[1])
    SLEEP = s if given[2] is None else given[2]
    PACED = f"default for {cls}; " if cls and None in given else ""

def batch_note(n):
    b = BATCH or n
    print(c("2", f"# --apply: {plural(-(-n // b), 'batch')} of up to {b}, {WORKERS} at a time" + (f", {SLEEP:g} s between batches" if SLEEP else "")
                 + f" ({PACED}--batch, --concurrency, --sleep)"))
    if SLEEP and n > b:                          # sending and peering time is not known before: the run shows it live
        print(c("2", f"# it takes at least {dur(SLEEP * (-(-n // b) - 1))} (the sleeps), plus the time to send and to peer"))

def dur(s):
    s = round(s)
    return f"{s // 3600} h {s % 3600 // 60} min" if s >= 3600 else f"{-(-s // 60)} min" if s >= 60 else f"{s} s"

def ask(question):
    return input(c("1;33", f"{question} [y/N]") + " ").strip().lower() == "y" or sys.exit("aborted")

def change_table(st, todo):
    """One line per OSD the change touches: %USE now, when the moves of now finish (PLANNED), when the moves
    left after this change finish (AFTER), the same for its PGs, and how many incoming / outgoing chunk moves it
    adds or removes."""
    df, chunk, _, in_now, _, out_b, in_b, _ = load(st)
    pgs = {p["pgid"]: p for p in st.pgs}
    d_in, d_out, d_b, d_objs = Counter(), Counter(), Counter(), 0
    for pg, up, want, _ in todo:
        p = pgs[pg]
        for sign, new in ((-1, up), (1, want)):  # remove the moves of now, add the moves of the new up set
            for o, n in diff(st, pg, p["acting"], new):
                if NONE not in (o, n):
                    d_out[o] += sign; d_in[n] += sign; d_objs += sign * objs(p)
                    d_b[o] -= sign * chunk(p); d_b[n] += sign * chunk(p)
    osds = [o for o in {*d_in, *d_out} if (d_in[o] or d_out[o]) and df.get(o, {}).get("kb")]
    pct = lambda o, add=0: 100 * (df[o]["kb_used"] * 1024 - out_b[o] + in_b[o] + add) / (df[o]["kb"] * 1024)
    num = lambda n: c("32" if n > 0 else "31", f"{n:+d}".rjust(5)) if n else f"{0:>5}"   # green + adds, red - removes
    moves_now = sum(in_now.values())
    mis = (f", misplaced {100 * st.misplaced / st.copies:.2f}% → "
           f"{100 * max(0, st.misplaced + d_objs) / st.copies:.2f}% (estimate)") if st.copies else ""
    print(c("2", f"# copies moving: {moves_now} now → {moves_now + sum(d_in.values())} after this change{mis}"))
    print(c("1", f"  {'OSD':<8} {'USE%':>5} {'PLANNED':>7} → {'AFTER':<5} {'PGS':>5} {'PLANNED':>7} → {'AFTER':<5} {'IN':>5} {'OUT':>5}"))
    now = lambda o: 100 * df[o]["kb_used"] / df[o]["kb"]
    for o in sorted(osds, key=now, reverse=True):     # fullest first, like status
        planned = st.pgn[o] - st.run_out[o] + st.run_in[o]
        print(f"  osd.{o:<4} {pct_c(now(o))} {pct_c(pct(o), '>7')} → {pct_c(pct(o, d_b[o]), '<5')} "
              f"{st.pgn[o]:>5} {planned:>7} → {planned + d_in[o] - d_out[o]:<5} {num(d_in[o])} {num(d_out[o])}")

def ids_spec(st, spec, host_ids, tier):
    """an OSD list with the OSDs of --...-host-ids added as plain ids, for keep / check / cancel"""
    ids = ",".join(map(str, sorted(host_osds(st, host_ids, tier))))
    return ",".join(x for x in (spec, ids) if x) or None

def do_plan(args):
    progress("# reading the cluster ...")
    st = State(full=True, df=True)
    progress()
    moving_parts(st, args)
    pool, tier = pool_id(st, args.pool), tier_of(st, getattr(args, "tier", None))
    if args.cmd == "keep":
        args.arg = ids_spec(st, args.arg, args.to_host_ids, args.tier)
    elif args.cmd == "cancel-backfill":
        args.arg["include"] = ids_spec(st, args.arg["include"], args.include_host_ids, args.tier)
        args.arg["exclude"] = ids_spec(st, args.arg["exclude"], args.exclude_host_ids, args.tier)
    elif args.cmd == "remap" and args.dst is None:  # picked once: the re-read after --apply checks the same TO
        args.arg = (args.pg, args.src, remap_target(st, args.pg, args.src))
    skip = getattr(args, "exclude_backfilling", False)
    todo, skipped = plan(st, args.cmd, args.arg, pool, tier, skip)
    pace(args, st, {o for t in todo for o in t[1] + t[2]})
    for pg, up, want, cmd in todo if args.verbose else []:
        print(f"{pg:9} {up} → {want}\n          {' '.join(cmd)}")
    if todo:
        change_table(st, todo)
    for s in skipped:
        print(f"# skip {s}")
    print(c("1", f"# {plural(len(todo), 'PG')} to change, {len(skipped)} skipped"))
    state = {p["pgid"]: p["state"] for p in st.pgs}
    busy = sum("backfilling" in state[t[0]].split("+") for t in todo)
    if busy and args.cmd in ("cancel-backfill", "keep"):
        print(c("33", f"# {busy} of these PGs are backfilling now: their copied part is lost (--exclude-backfilling keeps them)"))
    if todo:
        batch_note(len(todo))
    if not args.apply or not todo:
        if todo:
            print(c("33", "# dry run: add --apply to run it (-v shows each PG and its command)"))
        return
    args.yes or ask(f"change {plural(len(todo), 'PG')} now?")
    approved, last = {t[0]: t[3] for t in todo}, None
    print("# reading the cluster again: only what is still valid runs", flush=True)
    for attempt in range(4):
        st = State()                             # read again: run only approved commands that are still the same
        todo, skipped = plan(st, args.cmd, args.arg, pool, tier, skip)
        jobs = []
        for pg, up, want, cmd in todo:
            if approved.get(pg) == cmd:
                jobs.append((pg, cmd))
            elif pg in approved:
                print(c("33", f"# drop {pg}: " + ("it changed since the plan" if last is None else
                                                  "its command did not give the planned up set")))
                del approved[pg]
        if not jobs or attempt == 3 or {j[0] for j in jobs} == last:
            break
        if last is not None:
            print(f"# {plural(len(jobs), 'PG')} still need a change, trying again")
        else:                                    # the old pairs, from the read just before the first change
            write_undo(args.cmd, [(pg, st.items.get(pg, [])) for pg, _ in jobs])
        last = {j[0] for j in jobs}
        apply_jobs(jobs, f"pass {attempt + 1}", args.verbose)
        print("# waiting 10 s for the new OSD map, then checking the up sets", flush=True)
        time.sleep(10)                           # let the mons publish the new map
    other, total = len(todo) - len(jobs), len(approved)
    print(c("33" if jobs or skipped else "32", f"# {total - len(jobs)} of {plural(total, 'PG')} have the planned up set"
          + (": wrong " + " ".join(sorted(j[0] for j in jobs)) if jobs else "") + (f", {len(skipped)} skipped" if skipped else ""))
          + (f"; {plural(other, 'other PG')} need a change now: run again to see them" if other else ""))

def do_check(args):
    st = State()
    moving_parts(st, args)
    keep, pool, tier = osd_list(st, args.arg, args.to_host_ids, args.tier), pool_id(st, args.pool), tier_of(st, args.tier)
    inside = outside = 0
    bad = []
    for p in st.pgs:
        if pool not in (None, pool_of(p["pgid"])) or tier and not (set(p["up"]) | set(p["acting"])) - {NONE} <= tier:
            continue
        moves = [n for _, n in diff(st, p["pgid"], p["acting"], p["up"]) if n != NONE]
        o = [u for u in moves if u not in keep]
        inside += len(moves) - len(o); outside += len(o)
        if o:
            bad.append(p["pgid"])
    print(f"# copies moving: {inside} into the targets, {outside} outside them ({plural(len(bad), 'PG')})")
    if bad:
        print("# PGs with moves outside the targets: " + " ".join(bad[:50]) + (" ..." if len(bad) > 50 else ""))

def do_snapshot(args):
    st = State()
    moving_parts(st, args)
    bad = sum(NONE in p["up"] or len(p["up"]) != st.pools[pool_of(p["pgid"])].get("size", len(p["up"]))
              or "unknown" in p["state"] or "stale" in p["state"] for p in st.pgs)
    try:
        with open(args.arg, "x") as f:
            json.dump({"time": time.strftime("%Y-%m-%d %H:%M:%S"), "up": {p["pgid"]: p["up"] for p in st.pgs}}, f)
    except OSError as e:
        sys.exit(f"cannot write {args.arg}: {e}")
    print(f"saved the up set of {plural(len(st.pgs), 'PG')} to {args.arg}")
    if bad:
        print(c("33", f"# warning: {plural(bad, 'PG')} with a down OSD, a short up set, or unknown/stale: "
                      "restore skips them"))

def is_clean(p):
    st = set(p["state"].split("+"))
    return p["up"] == p["acting"] and {"active", "clean"} <= st <= QUIET

def unhealthy(st, bad=BAD):
    """'N PGs ...' when some PGs are not active or are in a `bad` state."""
    n = sum("active" not in p["state"].split("+") or any(b in p["state"] for b in bad) for p in st.pgs)
    return n and f"{plural(n, 'PG')} not active, or {'/'.join(bad)}"

def moving_parts(st, args):
    """Others that change PG mappings: the mgr balancer in an upmap mode stops every command that writes upmaps
    (check and snapshot only warn); a pg_num/pgp_num change stops remove and balance (--force), the others warn."""
    try:
        b = ceph("balancer", "status")
        on = b["active"] and "upmap" in b["mode"]           # upmap, and upmap-read on 19+
    except (SystemExit, KeyError, TypeError):
        on = False
        print(c("33", "# warning: cannot read ceph balancer status: if the mgr balancer is on, turn it off first"))
    if on and args.cmd not in ("check", "snapshot"):
        sys.exit("the mgr balancer is on: turn it off first with `ceph balancer off`")
    if on:
        print(c("33", "# warning: the mgr balancer is on: turn it off first with `ceph balancer off`"))
    grow = [p for p in st.pools.values() if p.get("pg_num_target", p.get("pg_num")) != p.get("pg_num")
            or p.get("pg_placement_num_target", p.get("pg_placement_num")) != p.get("pg_placement_num")]
    for p in grow:
        print(c("33", f"# warning: pool {p.get('pool_name', p['pool'])}: pg_num {p.get('pg_num')} → {p.get('pg_num_target')}, "
                      f"pgp_num {p.get('pg_placement_num')} → {p.get('pg_placement_num_target')}: its PGs split or merge and move"))
    if grow and args.cmd in ("remove", "balance") and not args.force:
        sys.exit("stopped: pg_num or pgp_num is changing (--force to run anyway)")

def drain_move(st, p, s, t):
    """(new pairs, want) that move p's shard from s to t, or None."""
    pg, up, old = p["pgid"], p["up"], st.items.get(p["pgid"], [])
    raw = st.raw(pg, up)
    if raw is None or pg in st.full or s not in up or t in up or not st.target_ok(s, t) \
            or st.fd.get(pool_of(pg), "") is None:
        return None
    # s may be here by x->s, also when CRUSH put s in another slot and a pair s->y moved it off
    via = [i for i, (f, to) in enumerate(old) if to == s and f in raw]
    if any(f == t for i, (f, _) in enumerate(old) if i not in via[:1]):  # pgremapper's panic case
        return None
    want = [t if o == s else o for o in up]
    tries = [old[:i] + ([] if old[i][0] == t else [(old[i][0], t)]) + old[i + 1:] for i in via[:1]] + [old + [(s, t)]]
    for new in tries:                            # change x->s to x->t first, else add s->t
        if len(new) <= st.pools[pool_of(pg)].get("size", len(up)) and len({f for f, _ in new}) == len(new) \
                and apply_items(raw, new) == want and st.fd_ok(pg, want) and st.in_take(pg, want):
            return new, want
    return None

def remove_move(st, p, s, t, up):
    """(None, want) that move p's shard from s to t in `up` (its up set after the moves planned before), or None.
    No pairs: remove works them out after the reweight, from what CRUSH picks then."""
    pg, want = p["pgid"], [t if o == s else o for o in up]
    if s in up and t not in up and st.target_ok(s, t) and st.fd_ok(pg, want) and st.in_take(pg, want) \
            and pg not in st.full and st.fd.get(pool_of(pg), "") is not None and st.raw(pg, p["up"]) is not None:
        return None, want
    return None

def upmap_cmd(pg, pairs):
    if not pairs:
        return ["ceph", "osd", "rm-pg-upmap-items", pg]
    return ["ceph", "osd", "pg-upmap-items", pg] + [str(x) for p in pairs for x in p]

def plural(n, word):
    return f"{n} {word}" + ("" if n == 1 else "es" if word.endswith("ch") else "s")

def human(b):                                     # like status: 162G, 5.4T, 1000-1023G shows as 1.0T
    for unit in "BKMGTP":
        if b < 1000 or unit == "P":
            return f"{b:.0f}{unit}" if b >= 100 or unit == "B" else f"{b:.1f}{unit}"
        b /= 1024


def tier_class(st, tier):
    """The device class of a --device-class; exits when no OSD has it."""
    cls = ALIAS.get(tier, tier)
    classes = {n.get("device_class") for n in st.nodes.values() if n["type"] == "osd"} - {None}
    if cls not in classes:
        sys.exit(f"unknown --device-class {tier}: no OSD has that device class (use one of: {', '.join(sorted(classes | set(ALIAS)))})")
    return cls

def load(st, pool=None, tier_osds=None, keep_small=False):
    """osd df, shard size (on disk, by pg dump osds), running moves (count and bytes per OSD), busy primaries, clean PGs.
    keep_small (drain --from OSD, all of it): also empty and tiny PGs (RGW index/log keep their data in omap)."""
    df = {n["id"]: n for n in (st.df_json or ceph("osd", "df"))["nodes"]}
    k = {name: int(ceph("osd", "erasure-code-profile", "get", name)["k"])
         for name in {p["erasure_code_profile"] for p in st.pools.values() if p.get("type") == 3}}
    div = {i: k[p["erasure_code_profile"]] if p.get("type") == 3 else 1 for i, p in st.pools.items()}
    ratio = on_disk(st.disk_json or ceph("pg", "dump", "osds"), st.pgs, div)   # omap is not in "allocated": not scaled
    chunk = lambda p: (p["stat_sum"]["num_bytes"] * ratio.get(pool_of(p["pgid"]), 1)
                       + p["stat_sum"].get("num_omap_bytes", 0)) / div[pool_of(p["pgid"])]

    def todo(p, n):                              # share of a moving PG not copied yet: kb_used of its targets holds the rest
        s, pl = p["stat_sum"], st.pools[pool_of(p["pgid"])]
        if not s.get("num_objects") or not n:
            return 1
        miss = p["up"].count(NONE) if pl.get("type") == 3 else max(pl.get("size", len(p["up"])) - len(p["up"]), 0)
        left = s.get("num_objects_misplaced", 0) + s.get("num_objects_degraded", 0) - s["num_objects"] * miss
        return min(1, max(0, left / (s["num_objects"] * n)))
    out_now, in_now, busy, out_b, in_b = Counter(), Counter(), Counter(), Counter(), Counter()
    for p in st.pgs:
        moves = diff(st, p["pgid"], p["acting"], p["up"])
        outs, ins = [o for o, n in moves if NONE not in (o, n)], [n for _, n in moves if n != NONE]
        out_now.update(outs); in_now.update(ins)
        for o in outs: out_b[o] += chunk(p)
        for o in ins: in_b[o] += chunk(p) * todo(p, len(ins))
        if "backfilling" in p["state"] or "recovering" in p["state"]:
            busy[p["acting_primary"]] += 1
    st.pgn = Counter({o: n.get("pgs", 0) for o, n in df.items()})   # for the PGS column
    st.run_out, st.run_in = out_now, in_now
    clean = [p for p in st.pgs if is_clean(p) and pool in (None, pool_of(p["pgid"]))
             and (keep_small or chunk(p) > 0)            # an empty PG frees nothing
             and st.fd.get(pool_of(p["pgid"]), "") is not None
             and (tier_osds is None or set(p["up"]) <= tier_osds)]
    sizes, acc, typ = sorted(map(chunk, clean)), 0, 0
    for typ in sizes:                            # the chunk size that holds the middle byte of the data
        acc += typ
        if acc >= sum(sizes) / 2:
            break
    st.typ = typ
    clean = [p for p in clean if keep_small or chunk(p) >= typ / 10]   # small pools (meta, log): a move frees nothing
    return df, chunk, out_now, in_now, busy, out_b, in_b, clean

def rule_warn(st, pool, tier_osds):
    bad = {pool_of(p["pgid"]) for p in st.pgs if st.fd.get(pool_of(p["pgid"]), "") is None
           and pool in (None, pool_of(p["pgid"])) and (tier_osds is None or set(p["up"]) <= tier_osds)}
    return [f"# pool {i}: rule not supported (more than one choose or take step), its PGs are not moved" for i in sorted(bad)]

def slot_rank(slots, planned, busy, o):          # free primary slot first, unknown next, full last
    if o not in slots:
        return (1, busy[o])
    used, mx = slots[o]
    return (0 if used + planned[o] < mx else 2, busy[o])

def objs(p):                                      # a new move makes one copy of each object misplaced
    return p["stat_sum"].get("num_objects", 0)

def budget(st, cap):
    """objects that may still become misplaced under --max-misplaced cap (%), inf without one"""
    return math.inf if cap is None else cap / 100 * st.copies - st.misplaced

def new_move(st, p, s, t, size, pairs, want, slots, planned, busy, **extra):
    o = p["acting_primary"]
    m = dict(pg=p["pgid"], s=s, t=t, primary=o, busy=busy[o], size=size, objs=objs(p), up=p["up"], old=st.items.get(p["pgid"], []),
             new=pairs, want=want, pri=f"{slots[o][0] + planned[o]}/{slots[o][1]}" if o in slots else "?", **extra)
    busy[o] += 1; planned[o] += 1
    return m

def drain_plan(st, src, targets, *, per_target=2, max_use=85, pool=None, usage_ge=None, goal=88, max_out=None,
               tier_osds=None, max_in=8, budget=math.inf, exclude=frozenset(), ask_slots=True, every_copy=False):
    """Pick new moves: one per clean PG, round-robin over the quietest targets.
    every_copy (remove): one for each copy of a PG on the sources; the `want` of its last move has all of them.
    src = {osd: wanted total outgoing}, or None to pick the sources by usage_ge / goal.
    targets None = every OSD but the sources and `exclude` (target_ok keeps device class and root)."""
    df, chunk, out_now, in_now, busy, out_b, in_b, clean = load(st, pool, tier_osds, keep_small=src is not None and None in src.values())
    info = {}
    avg = sum(map(chunk, clean)) / len(clean) if clean else 0
    # old PGs a source still deletes: their space comes back by itself, one average chunk each (as in balance)
    cand = set(src) if src is not None else \
        {o for o, n in df.items() if n["kb"] and round(100 * n["kb_used"] / n["kb"], 1) >= usage_ge}
    deleting = removing(cand)
    del_b = freed(st, df, chunk, deleting, lambda o: avg)
    if src is None:   # --usage-ge/--goal: chunks that must leave each full OSD to get below the goal
        in_pool = {o for p in clean for o in p["up"]}
        src = {}
        for o, n in df.items():
            size = n["kb"] * 1024
            now = 100 * n["kb_used"] * 1024 / size if size else 0
            after = now - 100 * (out_b[o] - in_b[o] + del_b[o]) / size if size else 0
            if round(now, 1) >= usage_ge and o in in_pool and (targets is None or o not in targets) and after > goal and avg:
                want = math.ceil((after - goal) / 100 * size / avg)
                add = want if max_out is None else max(0, min(want, max_out - out_now[o]))   # running moves count
                info[o] = (now, after, want, out_now[o], add)
                src[o] = out_now[o] + add
    else:             # --from: OSD without a total = every clean PG it holds; --max-out caps the total
        src = {o: min(out_now[o] + sum(o in p["up"] for p in clean) if n is None else n,
                      math.inf if max_out is None else max_out) for o, n in src.items()}
    if targets is None:
        targets = set(df) - set(exclude)
    need = {s: n - out_now[s] for s, n in src.items()}
    # free primary slots now (queued requests count as used); unknown = after free, before full
    clean = [p for p in clean if any(need.get(o, 0) > 0 for o in p["up"])]   # only PGs on a source can move
    ask = {p["acting_primary"] for p in clean}
    slots = pri_slots(ask) if ask and ask_slots else {}
    planned = Counter()
    pri_rank = lambda p: slot_rank(slots, planned, busy, p["acting_primary"])
    added, new, moves, used, capped = Counter(), Counter(), [], set(), False
    at = {}                                      # every_copy: {pg: its up set after the moves planned so far}
    def held_by(p):                              # the sources that still have a copy of p to move
        return [s for s in at.get(p["pgid"], p["up"]) if need.get(s, 0) > 0]
    def move(p, s, t):
        return remove_move(st, p, s, t, at.get(p["pgid"], p["up"])) if every_copy else drain_move(st, p, s, t)
    def use(t, extra=0):                         # running moves count as done
        return 100 * (df[t]["kb_used"] * 1024 - out_b[t] + in_b[t] + added[t] + extra) / (df[t]["kb"] * 1024)
    # targets: usable, not a source, in the tier, and below --max-in incoming moves (running ones count)
    live = [t for t in sorted(targets) if df.get(t, {}).get("kb") and st.usable(t) and t not in src
            and (tier_osds is None or t in tier_osds) and in_now[t] < max_in]
    small = {p["pgid"] for p in clean if chunk(p) < st.typ / 10}   # only with drain --from OSD (all of it)
    cands = list(live)
    while live and any(n > 0 for n in need.values()):
        t = min(live, key=lambda t: (use(t), in_now[t] + new[t]))     # emptiest first
        best = None
        for p in sorted(clean, key=pri_rank):
            size = chunk(p)
            if p["pgid"] in used or p["pgid"] in small or use(t, size) >= max_use:
                continue
            if objs(p) > budget:
                capped = True
                continue
            for s in sorted(held_by(p), key=lambda s: -need[s]):
                m = move(p, s, t)
                if m:
                    best = (p, s, size, *m)
                    break
            if best:
                break
        if not best:
            live.remove(t)
            continue
        p, s, size, pairs, want = best
        moves.append(new_move(st, p, s, t, size, pairs, want, slots, planned, busy))
        need[s] -= 1; new[t] += 1; added[t] += size; budget -= objs(p)
        at[p["pgid"]] = want
        if not every_copy or not held_by(p):
            used.add(p["pgid"])
        if new[t] >= per_target or in_now[t] + new[t] >= max_in:
            live.remove(t)
    # small PGs hold almost no data and do not change %USE: spread them by PG count, fewest first
    pgc = lambda t: st.pgn[t] - st.run_out[t] + st.run_in[t] + new[t]
    for p in sorted((p for p in clean if p["pgid"] in small), key=pri_rank):
        for s in held_by(p)[:None if every_copy else 1]:
            if objs(p) > budget:
                capped = True
                break
            for t in sorted((t for t in cands if new[t] < per_target and in_now[t] + new[t] < max_in
                             and use(t, chunk(p)) < max_use), key=lambda t: (pgc(t), use(t))):
                m = move(p, s, t)
                if m:
                    moves.append(new_move(st, p, s, t, chunk(p), *m, slots, planned, busy))
                    need[s] -= 1; new[t] += 1; added[t] += chunk(p); budget -= objs(p)
                    at[p["pgid"]] = m[1]
                    break
    newb, newn = Counter(), Counter()
    for m in moves:
        newb[m["s"]] += m["size"]; newn[m["s"]] += 1
    pct = lambda o, b=0: 100 * (df[o]["kb_used"] * 1024 + b) / (df[o]["kb"] * 1024) if df.get(o, {}).get("kb") else 0
    srcs = {s: (pct(s), pct(s, in_b[s] - out_b[s] - newb[s] - del_b[s]), out_now[s], newn[s], max(0, need[s])) for s in src}
    tgts = {t: (pct(t), use(t), in_now[t], new[t]) for t in new}
    return moves, need, (srcs, tgts), info, capped, deleting

def parallel(items, argv, get, label, workers=16):
    """{item: get(json)} of the ceph command argv(item), in parallel; an item that fails (down, timeout) is left out."""
    lock, done = threading.Lock(), [0]
    def one(i):
        try:
            r = subprocess.run([*argv(i), "-f", "json"], capture_output=True, text=True, timeout=30)
            if r.returncode == -signal.SIGINT:   # Ctrl-C hit the ceph child first
                raise KeyboardInterrupt
            return i, get(loads(r.stdout))
        except Exception:
            return i, None
        finally:
            with lock:
                done[0] += 1
                progress(f"# {label}: {done[0]}/{len(items)}")
    if not items:
        return {}
    ex = ThreadPoolExecutor(workers)
    try:
        out = {i: v for i, v in ex.map(one, items) if v is not None}
    finally:
        ex.shutdown(cancel_futures=True)         # Ctrl-C: do not start the rest
    progress()
    return out

def tell(osds, cmd, get, what):
    """{osd: get(json)} of `ceph tell osd.N <cmd>` in parallel; an OSD that fails (down, timeout) is left out."""
    return parallel(sorted(osds), lambda o: ["ceph", "tell", f"osd.{o}", *cmd], get,
                    f"asking {plural(len(osds), 'OSD')} for {what}")

def pri_slots(osds):
    """{osd: (used, max)} of the local (primary) backfill slots, from each OSD itself."""
    def get(d):
        d = d["local_reservations"]
        return len(d["in_progress"]) + sum(len(q["items"]) for q in d.get("queues", [])), d["max_allowed"]
    return tell(osds, ["dump_recovery_reservations"], get, "their backfill slots")

def freed(st, df, chunk, deleting, avg):
    """{osd: bytes its old PGs being deleted still free}: avg(osd) each, but at most its data minus the PGs it
    holds, because part of each old PG is already gone."""
    held = Counter()
    for p in st.pgs:
        for o in set(p["acting"]) | set(p["up"]):
            held[o] += chunk(p)
    return Counter({o: min(n * avg(o), max(0, df[o].get("kb_used_data", df[o]["kb_used"]) * 1024 - held[o]))
                    for o, n in deleting.items() if o in df})

def removing(osds):
    """{osd: old PGs it still deletes}, only the ones > 0: their %USE drops when that ends."""
    n = tell(osds, ["perf", "dump", "osd", "numpg_removing"], lambda d: d["osd"]["numpg_removing"],
             "old PGs they still delete")
    return {o: v for o, v in n.items() if v}

def pool_id(st, spec):
    """--pool (id or name) as a pool id, or None."""
    if spec is None:
        return None
    ids = [i for i, p in st.pools.items() if spec in (str(i), p.get("pool_name"))]
    return ids[0] if ids else sys.exit(f"unknown pool: {spec}")

def tier_of(st, tier):
    """OSD ids of a --device-class (its CRUSH device class), or None."""
    if not tier:
        return None
    cls = tier_class(st, tier)
    return {i for i, n in st.nodes.items() if n["type"] == "osd" and n.get("device_class") == cls}

def check_targets(st, t):
    if t and all(o in st.out for o in t):
        sys.exit("every --to target is down or out")
    return t

def do_drain(args):
    args.per_target, args.max_in = (math.inf if v is None else v for v in (args.per_target, args.max_in))
    progress("# reading the cluster ...")
    st = State(full=True, df=True)
    progress()
    moving_parts(st, args)
    pool, tier_osds = pool_id(st, args.pool), tier_of(st, args.tier)
    bad = unhealthy(st)
    if bad:
        print(c("33", f"# warning: {bad}"))
    if args.src:                                 # a host or a range: every OSD in it, all of its PGs
        args.src = {o: n for k, n in args.src.items() for o in ([k] if isinstance(k, int) else sorted(st.resolve(k)))}
    if args.from_host_ids:
        args.src = {o: None for o in sorted(host_osds(st, args.from_host_ids, args.tier))}
    excl = excluded(st, args)
    targets = osd_list(st, args.to, args.to_host_ids, args.tier)    # None: every OSD of the class and root
    if targets is not None:
        targets = check_targets(st, targets) - excl
    if targets is not None and not targets:
        sys.exit("no target left after --exclude-osds")
    moves, need, (srcs, tgts), info, capped, deleting = drain_plan(
        st, args.src, targets, per_target=args.per_target, max_use=args.max_use, pool=pool, usage_ge=args.usage_ge,
        goal=args.goal if args.goal is not None else max(0, (args.usage_ge or 0) - 2), max_out=args.max_out, tier_osds=tier_osds, max_in=args.max_in,
        budget=budget(st, args.max_misplaced), exclude=excl)
    notes = {o: f"deleting {plural(n, 'old PG')}" for o, n in deleting.items() if o in srcs}
    if args.goal is None and args.usage_ge is not None:
        args.goal = max(0, args.usage_ge - 2)
    if args.usage_ge is not None:
        print(c("1", f"# drain: {plural(len(srcs), 'OSD')} >= {args.usage_ge:g}% to below {args.goal:g}%, "
                     f"{plural(len(tgts), 'target')} used"))
    if args.usage_ge is not None and not info:
        print(f"# no OSD >= {args.usage_ge:g}% stays above {args.goal:g}% after its moves")
    left = {s: n for s, n in need.items() if n > 0 and s not in st.out}
    full = tgts and all(n >= args.per_target or n + r >= args.max_in for _, _, r, n in tgts.values())
    warn = rule_warn(st, pool, tier_osds) + [f"# osd.{s}: down or out, it has no PG to move"
                                             for s, n in need.items() if n > 0 and s in st.out]
    if args.src:                                 # PGs on the sources that drain cannot move now: not in the plan
        why = Counter("not active+clean (moving, degraded or inconsistent)" if not is_clean(p) else
                      "CRUSH rule with more than one choose or take step" for p in st.pgs
                      if (set(p["up"]) | set(p["acting"])) & set(args.src) and pool in (None, pool_of(p["pgid"]))
                      and (not is_clean(p) or st.fd.get(pool_of(p["pgid"]), "") is None))
        warn += [f"# {plural(n, 'PG')} on the sources not moved: {w}" for w, n in why.items()]
    if left:
        warn.append(f"# {plural(len(left), 'OSD')} still {'wants' if len(left) == 1 else 'want'} {plural(sum(left.values()), 'move')}: " +
                    (f"--max-misplaced {args.max_misplaced:g}% reached" if capped else
                     f"every target got its --per-target {args.per_target} / --max-in {args.max_in}; run again "
                     "when these moves are done, or raise --per-target" if full else "no valid clean PG/target left"))
    finish(args, moves, warn, srcs, tgts, notes, st)

def do_remove(args):
    """Empty OSDs for good, each PG moving once: plan like drain --from, then set the FLAGS, crush weight 0,
    pin every PG to its place before (restore) or to its drain target, unset the FLAGS. Later
    `ceph orch osd rm --zap` moves no data and removes them fast: CRUSH never picks an OSD with weight 0, so taking
    it out changes no mapping."""
    progress("reading the cluster (osd dump, osd tree, pg dump) ...")
    st = State(full=True, df=True)
    moving_parts(st, args)
    srcs = sorted(st.resolve(args.osds))
    pace(args, st, srcs)
    found = find_resume(st, srcs)
    if found and found[1]:
        return resume_remove(args, st, found[0], found[1])
    if found:
        print(c("33", f"# {found[0]} is an unfinished remove of these OSDs, not resumed: {found[2]}"))
    tier_osds = tier_of(st, args.tier)
    for o in srcs:
        if o in st.out - st.marked_out and st.weight(o) > 0:
            sys.exit(f"osd.{o} is down but still in: run `ceph osd out {o}`, wait until no PG is peering, then run remove again")
    # out, but it still has weight (a dead disk): no PG to move, but its purge would lower the host weight and move others
    mapped = {o for p in st.pgs for o in p["up"]}
    gone = [o for o in srcs if o in st.marked_out and st.weight(o) > 0 and (args.force or o not in mapped)]
    # an OSD of the host removed before: weight 0 and in no up set; its old copies (acting) move off by themselves
    idle = [o for o in srcs if not st.usable(o) and o not in mapped and o not in gone]
    if idle and len(idle) == len(srcs):
        sys.exit(f"{', '.join(f'osd.{o}' for o in idle)}: weight 0 and no PG maps to it; nothing to do "
                 f"({NAME} recovery-status --osds shows its old copies moving off)")
    if idle:
        print(c("33", f"# skipped {', '.join(f'osd.{o}' for o in idle)}: weight 0 and no PG maps to it "
                      "(old copies on it still move off by themselves)"))
        srcs = [o for o in srcs if o not in idle]
    live = [o for o in srcs if o not in gone]
    for o in live:
        if o in st.marked_out and st.weight(o) > 0:
            n = sum(o in p["up"] for p in st.pgs)
            sys.exit(f"osd.{o} is out, but {plural(n, 'PG')} still {'lists' if n == 1 else 'list'} it: wait until no PG is peering "
                     "and run remove again; --force when the PG is stale and stays so")
        if not st.usable(o):
            sys.exit(f"osd.{o}: down, out or crush weight 0 already; remove must run before ceph orch osd rm or a reweight")
    bad = unhealthy(st) if live else unhealthy(st, BAD[2:])   # only dead OSDs: their PGs are degraded, that is normal
    if bad and not args.force:
        sys.exit(f"stopped: {bad} (--force to run anyway)")
    excl = excluded(st, args)
    targets = osd_list(st, args.to, args.to_host_ids, args.tier)
    if targets is not None:
        targets = check_targets(st, targets) - excl
    moves, need, rows_s, rows_t, deleting = [], {}, {}, {}, {}
    if live:
        progress(f"planning where the PGs of {plural(len(live), 'OSD')} go ...")
        moves, need, (rows_s, rows_t), _, _, deleting = drain_plan(
            st, {o: None for o in live}, targets, per_target=math.inf, max_use=args.max_use, tier_osds=tier_osds,
            max_in=math.inf, exclude=excl, ask_slots=False,   # every PG moves at once: no need to ask hundreds of primaries
            every_copy=True)
    notes = {o: f"deleting {plural(n, 'old PG')}" for o, n in deleting.items() if o in rows_s}
    warn = rule_warn(st, None, tier_osds)
    left = sum(n for n in need.values() if n > 0)
    copies = lambda n: f"{n} PG cop{'y' if n == 1 else 'ies'}"     # a PG can have a copy on more than one of the OSDs
    if left:
        warn += [f"# {copies(n)} found no target ({w}): CRUSH picks the place"
                 for w, n in no_target(st, moves, live, targets, excl, tier_osds, args.max_use).items()]
    why = Counter("not active+clean" if not is_clean(p) else "CRUSH rule with more than one choose or take step" for p in st.pgs
                  if set(p["up"]) & set(srcs) and (not is_clean(p) or st.fd.get(pool_of(p["pgid"]), "") is None))
    warn += [f"# {plural(n, 'PG')} on the OSDs not planned ({w}): they go where CRUSH puts them" for w, n in why.items()]
    if gone or bad:                              # the other PGs: with want = up, command() fails when no pin is possible
        n = sum(st.command(p["pgid"], p["up"], p["up"])[0] is None for p in st.pgs if not set(p["up"]) & set(srcs))
        if n:
            warn.append(f"# {plural(n, 'PG')} cannot be pinned (another OSD is down, or the CRUSH rule is not supported): "
                        "CRUSH can give them a new target")
    progress()
    if live:
        print(c("1", f"# remove: {plural(len(live), 'OSD')} to empty for good, {plural(len(rows_t), 'target')} used"))
    if gone:
        n = sum(p["up"] != p["acting"] for p in st.pgs)
        print(c("1", f"# {', '.join(f'osd.{o}' for o in gone)}: out, but it still has crush weight, so its purge would move other PGs"))
        print(f"# remove takes the weight away and pins {'the other PGs' if live else 'every PG'} back: "
              f"no new target, also for the {plural(n, 'PG')} that move or rebuild now\n"
              "# (only an EC PG whose OSDs would swap places cannot be pinned; the end report shows them)")
    finish(args, moves, warn, rows_s, rows_t, notes, st, plan_only=True)
    names = ", ".join(f"osd.{o}" for o in srcs)
    classes = {st.nodes[o].get("device_class") for o in srcs}
    dstep, dsleep = min((STEP.get(x, STEP[None]) for x in classes), key=lambda d: (d[0] or math.inf, -d[1]))
    step = dstep if args.step is None else args.step
    step_sleep = dsleep if args.step_sleep is None else args.step_sleep
    dflt = "default for " + "/".join(sorted(x or "?" for x in classes)) + "; "
    groups = [srcs[i:i + step] for i in range(0, len(srcs), step)] if step else [srcs]
    npin = sum(bool(set(p["up"]) & set(srcs)) for p in st.pgs)   # about every PG on the OSDs gets a pin
    per = BATCH or npin or 1
    batches = -(-npin // per)
    # MAP_SETTLE per new map; the mons take changes in rounds of ~1 s; ~3 s per batch to see that no PG is peering
    flags_min = (len(groups) * MAP_SETTLE + (len(groups) - 1) * step_sleep + npin / min(WORKERS, per)
                 + batches * 3 + max(0, batches - 1) * SLEEP + 10) / 60
    rw = (f"{plural(step, 'OSD')} at a time, {step_sleep:g} s wait between them" if len(groups) > 1 else "all at once")
    print(c("1", f"# with --apply it does these steps (about {max(1, round(flags_min))} min for {plural(npin, 'pin')}, "
                 "more if CRUSH moves other PGs; no backfill or recovery in the cluster during this time):"))
    print(f"#   1. ceph osd set {', '.join(FLAGS)}\n"
          f"#   2. crush weight 0 for the {plural(len(srcs), 'OSD')}, {rw}"
          + " (" + (dflt if args.step is None and args.step_sleep is None and len(groups) > 1 else "") + "--step, --step-sleep)\n"
          f"#      {' '.join(f'osd.{o}' for o in srcs)}\n"
          f"#      after each one it waits until no PG is peering; it stops if new slow ops come\n"
          f"#   3. pin every PG back to where it is" + (", or to its planned target\n" if live else " (or where it goes now)\n") +
          f"#      {BATCH or 'all'} per batch, {WORKERS} at a time, {SLEEP:g} s between batches"
          + f" ({PACED}--batch, --concurrency, --sleep)\n"
          f"#   4. ceph osd unset {', '.join(FLAGS)}: "
          + (f"the {plural(len(moves), 'move')} start as backfill" if live else "backfill and recovery go on") + ", and the script ends\n"
          f"# Ctrl-C asks: continue, stop (pin what is done, unset the flags) or stop now (keep the flags; run the same command again to resume)")
    print(c("2", "# later" + by_hand(live, gone)))
    if left and args.apply and not args.force:   # CRUSH may have no place for them either: they would lose a copy
        sys.exit(f"stopped: {copies(left)} found no target; fix --max-use / --to / --exclude-osds, remove fewer hosts at once, "
                 "or --force to let CRUSH place them")
    if not args.apply:
        return print(c("33", "# dry run: add --apply to run it (-v shows each PG)"))
    args.yes or ask(f"set the crush weight of {names} to 0" + (f" and start {plural(len(moves), 'move')}" if live else "") + " now?")
    say("reading the cluster again: only what is still valid runs ...")
    st = State(full=True)                        # where every PG is now; a planned PG that changed is left to CRUSH
    now = {p["pgid"]: p for p in st.pgs}
    for o in srcs:
        if o in gone and (o not in st.marked_out or not st.weight(o)):
            sys.exit(f"osd.{o}: in again or crush weight 0 now; nothing changed")
        if o not in gone and not st.usable(o):
            sys.exit(f"osd.{o}: down, out or crush weight 0 now; nothing changed")
    keep = [m for m in moves if m["pg"] in now and is_clean(now[m["pg"]]) and now[m["pg"]]["up"] == m["up"]]
    for pg in dict.fromkeys(m["pg"] for m in moves if m not in keep):
        print(c("33", f"# drop {pg}: it changed since the plan, it goes where CRUSH puts it"))
    moves = keep
    snap = {pg: p["up"] for pg, p in now.items()}
    old_items, weights = dict(st.items), {o: st.weight(o) for o in srcs}
    # the flags hold the backfill, and the log-based recovery of small PGs (done in seconds otherwise), until the
    # pins are in; a flag that was set before stays set
    flags = (ceph("osd", "dump") or {}).get("flags", "").split(",")
    own = [f for f in FLAGS if f not in flags]
    path = os.path.join(tempfile.gettempdir(), f"{NAME}-remove-{time.strftime('%Y%m%d-%H%M%S')}.json")
    run_remove(args, srcs, groups, step_sleep, moves, snap, old_items, weights, own, path, [], gone)

def no_target(st, moves, srcs, targets, excl, tier_osds, max_use):
    """{reason: copies on srcs that the plan of remove gave no target}"""
    done, at, out = {(m["pg"], m["s"]) for m in moves}, {m["pg"]: m["want"] for m in moves}, Counter()
    free = {o for o in st.nodes if o >= 0 and st.usable(o)} if targets is None else targets
    free = {o for o in free - excl - set(srcs) if tier_osds is None or o in tier_osds}
    for p in st.pgs:
        pg, fd = p["pgid"], st.fd.get(pool_of(p["pgid"]), "")
        if fd is None or not is_clean(p) or tier_osds is not None and not set(p["up"]) <= tier_osds:
            continue                             # not planned at all: another message
        for s in set(p["up"]) & set(srcs):
            if (pg, s) not in done:
                full = any(remove_move(st, p, s, t, at.get(pg, p["up"])) for t in free)
                out[f"--max-use {max_use:g}: every OSD that can take it is too full" if full else
                    f"no free {fd} left for it: failure domain, --to, --exclude-osds"] += 1
    return out

def by_hand(live, gone):
    """The commands that remove leaves to the user."""
    ids = lambda osds: " ".join(map(str, osds))
    out = ", you run these by hand (the script does not remove any OSD):"
    if live:
        out += (f"\n#   watch the moves:  {NAME} recovery-status --osds {','.join(map(str, live))}"
                f"\n#   any time:         ceph orch osd rm {ids(live)} --zap   (it waits until the OSDs are empty; "
                "moves no data, so it is fast)")
    if gone:
        out += (f"\n#   when its PGs are rebuilt or moved: ceph orch osd rm {ids(gone)}   (cephadm; moves no data)"
                f"\n#     without cephadm: " + "; ".join(f"ceph osd purge {o} --yes-i-really-mean-it" for o in gone))
    return out

def run_remove(args, srcs, groups, step_sleep, moves, snap, old_items, weights, own, path, zero0, gone):
    """The part of remove that changes the cluster: flags, one reweight per round, pins, unset. zero0 and no groups:
    a resume (the OSDs are at weight 0 already, only pin and unset)."""
    slow0 = slow_ops()
    if slow0:
        print(c("33", "# warning: the cluster has slow ops (SLOW_OPS) already; only new ones stop the reweights"))
    touched, todo, skipped, zero, stop, keep, up_now = set(), [], [], list(zero0), "", False, snap
    if groups:                                   # a state file for a rerun after kill -9 (resume_remove reads it)
        save_state(path, srcs, zero, own, snap, moves, old_items, weights)
    try:
        for f in own if groups else []:          # a resume: the flags are set already
            say(f"step 1/4: ceph osd set {f}")
            run_cmd(["ceph", "osd", "set", f])
        for i, grp in enumerate(groups):
            if i:                                # between reweights: sleep, stop on new slow ops
                say(f"step 2/4: sleeping {step_sleep:g} s before round {i + 1}/{len(groups)} (--step-sleep)")
                for k in range(math.ceil(step_sleep)):
                    progress(f"# sleeping, {step_sleep - k:.0f} s left")
                    try:
                        time.sleep(min(1, step_sleep - k))
                    except KeyboardInterrupt:
                        choice = pause(zero, srcs)
                        if choice != "c":
                            stop, keep = "interrupted", choice == "k"
                            break
                progress()
                if stop:
                    break
                if slow_ops() and not slow0:
                    stop = "new slow ops (SLOW_OPS)"
                    break
            for o in grp:
                say(f"step 2/4: ceph osd crush reweight osd.{o} 0" + (f"   (round {i + 1}/{len(groups)})" if len(groups) > 1 else ""))
                try:
                    ok, err = run_cmd(["ceph", "osd", "crush", "reweight", f"osd.{o}", "0"])
                except KeyboardInterrupt:        # it may have reached the mon: pin this OSD too (the undo file sets its weight back)
                    zero.append(o)
                    raise
                if not ok:
                    print(c("31", f"# FAILED crush reweight osd.{o}: {err}"))
                    stop = f"crush reweight osd.{o} failed"
                    break
                zero.append(o)
                save_state(path, srcs, zero, own, snap, moves, old_items, weights)
            if stop:
                break
            say("step 2/4: waiting until no PG has them in its up set and none is peering ...")
            t0 = time.time()                     # the new map is in pg dump when no PG has these OSDs in up any more
            old_up, up_now = up_now, {}          # a dead OSD is in no up set: wait up to 3 x MAP_SETTLE for any change
            settle = MAP_SETTLE if set(grp) - set(gone) else 3 * MAP_SETTLE
            while True:
                try:
                    pgs = ceph("pg", "dump", "pgs_brief")      # one call: up sets and states
                    pgs = pgs["pg_stats"] if isinstance(pgs, dict) else pgs
                    n = sum(bool(set(p["up"]) & set(zero)) for p in pgs)
                    busy = busy_pgs(pgs)
                    up_now = {p["pgid"]: p["up"] for p in pgs}
                    # a fixed minimum: pg dump has no osdmap epoch, and with a drained OSD n is 0 at once
                    if not n and not busy and time.time() - t0 >= (settle if up_now == old_up else MAP_SETTLE):
                        say(f"step 2/4: the new map is in after {time.time() - t0:.0f} s")
                        break
                    if time.time() - t0 > MAP_WAIT:
                        stop = f"after {MAP_WAIT} s still {plural(n, 'PG')} on the OSDs and {busy} peering"
                        break
                    progress(f"# waiting for the new map: {plural(n, 'PG')} still on the OSDs, {busy} peering")
                    time.sleep(3)
                except KeyboardInterrupt:
                    choice = pause(zero, srcs)
                    if choice != "c":
                        stop, keep = "interrupted", choice == "k"
                        break
            progress()
            if stop:
                break
    finally:
        try:                                     # also after Ctrl-C or an error: pin what is done, then unset the flags
            exc = sys.exc_info()[0]
            if keep:
                raise StopIteration              # "k": no pins, the flags stay set (handled below)
            if stop or exc:
                why = stop or ("interrupted" if exc is KeyboardInterrupt else f"error ({exc.__name__})")
                print(c("31", f"\n# stopped: {why}; no more reweights, pinning the OSDs done so far before the flags are unset"))
            plan_snap = dict(snap)               # the plan of the reweighted OSDs; every other PG stays where it is
            for m in moves:                      # the last move of a PG has the targets of all its copies
                plan_snap[m["pg"]] = [t if s in zero else s for s, t in zip(snap[m["pg"]], m["want"])]
            last = None
            for attempt in range(4 if zero else 0):   # pin: restore to the plan, again until nothing changes
                todo, skipped = plan(State(), "restore", plan_snap, None)
                jobs = [(pg, cmd) for pg, _, _, cmd in todo]
                if not jobs or {j[0] for j in jobs} == last:
                    break
                last = {j[0] for j in jobs}
                touched |= last
                say(f"step 3/4: pin pass {attempt + 1}: {plural(len(jobs), 'PG')}")
                try:
                    apply_jobs(jobs, f"pin pass {attempt + 1}", args.verbose)
                except KeyboardInterrupt:        # c: pin on (the next pass sends what is left); s: stop pinning; k: keep the flags
                    choice = pause(zero, srcs)
                    if choice == "k":
                        keep = True
                        raise StopIteration
                    if choice == "s":
                        break
                    last = None
                    continue
                time.sleep(10)                   # let the mons publish the new map
        except StopIteration:
            pass
        except KeyboardInterrupt:                # Ctrl-C again while pinning: stop now, the flags stay set
            keep = True
        except BaseException as e:               # ceph failing while pinning: the flags still go
            print(c("31", f"# pinning did not finish ({type(e).__name__} {e}): some PGs go where CRUSH puts them; "
                          "the undo file below sets everything back"))
        finally:
            unset = []
            old_int = signal.signal(signal.SIGINT, signal.SIG_IGN)   # a late Ctrl-C must not stop the unset or the undo file
            try:
                for f in [] if keep else own:
                    say(f"step 4/4: ceph osd unset {f}")
                    if run_cmd(["ceph", "osd", "unset", f])[0]:
                        unset.append(f)
                    else:
                        print(c("31", f"# FAILED: run `ceph osd unset {f}` by hand, nothing moves while it is set"))
                write_undo("remove", [(pg, old_items.get(pg, [])) for pg in sorted(touched)],
                           [f"ceph osd crush reweight osd.{o} {weights[o]}" for o in zero])
            finally:
                signal.signal(signal.SIGINT, old_int)
            if keep:
                print(c("33", f"\n# stopped now: {' and '.join(own) or 'the flags'} stay set, so nothing moves (degraded PGs do not recover either)\n"
                              f"#   resume: run the same command again; it finds {path}, pins the PGs and unsets the flags\n"
                              f"#   or unset them by hand: {'; '.join('ceph osd unset ' + f for f in own)} "
                              "(the PGs not pinned then go where CRUSH puts them)\n"
                              "#   or put the weights back with the undo file above, wait until the PGs are not remapped, then unset the flags"))
            elif len(unset) == len(own):
                try:
                    os.remove(path)
                except OSError:
                    pass
    if keep:
        sys.exit(1)                              # the message above says what to do
    print(c("33" if todo or skipped else "32", f"# {len(touched) - len(todo)} of {plural(len(touched), 'pinned PG')} have the planned up set"
          + (f", {len(skipped)} could not be pinned (they move where CRUSH puts them)" if skipped else "")))
    for s in skipped[:10]:
        print(c("33", f"#   {s}"))
    if zero and not keep:
        print("# now" + by_hand([o for o in zero if o not in gone], [o for o in zero if o in gone]))
    if (stop or not groups) and len(zero) < len(srcs):
        print(c("33", f"# not reweighted: {', '.join(f'osd.{o}' for o in srcs if o not in zero)}; run remove again for them"))
    if stop.startswith("interrupted"):
        sys.exit("stopped: interrupted")

def pause(zero, srcs):
    """Ctrl-C while it waits: ask what to do. c = go on, s = stop the normal way (pin, unset the flags),
    k = stop now and keep the flags. Ctrl-C again = k; no answer in 2 min (or no terminal) = s."""
    print(c("33", f"\n# paused: {len(zero)} of {len(srcs)} OSDs are at weight 0, the flags are set, nothing moves while you decide\n"
                  "#   c  continue (Ctrl-C was a mistake)\n"
                  "#   s  stop: pin what is done, unset the flags (the normal stop)\n"
                  "#   k  stop now, keep the flags set (rerun to resume, or put the weights back)"))
    try:
        while sys.stdin.isatty():
            print("# your choice [c/s/k] (no answer in 2 min = s): ", end="", flush=True)
            if not select.select([sys.stdin], [], [], 120)[0]:
                break
            ans = sys.stdin.readline().strip().lower()
            if ans in ("c", "s", "k"):
                return ans
    except KeyboardInterrupt:
        return "k"
    print("\n# no answer: stopping the normal way")
    return "s"

def save_state(path, srcs, zero, own, snap, moves, old_items, weights):
    """What a rerun needs after kill -9: the up sets from before, the plan, the old pins and weights."""
    d = dict(time=time.time(), srcs=srcs, zero=zero, own=own, snap=snap, plan={m["pg"]: [m["s"], m["want"]] for m in moves},
             old=old_items, weights=weights)
    try:
        with open(path + ".tmp", "w") as f:
            json.dump(d, f)
        os.replace(path + ".tmp", path)
    except OSError as e:
        print(c("33", f"# cannot write {path}: {e} (a rerun after kill -9 will not find the state)"))

def find_resume(st, srcs):
    """(path, state, None) of a remove of these OSDs that stopped with its flags still set; (path, None, why) when
    the file is there but the cluster is not as it left it; None without a file."""
    for path in sorted(glob.glob(os.path.join(tempfile.gettempdir(), f"{NAME}-remove-*.json")), reverse=True):
        try:
            d = json.load(open(path))
            if os.stat(path).st_uid != os.getuid():       # only our own files
                continue
            rest = set(srcs) - set(d["srcs"])             # OSDs removed before (skipped by the run) are not in the file
            if not set(d["srcs"]) <= set(srcs) or any(st.weight(o) > 0 for o in rest):
                continue
            age = time.time() - d["time"]
            flags = set((ceph("osd", "dump") or {}).get("flags", "").split(","))
            weights = {int(k): v for k, v in d["weights"].items()}
            back = [o for o in d["zero"] if st.weight(o) > 0]
            if age > 24 * 3600:                  # the time of the last reweight: the pins after it can take hours
                return path, None, f"it is {age / 3600:.0f} h old"
            if not set(d["own"]) <= flags or not flags & set(FLAGS):
                return path, None, "the flags are not set any more"
            if back:
                return path, None, f"{', '.join(f'osd.{o}' for o in back)} has weight again"
            d["weights"] = weights
            return path, d, None
        except (OSError, ValueError, KeyError):
            continue
    return None

def resume_remove(args, st, path, d):
    zero, age = d["zero"], (time.time() - d["time"]) / 60
    print(c("33", f"# found an unfinished remove from {age:.0f} min ago: {len(zero)} of {len(d['srcs'])} OSDs at weight 0, "
                  f"{' and '.join(d['own']) or 'the flags'} still set ({path})\n"
                  "# resume = pin their PGs and the side moves, then unset the flags (a normal stop); for the other OSDs run remove again after that"))
    now = {p["pgid"]: p["up"] for p in st.pgs}
    n = sum(now.get(pg) != up for pg, up in d["snap"].items())
    print(c("33", f"# {plural(n, 'PG')} differ from the snapshot of the first run: they are pinned back (or to their planned target)"))
    if not args.apply:
        return print(c("33", "# add --apply to resume"))
    if args.yes:
        sys.exit("not resumed with --yes: run it without --yes to answer, or unset the flags by hand and start over")
    ask("resume now?")
    moves = [dict(pg=pg, s=s, want=w) for pg, (s, w) in d["plan"].items()]
    old = {pg: [tuple(x) for x in v] for pg, v in d["old"].items()}
    run_remove(args, d["srcs"], [], 0, moves, d["snap"], old, d["weights"], d["own"], path, zero,
               [o for o in d["srcs"] if o in st.marked_out])

def slow_ops():
    """True when `ceph health` has SLOW_OPS (blocked client ops)."""
    try:
        return "SLOW_OPS" in (ceph("health") or {}).get("checks", {})
    except (SystemExit, KeyError):
        return False

def host_osds(st, spec, tier):
    """OSD ids of the hosts with these numbers (the last number in the host name, like status
    --host-ids): "13,18-20". With --device-class only OSDs of that class; two hosts with one number need --device-class."""
    if not spec:
        return set()
    nums = set()
    for part in spec.split(","):
        a, _, b = part.strip().partition("-")
        if not a.isdigit() or b and not b.isdigit():
            sys.exit(f"host ids must look like 13 or 18-20: {spec}")
        nums |= set(range(int(a), int(b or a) + 1))
    cls = tier_class(st, tier) if tier else None
    out = set()
    for n in sorted(nums):
        hosts = [h for h in st.nodes.values() if h["type"] == "host"
                 and (m := re.search(r"(\d+)\D*$", h["name"])) and int(m[1]) == n]
        osds = {o for h in hosts for o in h.get("children", []) if o in st.nodes
                and (cls is None or st.nodes[o].get("device_class") == cls)}
        names = sorted({h["name"] for h in hosts for o in h.get("children", []) if o in osds})
        if not names:
            sys.exit(f"no host with number {n}" + (f" in device class {tier}" if tier else ""))
        if len(names) > 1:
            sys.exit(f"host number {n} matches {', '.join(names)}: add --device-class or use the full host name")
        out |= osds
    return out

def osd_list(st, spec, host_ids, tier):
    """OSDs of an OSD list (ids, ranges, CRUSH names) plus a --...-host-ids list, or None when both are empty."""
    if not spec and not host_ids:
        return None
    return (st.resolve(spec) if spec else set()) | host_osds(st, host_ids, tier)

def excluded(st, args):
    return osd_list(st, args.exclude_osds, args.exclude_host_ids, args.tier) or set()

def table(title, rows, notes, left, pgs):
    """One line per OSD: %USE now -> after, PGs now -> after, moves running and new (and still wanted);
    red - = out, green + = in."""
    sign, col = ("-", "31") if left else ("+", "32")
    num = lambda n, w: c(col, f"{sign}{n}".rjust(w)) if n else f"{0:>{w}}"
    left = left and any(r[4:] and r[4] for r in rows.values())     # LEFT: moves still wanted but not planned
    print(c("1", f"  {title:<8} {'USE%':>5} → {'AFTER':<5} {'PGS':>5} → {'AFTER':<5} {'RUNNING':>7} {'NEW':>4}" + (f" {'LEFT':>5}" if left else "")))
    for o, (now, after, run, new, *rest) in sorted(rows.items(), key=lambda x: x[1][0], reverse=left):
        more = rest[0] if rest else 0
        print(f"  osd.{o:<4} {pct_c(now)} → {pct_c(after, '<5')} {pgs[o][0]:>5} → {pgs[o][1]:<5} {num(run, 7)} {num(new, 4)}"
              + (f" {c('33', f'{more:5}') if more else f'{more:5}'}" if left else "") + (c("2", f"  {notes[o]}") if notes.get(o) else ""))

def finish(args, moves, warn, srcs, tgts, notes={}, st=None, plan_only=False):
    """Sources and targets (-v: also each PG, its command and undo); with --apply ask, read again, check and run."""
    extra = bool(moves) and "su" in moves[0]
    if moves and args.verbose:
        print(c("1", f"{'PG':9} {'from → to':12} {'primary':>7} {'slots need/max':>14} {'size':>8}"
                     + (f" {'from %':>7} {'to %':>6}" if extra else "")))
    for m in moves if args.verbose else []:
        frm, to = c("31", f"{m['s']:>4}"), c("32", f"{m['t']:<4}")
        print(f"{m['pg']:9} {frm} → {to} {m['primary']:>7} {m['pri']:>14} {human(m['size']):>8}"
              + (f" {m['su']:7.1f} {m['tu']:6.1f}" if extra else ""))
    # PGs on the OSD (the PGS of `ceph osd df`) now, and when the running and the new moves are done
    d = Counter()
    for m in moves:
        d[m["s"]] -= 1; d[m["t"]] += 1
    pgn, ro, ri = (getattr(st, k, Counter()) for k in ("pgn", "run_out", "run_in"))
    pgs = {o: (pgn[o], pgn[o] - ro[o] + ri[o] + d[o]) for o in {*srcs, *tgts}}
    if srcs:
        table("SOURCE", srcs, notes, True, pgs)
    if tgts:
        table("TARGET", tgts, {}, False, pgs)
    for w in warn:
        print(c("33", w))
    if not moves:
        return None if plan_only else print("# nothing to do")
    if args.verbose and not plan_only:
        print(c("1", "# commands:"))
        for m in moves:
            print(" ".join(upmap_cmd(m["pg"], m["new"])))
        print(c("33", "# undo one PG (its old pairs):"))
        for m in moves:
            print(c("2", " ".join(upmap_cmd(m["pg"], m["old"]))))
    mis = lambda add=0: f"{100 * (st.misplaced + add) / st.copies:.2f}%"
    print(c("1", f"# {plural(len(moves), 'new move')}, {human(sum(m['size'] for m in moves))}")
          + (c("2", f", misplaced {mis()} → {mis(sum(m['objs'] for m in moves))} (estimate)") if st and st.copies else ""))
    if plan_only:
        return
    pace(args, st, {m["s"] for m in moves} | {m["t"] for m in moves})
    batch_note(len(moves))
    if not args.apply:
        return print(c("33", "# dry run: add --apply to run it (-v shows each PG, its command and its undo)"))
    args.yes or ask(f"apply these {plural(len(moves), 'move')} now?")
    print("# reading the cluster again: only what is still valid runs", flush=True)
    st = State(full=True)                        # read again: only run what is still valid
    bad = unhealthy(st)
    if bad and args.cmd == "balance" and not args.force:
        sys.exit(f"stopped: {bad} now (--force to run anyway)")
    df, _, _, in_now, _, out_b, in_b, _ = load(st)
    now = {p["pgid"]: p for p in st.pgs}
    ok, n, add, left = [], Counter(), Counter(), budget(st, args.max_misplaced)
    for m in moves:
        p, t = now.get(m["pg"]), m["t"]
        valid = rebuild(st, p) == (m["s"], False) if p and args.cmd == "balance-degraded" else p and is_clean(p)
        if not (valid and p["up"] == m["up"] and st.items.get(m["pg"], []) == m["old"]
                and drain_move(st, p, m["s"], t) == (m["new"], m["want"])):
            print(c("33", f"# drop {m['pg']}: it changed since the plan"))
        elif in_now[t] + n[t] >= args.max_in and args.cmd != "balance-degraded" or 100 * (df[t]["kb_used"] * 1024 - out_b[t] + in_b[t] + add[t]
                                                       + m["size"]) / (df[t]["kb"] * 1024) >= args.max_use:
            print(c("33", f"# drop {m['pg']}: osd.{t} gets more data now (--max-in/--max-use)"))
        elif m["objs"] > left:
            print(c("33", f"# drop {m['pg']}: misplaced is higher now (--max-misplaced)"))
        else:
            ok.append(m); n[t] += 1; add[t] += m["size"]; left -= m["objs"]
    if not ok:
        sys.exit("nothing left to apply")
    write_undo(args.cmd, [(m["pg"], m["old"]) for m in ok])
    apply_jobs([(m["pg"], upmap_cmd(m["pg"], m["new"])) for m in ok], "applied", args.verbose)
    print("# waiting 10 s for the new OSD map, then checking the up sets", flush=True)
    time.sleep(10)                               # let the mons publish the new map
    st = State()
    up = {p["pgid"]: p["up"] for p in st.pgs}
    bad = [m["pg"] for m in ok if not same_up(st, m["pg"], up.get(m["pg"]), m["want"])]
    print(c("33" if bad else "32", f"# {len(ok) - len(bad)} of {plural(len(ok), 'PG')} have the planned up set" + (": wrong " + " ".join(bad) if bad else "")))

TIE = 0.05    # balance: moves within 5% of the best gain count as equal; then fewer pairs, free slot, even primaries

def balance_plan(st, tier_osds, *, targets=None, band=1, max_moves=None, usage_ge=None, max_out=3, max_in=8,
                 per_target=2, max_use=85, pool=None, budget=math.inf):
    """Greedy on the projected %USE (running moves count as done): move one clean shard at a time off the
    fullest OSD above mean+band (onto the emptiest below mean-band when none is above), the move that
    lowers sum(size * (use - mean)^2) most, with no target above mean+band and no source below mean-band.
    The mean is per CRUSH root (moves stay inside one), over the roots that hold the device class's PGs."""
    df, chunk, out_now, in_now, busy, out_b, in_b, clean = load(st, pool, tier_osds)
    roots = {st.root.get(o) for p in st.pgs if pool in (None, pool_of(p["pgid"])) for o in p["up"] if o in tier_osds}
    osds = [o for o in sorted(tier_osds) if df.get(o, {}).get("kb") and st.usable(o) and st.root[o] in roots]
    size = {o: df[o]["kb"] * 1024 for o in osds}
    used = {o: df[o]["kb_used"] * 1024 - out_b[o] + in_b[o] for o in osds}
    clean = [p for p in clean if set(p["up"]) <= used.keys()]
    mine = {o: [] for o in osds}
    for p in clean:
        for o in p["up"]:
            mine[o].append(p)
    deleting = removing({o for o in osds if mine[o]})   # old PGs still being deleted: their space comes back by itself
    # only for sources: after a cancel a target deletes empty PGs; as full chunks they would overfill it
    fr = freed(st, df, chunk, deleting, lambda o: sum(map(chunk, mine[o])) / len(mine[o]))
    tot, cap = Counter(), Counter()
    for o in osds:
        tot[st.root[o]] += used[o] - fr[o]; cap[st.root[o]] += size[o]
    mean = {o: 100 * tot[st.root[o]] / cap[st.root[o]] for o in osds}
    lo, hi = {o: m - band for o, m in mean.items()}, {o: m + band for o, m in mean.items()}
    pct = lambda o, add=0: 100 * (used[o] - fr[o] + add) / size[o]     # as a source: deletes count as done
    tpct = lambda o, add=0: 100 * (used[o] + add) / size[o]            # as a target: what it holds now
    view = lambda o: max(pct(o), min(tpct(o), mean[o]))   # deletes bring it down to the mean at most, never under the band
    before = {o: view(o) for o in osds}
    tgts = [t for t in osds if targets is None or t in targets]
    new_in, new_out, planned, slots, asked, moves, done, stuck = Counter(), Counter(), Counter(), {}, set(), [], set(), {}
    capped = False
    real = lambda o: 100 * df[o]["kb_used"] / df[o]["kb"]   # %USE now, like drain and status
    may_send = lambda s: (usage_ge is None or round(real(s), 1) >= usage_ge) and not new_in[s]
    slot = lambda s: out_now[s] + new_out[s] < max_out
    room = lambda t: new_in[t] < per_target and in_now[t] + new_in[t] < max_in
    dev = lambda o: view(o) - mean[o]
    # The plan works on one read of the cluster, so these answers never change while it plans: work each out once.
    size_of, ok = {p["pgid"]: chunk(p) for p in clean}, functools.cache(st.target_ok)
    dm_memo = {}
    def dm(p, s, t):                             # equal OSDs put thousands of moves in the tie band, every move
        k = (p["pgid"], s, t)
        if k not in dm_memo:
            dm_memo[k] = drain_move(st, p, s, t)
        return dm_memo[k]
    extra = Counter()                            # {(pool, osd): primaries above its fair share, PGs / copies}
    for p in st.pgs:
        extra[pool_of(p["pgid"]), p["up_primary"]] += 1
        up = [o for o in p["up"] if o != NONE]
        for o in up:
            extra[pool_of(p["pgid"]), o] -= 1 / len(up)
    carry = lambda p, s: (p["up_primary"] == s) - 1 / len(p["up"])     # what the shard on s takes along to its target
    def evens(p, s, t):                          # how much the move lowers the sum of extra^2
        pl, c = pool_of(p["pgid"]), carry(p, s)
        return 2 * c * (extra[pl, s] - extra[pl, t] - c)
    def rank(m):
        slot_state, load = slot_rank(slots, planned, busy, m[1]["acting_primary"])
        return len(m[5]) - len(st.items.get(m[1]["pgid"], [])), slot_state, -evens(*m[1:4]), load, -m[0]
    shown = 0.0
    while max_moves is None or len(moves) < max_moves:
        if osds and time.monotonic() - shown > 0.5:   # a long plan (no --max-moves) shows where it is
            shown, now = time.monotonic(), {o: view(o) for o in osds}
            progress(f"# planning: {plural(len(moves), 'move')}, "
                     f"{sum(v > hi[o] for o, v in now.items())} OSDs over the band, "
                     f"{sum(v < lo[o] for o, v in now.items())} under, "
                     f"max {max(now.values()):.1f}%, min {min(now.values()):.1f}%")
        over = [o for o in osds if view(o) > hi[o] and o not in stuck and may_send(o) and slot(o)]
        under = [o for o in tgts if view(o) < lo[o] and o not in stuck and room(o) and not new_out[o]]
        if over:                                 # the fullest first, to any target
            x = max(over, key=dev)
            # a target above the band or at --max-use only gets fuller, so the checks below would refuse it anyway
            tg = [t for t in tgts if not new_out[t] and tpct(t) <= hi[t] and tpct(t) < max_use]
            cand = ((p, x, t) for p in mine[x] for t in tg)
        elif under:                              # then the emptiest, from any OSD above the mean
            x = min(under, key=dev)
            src = {s for s in osds if pct(s) > mean[s] and may_send(s)}   # once per OSD, not once per shard
            cand = ((p, s, x) for p in clean for s in p["up"] if s in src)
        else:
            break
        scored, blocked, cut = [], [], False
        for p, s, t in cand:
            b = size_of[p["pgid"]]
            if p["pgid"] in done or t in p["up"] or new_out[t] or not ok(s, t) \
                    or pct(s, -b) < lo[s] or tpct(t, b) > hi[t] or tpct(t, b) >= max_use:
                continue
            if objs(p) > budget:
                cut = True
                continue
            gain = 2 * b * ((used[s] - fr[s]) / size[s] - used[t] / size[t]) - b * b * (1 / size[s] + 1 / size[t])
            if gain > 0:
                (scored if room(t) and slot(s) else blocked).append((gain, p, s, t, b))
        best = []
        for gain, p, s, t, b in sorted(scored, key=lambda m: -m[0]):
            if best and gain < best[0][0] * (1 - TIE):
                break
            m = dm(p, s, t)
            if m:
                best.append((gain, p, s, t, b, *m))
        if not best and cut:                     # --max-misplaced: no PG fits any more
            capped = True
            break
        if not best:
            if any(dm(p, s, t) for _, p, s, t, _ in blocked):   # only the move limits stop it
                why = "targets full (--per-target/--max-in)" if over else f"sources at --max-out {max_out}"
                stuck.update({o: why for o in over or under if st.root[o] == st.root[x]})
            else:
                stuck[x] = "no valid clean PG/target left"
            continue
        if not asked:                            # first move: ask every primary at once, in parallel
            asked = {q["acting_primary"] for q in clean} | {m[1]["acting_primary"] for m in best}
            slots.update(pri_slots(asked))
        ask = {m[1]["acting_primary"] for m in best} - asked
        if ask:
            slots.update(pri_slots(ask)); asked |= ask
        gain, p, s, t, b, pairs, want = min(best, key=rank)
        used[s] -= b; used[t] += b
        extra[pool_of(p["pgid"]), s] -= carry(p, s); extra[pool_of(p["pgid"]), t] += carry(p, s)
        moves.append(new_move(st, p, s, t, b, pairs, want, slots, planned, busy, su=pct(s), tu=tpct(t)))
        done.add(p["pgid"]); new_out[s] += 1; new_in[t] += 1; budget -= objs(p)
    progress()
    def why(o):
        if o in stuck:
            return stuck[o]
        if view(o) > hi[o] and not slot(o):
            return f"--max-out {max_out}"
        if view(o) > hi[o] and usage_ge is not None and round(real(o), 1) < usage_ge:
            return "below --usage-ge"
        if view(o) < lo[o] and o not in tgts:
            return "not a target (--to/--exclude-osds)"
        if view(o) < lo[o] and not room(o):
            return "--per-target/--max-in"
        if capped:
            return "--max-misplaced"
        return f"--max-moves {max_moves}" if max_moves is not None else "no valid clean PG/target left"
    rows = ({s: (real(s), pct(s), out_now[s], new_out[s], 0) for s in new_out},
            {t: (real(t), tpct(t), in_now[t], new_in[t]) for t in new_in})
    return SimpleNamespace(moves=moves, rows=rows, deleting=deleting, use={t: (tpct(t), new_in[t], in_now[t]) for t in new_in}, mean=mean,
                           lo=lo, hi=hi, before=before, after={o: view(o) for o in osds}, stuck=stuck,
                           left={o: why(o) for o in osds if not lo[o] <= view(o) <= hi[o]})

def spread(use, r):
    """(over, under, max, min, stddev) of {osd: %USE}; stddev around the root mean, like `ceph osd df`."""
    return (sum(x > r.hi[o] for o, x in use.items()), sum(x < r.lo[o] for o, x in use.items()), max(use.values()),
            min(use.values()), math.sqrt(sum((x - r.mean[o]) ** 2 for o, x in use.items()) / len(use)))

def do_balance(args):
    args.per_target, args.max_in, args.max_out = (math.inf if v is None else v
                                                  for v in (args.per_target, args.max_in, args.max_out))
    progress("# reading the cluster ...")
    st = State(full=True, df=True)
    progress()
    moving_parts(st, args)
    pool, tier_osds = pool_id(st, args.pool), tier_of(st, args.tier)
    bad = unhealthy(st)
    if bad and not args.force:
        sys.exit(f"{bad}: balance waits for a healthy cluster (--force to run anyway)")
    targets = osd_list(st, args.to, args.to_host_ids, args.tier)
    if targets is not None:
        check_targets(st, targets)
    if args.exclude_osds or args.exclude_host_ids:
        targets = (tier_osds if targets is None else targets) - excluded(st, args)
    r = balance_plan(st, tier_osds, targets=targets, band=args.band,
                     max_moves=args.max_moves, usage_ge=args.usage_ge, max_out=args.max_out, max_in=args.max_in,
                     per_target=args.per_target, max_use=args.max_use, pool=pool, budget=budget(st, args.max_misplaced))
    if not r.before:
        sys.exit(f"no up+in OSD with PGs in tier {args.tier}")
    roots = sorted({st.root[o] for o in r.before})
    for rt in roots:
        g = [o for o in r.before if st.root[o] == rt]
        name = f" root {st.nodes[rt]['name']}" if len(roots) > 1 else ""
        print(f"# {args.tier}{name}: {plural(len(g), 'OSD')}, mean {r.mean[g[0]]:.1f}%, band {r.lo[g[0]]:.1f}% .. "
              f"{r.hi[g[0]]:.1f}%" + "")
    b, a = spread(r.before, r), spread(r.after, r)
    print(c("2", f"# over the band {b[0]} → {a[0]}, under {b[1]} → {a[1]}, max {b[2]:.1f}% → {a[2]:.1f}%, "
                 f"min {b[3]:.1f}% → {a[3]:.1f}%, stddev {b[4]:.2f} → {a[4]:.2f}"))
    groups = {}
    for o in sorted(r.left, key=lambda o: -abs(r.after[o] - r.mean[o])):
        groups.setdefault(r.left[o], []).append(f"osd.{o}={r.after[o]:.1f}%")
    warn = rule_warn(st, pool, tier_osds) + [
        f"# {plural(len(g), 'OSD')} still outside the band ({why}): " + " ".join(g[:12]) + (" ..." if len(g) > 12 else "")
        for why, g in groups.items()]
    notes = {o: f"deleting {plural(n, 'old PG')}" for o, n in r.deleting.items()}
    finish(args, r.moves, warn, *r.rows, notes, st=st)

def rebuild(st, p):
    """(the OSD that gets the missing copy, running) of a degraded PG; (None, why) when it cannot move; (None, None)
    when nothing is missing. Replicated: up minus acting; EC: the up OSD in a NONE slot of acting."""
    pg, up, act, state = p["pgid"], p["up"], p["acting"], set(p["state"].split("+"))
    if not state & {"degraded", "undersized"}:
        return None, None
    if state & {"peering", "unknown", "stale", "incomplete", "down"}:
        return None, "peering, unknown, stale, incomplete or down"
    pl = st.pools[pool_of(pg)]
    if pl.get("type") == 3:
        miss = act.count(NONE)
        new = [u for u, a in zip(up, act) if u != a and u != NONE]
    else:
        miss = pl.get("size", len(up)) - len([a for a in act if a != NONE])
        new = [u for u in up if u not in act and u != NONE]
    if not miss:
        return None, "recovering in place (acting = up): nothing to move"
    if not new:
        return None, "no OSD for the missing copy (a down OSD that is still in, or no CRUSH place)"
    if len(new) > 1 or miss > 1:
        return None, "more than one new OSD or missing copy"
    if st.fd.get(pool_of(pg), "") is None:
        return None, "CRUSH rule with more than one choose or take step"
    return new[0], bool(state & {"backfilling", "recovering"})

def degraded_plan(st, osds=None, targets=None, exclude=frozenset(), pool=None, tier_osds=None, max_in=2, max_use=85):
    """Per OSD that gets rebuilds: keep the running ones, then waiting ones while it has at most max_in incoming
    moves (backfills count) and stays below max_use; move the others to the OSD with the fewest incoming moves, then
    the emptiest (same class and root, another host, failure domain). Existing copies never move."""
    df, chunk, _, in_now, _, out_b, in_b, _ = load(st)
    use = lambda o, b=0: 100 * (df[o]["kb_used"] * 1024 - out_b[o] + in_b[o] + b) / (df[o]["kb"] * 1024)
    by, skip = {}, Counter()
    for p in st.pgs:
        if pool not in (None, pool_of(p["pgid"])) or tier_osds and not (set(p["up"]) | set(p["acting"])) - {NONE} <= tier_osds:
            continue
        n, run = rebuild(st, p)
        if n is None:
            if run:
                skip[run] += 1
        elif osds is None or n in osds:
            by.setdefault(n, []).append((p, run))
    pending = {}                                 # per OSD, the waiting rebuilds over --max-in / --max-use
    for n, rs in sorted(by.items()):
        rs.sort(key=lambda r: (not r[1], r[0]["pgid"]))      # running first: they always stay
        keep, others, b = len(rs), in_now[n] - len(rs), 0
        while keep and not rs[keep - 1][1] and (others + keep > max_in or use(n, b) >= max_use):
            keep -= 1
            pending.setdefault(n, []).append(rs[keep][0]); b -= chunk(rs[keep][0])
    cur, add = Counter(in_now), Counter()
    moves, nowhere, slots, planned, busy = [], 0, {}, Counter(), Counter()
    while pending:                               # the most crowded OSD first, one rebuild at a time
        n = max(pending, key=lambda o: (cur[o], -o))
        p = pending[n].pop(0)
        pending[n] or pending.pop(n)
        b = chunk(p)
        # a new OSD ends with at most --max-in incoming moves, or with fewer than the old OSD had: every move evens out
        cands = sorted((t for t in df if df[t].get("kb") and t not in p["up"] and t not in exclude
                        and (targets is None or t in targets) and (tier_osds is None or t in tier_osds)
                        and st.parent.get(t) != st.parent.get(n) and cur[t] + 1 <= max(max_in, cur[n] - 1)
                        and use(t, add[t] + b) < max_use),
                       key=lambda t: (cur[t], use(t, add[t])))
        pick = next(((t, m) for t in cands if (m := drain_move(st, p, n, t))), None)
        if not pick:
            nowhere += 1                         # it stays where it is
            continue
        t, (pairs, want) = pick
        moves.append(new_move(st, p, n, t, b, pairs, want, slots, planned, busy))
        moves[-1]["objs"] = 0                    # the copy is missing anyway: no new misplaced objects
        add[t] += b; add[n] -= b; cur[t] += 1; cur[n] -= 1
    rows = {o: (100 * df[o]["kb_used"] / df[o]["kb"], use(o, add[o]), in_now[o], cur[o])
            for o in {m["s"] for m in moves} | {m["t"] for m in moves}}
    return SimpleNamespace(moves=moves, rows=rows, skip=skip, nowhere=nowhere,
                           count=sum(map(len, by.values())), osds=len(by))

def do_balance_degraded(args):
    progress("# reading the cluster ...")
    st = State(full=True, df=True)
    progress()
    moving_parts(st, args)
    pool, tier_osds = pool_id(st, args.pool), tier_of(st, args.tier)
    targets = osd_list(st, args.to, args.to_host_ids, args.tier)
    if targets is not None:
        targets = check_targets(st, targets)
    args.max_misplaced = None                    # finish() reads it; a rebuild adds no misplaced objects
    r = degraded_plan(st, st.resolve(args.osds) if args.osds else None, targets, excluded(st, args), pool, tier_osds,
                      args.max_in, args.max_use)
    print(c("1", f"# {plural(r.count, 'rebuild')} of a missing copy to {plural(r.osds, 'OSD')}: "
                 f"{len(r.moves)} move to another OSD, the others stay")
          + c("2", f"  (each OSD keeps its running rebuilds, then up to --max-in {args.max_in} incoming moves, "
                   f"below --max-use {args.max_use:g}%)"))
    if r.rows:
        print(c("1", f"  {'OSD':<8} {'USE%':>5} → {'AFTER':<5} {'IN':>4} → {'AFTER':<5}") + c("2", "  IN: incoming moves, rebuilds and backfills"))
    for o, (now, after, i, j) in sorted(r.rows.items(), key=lambda x: -x[1][1]):
        print(f"  osd.{o:<4} {pct_c(now)} → {pct_c(after, '<5')} {i:>4} → {j:<5}")
    warn = [f"# {plural(n, 'degraded PG')} skipped: {why}" for why, n in r.skip.items()]
    if r.nowhere:
        warn.append(f"# {plural(r.nowhere, 'rebuild')} found no other OSD (--max-in, --max-use, failure domain, --to): they stay")
    finish(args, r.moves, warn, {}, {}, st=st)

def count(cast):                                 # argparse type: a number, 0 or more
    def check(s):
        v = cast(s)
        if v < 0:
            raise argparse.ArgumentTypeError(f"must be 0 or more: {s}")
        return v
    check.__name__ = cast.__name__
    return check

def osd_totals(s):        # --from 52:4,49:3, 130 (= all its PGs), a host or a range (all their PGs; resolved later)
    try:
        src = {int(o) if o.isdigit() else o: int(n[0]) if n else None
               for o, *n in (x.strip().split(":", 1) for x in s.split(",") if x.strip())}
    except ValueError:
        src = {}
    if not src or any(n is not None and (n < 0 or isinstance(o, str)) for o, n in src.items()):
        raise argparse.ArgumentTypeError(f"use OSD[:TOTAL], a host or a range, e.g. 130, 52:4,49:3, "
                                         f"node13 or 126-135 (a TOTAL needs one OSD id; not {s!r})")
    return src

def main(argv=None):
    fmt = lambda prog: argparse.RawDescriptionHelpFormatter(prog, max_help_position=30)
    ap = argparse.ArgumentParser(prog=NAME, description=__doc__, epilog=MAIN, formatter_class=fmt)
    sub = ap.add_subparsers(dest="cmd", required=True, metavar="command")
    to = "OSD ids, ranges (10-19), CRUSH bucket names (host, rack, root ...)"
    hostids = "13 or 18-20 (add --device-class when two classes share a number)"
    def apply_opts(p, pool=True):
        p.add_argument("--apply", action="store_true", help="make the change (default: only show the plan)")
        p.add_argument("--yes", action="store_true", help="do not ask before --apply")
        b, w, s = PACE["ssd"]
        p.add_argument("--concurrency", type=count(int), metavar="N",
                       help=f"ceph commands at the same time; with the number of --batch, a batch is one or two new osdmaps; "
                            f"1 = one osdmap per command (default {WORKERS}, ssd {w})")
        p.add_argument("--batch", type=count(int), metavar="N",
                       help=f"commands per batch; before the next batch it waits until no PG is peering "
                            f"(default {BATCH}, ssd {b}; 0 = all in one batch)")
        p.add_argument("--sleep", type=count(float), metavar="SEC",
                       help=f"also wait SEC seconds between two batches, before the peering check (default {SLEEP:g}, ssd {s:g})")
        if pool:
            p.add_argument("--pool", help="only this pool (id or name)")
    for name, helptext, positional in (("check", "count moves into and outside --to (read-only)", None),
                                       ("keep", "stop every move that does not go to --to", None),
                                       ("cancel-backfill", "stop moves: all, or those of --include-osds (like pgremapper)", ""),
                                       ("remap", "move one shard of one PG: remap PG FROM [TO]", "remap"),
                                       ("snapshot", "save every PG's up set (before a CRUSH change)", "file"),
                                       ("restore", "put PGs back to a snapshot", "file")):
        p = sub.add_parser(name, help=helptext, description=helptext, epilog=NOTES[name], formatter_class=fmt)
        if positional == "remap":
            p.add_argument("pg")
            p.add_argument("src", type=count(int), metavar="FROM")
            p.add_argument("dst", type=count(int), metavar="TO", nargs="?",
                           help="the new OSD (default: same class and root, other host, fewest incoming moves, then emptiest)")
        elif positional == "":
            p.add_argument("--include-osds", metavar="OSDS", help=f"only moves from or to these: {to}")
            p.add_argument("--include-host-ids", metavar="IDS", help=f"the same, by host number: {hostids}")
            p.add_argument("--exclude-osds", metavar="OSDS", help="leave the moves from or to these alone")
            p.add_argument("--exclude-host-ids", metavar="IDS", help=f"the same, by host number: {hostids}")
            p.add_argument("--source", action="store_true", help="--include/--exclude-osds match only the old OSD")
            p.add_argument("--target", action="store_true", help="--include/--exclude-osds match only the new OSD")
        elif positional:
            p.add_argument("arg", metavar=positional)
        else:
            p.add_argument("--to", dest="arg", metavar="TARGETS",
                           help=f'where moves may still go: {to}; "none" = nowhere (--to or --to-host-ids is needed)')
            p.add_argument("--to-host-ids", metavar="IDS", help=f"the same, by host number: {hostids}")
            if name == "check":
                p.add_argument("--pool", help="only this pool (id or name)")
                p.add_argument("--device-class", "--tier", dest="tier", metavar="CLASS", help="only PGs whose OSDs are all in this device class")
        if name in ("keep", "cancel-backfill"):
            p.add_argument("--exclude-backfilling", action="store_true",
                           help="leave PGs that are backfilling now alone: stop only the waiting ones (backfill_wait)")
        if name in ("restore", "keep", "cancel-backfill", "remap"):
            apply_opts(p, pool=name != "remap")
            if name != "remap":
                p.add_argument("--device-class", "--tier", dest="tier", metavar="CLASS", help="only PGs whose OSDs are all in this device class")
            p.add_argument("-v", "--verbose", action="store_true", help="also show each PG and its ceph command")
    helptext = "move clean PGs off full OSDs (--usage-ge) or off --from OSDs / hosts"
    p = sub.add_parser("drain", help=helptext, description=helptext, epilog=NOTES["drain"], formatter_class=fmt)
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--from", dest="src", type=osd_totals, metavar="OSDS",
                   help="130 = every clean PG off osd.130; node13 or 126-135 = off every OSD in it; "
                        "52:4 = 4 outgoing moves in all")
    g.add_argument("--from-host-ids", metavar="IDS", help=f"every OSD of these hosts: {hostids}")
    g.add_argument("--usage-ge", type=count(float), metavar="PCT",
                   help="instead of --from: every OSD at >= PCT %%USE that stays above --goal")
    p.add_argument("--goal", type=count(float), metavar="PCT",
                   help="with --usage-ge: moves until the OSD is below PCT (default: 2 below --usage-ge)")
    p.add_argument("--max-out", type=count(int), metavar="N",
                   help="max outgoing moves per source in all, running ones count (default no limit)")
    p.add_argument("--to", metavar="OSDS", help=f"only these targets (default: the emptiest of the device class): {to}")
    p.add_argument("--to-host-ids", metavar="IDS", help=f"the same, by host number: {hostids}")
    p.add_argument("--device-class", "--tier", dest="tier", metavar="CLASS", help="only PGs and targets of this device class")
    drain = p
    # argparse %-formats help but not description: "% ()" turns %% into % there too
    helptext = "even out the %%USE of a device class: move clean PG shards off the fullest"
    p = sub.add_parser("balance", help=helptext, description=helptext % (), epilog=NOTES["balance"], formatter_class=fmt)
    p.add_argument("--device-class", "--tier", dest="tier", metavar="CLASS", required=True, help="the OSDs to even out and the PGs to move")
    p.add_argument("--band", type=count(float), default=1, metavar="PCT",
                   help="goal: every OSD within the mean of its CRUSH root +- PCT %%USE (default 1)")
    p.add_argument("--max-moves", type=count(int), metavar="N", help="max new moves in this run (default no limit)")
    p.add_argument("--to", metavar="OSDS", help=f"only these targets (default: every OSD of the device class): {to}")
    p.add_argument("--to-host-ids", metavar="IDS", help=f"the same, by host number: {hostids}")
    p.add_argument("--usage-ge", type=count(float), metavar="PCT", help="only sources at >= PCT %%USE")
    p.add_argument("--max-out", type=count(int), metavar="N", help="max outgoing moves per source in all (default no limit)")
    p.add_argument("--force", action="store_true", help="run even when PGs are degraded or not active, or pg_num is changing")
    for p in (drain, sub.choices["balance"]):
        # one run plans everything; moves that cannot start at once wait in backfill_wait
        p.add_argument("--per-target", type=count(int), metavar="N", help="max new moves to each target (default no limit)")
        p.add_argument("--max-in", type=count(int), metavar="N",
                       help="skip a target with N incoming moves in all, running ones count (default no limit)")
        p.add_argument("--max-use", type=count(float), default=85, metavar="PCT",
                       help="skip a target at PCT %%USE after the moves (default 85)")
        p.add_argument("--exclude-osds", metavar="OSDS", help=f"never move data to these: {to}")
        p.add_argument("--exclude-host-ids", metavar="IDS", help=f"the same, by host number: {hostids}")
        p.add_argument("--max-misplaced", type=count(float), metavar="PCT",
                       help="stop planning above PCT %% misplaced (estimate; default no limit)")
        apply_opts(p)
        p.add_argument("-v", "--verbose", action="store_true", help="also show each PG, its ceph command and its undo")
    helptext = "spread the rebuilds of missing copies over more OSDs; existing copies never move"
    p = sub.add_parser("balance-degraded", help=helptext, description=helptext, epilog=NOTES["balance-degraded"], formatter_class=fmt)
    p.add_argument("--osds", metavar="OSDS", help=f"only the rebuilds that go to these OSDs now (default: all): {to}")
    p.add_argument("--to", metavar="OSDS", help=f"only these new OSDs (default: any of the class and root): {to}")
    p.add_argument("--to-host-ids", metavar="IDS", help=f"the same, by host number: {hostids}")
    p.add_argument("--exclude-osds", metavar="OSDS", help=f"never move a rebuild to these: {to}")
    p.add_argument("--exclude-host-ids", metavar="IDS", help=f"the same, by host number: {hostids}")
    p.add_argument("--device-class", "--tier", dest="tier", metavar="CLASS", help="only PGs whose OSDs are all in this device class")
    p.add_argument("--max-in", type=count(int), default=2, metavar="N",
                   help="incoming moves an OSD keeps, running ones count; a new OSD may go above it only while it has fewer than the old one (default 2)")
    p.add_argument("--max-use", type=count(float), default=85, metavar="PCT",
                   help="an OSD must stay below PCT %%USE after its rebuilds (default 85)")
    apply_opts(p)
    p.add_argument("-v", "--verbose", action="store_true", help="also show each PG, its ceph command and its undo")
    helptext = "empty OSDs for good: each PG moves once, then ceph orch osd rm --zap is fast"
    p = sub.add_parser("remove", help=helptext, description=helptext, epilog=NOTES["remove"], formatter_class=fmt)
    p.add_argument("osds", metavar="OSDS", help=f"the OSDs to empty: {to}")
    p.add_argument("--to", metavar="OSDS", help=f"only these targets (default: the emptiest of the device class): {to}")
    p.add_argument("--to-host-ids", metavar="IDS", help=f"the same, by host number: {hostids}")
    p.add_argument("--exclude-osds", metavar="OSDS", help=f"never move data to these: {to}")
    p.add_argument("--exclude-host-ids", metavar="IDS", help=f"the same, by host number: {hostids}")
    p.add_argument("--device-class", "--tier", dest="tier", metavar="CLASS", help="only targets of this device class")
    p.add_argument("--max-use", type=count(float), default=85, metavar="PCT",
                   help="skip a target at PCT %%USE after the moves (default 85)")
    p.add_argument("--force", action="store_true", help="run even when PGs are degraded, some PGs find no target, or pg_num is changing")
    p.add_argument("--step", type=count(int), metavar="N", help="OSDs per reweight, 0 = all at once (default 1)")
    p.add_argument("--step-sleep", type=count(float), metavar="SEC", help="seconds between reweights (default 10 for ssd, 0 for others)")
    apply_opts(p, pool=False)
    p.add_argument("-v", "--verbose", action="store_true", help="also show each PG and the pin commands")
    for p in sub.choices.values():
        p.add_argument("--no-color", action="store_true", help="no colors (also when not a terminal, or NO_COLOR is set)")
    ap.add_argument("--version", action="version", version=f"{NAME} {__version__}")
    for name, h in (("recovery-status", "show the PGs that are moving, per OSD (read-only)"), ("recovery-speed", "show or set the recovery speed"),
                    ("completion", "print the bash or zsh completion script: completion bash|zsh")):
        sub.add_parser(name, help=h)   # help only: __main__ sends these words to their own module
    args = ap.parse_args(argv)
    if args.cmd in ("keep", "check") and not (args.arg or args.to_host_ids):
        ap.error(f"{args.cmd} needs --to or --to-host-ids")
    global COLOR
    COLOR = COLOR and not args.no_color
    if args.cmd == "cancel-backfill":
        args.arg = {"include": args.include_osds, "exclude": args.exclude_osds,
                    "source": args.source, "target": args.target}
    elif args.cmd == "remap":
        args.arg, args.pool = (args.pg, args.src, args.dst), None
    try:
        {"snapshot": do_snapshot, "check": do_check, "drain": do_drain, "balance": do_balance, "remove": do_remove,
         "balance-degraded": do_balance_degraded}.get(args.cmd, do_plan)(args)
    except (KeyboardInterrupt, EOFError):
        sys.exit("\nstopped: commands printed above may have run, run again to see what is left")

if __name__ == "__main__":
    main()
