#!/usr/bin/env python3
"""Self-check for `ceph-upmapper drain` and `balance` with fake ceph output. Run: python3 tests/test_upmap.py"""
from collections import Counter
import math, contextlib, copy, importlib.util, io, itertools, os, sys
from types import SimpleNamespace

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))
sys.dont_write_bytecode = True
os.environ["CEPH_TIERS"] = "flash=ssd,disks=hdd"     # own names for device classes, read when the script loads
import ceph_upmapper.upmap as bg
from ceph_upmapper.common import on_disk
RUN_ALL = bg.run_all
RUN_CEPH, RUN_CMD = bg.ceph, bg.run_cmd
import subprocess
import tempfile; os.chdir(tempfile.mkdtemp())
tempfile.tempdir = os.getcwd()                 # --apply writes its undo file to the temp folder: here a folder of its own
bg.pri_slots = lambda osds: {}                 # never call a real ceph tell
bg.removing = lambda osds: {}
HELD, bg.held = bg.held, lambda pgs: {}        # never call a real ceph pg query

# 8 hosts h0..h7, osd 2i and 2i+1 on host i. Pool 1: replicated, host. Pool 2: EC 2+1, osd. Pool 3: EC 4+2, host.
TREE = {"nodes": [{"id": -1, "name": "default", "type": "root", "children": [-10 - i for i in range(8)]}]
        + [{"id": -10 - i, "name": f"h{i}", "type": "host", "children": [2 * i, 2 * i + 1]} for i in range(8)]
        + [{"id": o, "name": f"osd.{o}", "type": "osd", "device_class": "hdd"}
           for o in range(16)]}
RULES = [{"rule_id": 0, "steps": [{"op": "take", "item_name": "default"}, {"op": "chooseleaf_firstn", "type": "host"}, {"op": "emit"}]},
         {"rule_id": 1, "steps": [{"op": "take", "item_name": "default"}, {"op": "choose_indep", "type": "osd"}, {"op": "emit"}]}]
POOLS = [{"pool": 1, "crush_rule": 0, "type": 1, "size": 3},
         {"pool": 2, "crush_rule": 1, "type": 3, "erasure_code_profile": "ec21", "size": 3},
         {"pool": 3, "crush_rule": 0, "type": 3, "erasure_code_profile": "ec42", "size": 6}]
GB = 1 << 30

def pg(pgid, up, acting=None, state="active+clean", gb=1, objs=0, mis=0):
    acting = acting or up
    return {"pgid": pgid, "up": up, "acting": acting, "acting_primary": acting[0], "state": state,
            "up_primary": next((o for o in up if o != bg.NONE), -1),
            "stat_sum": {"num_bytes": gb * GB, "num_objects": objs, "num_object_copies": objs * len(up),
                         "num_objects_misplaced": mis}}

def fake(pgs, items=None, use=None, tree=TREE, gib=None, down=(), disk=None, out=()):
    """Install a fake ceph(); pgs may be a list of PG lists, one per read."""
    reads = pgs if pgs and isinstance(pgs[0], list) else [pgs]
    dump = {"epoch": 7, "pools": POOLS, "osds": [{"osd": o, "up": int(o not in down), "in": int(o not in out)} for o in range(16)],
            "pg_upmap_items": [{"pgid": k, "mappings": [{"from": f, "to": t} for f, t in v]}
                               for k, v in (items or {}).items()]}
    kb = lambda o: (gib or {}).get(o, 100) << 20  # 100 GiB disks unless gib says other
    data = {"osd dump": dump, "osd tree": tree, "osd crush rule dump": RULES,
            "osd df": {"nodes": [{"id": o, "kb": kb(o), "kb_used": int(kb(o) * (use or {}).get(o, 10) / 100),
                                  "utilization": (use or {}).get(o, 10), "pgs": sum(o in p["acting"] for p in reads[0])}
                                 for o in range(16)]},
            "balancer status": {"active": False, "mode": "upmap"}, "pg dump osds": disk or {"pool_statfs": []},
            "osd erasure-code-profile get ec21": {"k": "2", "m": "1"},
            "osd erasure-code-profile get ec42": {"k": "4", "m": "2"}}
    def ceph(*a):
        a = " ".join(a)
        if a.startswith("pg dump pgs"):
            return {"pg_stats": reads.pop(0) if len(reads) > 1 else reads[0]}
        return data[a]
    bg.ceph = ceph

def plan(pgs, src, to, items=None, per=2, max_use=85, use=None, **kw):
    fake(pgs, items, use)
    moves, need, *_ = bg.drain_plan(bg.State(full=True), src, set(to), per_target=per, max_use=max_use, **kw)
    return {m["pg"]: m for m in moves}, need

def check(name, cond):
    print(("ok   " if cond else "FAIL ") + name)
    if not cond:
        check.failed = True
check.failed = False

# 1. PGs that copy (backfilling, backfill_wait, degraded) are never touched
m, _ = plan([pg("1.0", [0, 2, 6], [0, 2, 4], "active+remapped+backfilling"),
             pg("1.1", [0, 2, 8], [0, 2, 4], "active+remapped+backfill_wait"),
             pg("1.2", [0, 2, 4], state="active+recovery_wait+degraded"),
             pg("1.3", [0, 2, 4])], {0: 4}, [10, 12])
check("only the clean PG is moved", list(m) == ["1.3"])

# 1b. PGs of small pools (meta, log) are not moved: a move frees nothing
m, _ = plan([pg("1.0", [0, 2, 4], gb=0.001)] + [pg(f"1.{i}", [0, 2, 4]) for i in range(1, 4)], {0: 4}, [10, 12])
check("tiny PG is not picked, the big ones are", "1.0" not in m and len(m) == 3)
m, _ = plan([pg("1.0", [0, 2, 4], gb=0.001), pg("1.1", [0, 2, 6], gb=0)] + [pg(f"1.{i}", [0, 2, 4]) for i in range(2, 4)],
            {0: None}, [10, 12], per=4)
check("--from 0 (all of it): the tiny and the empty (omap only) PG move too", len(m) == 4)
m, _ = plan([pg(f"1.{i}", [0, 2, 4], gb=0) for i in range(6)] + [pg("1.9", [0, 2, 6], gb=10)], {0: None}, [10, 12], per=9,
            use={10: 10, 12: 11})
check("--from 0: empty PGs spread by PG count over 10 and 12 (3 and 4 with the big one), not all to the emptiest",
      sorted(Counter(x["t"] for x in m.values()).values()) == [3, 4])

# 1c. --from 0 (no total) = every clean PG of osd.0; --max-out caps it
m, need = plan([pg(f"1.{i}", [0, 2, 4]) for i in range(5)] + [pg("1.9", [6, 2, 8])], {0: None}, [10, 12, 14], per=math.inf, max_in=math.inf)
check("--from 0: all 5 clean PGs of osd.0 move, none left", len(m) == 5 and need[0] == 0)
m, _ = plan([pg(f"1.{i}", [0, 2, 4]) for i in range(5)], {0: None}, [10, 12, 14], per=math.inf, max_in=math.inf, max_out=2)
check("--from 0 --max-out 2: only 2 move", len(m) == 2)
check("--from parsing: 130 and 52:4", bg.osd_totals("130,52:4") == {130: None, 52: 4})

# 2. --per-target spreads; emptiest target first; --max-in skips a target with many incoming moves
six = [pg(f"1.{i}", [0, 2, 4]) for i in range(6)]
m, _ = plan(six, {0: 6}, [10, 12, 14], per=1)
check("per-target 1: one move per target", sorted(x["t"] for x in m.values()) == [10, 12, 14])
m, _ = plan(six, {0: 6}, [10, 12, 14], per=2)
check("per-target 2: two moves per target", sorted(x["t"] for x in m.values()) == [10, 10, 12, 12, 14, 14])
m, _ = plan(six, {0: 6}, [10, 12, 14], per=math.inf, max_in=math.inf)
check("no limit (drain default): every wanted move is planned, spread", len(m) == 6 and len({x["t"] for x in m.values()}) == 3)
busy10 = [pg("1.9", [10, 6, 8], [12, 6, 8], "active+remapped+backfilling")]
m, _ = plan(busy10 + [pg("1.0", [0, 2, 4])], {0: 1}, [10, 14, 15], use={14: 50, 15: 20})
check("emptiest target first (10 at 10%, even with 1 incoming)", [x["t"] for x in m.values()] == [10])
fake(busy10 + [pg("1.0", [0, 2, 4])], use={14: 50, 15: 20})
moves = bg.drain_plan(bg.State(full=True), {0: 1}, {10, 14, 15}, max_in=1)[0]
check("--max-in 1: target with 1 running incoming skipped", [x["t"] for x in moves] == [15])

# 3. --from TOTAL counts moves the source already has
m, need = plan([pg("1.9", [10, 2, 4], [0, 2, 4], "active+remapped+backfilling")] + six, {0: 3}, [12, 14])
check("existing outgoing move counts", len(m) == 2 and need[0] == 0)

m, need = plan([pg("1.9", [2, 7, 0], [2, 0, 6], "active+remapped+backfilling")] + six, {0: 1}, [12])
check("replicated: other order in up/acting is not a move of 0", len(m) == 1)

# 4. x->s pair is replaced by x->t
m, _ = plan([pg("1.5", [0, 2, 4])], {0: 1}, [10], items={"1.5": [(6, 0)]})
check("x->s becomes x->t", m["1.5"]["new"] == [(6, 10)] and m["1.5"]["want"] == [10, 2, 4])
check("restore is the old pair list", bg.upmap_cmd("1.5", m["1.5"]["old"])[-2:] == ["6", "0"])

# 5. x->s with x == t: the pair is removed
m, _ = plan([pg("1.5", [0, 2, 4])], {0: 1}, [6], items={"1.5": [(6, 0)]})
check("x == t removes the pair", m["1.5"]["new"] == [] and bg.upmap_cmd("1.5", [])[2] == "rm-pg-upmap-items")

# 6. target is already the From of a pair (pgremapper panic): skip, no crash
items = {"1.6": [(10, 8)]}
m, _ = plan([pg("1.6", [8, 2, 4])], {2: 1}, [10], items=items)
check("t is a From: skipped", m == {})
m, _ = plan([pg("1.6", [8, 2, 4])], {2: 1}, [10, 12], items=items)
check("t is a From: other target used", m["1.6"]["t"] == 12 and m["1.6"]["new"] == [(10, 8), (2, 12)])

# 7. failure domain: no two members on one host
m, _ = plan([pg("1.0", [0, 2, 4])], {0: 1}, [3, 5])
check("failure domain breaks: skipped", m == {})
m, _ = plan([pg("1.0", [0, 2, 4])], {0: 1}, [3, 5, 7])
check("failure domain: good target used", m["1.0"]["t"] == 7)

# 8. --max-use, EC chunk = PG bytes / k, replicated = full PG bytes
m, _ = plan([pg("1.0", [0, 2, 4]), pg("1.1", [0, 2, 4])], {0: 2}, [10, 12], use={10: 84, 12: 50})
check("max-use stops a full target", [x["t"] for x in m.values()] == [12, 12])
m, _ = plan([pg("2.0", [0, 1, 2], gb=10)], {0: 1}, [10], use={10: 79})
check("EC: chunk is bytes / k, fits", m["2.0"]["size"] == 5 * GB)
m, _ = plan([pg("1.0", [0, 2, 4], gb=10)], {0: 1}, [10], use={10: 79})
check("replicated: full PG bytes, does not fit", m == {})

# 9. EC pool with failure domain osd: two shards on one host is fine, a shard twice is not
m, _ = plan([pg("2.0", [0, 1, 2])], {0: 1}, [1, 3])
check("EC osd domain: moves to 3 on host h1", m["2.0"]["want"] == [3, 1, 2])

m, _ = plan([pg("1.0", [0, 2, 4]), pg("2.0", [0, 1, 2])], {0: 2}, [10, 12])
fake([pg("1.0", [0, 2, 4]), pg("2.0", [0, 1, 2])])
moves = bg.drain_plan(bg.State(full=True), {0: 2}, {10, 12}, pool=2)[0]
check("--pool limits the PGs", len(m) == 2 and [x["pg"] for x in moves] == ["2.0"])

# 10. prefer the PG whose primary copies the fewest PGs now
busy4 = [pg(f"1.{9 + i}", [4, 8, 12], [4, 8, 14], "active+remapped+backfilling") for i in range(2)]
m, _ = plan(busy4 + [pg("1.0", [4, 0, 2]), pg("1.1", [6, 0, 2])], {0: 1}, [10])
check("quiet primary preferred", list(m) == ["1.1"])

# 11. --apply reads again and drops a PG that started to copy
first = [pg("1.0", [0, 2, 4]), pg("1.1", [0, 6, 8])]
second = [pg("1.0", [0, 2, 4], state="active+clean+scrubbing"), pg("1.1", [0, 6, 8], [0, 6, 4], "active+remapped+backfilling")]
after = [pg("1.0", [10, 2, 4], [0, 2, 4], "active+remapped+backfill_wait"), second[1]]
fake([first, second, after])
ran = []
bg.run_cmd = lambda cmd: (ran.append(cmd), (True, ""))[1]
bg.time.sleep = lambda s: None
args = SimpleNamespace(cmd="drain", verbose=False, src={0: 2}, to="10,12", per_target=2, max_use=85, pool=None, apply=True, yes=True,
                       usage_ge=None, goal=88, max_out=3, tier=None, max_in=8, exclude_osds=None, exclude_host_ids=None, to_host_ids=None, from_host_ids=None, max_misplaced=None)
out = io.StringIO()
with contextlib.redirect_stdout(out):
    bg.do_drain(args)
check("apply: changed PG dropped, clean one applied",
      ran == [["ceph", "osd", "pg-upmap-items", "1.0", "0", "10"]] and "drop 1.1" in out.getvalue())
check("apply: up set checked after", "1 of 1 PG have the planned up set" in out.getvalue())

# 11b. --batch: commands go out in batches; before the next batch it waits until no PG is peering
calls, states = [], [["active+peering"], ["active+clean"]]
bg.run_all = lambda jobs, label, show: (calls.append(len(jobs)), [])[1]
bg.busy_pgs = lambda: states.pop(0).count("active+peering") if states else 0
bg.time.sleep = lambda s: None
bg.BATCH = 2
with contextlib.redirect_stdout(io.StringIO()):
    bg.apply_jobs([(str(i), []) for i in range(5)], "t", False)
check("--batch 2: 5 commands go out as 2+2+1, waits for peering between", calls == [2, 2, 1] and not states)
bg.BATCH, bg.run_all = 50, RUN_ALL

# 12. --usage-ge/--goal: sources and move counts are computed; --max-out caps the total per source
fake([pg(f"1.{i}", [0, 2 * i + 2, 2 * i + 4], gb=2) for i in range(5)], use={0: 95, 2: 89})
moves, need, _, info, *_ = bg.drain_plan(bg.State(full=True), None, {12, 14}, usage_ge=90, goal=88, max_out=2)
check("goal: osd.0 95% needs ceil(7 GiB / 2 GiB) = 4, osd.2 at 89% not a source",
      set(info) == {0} and info[0][2] == 4 and round(info[0][1]) == 95)
check("goal: --max-out 2 caps the total", len(moves) == 2 and all(m["s"] == 0 for m in moves))
fake([pg("1.9", [8, 6, 12], [0, 6, 12], "active+remapped+backfilling", gb=2)]
     + [pg(f"1.{i}", [0, 2 * i + 2, 2 * i + 4], gb=2) for i in range(5)], use={0: 95})
moves, _, _, info, *_ = bg.drain_plan(bg.State(full=True), None, {12, 14}, usage_ge=90, goal=88, max_out=2)
check("goal: a source with 1 running move gets 1 new with --max-out 2", len(moves) == 1 and info[0][3:] == (1, 1))

# 13. a PG whose primary has a free slot (real reservation dump) goes first
bg.pri_slots = lambda osds: {0: (3, 3), 6: (0, 3)}
m, _ = plan([pg("1.0", [0, 2, 4]), pg("1.1", [6, 0, 8])], {0: 1}, [10])
check("slots: primary with a free slot preferred", list(m) == ["1.1"] and m["1.1"]["pri"] == "0/3")

# 14. --tier: only PGs whose members are all in the tier, only targets of the tier (osd 12-15 are outside the tier)
fake([pg("1.0", [0, 2, 4]), pg("1.1", [0, 12, 4])])
moves = bg.drain_plan(bg.State(full=True), {0: 2}, {10, 14}, tier_osds=set(range(12)))[0]
check("tier: ssd target and mixed PG skipped", [(m["pg"], m["t"]) for m in moves] == [("1.0", 10)])

# 15. balance: 100 GiB disks, tier hdd = osd 0-11 on h0-h5 unless said otherwise
def bal(pgs, use, tier=range(12), items=None, tree=TREE, gib=None, **kw):
    fake(pgs, items, use, tree, gib)
    return bg.balance_plan(bg.State(full=True), set(tier), **{"band": 2, **kw})     # the cases are built for +-2

host = lambda o: o // 2
def sane(r):
    """host failure domain, one move per PG, no target above mean+band, no source below mean-band"""
    return (all(len({host(o) for o in m["want"]}) == len(m["want"]) for m in r.moves)
            and len({m["pg"] for m in r.moves}) == len(r.moves)
            and all(m["tu"] <= r.hi[m["t"]] + 1e-9 and m["su"] >= r.lo[m["s"]] - 1e-9 for m in r.moves))

rep = [pg(f"1.{i}", [0, 2, 4 + i % 8], gb=2) for i in range(30)]           # osd 0 and 2 in every PG
r = bal(rep, {0: 70, 2: 60}, max_moves=1)
check("balance: fullest first (osd.0 at 70% before osd.2 at 60%)", [m["s"] for m in r.moves] == [0])
r = bal(rep, {0: 70, 2: 60}, max_out=10)
b, a = bg.spread(r.before, r), bg.spread(r.after, r)
check("balance: max deviation and stddev go down", a[2] < b[2] and a[4] < b[4] and len(r.moves) > 6)
check("balance: replicated host domain, no overshoot, one move per PG", sane(r))
check("balance: mean is sum used / sum size", abs(r.mean[0] - (70 + 60 + 10 * 10) / 12) < 1e-9)

ec = [pg(f"3.{i}", [0, 2, 4, 6, 8, 10][i % 6:] + [0, 2, 4, 6, 8, 10][:i % 6], gb=8) for i in range(24)]
r = bal(ec, {0: 60, 6: 55}, tier=range(16), max_moves=40)
check("balance: EC 4+2 host domain holds, chunk = bytes / 4", r.moves and sane(r) and r.moves[0]["size"] == 2 * GB)
r = bal(ec, {0: 60, 6: 55})                                                # 6 hosts only: just the sibling OSD
check("balance: EC 4+2 on 6 hosts only moves inside the host", r.moves and all(host(m["s"]) == host(m["t"]) for m in r.moves))

rep1 = [pg(f"1.{50 + i}", [1, 3, 4 + i % 8], gb=1) for i in range(10)]
r = bal([pg("1.20", [1, 2, 4], [0, 2, 4], "active+remapped+backfilling", gb=8)] + rep + rep1, {0: 20})
check("balance: running move counts (osd.0 20% -> 12% in the band, osd.1 10% -> 18% over it)",
      round(r.before[0]) == 12 and round(r.before[1]) == 18 and {m["s"] for m in r.moves} == {1})

moving = [pg("1.0", [0, 2, 6], [0, 2, 4], "active+remapped+backfilling"),
          pg("1.1", [0, 2, 4], state="active+remapped+backfill_wait"),
          pg("1.2", [0, 2, 4], state="active+recovery_wait+degraded"),
          pg("1.3", [0, 2, 4], state="active+clean+scrubbing+deep")]
r = bal(moving, {0: 70})
check("balance: only clean PGs (scrubbing counts as clean)", [m["pg"] for m in r.moves] == ["1.3"])

r = bal([pg("1.1", [0, 2, 4], gb=2), pg("1.0", [0, 2, 4], gb=2)], {0: 70}, items={"1.0": [(6, 0)]}, max_moves=1)
check("balance: removing a pair wins when the gain is equal", r.moves[0]["pg"] == "1.0" and r.moves[0]["new"] == [])
bg.pri_slots = lambda osds: {0: (1, 1), 6: (0, 1)}
r = bal([pg("1.0", [0, 2, 4], gb=2), pg("1.1", [6, 0, 8], gb=2)], {0: 70}, max_moves=1)
check("balance: free primary slot wins when the gain is equal", r.moves[0]["pg"] == "1.1" and r.moves[0]["pri"] == "0/1")

# 15b. balance: with equal gain and slots, the move that evens the primaries (osd.0 is the fullest, all PGs are on it)
lead, member = [pg(f"1.{i}", [0, 2, 4], gb=2) for i in range(5)], [pg(f"1.{10 + i}", [6, 0, 8], gb=2) for i in range(5)]
r = bal(member[:1] + lead, {0: 70}, max_moves=1)
check("balance: a free primary slot goes before even primaries", r.moves[0]["pg"] == "1.10")
bg.pri_slots = lambda osds: {}
r = bal(member[:1] + lead, {0: 70}, max_moves=1)
check("balance: primary of too many PGs: a PG it is primary of moves", r.moves[0]["pg"] in {p["pgid"] for p in lead})
r = bal(lead[:1] + member, {0: 70}, max_moves=1)
check("balance: primary of too few PGs: a PG it is not primary of moves", r.moves[0]["pg"] in {p["pgid"] for p in member})
r = bal([dict(member[0], stat_sum={"num_bytes": 3 * GB})] + lead, {0: 70}, max_moves=1)
check("balance: more bytes still win over even primaries", r.moves[0]["pg"] == "1.10")
aff = [dict(pg(f"3.{i}", [0, 2, 4, 6, 8, 10], gb=8), up_primary=2) for i in range(2)]    # primary-affinity: not the first
own = [dict(pg(f"3.{10 + i}", [2, 0, 4, 6, 8, 10], gb=8), up_primary=0) for i in range(4)]
r = bal(aff + own, {0: 70}, tier=range(16), max_moves=1)
check("balance: the primary is up_primary, not the first OSD (EC with primary-affinity)", r.moves[0]["pg"] in {p["pgid"] for p in own})
other = [pg(f"3.{i}", [0, 2, 4, 6, 8, 10], gb=8) for i in range(9)]
r = bal(lead[:1] + member + other, {0: 70}, tier=range(16), pool=1, max_moves=1)
check("balance: primaries count per pool (osd.0: too few in pool 1, too many in pool 3)", r.moves[0]["pg"] in {p["pgid"] for p in member})

r = bal(rep, {0: 70, 2: 60}, max_moves=2)
check("balance: --max-moves", len(r.moves) == 2 and r.left[0] == "--max-moves 2")
r = bal([pg("1.20", [1, 6, 8], [0, 6, 8], "active+remapped+backfilling", gb=1)] + rep, {0: 70}, max_out=2)
check("balance: --max-out 2 with 1 running: 1 new", sum(m["s"] == 0 for m in r.moves) == 1 and r.left[0] == "--max-out 2")
r = bal([pg("1.20", [11, 6, 8], [10, 6, 8], "active+remapped+backfilling", gb=0)] + rep, {0: 70}, max_in=1)
check("balance: --max-in 1 skips a target with 1 running incoming", r.moves and 11 not in {m["t"] for m in r.moves})
r = bal(rep, {0: 70}, per_target=1)
check("balance: --per-target 1", r.moves and len({m["t"] for m in r.moves}) == len(r.moves))
r = bal(rep, {0: 70}, max_use=11)
check("balance: --max-use blocks every target", r.moves == [] and 0 in r.stuck)
r = bal(rep + [pg("1.40", [0, 12, 4], gb=2)], {0: 70}, max_moves=40)
check("balance: --tier: no ssd target, no mixed PG", r.moves and all(m["t"] < 12 and m["pg"] != "1.40" for m in r.moves))
r = bal(rep + ec, {0: 70}, tier=range(16), pool=3)
check("balance: --pool 3", r.moves and all(m["pg"].startswith("3.") for m in r.moves))
r = bal(rep, {0: 70}, targets={8, 9})
check("balance: --to", r.moves and {m["t"] for m in r.moves} <= {8, 9})
r = bal(rep, {0: 70, 2: 60, 4: 30}, usage_ge=65)
check("balance: --usage-ge 65: osd.2 at 60% is no source", r.moves and {m["s"] for m in r.moves} == {0})

mixed = [pg(f"1.{i}", [0, 2, 4 + i % 8], gb=8 if i % 2 else 2) for i in range(30)]
r = bal(mixed, {0: 70})
check("balance: an 8 GiB move would push the target over mean+band: only 2 GiB ones", r.moves and sane(r)
      and {m["size"] for m in r.moves} == {2 * GB})
r = bal(mixed, {o: 40 for o in range(12)} | {0: 45.5, 11: 30})
check("balance: an 8 GiB move would push the source under mean-band: only 2 GiB ones", r.moves and sane(r)
      and {m["size"] for m in r.moves} == {2 * GB})
r = bal([pg(f"1.{i}", [0, 2, 10]) for i in range(3)] + [pg(f"1.{10 + i}", [3, 1, 4]) for i in range(3)],   # osd.1 leads none: first target
        {o: 38.5 for o in range(12)} | {0: 50, 11: 20}, max_out=1)
check("balance: an OSD that gets a new move sends none", r.moves[0]["t"] == 1 and all(m["s"] != 1 for m in r.moves)
      and len(r.moves) > 1)
r = bal([pg("1.0", [2, 4, 6], gb=8)] + [pg(f"1.{1 + i}", [0, 8, 6], gb=2) for i in range(3)],
        {o: 40 for o in range(12)} | {2: 45.9, 0: 45.8, 11: 30}, band=5)
check("balance: an OSD that sends a new move gets none (osd.2 at 37.9% after its move)",
      r.moves[0]["s"] == 2 and len(r.moves) > 1 and not {m["s"] for m in r.moves} & {m["t"] for m in r.moves})

r = bal([pg("1.0", [0, 2, 4])], {0: 42.1, 6: 40.9, 2: 39.64, 4: 39.64, 8: 39.64, 10: 39.64},
        tier=[0, 2, 4, 6, 8, 10], gib={0: 25}, targets={6})
check("balance: no move that makes it worse (1 GiB = 4% of a 25 GiB source, 1% of the target)",
      r.moves == [] and 0 in r.stuck)

r = bal(rep, {o: 40 for o in range(12)})
check("balance: all equal: no move", r.moves == [] and r.left == {})
r = bal(rep, {o: 40 for o in range(12)} | {0: 41.5, 1: 38.5})
check("balance: all within mean +-2: no move", r.moves == [] and r.left == {})

r = bal([pg(f"1.{i}", [0, 2, 4], gb=2) for i in range(5)] + [pg(f"1.{10 + i}", [6, 8, 10], gb=2) for i in range(5)],
        {0: 70, 6: 60}, targets={3, 5})
check("balance: stuck source (every target breaks the host domain) is skipped, the next one moves",
      0 in r.stuck and r.left[0] == "no valid clean PG/target left" and r.moves and {m["s"] for m in r.moves} == {6})

r = bal(rep, {o: 42 for o in range(11)} | {11: 20})
check("balance: nothing over the band: fills the OSD under it",
      r.moves and {m["t"] for m in r.moves} == {11} and sane(r))

tree = copy.deepcopy(TREE)
tree["nodes"][0]["children"].remove(-17)                                  # h7 (osd 14, 15) in another root
tree["nodes"].append({"id": -2, "name": "other", "type": "root", "children": [-17]})
next(n for n in tree["nodes"] if n["id"] == 13)["crush_weight"] = 0
r = bal(rep, {0: 70, 13: 1, 14: 1, 15: 1}, tier=range(16), tree=tree, max_moves=40)
check("balance: no target in another root or with crush weight 0", r.moves and not {13, 14, 15} & {m["t"] for m in r.moves})

first = [pg("1.0", [0, 2, 4], gb=2), pg("1.1", [0, 6, 8], gb=2)]
second = [first[0], pg("1.1", [0, 6, 8], [0, 6, 4], "active+remapped+backfilling", gb=2)]
fake([first, second, [pg("1.0", [1, 2, 4], [0, 2, 4], "active+remapped+backfill_wait", gb=2), second[1]]], use={0: 70})
ran = []
args = SimpleNamespace(cmd="balance", verbose=False, force=False, tier="disks", to="1,3", band=2, max_moves=2, usage_ge=None, max_out=3, max_in=8,
                       per_target=1, max_use=85, pool=None, apply=True, yes=True, exclude_osds=None, exclude_host_ids=None, to_host_ids=None, from_host_ids=None, max_misplaced=None)
out = io.StringIO()
with contextlib.redirect_stdout(out):
    bg.do_balance(args)
o = out.getvalue()
check("balance --apply: changed PG dropped, clean one applied, up set checked",
      ran == [["ceph", "osd", "pg-upmap-items", "1.0", "0", "1"]] and "drop 1.1" in o and "1 of 1 PG have the planned up set" in o)
check("balance output: header and table", "mean 13.8%" in o and "over the band 1 → 1" in o and "SOURCE" in o and "TARGET" in o and "undo commands" in o)

# 16. command() guards: down OSD in up (P1, P2), out target (P3); same-class, weight > 0 targets (A1)
NO = bg.NONE
fake([pg("1.0", [3, 4], [2, 4])], items={"1.0": [(0, 1)]})
check("P1: replicated up shorter than pool size: no command", bg.State().command("1.0", [3, 4], [0, 4])[0] is None)
fake([pg("3.0", [0, 2, NO, 6, 8, 10])])
check("P2: NONE in up: no command", bg.State().command("3.0", [0, 2, NO, 6, 8, 10], [0, 2, 4, 6, 8, 10])[0] is None)
fake([pg("1.0", [0, 2, 4])], down={7})
check("P3: want has a down OSD: no command", bg.State().command("1.0", [0, 2, 4], [0, 2, 7])[0] is None)
check("P3: healthy want: command", bg.State().command("1.0", [0, 2, 4], [0, 2, 6])[0] == ["ceph", "osd", "pg-upmap-items", "1.0", "4", "6"])
fake([pg("2.d", [3, 4, 2], [4, 3, 1], state="active+remapped+backfilling")])
check("EC shards that swap places: skipped with the reason; no pair order works",
      bg.State().command("2.d", [3, 4, 2], [4, 3, 1]) == (None, "EC shards swap places: pg-upmap-items cannot express a swap")
      and all(bg.apply_items([3, 4, 2], o) != [4, 3, 1] for o in itertools.permutations([(3, 4), (4, 3), (2, 1)])))
tree = copy.deepcopy(TREE)
next(n for n in tree["nodes"] if n["id"] == 10)["device_class"] = "ssd"
next(n for n in tree["nodes"] if n["id"] == 12)["crush_weight"] = 0
fake([pg("1.0", [0, 2, 4])], tree=tree)
check("drain target: other device class or weight 0 is refused",
      bg.drain_plan(bg.State(full=True), {0: 1}, {10, 12})[0] == [])

# 16b. rule take dc-a (h0-h3) under root default: no target in dc-b (the mon drops the PG's whole entry)
dc = copy.deepcopy(TREE)
dc["nodes"][0]["children"] = [-2, -3]
dc["nodes"] += [{"id": -2, "name": "dc-a", "type": "datacenter", "children": [-10, -11, -12, -13]},
                {"id": -3, "name": "dc-b", "type": "datacenter", "children": [-14, -15, -16, -17]}]
RULES_ALL, RULES = RULES, copy.deepcopy(RULES)
RULES[0]["steps"][0]["item_name"] = "dc-a"
rep_a = [pg("1.0", [0, 2, 4]), pg("1.1", [1, 3, 6]), pg("1.2", [0, 5, 7])]
fake(rep_a, use={0: 90, 1: 40, 2: 40, 3: 40, 4: 40, 5: 40, 6: 40, 7: 40}, tree=dc)  # dc-b (8-15) is the emptiest
m = bg.drain_plan(bg.State(full=True), {0: None}, None, per_target=10)[0]
check("take dc-a: drain osd.0 moves PGs, but never to an OSD in dc-b", m and all(x["t"] < 8 for x in m))
open("snap-take.json", "w").write('{"up": {"1.0": [0, 2, 8]}}')
fake([pg("1.0", [0, 2, 4], [0, 2, 8], "active+remapped+backfill_wait")], tree=dc)
todo, skipped = bg.plan(bg.State(), "restore", "snap-take.json", None)
check("take dc-a: restore to osd.8 (dc-b) is skipped with the reason",
      not todo and any("1.0: target outside the rule's take bucket" in x for x in skipped))
st = bg.State()
check("take dc-a: a missing shard (NONE) does not block, a dc-b OSD does", st.in_take("1.0", [0, bg.NONE, 2])
      and not st.in_take("1.0", [0, bg.NONE, 8]))
RULES[0]["steps"][0]["item_name"] = "default~hdd"           # device-class rule: shadow bucket of default
tree = copy.deepcopy(TREE)
next(n for n in tree["nodes"] if n["id"] == 10)["device_class"] = "ssd"
fake(rep_a, use={0: 90}, tree=tree)
st = bg.State(full=True)
check("take default~hdd: drain still moves PGs", bg.drain_plan(st, {0: None}, None, per_target=10)[0])
check("take default~hdd: an ssd target is outside the take", st.command("1.0", [0, 2, 4], [0, 2, 10])
      == (None, "target outside the rule's take bucket"))
RULES[0]["steps"][1:1] = [{"op": "emit"}, {"op": "take", "item_name": "default"}]
fake(rep_a, tree=tree)
check("a rule with two take steps (one choose) is not supported", bg.State().command("1.0", [0, 2, 4], [0, 2, 6])
      == (None, "rule not supported"))
RULES = RULES_ALL

# 17. keep on a replicated pool compares sets, not positions
fake([pg("1.0", [2, 7, 0], [2, 0, 6])])
check("keep --to 7: the move 6 -> 7 is wanted, nothing to change", list(bg.wanted(bg.State(), "keep", "7", None)) == [])

# 18. balance waits for a healthy cluster, unless --force
fake([pg("1.0", [0, 2, 4], state="active+undersized+degraded")], use={0: 70})
args = SimpleNamespace(cmd="balance", verbose=False, force=False, tier="disks", to=None, band=2, max_moves=2, usage_ge=None, max_out=3,
                       max_in=8, per_target=1, max_use=85, pool=None, apply=False, yes=False, exclude_osds=None, exclude_host_ids=None, to_host_ids=None, from_host_ids=None, max_misplaced=None)
try:
    with contextlib.redirect_stdout(io.StringIO()):
        bg.do_balance(args)
    refused = False
except SystemExit as e:
    refused = "healthy" in str(e)
check("balance: refuses on a degraded PG without --force", refused)

# 19. cancel: up := acting. Hosts: osd 2i, 2i+1 on host i. Moves stay on one host.
def cb(pgs, items, **o):
    fake(pgs, items)
    arg = dict(include=None, exclude=None, source=False, target=False) | o
    todo, skipped = bg.plan(bg.State(), "cancel-backfill", arg, None)
    return {t[0]: t for t in todo}, skipped

mv = [pg("1.0", [1, 2, 4], [0, 2, 4], "active+remapped+backfill_wait"),    # rep: 0 -> 1
      pg("1.1", [0, 2, 5], [0, 2, 4], "active+remapped+backfill_wait"),    # rep: 4 -> 5
      pg("1.2", [0, 2, 4], [1, 2, 4], "active+remapped+backfill_wait"),    # rep: 1 -> 0 (out of osd.1)
      pg("2.0", [1, 2, 4], [0, 2, 4], "active+remapped+backfill_wait"),    # EC osd domain: 0 -> 1
      pg("3.0", [0, 2, 4, 6, 8, 11], [0, 2, 4, 6, 8, 10], "active+remapped+backfill_wait"),  # EC host: 10 -> 11
      pg("3.1", [0, 2, 4, 6, 8, 10])]                                      # clean
its = {"1.0": [(0, 1)], "1.1": [(4, 5)], "1.2": [(1, 0)], "2.0": [(0, 1)], "3.0": [(10, 11)]}
m, sk = cb(mv, its)
check("cancel: no options stops every move (rep and EC), clean PG left",
      set(m) == {"1.0", "1.1", "1.2", "2.0", "3.0"} and not sk
      and all(m[k][3][:3] == ["ceph", "osd", "rm-pg-upmap-items"] for k in m)
      and m["3.0"][2] == [0, 2, 4, 6, 8, 10])
m, _ = cb(mv, its, include="1")
check("--include-osds 1: move INTO osd.1 (1.0, 2.0) and OUT of osd.1 (1.2), nothing else", set(m) == {"1.0", "1.2", "2.0"})
m, _ = cb(mv, its, include="11")
check("--include-osds 11: only the PG that moves into osd.11", set(m) == {"3.0"})
m, _ = cb(mv, its, exclude="1")
check("--exclude-osds 1: leaves moves into and out of osd.1", set(m) == {"1.1", "3.0"})
m, _ = cb(mv, its, include="1", target=True)
check("--include-osds 1 --target: only the new OSD matches (1.0, 2.0)", set(m) == {"1.0", "2.0"})
m, _ = cb(mv, its, include="1", source=True)
check("--include-osds 1 --source: only the old OSD matches (1.2)", set(m) == {"1.2"})
m, _ = cb(mv, its, exclude="1", target=True)
check("--exclude-osds 1 --target: 1.2 (old osd.1) is still stopped", set(m) == {"1.1", "1.2", "3.0"})

# EC 4+2 with a missing shard and a misplaced move: stop the move, keep the rebuild
NO = bg.NONE
deg = [pg("3.0", [1, 2, 4, 6, 8, 10], [0, 2, 4, 6, 8, NO], "active+remapped+backfill_wait+degraded")]
m, _ = cb(deg, {"3.0": [(0, 1)]})
check("EC missing shard + move: move stopped, rebuild kept, no NONE in the command",
      m["3.0"][2] == [0, 2, 4, 6, 8, 10] and str(NO) not in m["3.0"][3])
m, _ = cb([pg("3.0", [0, 2, 4, 6, 8, 10], [0, 2, 4, 6, 8, NO], "active+degraded")], {})
check("EC missing shard only: nothing to stop", m == {})

# the good move cannot stay (failure domain): the whole PG is stopped. Here 0->1 stays (own host), 6->3 is
# stopped alone it would leave h0 twice; so use a swap: acting [0,2,4], up [2,0,..] is the same set (no move).
m, _ = cb([pg("1.0", [1, 3, 4], [0, 2, 4], "active+remapped+backfill_wait")], {"1.0": [(0, 1), (2, 3)]}, include="1")
check("rep: two moves on different hosts, --include-osds 1 stops only 0->1", m["1.0"][2] == [0, 3, 4])
m, _ = cb([pg("1.0", [1, 2, 4], [0, 2, 4], "active+remapped+backfill_wait")], {"1.0": [(0, 1)]}, include="9")
check("--include-osds 9: no move there, nothing", m == {})

# 20. remap
def rm(pgs, f, t, items=None, **kw):
    fake(pgs, items, **kw)
    st = bg.State()
    return bg.plan(st, "remap", ("1.0", f, t), None)
todo, sk = rm([pg("1.0", [0, 2, 4])], 0, 1)
check("remap: valid case gives the pg-upmap-items command", todo and todo[0][3] == ["ceph", "osd", "pg-upmap-items", "1.0", "0", "1"])
todo, sk = rm([pg("1.0", [0, 2, 4])], 0, 3)
check("remap: target on a host already in the PG is refused (failure domain)", not todo and "failure domain" in sk[0])
todo, sk = rm([pg("1.0", [1, 2, 4], [0, 2, 4], "active+remapped+backfill_wait")], 0, 1, items={"1.0": [(0, 1)]})
check("remap: already done, nothing to do", not todo and not sk)
def refused(*a, **kw):
    try:
        rm(*a, **kw)
    except SystemExit as e:
        return str(e)
tree = copy.deepcopy(TREE)
next(n for n in tree["nodes"] if n["id"] == 10)["device_class"] = "ssd"
fake([pg("1.0", [0, 2, 4])], tree=tree)
check("remap: target in another device class is refused",
      "cannot take a shard" in str(refused([pg("1.0", [0, 2, 4])], 0, 10, tree=tree)))
check("remap: target down is refused", "cannot take a shard" in str(refused([pg("1.0", [0, 2, 4])], 0, 7, down={7})))
check("remap: FROM not in up is refused", "must be in it" in str(refused([pg("1.0", [0, 2, 4])], 6, 7)))
check("remap: TO already in up is refused", "must be in it" in str(refused([pg("1.0", [0, 2, 4])], 0, 2)))
def auto(pgs, f, use=None, items=None, tree=TREE):
    fake(pgs, items, use, tree=tree)
    st, out = bg.State(full=True, df=True), io.StringIO()
    with contextlib.redirect_stdout(out):
        t = bg.remap_target(st, "1.0", f)
    return t, out.getvalue()
use = {o: 50 for o in range(16)} | {9: 20, 12: 30}
t, o = auto([pg("1.0", [0, 2, 4])], 0, use)
check("remap auto: the emptiest OSD on a free host (osd.9), not FROM's host or a host in the PG", t == 9 and "osd.9" in o)
t, _ = auto([pg("1.0", [0, 2, 4]), pg("1.1", [9, 6, 8], [10, 6, 8], "active+remapped+backfill_wait")], 0, use)
check("remap auto: an incoming move counts first (osd.9 has one, osd.12 is next)", t == 12)
t, _ = auto([pg("1.0", [0, 2, 4])], 0, {o: 90 for o in range(16)} | {1: 10, 15: 40})
check("remap auto: FROM's own host is never picked, also when it is the emptiest", t == 15)
try:
    auto([pg("1.0", [0, 2, 4])], 0, {o: 90 for o in range(16)})
    msg = ""
except SystemExit as e:
    msg = str(e)
check("remap auto: no OSD below 85% after -> exit, give TO", "give TO" in msg)
tree = copy.deepcopy(TREE)
for n in tree["nodes"]:
    if n.get("type") == "osd" and n["id"] >= 8:
        n["device_class"] = "ssd"
t, _ = auto([pg("1.0", [0, 2, 4])], 0, use, tree=tree)
check("remap auto: same device class only (hdd: osd.6 or 7)", t in (6, 7))
fake([pg("1.0", [0, 2, 4])], use=use)
args = SimpleNamespace(cmd="remap", pg="1.0", src=0, dst=None, arg=("1.0", 0, None), pool=None, verbose=False,
                       apply=False, yes=False, batch=None, concurrency=None, sleep=None)
out = io.StringIO()
with contextlib.redirect_stdout(out):
    bg.do_plan(args)
check("remap auto: do_plan fixes TO once and plans 0 -> 9", args.arg == ("1.0", 0, 9) and "pg-upmap-items" not in out.getvalue()
      and "1 PG to change" in out.getvalue())

# 21. --concurrency 0 is clamped to 1 (a pool of 0 workers would crash)
fake([pg("1.0", [1, 2, 4], [0, 2, 4], "active+remapped+backfill_wait")], {"1.0": [(0, 1)]})
ran.clear()
old = sys.argv
sys.argv = ["x", "cancel-backfill", "--apply", "--yes", "--concurrency", "0"]
out = io.StringIO()
with contextlib.redirect_stdout(out):
    bg.main()
sys.argv = old
check("--concurrency 0: no crash, clamped to 1, command ran", bg.WORKERS == 1 and ran and ran[0][2] == "rm-pg-upmap-items")

# 22. --exclude-osds: never a target, in drain and balance
FINISH, got, warns = bg.finish, [], []
bg.finish = lambda args, moves, warn, *a, **k: (got.extend(moves), warns.extend(warn))
def run(fn, **o):
    got.clear(); warns.clear()
    base = dict(cmd="drain", verbose=False, src={0: 4}, to="10,12", per_target=None, max_use=85, pool=None, apply=False,
                yes=False, usage_ge=None, goal=88, max_out=None, tier=None, max_in=None, exclude_osds=None, exclude_host_ids=None, to_host_ids=None, from_host_ids=None, max_misplaced=None)
    if fn is bg.do_balance:
        base.update(cmd="balance", force=False, tier="disks", to=None, band=2, max_moves=10, usage_ge=None, max_out=10,
                    max_in=8, per_target=2)
    with contextlib.redirect_stdout(io.StringIO()):
        try:
            fn(SimpleNamespace(**{**base, **o}))
        except SystemExit as e:
            return str(e)
four = [pg(f"1.{i}", [0, 2, 4], objs=1000) for i in range(4)]
fake(four)
run(bg.do_drain, exclude_osds="10")
check("drain --exclude-osds 10: every move goes to osd.12", len(got) == 4 and {m["t"] for m in got} == {12})
run(bg.do_drain, exclude_osds="h6")
check("drain --exclude-osds h6 (host of osd.12): every move goes to osd.10", len(got) == 4 and {m["t"] for m in got} == {10})
check("drain: every target excluded is an error", "no target left" in run(bg.do_drain, exclude_osds="10,12"))
reps = [pg(f"1.{i}", [0, 2, 4 + i % 6], gb=2) for i in range(30)]
fake(reps, use={0: 70, 2: 60, 15: 1})                      # osd.15 is almost empty, like an OSD being drained
run(bg.do_balance)
check("balance: the empty osd.15 is a target without --exclude-osds", 15 in {m["t"] for m in got})
run(bg.do_balance, exclude_osds="15")
check("balance --exclude-osds 15: never a target, other moves still planned",
      got and 15 not in {m["t"] for m in got} and any("not a target" in w and "osd.15=" in w for w in warns))
run(bg.do_balance, exclude_osds="15", to="12-15")
check("balance --to and --exclude-osds together", got and {m["t"] for m in got} <= {12, 13, 14})

# 23. misplaced: the plan shows now -> after; --max-misplaced stops planning there
fake([pg("1.0", [0, 2, 4], objs=1000, mis=600)] + four[1:])    # 12000 object copies, 600 misplaced = 5%
run(bg.do_drain, src={0: 2}, max_misplaced=15)                  # room for 1200 objects: one PG of 1000
check("drain --max-misplaced 15: one move, then stops with the reason",
      len(got) == 1 and any("--max-misplaced 15% reached" in w for w in warns))
run(bg.do_drain, src={0: 2}, max_misplaced=4)
check("drain --max-misplaced below misplaced now: nothing planned", got == [] and any("--max-misplaced" in w for w in warns))
run(bg.do_drain, src={0: 2})
check("drain without --max-misplaced: both moves", len(got) == 2)
r = bal([pg(f"1.{i}", [0, 2, 4 + i % 8], gb=2, objs=100) for i in range(30)], {0: 70, 2: 60}, max_out=10, budget=250)
check("balance budget 250 objects: 2 moves of 100, reason --max-misplaced",
      len(r.moves) == 2 and "--max-misplaced" in r.left.values())
bg.finish = FINISH
out = io.StringIO()
args = SimpleNamespace(cmd="drain", verbose=False, src={0: 2}, to="10,12", per_target=2, max_use=85, pool=None, apply=False,
                       yes=True, usage_ge=None, goal=88, max_out=None, tier=None, max_in=8, exclude_osds=None, exclude_host_ids=None, to_host_ids=None, from_host_ids=None, max_misplaced=None)
fake([pg("1.0", [0, 2, 4], objs=1000, mis=600)] + four[1:])
with contextlib.redirect_stdout(out):
    bg.do_drain(args)
check("plan prints misplaced now -> after", "misplaced 5.00% → 21.67% (estimate)" in out.getvalue())
first = four                                                    # plan: room for 2400 objects at 20% = 2 moves
second = [pg("1.0", [0, 2, 4], objs=1000, mis=1000)] + four[1:]   # at apply misplaced is 1000: room for 1 more
fake([first, second, second])
ran.clear()
args.apply, args.max_misplaced = True, 20
out = io.StringIO()
with contextlib.redirect_stdout(out):
    bg.do_drain(args)
check("apply: misplaced read again, the move that no longer fits is dropped",
      len(ran) == 1 and "misplaced is higher now" in out.getvalue())


# 24. balance has no --max-moves limit by default; --max-moves still caps a run
many = [pg(f"1.{i}", [0, 2 + 2 * (i % 2), 6 + 2 * (i % 3)]) for i in range(40)]
r = bal(many, {0: 90}, max_out=100, per_target=100, max_in=100)
check("balance: no move limit by default (more than 20 moves)", len(r.moves) > 20 and sane(r))
r = bal(many, {0: 90}, max_out=100, per_target=100, max_in=100, max_moves=5)
check("balance --max-moves 5: 5 moves, reason --max-moves", len(r.moves) == 5 and "--max-moves 5" in r.left.values())

# 25. old PGs still being deleted count as freed (one average chunk each): the OSD still sends, but less
rep2 = [pg(f"1.{i}", [0, 2, 4 + i % 8], gb=2) for i in range(30)]       # chunk 2 GiB = 2% of a 100 GiB disk
free = dict(max_out=100, per_target=100, max_in=100)
r1 = bal(rep2, {0: 70, 2: 60}, **free)
bg.removing = lambda osds: {0: 5} if 0 in osds else {}
r2 = bal(rep2, {0: 70, 2: 60}, **free)
bg.removing = lambda osds: {}
out1, out2 = (sum(m["s"] == 0 for m in r.moves) for r in (r1, r2))
check("deleting: osd.0 with 5 old PGs is still a source, with fewer moves", 0 < out2 < out1 and r2.deleting == {0: 5})
check("deleting: osd.0 counts 10 GiB less (70% -> 60%)", round(r2.before[0]) == 60 and round(r1.before[0]) == 70)
# a target deleting old PGs is NOT emptier: after a cancel they are empty copies (a real target went
# to 82% while balance showed 78.3 -> 76.4)
use = {o: 60 for o in range(12)} | {0: 72}
bg.removing = lambda osds: {6: 5} if 6 in osds else {}
r3 = bal(rep2, use, **free)
bg.removing = lambda osds: {}
into6 = [m for m in r3.moves if m["t"] == 6]
check("deleting on a target: osd.6 at 60% with 5 old PGs gets 1 move (to 62%, under the band), not 5",
      len(into6) == 1 and round(r3.use[6][0]) == 62 and r3.use[6][0] <= r3.hi[6])
check("deleting on a target: the summary shows osd.6 at 60% (in the band), not 50% under it",
      round(r3.before[6]) == 60 and 6 not in r3.left)

# 26. balance CLI defaults: no limit on moves, per target, incoming or outgoing
fake(many, use={0: 90})
FINISH2, got2 = bg.finish, []
bg.finish = lambda args, moves, *a, **k: got2.extend(moves)
with contextlib.redirect_stdout(io.StringIO()):
    bg.do_balance(SimpleNamespace(cmd="balance", verbose=False, force=False, tier="disks", to=None, band=2, max_moves=None,
                                  usage_ge=None, max_out=None, max_in=None, per_target=None, max_use=85, pool=None,
                                  apply=False, yes=False, exclude_osds=None, exclude_host_ids=None, to_host_ids=None, from_host_ids=None, max_misplaced=None))
bg.finish = FINISH2
check("balance defaults: one run plans the whole balance (osd.0 sends more than 3, a target gets more than 2)",
      sum(m["s"] == 0 for m in got2) > 3 and max(Counter(m["t"] for m in got2).values()) > 2)

# 27. progress on a terminal: each batch counts its commands, the wait between batches shows the peering PGs
class Tty(io.StringIO):
    def isatty(self):
        return True
states = [3, 0]
bg.busy_pgs = lambda: states.pop(0) if states else 0
bg.run_cmd = lambda cmd: (True, "")
bg.BATCH, out = 2, Tty()
with contextlib.redirect_stdout(out):
    bg.apply_jobs([(str(i), ["x"]) for i in range(5)], "applied", False)
bg.BATCH = 50
o = out.getvalue()
check("progress: batch k/n, commands sent, PGs peering, ok line per batch",
      "batch 2/3: waiting, 3 PGs peering" in o and "applied 2/5: 2/2 sent" in o
      and "# batch 3/3, applied 5/5, about 0 s left: 1 ok, 0 failed" in o and "# batch 1/3, applied 2/5: 2 ok" in o)
check("dur: 9 s, 2 min, 1 h 1 min",
      [bg.dur(x) for x in (9.4, 61, 3700)] == ["9 s", "2 min", "1 h 1 min"])
out = io.StringIO()
with contextlib.redirect_stdout(out):
    bg.apply_jobs([(str(i), ["x"]) for i in range(2)], "applied", False)
check("progress: no status lines when not a terminal (pipe, log file)", "sent" not in out.getvalue() and "\r" not in out.getvalue())

# 28. --from a host or a range: every OSD in it, all of its PGs
check("--from parsing: host, range, mixed", bg.osd_totals("node13") == {"node13": None}
      and bg.osd_totals("126-135,52:4") == {"126-135": None, 52: 4})
try:
    bg.osd_totals("h3:4"); bad_count = False
except Exception:
    bad_count = True
check("--from parsing: a TOTAL with a host is refused", bad_count)
host_pgs = [pg(f"1.{i}", [0, 2, 4]) for i in range(6)] + [pg(f"1.{i + 6}", [1, 6, 8]) for i in range(6)]
fake(host_pgs)
bg.finish, got3 = (lambda args, moves, *a, **k: got3.extend(moves)), []
def drain_cli(**o):
    got3.clear()
    a = dict(cmd="drain", verbose=False, to="10,12,14", per_target=None, max_use=85, pool=None, apply=False, yes=False,
             usage_ge=None, goal=88, max_out=None, tier=None, max_in=None, exclude_osds=None, exclude_host_ids=None, to_host_ids=None, from_host_ids=None, max_misplaced=None)
    with contextlib.redirect_stdout(io.StringIO()):
        bg.do_drain(SimpleNamespace(**{**a, **o}))
    return Counter(m["t"] for m in got3), Counter(m["s"] for m in got3)
tc, sc = drain_cli(src={"h0": None})
check("--from h0: all 12 PGs leave osd.0 and osd.1, spread 4/4/4 over the 3 targets",
      sc == {0: 6, 1: 6} and tc == {10: 4, 12: 4, 14: 4})
tc, sc = drain_cli(src={"0-1": None})
check("--from 0-1 (range) is the same as the host", sc == {0: 6, 1: 6} and tc == {10: 4, 12: 4, 14: 4})
bg.finish = FINISH

# 29. drain spreads by %USE: the emptiest target first, after each move again (targets end level, not equal counts)
fake([pg(f"1.{i}", [0, 2, 4], gb=2) for i in range(12)], use={10: 10, 12: 20, 14: 30})
moves, need, (_, tgts), *_ = bg.drain_plan(bg.State(full=True), {0: None}, {10, 12, 14}, per_target=math.inf, max_in=math.inf)
after = {t: v[1] for t, v in tgts.items()}
check("drain fills the emptiest first: osd.10 (10%) gets most, osd.14 (30%) least, end within one chunk (2%)",
      len(moves) == 12 and after[10] >= after.get(12, 20) - 2.01 and max(after.values()) - min(after.values()) <= 2.01
      and Counter(m["t"] for m in moves)[10] > Counter(m["t"] for m in moves)[12] >= Counter(m["t"] for m in moves)[14])

# 30. restore: a move whose copy is done is left alone; log-based recovery (acting = up, degraded) is still put back
import json as _json
with open("snap.json", "w") as fh:
    _json.dump({"up": {"1.0": [0, 2, 4], "1.1": [0, 2, 4]}}, fh)
fake([pg("1.0", [0, 2, 6]), pg("1.1", [0, 2, 6], state="active+recovery_wait+degraded")])
todo, skipped = bg.plan(bg.State(), "restore", "snap.json", None)
check("restore: finished move skipped, recovering one (acting = up) put back",
      [t[0] for t in todo] == ["1.1"] and any("1.0: new move already finished" in x for x in skipped))

# 31. drain without --to: every OSD of the same class and root may be a target, the emptiest first
tree2 = copy.deepcopy(TREE)
for o in (14, 15):
    next(n for n in tree2["nodes"] if n["id"] == o)["device_class"] = "ssd"         # another class: never a target
fake(host_pgs, use={10: 5, 14: 1, 15: 1}, tree=tree2)
bg.finish = lambda args, moves, *a, **k: got3.extend(moves)
tc, sc = drain_cli(src={"h0": None}, to=None)
check("no --to: all 12 PGs leave h0, never to h0, never to the ssd OSDs 14/15",
      sc == {0: 6, 1: 6} and not {0, 1, 14, 15} & set(tc))
check("no --to: the emptiest (osd.10 at 5%) gets the most, the rest is spread over many OSDs",
      tc.most_common(1)[0][0] == 10 and len(tc) >= 5 and all(len({o // 2 for o in m["want"]}) == 3 for m in got3))
tc, _ = drain_cli(src={"h0": None}, to=None, exclude_osds="10")
check("no --to with --exclude-osds 10: never osd.10", got3 and 10 not in tc)
fake([pg(f"1.{i}", [0, 2 + 2 * (i % 3), 8 + 2 * (i % 2)], gb=2) for i in range(10)], use={0: 95}, tree=tree2)
tc, sc = drain_cli(src=None, usage_ge=90, goal=88, to=None)
check("no --to with --usage-ge: osd.0 (95%) is the source and drained, never a target", sc.get(0, 0) >= 4 and 0 not in tc)
bg.finish = FINISH

# 32. --tier for cancel / keep / restore: only PGs whose OSDs are all in the tier (osd 12-15 are ssd here)
tree3 = copy.deepcopy(TREE)
for o in (12, 13, 14, 15):
    next(n for n in tree3["nodes"] if n["id"] == o)["device_class"] = "ssd"
fake([pg("1.0", [0, 2, 6], [0, 2, 4], "active+remapped+backfill_wait"),
      pg("2.0", [12, 14, 15], [12, 14, 13], "active+remapped+backfill_wait")], tree=tree3)   # pool 2: osd domain
arg = {"include": None, "exclude": None, "source": False, "target": False}
st = bg.State()
todo_all = [t[0] for t in bg.plan(st, "cancel-backfill", arg, None)[0]]
todo_hdd = [t[0] for t in bg.plan(st, "cancel-backfill", arg, None, bg.tier_of(st, "disks"))[0]]
todo_ssd = [t[0] for t in bg.plan(st, "cancel-backfill", arg, None, bg.tier_of(st, "flash"))[0]]
check("cancel --tier: disks stops only the hdd PG, flash only the ssd PG",
      todo_all == ["1.0", "2.0"] and todo_hdd == ["1.0"] and todo_ssd == ["2.0"])

# 33. cancel / keep / restore show one line per OSD like balance (PG lines only with -v)
fake([pg("1.0", [0, 2, 6], [0, 2, 4], "active+remapped+backfill_wait", gb=2)])
old = sys.argv
sys.argv = ["x", "cancel-backfill"]
out = io.StringIO()
with contextlib.redirect_stdout(out):
    bg.main()
sys.argv = ["x", "cancel-backfill", "-v"]
out_v = io.StringIO()
with contextlib.redirect_stdout(out_v):
    bg.main()
sys.argv = old
o = out.getvalue()
check("cancel table: osd.6 planned 12% -> 10% (-1 in), osd.4 planned 8% -> 10% (-1 out), 1 move -> 0",
      "copies moving: 1 now → 0 after this change" in o and "osd.6     10.0    12.0 → 10.0      0       1 → 0        -1     0" in o
      and "osd.4     10.0     8.0 → 10.0      1       0 → 1         0    -1" in o and "1.0 " not in o and "1.0 " in out_v.getvalue())

# 34. the change table colors the signs on a terminal: red - (removes), green + (adds)
fake([pg("1.0", [0, 2, 6], [0, 2, 4], "active+remapped+backfill_wait", gb=2)])
bg.COLOR, out = True, io.StringIO()
with contextlib.redirect_stdout(out):
    bg.change_table(bg.State(full=True), [("1.0", [0, 2, 6], [0, 2, 4], None)])
bg.COLOR = False
check("change table: -1 is red on a terminal", "\033[31m   -1\033[0m" in out.getvalue())

# 35. consistency: undo file for cancel too, sizes like status, drain counts old PGs being deleted,
#     balance USE% = real %USE now, check takes --tier
import glob
undos = glob.glob(os.path.join(tempfile.gettempdir(), bg.NAME + "-undo-cancel-*.sh"))
check("cancel --apply wrote an undo file with the old pairs (test 21)",
      undos and "ceph osd pg-upmap-items 1.0 0 1" in open(undos[0]).read())
check("human() like status: 960K, 5.3T, 1010G -> 1.0T, 162G",
      (bg.human(960 * 1024), bg.human(5.3 * 2**40), bg.human(1010 * 2**30), bg.human(162 * 2**30)) == ("960K", "5.3T", "1.0T", "162G"))
fake([pg(f"1.{i}", [0, 2 * i + 2, 2 * i + 4], gb=2) for i in range(5)], use={0: 95})
m1 = bg.drain_plan(bg.State(full=True), None, {12, 14}, usage_ge=90, goal=88, per_target=math.inf, max_in=math.inf)
bg.removing = lambda osds: {0: 2} if 0 in osds else {}
m2 = bg.drain_plan(bg.State(full=True), None, {12, 14}, usage_ge=90, goal=88, per_target=math.inf, max_in=math.inf)
bg.removing = lambda osds: {}
check("drain: osd.0 at 95% deleting 2 old PGs (2% each) needs 2 moves, not 4; AFTER counts them",
      len(m1[0]) == 4 and len(m2[0]) == 2 and m2[5] == {0: 2} and round(m2[2][0][0][1]) == 87)
r = bal(rep, {0: 70, 2: 60}, max_moves=1)
check("balance table USE% is the real %USE now (70), not the projected value", round(r.rows[0][0][0]) == 70)
fake([pg("1.0", [0, 2, 6], [0, 2, 4], "active+remapped+backfill_wait"),
      pg("2.0", [12, 14, 15], [12, 14, 13], "active+remapped+backfill_wait")], tree=tree3)
out = io.StringIO()
with contextlib.redirect_stdout(out):
    bg.do_check(SimpleNamespace(arg="6", pool=None, tier="disks", to_host_ids=None))
check("check --tier disks counts only the hdd PG", "copies moving: 1 into the targets, 0 outside them" in out.getvalue())

# 36. cancel / keep / restore end with the same line as drain and balance
moving = [pg("1.0", [0, 2, 6], [0, 2, 4], "active+remapped+backfill_wait")]
fake([moving, moving, [pg("1.0", [0, 2, 4])]])
old = sys.argv
sys.argv = ["x", "cancel-backfill", "--apply", "--yes"]
out = io.StringIO()
with contextlib.redirect_stdout(out):
    bg.main()
sys.argv = old
check("cancel --apply ends with '1 of 1 PG have the planned up set'", "# 1 of 1 PG have the planned up set" in out.getvalue())

# 37. --...-host-ids (host numbers, like status --host-ids); hosts lab-osd0..7, and other-osd5 = a second host 5 (ssd)
tree4 = copy.deepcopy(TREE)
for n in tree4["nodes"]:
    if n["type"] == "host":
        n["name"] = f"lab-osd{-n['id'] - 10}"
next(n for n in tree4["nodes"] if n["id"] == -16)["name"] = "other-osd5"          # host 6 (osd 12, 13) is also number 5
for o in (12, 13):
    next(n for n in tree4["nodes"] if n["id"] == o)["device_class"] = "ssd"
fake(host_pgs, tree=tree4)
st4 = bg.State(full=True)
check("host_osds: 0 -> osd 0,1; 1-2 -> osd 2-5", bg.host_osds(st4, "0", None) == {0, 1} and bg.host_osds(st4, "1-2", None) == {2, 3, 4, 5})
try:
    bg.host_osds(st4, "5", None); amb = ""
except SystemExit as e:
    amb = str(e)
check("host_osds: number 5 on two hosts needs --tier", "lab-osd5, other-osd5" in amb and "--device-class" in amb)
check("host_osds: number 5 with --tier disks = lab-osd5 only (osd 10, 11)", bg.host_osds(st4, "5", "disks") == {10, 11})
check("--tier takes the device class too: hdd = disks", bg.tier_of(st4, "hdd") == bg.tier_of(st4, "disks") and 12 not in bg.tier_of(st4, "hdd"))
try:
    bg.tier_of(st4, "nvme"); bad = ""
except SystemExit as e:
    bad = str(e)
check("--tier with no such device class: error that lists the classes and names", "unknown --device-class nvme" in bad and "disks, flash, hdd, ssd" in bad)
st4.nodes[-11]["name"] = "lab-osd1-index"                                          # number not at the end
check("host_osds: the last number in the name (lab-osd1-index = 1)", bg.host_osds(st4, "1", None) == {2, 3})
st4.nodes[-11]["name"] = "lab-osd1"
bg.finish = lambda args, moves, *a, **k: got3.extend(moves)
tc, sc = drain_cli(src=None, from_host_ids="0", to=None, to_host_ids="7", tier="disks")
check("drain --from-host-ids 0 --to-host-ids 7: all PGs off osd 0/1, only to host 7", sc == {0: 6, 1: 6} and set(tc) <= {14, 15})
tc, _ = drain_cli(src=None, from_host_ids="0", to=None, exclude_host_ids="7,5", tier="disks")
check("drain --exclude-host-ids 7,5: never to osd 10, 11, 14, 15", tc and not {10, 11, 14, 15} & set(tc))
bg.finish = FINISH
fake([pg("1.0", [0, 2, 6], [0, 2, 4], "active+remapped+backfill_wait"),
      pg("1.1", [0, 2, 8], [0, 2, 10], "active+remapped+backfill_wait")], tree=tree4)
old = sys.argv
sys.argv = ["x", "cancel-backfill", "--include-host-ids", "3"]
out = io.StringIO()
with contextlib.redirect_stdout(out):
    bg.main()
check("cancel --include-host-ids 3: only the PG moving into host 3 (osd 6)", "# 1 PG to change" in out.getvalue())
for argv, want in ((["x", "keep"], "needs --to or --to-host-ids"), (["x", "balance", "--tier", "disks", "--from-ge", "65"], "unrecognized")):
    sys.argv, err = argv, io.StringIO()
    try:
        with contextlib.redirect_stderr(err):
            bg.main()
    except SystemExit:
        pass
    check(f"{' '.join(argv[1:])}: refused ({want})", want in err.getvalue())
bg.COLOR, sys.argv = True, ["x", "check", "--to", "6", "--no-color"]
with contextlib.redirect_stdout(io.StringIO()):
    bg.main()
sys.argv = old
check("--no-color turns colors off", bg.COLOR is False)
fake([pg(f"1.{i}", [0, 2 * i + 2, 2 * i + 4], gb=2) for i in range(5)], use={0: 81.96})
_, _, _, info, *_ = bg.drain_plan(bg.State(full=True), None, {12, 14}, usage_ge=82, goal=78)
check("drain --usage-ge 82 takes an OSD at 81.96% (shown as 82.0, like status)", 0 in info)

# 38. --sleep: wait SEC seconds between two batches (not before the first, not after the last), then the peering check
slept, calls = [], []
bg.run_all = lambda jobs, label, show: (calls.append(len(jobs)), [])[1]
bg.busy_pgs = lambda *a: 0
SLEEP_FN, bg.time.sleep = bg.time.sleep, lambda x: slept.append(x)
bg.BATCH, bg.SLEEP = 2, 2.5
with contextlib.redirect_stdout(io.StringIO()):
    bg.apply_jobs([(str(i), []) for i in range(5)], "t", False)
bg.BATCH, bg.SLEEP, bg.run_all, bg.time.sleep = 50, 0, RUN_ALL, SLEEP_FN
check("--sleep 2.5 with --batch 2: 2+2+1 commands, 2.5 s slept twice (1 + 1 + 0.5)", calls == [2, 2, 1] and slept == [1, 1, 0.5] * 2)

# 39. a running move counts only its part not copied yet: kb_used of the target already holds the rest
run = [pg(f"1.{i}", [0, 2, 10], [0, 2, 4], "active+remapped+backfilling", gb=2, objs=100, mis=50) for i in range(10)]
clean = [pg(f"1.{20 + i}", [10, 0, 2], gb=1, objs=10) for i in range(20)]
fake(run + clean + [pg("1.40", [0, 2, 8], [0, 2, 6], "active+remapped+backfill_wait", gb=2, objs=100, mis=100),
                    pg("3.0", [0, 2, 4, 6, 8, 10], [0, 2, 4, 6, 8, 12], "active+remapped+backfilling", gb=8, objs=100, mis=25)])
df, chunk, out_now, in_now, busy, out_b, in_b, _ = bg.load(bg.State(full=True))
check("load: half-copied PGs add half their size to the target, the source frees all of it",
      in_b[10] == 10 * GB + 0.25 * 2 * GB and out_b[4] == 20 * GB)
check("load: a waiting PG adds all of it", in_b[8] == 2 * GB)
r = bal(run + clean, {i: 50 for i in range(12)} | {4: 70, 10: 40})
check("balance: a target with half-copied PGs coming in is not seen as too full (no moves off it)",
      abs(r.before[10] - 50) < 0.1 and not any(m["s"] == 10 for m in r.moves))

# 40. the source is in the PG by x->s while CRUSH put it in another slot that s->y moved off
fake([pg("3.0", [0, 12, 4, 6, 8, 2], gb=8, objs=10)], {"3.0": [(2, 12), (10, 2)]})
moves = bg.drain_plan(bg.State(full=True), {2: None}, {14}, per_target=2, max_use=95)[0]
check("drain: source both from and to of old pairs: 10->2 becomes 10->14", [m["new"] for m in moves] == [[(2, 12), (10, 14)]])

# 41. old PGs being deleted free at most the data that is left
REMOVING, bg.removing = bg.removing, lambda osds: {0: 10} if 0 in osds else {}
fake([pg(f"1.{i}", [0, 2, 4 + 2 * (i % 4)], gb=4, objs=10) for i in range(5)], use={0: 30})
_, _, (srcs, _), *_ = bg.drain_plan(bg.State(full=True), {0: None}, {10, 12, 14}, per_target=5, max_use=95)
check("drain --from with 10 old PGs (one average chunk = 40G) but only 10G left on disk: AFTER is 0, not -30%",
      abs(srcs[0][1]) < 0.01)
r = bal([pg(f"1.{i}", [0, 2, 4 + 2 * (i % 4)], gb=4, objs=10) for i in range(5)], {0: 30})
check("balance: the same cap (osd.0 at 30%, above the mean, with 20G of PGs counts 20%, not -10%)", abs(r.before[0] - 20) < 0.01)
bg.removing = REMOVING

# 42. a move off a weight-0 OSD (ceph orch osd rm) cannot be pinned back: the mon drops the PG's whole upmap entry
import json
tree = copy.deepcopy(TREE)
next(n for n in tree["nodes"] if n["id"] == 0)["crush_weight"] = 0
fake([pg("1.0", [1, 2, 4], [0, 2, 4], "active+remapped+backfill_wait"),       # 0 -> 1 only: left alone
      pg("1.1", [1, 3, 4], [0, 2, 4], "active+remapped+backfill_wait")], tree=tree)   # 0 -> 1 left, 2 -> 3 stopped
arg = dict(include=None, exclude=None, source=False, target=False)
todo = {t[0]: t[2] for t in bg.plan(bg.State(), "cancel-backfill", arg, None)[0]}
check("cancel: a move off a weight-0 OSD is left alone, the other move of the PG is still stopped",
      todo == {"1.1": [1, 2, 4]})
check("command: a weight-0 target is refused", bg.State().command("1.0", [1, 2, 4], [0, 2, 4])[0] is None)
json.dump({"up": {"1.0": [0, 2, 4], "1.1": [0, 2, 4]}}, open("snap-w0.json", "w"))
todo = {t[0]: t[2] for t in bg.plan(bg.State(), "restore", "snap-w0.json", None)[0]}
check("restore: the same, no pin back to the weight-0 OSD", todo == {"1.1": [1, 2, 4]})

# 43. drain --from: PGS now -> after per OSD, and a note for PGs on the source it cannot move
fake([pg("1.0", [0, 2, 4]), pg("1.1", [0, 2, 6]), pg("1.2", [0, 2, 8], [0, 2, 4], "active+remapped+backfill_wait")])
sys.argv = ["x", "drain", "--from", "0", "--to", "10,12"]
out = io.StringIO()
with contextlib.redirect_stdout(out):
    bg.main()
o = out.getvalue()
check("drain table: PGS 3 -> 1 on the source, 0 -> 1 on each target",
      "osd.0     10.0 → 8.0       3 → 1  " in o and "osd.10    10.0 → 11.0      0 → 1  " in o)
check("drain: the PG it cannot move is named", "# 1 PG on the sources not moved: not active+clean" in o)

# 44. remove: plan like drain, then norebalance, weight 0, pin back. After the reweight CRUSH sends 1.0 (on osd.0) to
# osd.1 and moves 1.1 (not on osd.0) from 10 to 11: 1.0 must go to its drain target 10, 1.1 must stay on 10.
before = [pg("1.0", [0, 2, 4]), pg("1.1", [6, 8, 10])]
after = [pg("1.0", [1, 2, 4], [0, 2, 4], "active+remapped+backfill_wait"),
         pg("1.1", [6, 8, 11], [6, 8, 10], "active+remapped+backfill_wait")]
import time
import itertools
CLOCK = itertools.count(0, 10)                 # a fake clock: 10 s per call, so a wait loop ends at once
TIME, bg.time = bg.time, SimpleNamespace(time=lambda: next(CLOCK), sleep=lambda s: None, strftime=time.strftime)
def remove(*a, flags=""):
    global ran
    ran = []
    fake([before, before, after])     # plan, the read before --apply, after the reweight
    real = bg.ceph
    bg.ceph = lambda *x: dict(real(*x), flags=flags) if x[:2] == ("osd", "dump") else real(*x)
    bg.run_cmd = lambda cmd: (ran.append(cmd), (True, ""))[1]
    sys.argv = ["x", "remove", "0", "--to", "10", *a]
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        bg.main()
    return out.getvalue()
o = remove()
check("remove dry run: plans 1.0 osd.0 -> osd.10, runs nothing", ran == [] and "PGS" in o and "dry run" in o)
fake([before, before, after])     # plan, the read before --apply, after the reweight
o = remove("--apply", "--yes")
check("remove --apply: the 3 flags, weight 0, 1.0 pinned to its target, 1.1 pinned back, flags unset",
      ran[:4] == [["ceph", "osd", "set", "nobackfill"], ["ceph", "osd", "set", "norebalance"], ["ceph", "osd", "set", "norecover"],
                  ["ceph", "osd", "crush", "reweight", "osd.0", "0"]]
      and sorted(ran[4:6]) == [["ceph", "osd", "pg-upmap-items", "1.0", "1", "10"], ["ceph", "osd", "pg-upmap-items", "1.1", "11", "10"]]
      and ran[6:] == [["ceph", "osd", "unset", "nobackfill"], ["ceph", "osd", "unset", "norebalance"], ["ceph", "osd", "unset", "norecover"]])
undo = sorted(glob.glob(os.path.join(tempfile.gettempdir(), bg.NAME + "-undo-remove-*.sh")))
check("remove: undo file sets the weight back first, then the old pairs",
      undo and open(undo[-1]).read().splitlines()[0].startswith("ceph osd crush reweight osd.0 "))
o = remove("--apply", "--yes", flags="noout,norebalance")
check("remove: a flag set before is left set (norebalance), the other one is set and unset",
      ["ceph", "osd", "unset", "norebalance"] not in ran and ["ceph", "osd", "set", "norebalance"] not in ran
      and ["ceph", "osd", "unset", "norecover"] in ran)
ran = []                                       # remove 0,3: the reweight of osd.3 fails
fake([before, before, after])     # plan, the read before --apply, after the reweight
bg.run_cmd = lambda cmd: (ran.append(cmd), (cmd[-2:] != ["osd.3", "0"], "EPERM"))[1]
sys.argv = ["x", "remove", "0,3", "--to", "10", "--apply", "--yes"]
with contextlib.redirect_stdout(io.StringIO()) as out:
    bg.main()
undo = sorted(glob.glob(os.path.join(tempfile.gettempdir(), bg.NAME + "-undo-remove-*.sh")))
check("remove: a failed reweight stops there, what moved is still pinned, flags unset, undo has only osd.0",
      ["ceph", "osd", "pg-upmap-items", "1.1", "11", "10"] in ran and ran[-2:] == [["ceph", "osd", "unset", "norebalance"],
      ["ceph", "osd", "unset", "norecover"]] and "FAILED crush reweight osd.3" in out.getvalue()
      and [l for l in open(undo[-1]) if "reweight" in l] == [l for l in open(undo[-1]) if "reweight osd.0 " in l] != [])
ran = []                                       # osd.2 holds a copy of 1.0 already: no target for it
fake([before, before, after])     # plan, the read before --apply, after the reweight
sys.argv = ["x", "remove", "0", "--to", "2", "--apply", "--yes"]
try:
    with contextlib.redirect_stdout(io.StringIO()):
        bg.main()
    msg = ""
except SystemExit as e:
    msg = str(e)
check("remove --apply: refused when a PG finds no target (without --force), nothing run",
      "found no target" in msg and ran == [])
tree = copy.deepcopy(TREE)
next(n for n in tree["nodes"] if n["id"] == 0)["crush_weight"] = 0
fake(before, tree=tree)
sys.argv = ["x", "remove", "0"]
try:
    with contextlib.redirect_stdout(io.StringIO()):
        bg.main()
    msg = ""
except SystemExit as e:
    msg = str(e)
check("remove: refuses an OSD with crush weight 0 already", "crush weight 0 already" in msg)
tree = copy.deepcopy(TREE)
next(n for n in tree["nodes"] if n["id"] == 12)["crush_weight"] = 0
fake(before + [pg("1.9", [1, 3, 5], [12, 3, 5], "active+remapped+backfilling")], tree=tree)   # osd.12: removed before, one old copy left
sys.argv = ["x", "remove", "0,12"]
with contextlib.redirect_stdout(io.StringIO()) as out:
    bg.main()
check("remove: an OSD at weight 0 in no up set (removed before, old copy still moving off) is skipped, not an error",
      "skipped osd.12" in out.getvalue() and "SOURCE" in out.getvalue() and "osd.0 " in out.getvalue())
sys.argv = ["x", "remove", "12"]
try:
    with contextlib.redirect_stdout(io.StringIO()):
        bg.main()
    msg = ""
except SystemExit as e:
    msg = str(e)
check("remove: only empty weight-0 OSDs: nothing to do", "nothing to do" in msg)

# 45. remove: reweight one group at a time (default 1 OSD, sleep between), then one pin round for all of them
before2 = before + [pg("1.2", [3, 4, 6])]
after2 = after + [pg("1.2", [2, 4, 6], [3, 4, 6], "active+remapped+backfill_wait")]   # one map for every later read
def remove2(*a, tree=TREE, reads=None, cmd=None, **kw):
    global ran
    ran = []
    fake(reads or [before2, before2, after2], tree=tree, **kw)
    bg.run_cmd = cmd or (lambda c: (ran.append(c), (True, ""))[1])
    sys.argv = ["x", "remove", *a]
    with contextlib.redirect_stdout(io.StringIO()) as out:
        try:
            bg.main()
        except SystemExit as e:
            print(f"EXIT {e}")
    return out.getvalue()
idx = lambda pred: [i for i, x in enumerate(ran) if pred(x)]
RW = lambda x: x[:4] == ["ceph", "osd", "crush", "reweight"]
PIN = lambda x: x[:3] == ["ceph", "osd", "pg-upmap-items"]
UNSET = lambda x: x[:3] == ["ceph", "osd", "unset"]
o = remove2("0,3", "--to", "10")
check("remove dry run shows the steps: 1 OSD at a time, 0 s (hdd default), the time, and the commands for later",
      "2. crush weight 0 for the 2 OSDs, 1 OSD at a time, 0 s wait between them (default for hdd; --step" in o
      and "(about 1 min for 2 pins, more if CRUSH moves other PGs;" in o and "ceph orch osd rm 0 3 --zap" in o and "0 s between batches (--batch" in o and ran == [])
ssd = copy.deepcopy(TREE)
for n in ssd["nodes"]:
    if n["type"] == "osd":
        n["device_class"] = "ssd"
o = remove2("0,3", "--to", "10", tree=ssd)
check("remove dry run on ssd: 10 s between reweights; pins 10 per batch, 10 at a time, 20 s between (ssd defaults)",
      "1 OSD at a time, 10 s wait between them (default for ssd; --step" in o
      and "10 per batch, 10 at a time, 20 s between batches (default for ssd; --batch" in o)
o = remove2("0,3", "--to", "10", "--sleep", "2", tree=ssd)
check("remove on ssd with --sleep 2: batch and concurrency still the ssd defaults", "10 per batch, 10 at a time, 2 s between batches (default for ssd; --batch" in o)
lots = [[pg(f"1.{i:x}", [0, 2 + 2 * (i % 3), 8 + 2 * (i % 2)], gb=.01) for i in range(600)]]
mins = lambda *a: int(remove2("0", *a, tree=ssd, reads=lots).split("does these steps (about ")[1].split(" min for 600 pins")[0])
check("remove: the time counts about 1 s for each round of --concurrency commands, 3 s of peering and --sleep per batch",
      (mins(), mins("--concurrency", "1"), mins("--batch", "0", "--concurrency", "5")) == (24, 33, 3))
o = remove2("0,3", "--to", "10", "--sleep", "2", "--batch", "5", "--concurrency", "3", tree=ssd)
check("remove on ssd with all three given: no default note", "5 per batch, 3 at a time, 2 s between batches (--batch" in o)
o = remove2("0,3", "--to", "10", "--step", "0", "--step-sleep", "5", tree=ssd)
check("remove --step 0: both OSDs at once, no 'default' note", "crush weight 0 for the 2 OSDs, all at once (--step" in o)
remove2("0,3", "--to", "10", "--apply", "--yes")
rw, pins, unset = idx(RW), idx(PIN), idx(UNSET)
check("remove --apply: flags set once, osd.0 then osd.3, then the pins (1.2 to its target 10), then the flags unset",
      len(rw) == 2 and len(unset) == 3 and rw[1] < min(pins) and max(pins) < min(unset)
      and ["ceph", "osd", "pg-upmap-items", "1.2", "2", "10"] in ran and len(idx(lambda x: x[:3] == ["ceph", "osd", "set"])) == 3)
BUSY, bg.busy_pgs = bg.busy_pgs, lambda *a: 1     # a PG keeps peering: stop after osd.0, pin it, unset
o = remove2("0,3", "--to", "10", "--apply", "--yes")
bg.busy_pgs = BUSY
check("remove: peering does not end in 2 min: no more reweights, osd.0 is pinned, flags unset, osd.3 named",
      "stopped: after 120 s" in o and len(idx(RW)) == 1 and ["ceph", "osd", "pg-upmap-items", "1.0", "1", "10"] in ran
      and UNSET(ran[-1]) and "not reweighted: osd.3" in o)
SLOW, bg.slow_ops = bg.slow_ops, iter([False, True]).__next__     # before the start: none; before the 2nd reweight: new
o = remove2("0,3", "--to", "10", "--apply", "--yes")
bg.slow_ops = SLOW
check("remove: new slow ops before the 2nd reweight: stops, osd.0 pinned, flags unset",
      "stopped: new slow ops" in o and len(idx(RW)) == 1 and idx(PIN) and UNSET(ran[-1]))
def ctrl_c(c):                                 # Ctrl-C while osd.3 is reweighted
    if c[-2:] == ["osd.3", "0"]:
        raise KeyboardInterrupt
    ran.append(c)
    return True, ""
o = remove2("0,3", "--to", "10", "--apply", "--yes", cmd=ctrl_c)
check("remove: Ctrl-C during the reweights: says so, osd.0 is still pinned, then the flags are unset, then it exits",
      "# stopped: interrupted" in o and ["ceph", "osd", "pg-upmap-items", "1.0", "1", "10"] in ran and UNSET(ran[-1]) and "EXIT" in o)
moved = [p if p["pgid"] != "1.2" else pg("1.2", [3, 4, 8], [3, 4, 6], "active+remapped+backfilling") for p in before2]
o = remove2("0,3", "--to", "10", "--apply", "--yes", reads=[before2, moved, after2])
check("remove: a planned PG that changed between the plan and --apply is dropped (left to CRUSH)",
      "# drop 1.2: it changed since the plan" in o and ["ceph", "osd", "pg-upmap-items", "1.2", "2", "10"] not in ran)
remove2("0,3", "--to", "10", "--apply", "--yes", "--step", "0")
rw = idx(RW)
check("remove --step 0: both reweights at once, before any pin", len(rw) == 2 and rw[1] == rw[0] + 1 and rw[1] < min(idx(PIN)))

# 46. Ctrl-C asks (c / s / k); k keeps the flags and a state file; a rerun finds it and resumes
import glob
def states():
    return glob.glob(os.path.join(tempfile.gettempdir(), bg.NAME + "-remove-*.json"))
def clear_states():
    for f in states():
        os.remove(f)
def interrupt_once(choice):
    """Ctrl-C at the first sleep (between the two rounds); pause() answers `choice`"""
    hit = []
    def sleep(x):
        if not hit:
            hit.append(1)
            raise KeyboardInterrupt
    bg.time.sleep, bg.pause = sleep, lambda zero, srcs: choice
clear_states()
interrupt_once("k")
o = remove2("0,3", "--to", "10", "--apply", "--yes", "--step-sleep", "5")
check("remove: Ctrl-C, answer k: osd.0 reweighted, nothing pinned, the flags NOT unset, state file kept, exit",
      len(idx(RW)) == 1 and not idx(PIN) and not idx(UNSET) and "stay set" in o and len(states()) == 1 and "EXIT" in o)
state_file = states()[0]
check("remove: the state file has the plan, the old up sets and the weights",
      all(k in json.load(open(state_file)) for k in ("srcs", "zero", "own", "snap", "plan", "old", "weights"))
      and json.load(open(state_file))["zero"] == [0])
def flags_set(f=True):
    real = bg.ceph
    bg.ceph = lambda *a: {**real(*a), "flags": "nobackfill,norebalance,norecover"} if a[:2] == ("osd", "dump") and f else real(*a)
    return real
zero0 = copy.deepcopy(TREE)
next(n for n in zero0["nodes"] if n["id"] == 0)["crush_weight"] = 0
bg.ask = lambda q: True
rerun = [pg("1.0", [1, 2, 4], [0, 2, 4], "active+remapped+backfill_wait"), pg("1.1", [6, 8, 10]), pg("1.2", [3, 4, 6])]
def resume(*a, flags=True, age=60, **kw):
    global ran
    ran = []
    for f in states():                           # the fake clock runs 10 s per call: make the file look a minute old
        d = json.load(open(f)); d["time"] = bg.time.time() - age; json.dump(d, open(f, "w"))
    fake([rerun], tree=zero0)
    real = flags_set(flags)
    bg.run_cmd = lambda c: (ran.append(c), (True, ""))[1]
    sys.argv = ["x", "remove", "0,3", "--to", "10", *a]
    with contextlib.redirect_stdout(io.StringIO()) as out:
        try:
            bg.main()
        except SystemExit as e:
            print(f"EXIT {e}")
    bg.ceph = real
    return out.getvalue()
o = resume("--apply")
check("remove rerun after a stop with k: finds the file, pins osd.0's PG to its target, unsets the flags, asks osd.3 again",
      "found an unfinished remove" in o and ["ceph", "osd", "pg-upmap-items", "1.0", "1", "10"] in ran
      and [r[3] for r in ran if UNSET(r)] == ["nobackfill", "norebalance", "norecover"] and not idx(RW) and "not reweighted: osd.3" in o
      and not states())
check("remove rerun: the prompt says how many PGs differ from the snapshot", "differ from the snapshot of the first run" in o)
clear_states()
interrupt_once("k")
remove2("0,3", "--to", "10", "--apply", "--yes", "--step-sleep", "5")
o = resume("--apply", "--yes")
check("remove rerun with --yes: never resumes by itself", "not resumed with --yes" in o and not ran)
o = resume(age=2 * 3600)
check("remove rerun 2 h later (many pins take long): still resumes", "found an unfinished remove from 120 min ago" in o)
o = resume(age=25 * 3600)
check("remove rerun 25 h later: not resumed, says why", "not resumed: it is 25 h old" in o and "found an unfinished" not in o)
o = resume()
check("remove rerun without --apply: tells what it would do, changes nothing", "found an unfinished remove" in o and "add --apply to resume" in o and not ran)
clear_states()
interrupt_once("k")
remove2("0,3", "--to", "10", "--apply", "--yes", "--step-sleep", "5")
bg.time.sleep = lambda s: None
osd12 = copy.deepcopy(zero0)                     # osd.12 was removed before: weight 0, no PG; the host name gives 0,3,12
next(n for n in osd12["nodes"] if n["id"] == 12)["crush_weight"] = 0
for f in states():
    d = json.load(open(f)); d["time"] = bg.time.time() - 60; json.dump(d, open(f, "w"))
ran = []
fake([rerun], tree=osd12)
real = flags_set()
bg.run_cmd = lambda c: (ran.append(c), (True, ""))[1]
sys.argv = ["x", "remove", "0,3,12", "--to", "10", "--apply"]
with contextlib.redirect_stdout(io.StringIO()) as out:
    bg.main()
bg.ceph = real
check("remove rerun: a host with an OSD removed before (weight 0, not in the file) still resumes",
      "found an unfinished remove" in out.getvalue() and [r[3] for r in ran if UNSET(r)] == ["nobackfill", "norebalance", "norecover"])
clear_states()
interrupt_once("k")
remove2("0,3", "--to", "10", "--apply", "--yes", "--step-sleep", "5")
bg.time.sleep = lambda s: None
for f in states():
    d = json.load(open(f)); d["time"] = bg.time.time() - 60; json.dump(d, open(f, "w"))
real_uid, bg.os = bg.os.getuid, SimpleNamespace(**{k: getattr(os, k) for k in dir(os) if not k.startswith("__")})
bg.os.getuid = lambda: os.getuid() + 1           # another user's file in the temp folder is not used
fake([rerun], tree=zero0)
real = flags_set()
sys.argv = ["x", "remove", "0,3", "--to", "10"]
with contextlib.redirect_stdout(io.StringIO()) as out:
    bg.main()
bg.ceph = real
check("remove rerun: a state file of another user is ignored", "found an unfinished" not in out.getvalue() and "not resumed" not in out.getvalue())
bg.os = os
clear_states()
interrupt_once("k")
remove2("0,3", "--to", "10", "--apply", "--yes", "--step-sleep", "5")
bg.time.sleep = lambda s: None
o = resume("--apply", flags=False)
check("remove rerun when the flags are gone: not resumed, says why, the normal plan goes on",
      "not resumed: the flags are not set any more" in o and "found an unfinished" not in o)
clear_states()
sig = []
SIGNAL, bg.signal = bg.signal, SimpleNamespace(SIGINT=bg.signal.SIGINT, SIG_IGN=bg.signal.SIG_IGN,
                                               signal=lambda n, h: (sig.append(h), "old")[1])
remove2("0,3", "--to", "10", "--apply", "--yes")
bg.signal = SIGNAL
check("remove: Ctrl-C is ignored while the flags are unset, then the old handler is back",
      sig == [SIGNAL.SIG_IGN, "old"])
clear_states()
interrupt_once("c")
o = remove2("0,3", "--to", "10", "--apply", "--yes", "--step-sleep", "5")
check("remove: Ctrl-C, answer c: goes on, both OSDs reweighted, pins, flags unset, state file removed",
      len(idx(RW)) == 2 and idx(PIN) and len(idx(UNSET)) == 3 and not states() and "EXIT" not in o)
clear_states()
interrupt_once("s")
o = remove2("0,3", "--to", "10", "--apply", "--yes", "--step-sleep", "5")
check("remove: Ctrl-C, answer s: osd.0 pinned, flags unset, state file removed, exit",
      len(idx(RW)) == 1 and idx(PIN) and len(idx(UNSET)) == 3 and not states() and "EXIT stopped: interrupted" in o)
bg.time.sleep = lambda s: None
# 46a. remove of an OSD that died and is out, but still has weight, in the middle of a backfill. 1.0 lost its copy on
# osd.0 and rebuilds on osd.1; 1.1 moves 12 -> 10. Weight 0 lowers the weight of h0: CRUSH then moves both; pin both back.
UND = "active+undersized+degraded+remapped+backfilling"
dead1 = [pg("1.0", [1, 2, 4], [2, 4], UND), pg("1.1", [6, 8, 10], [6, 8, 12], "active+remapped+backfilling")]
dead2 = [pg("1.0", [14, 2, 4], [2, 4], UND), pg("1.1", [6, 8, 11], [6, 8, 12], "active+remapped+backfill_wait")]
def dead(*a, reads=None, **kw):
    global ran
    ran = []
    fake(reads or [dead1, dead1, dead2], **{"down": (0,), "out": (0,), **kw})
    bg.run_cmd = lambda c: (ran.append(c), (True, ""))[1]
    sys.argv = ["x", "remove", *a]
    with contextlib.redirect_stdout(io.StringIO()) as out:
        try:
            bg.main()
        except SystemExit as e:
            print(f"EXIT {e}")
    return out.getvalue()
clear_states()
o = dead("0")
check("remove dead OSD, dry run: says it is out with weight, that no PG gets a new target, no zap, runs nothing",
      ran == [] and "osd.0: out, but it still has crush weight" in o and "dry run" in o and "--zap" not in o
      and "ceph osd purge 0" in o and "EXIT" not in o)
o = dead("0", "--apply", "--yes")
check("remove dead OSD --apply: flags (nobackfill too), weight 0, the rebuild and the running move keep their targets, unset",
      [r[3] for r in ran[:3]] == ["nobackfill", "norebalance", "norecover"] and ran[3][-2:] == ["osd.0", "0"]
      and sorted(ran[4:6]) == [["ceph", "osd", "pg-upmap-items", "1.0", "14", "1"], ["ceph", "osd", "pg-upmap-items", "1.1", "11", "10"]]
      and len(ran) == 9 and all(map(UNSET, ran[6:])) and "ceph osd purge 0" in o and "--zap" not in o and "EXIT" not in o)
o = dead("0", "--apply", "--yes", reads=[dead1 + [pg("1.2", [1, 2, 6], [2], "undersized+degraded+peered")]])
check("remove dead OSD: a PG that is not active stops it", "EXIT stopped: 1 PG" in o and "--force" in o and ran == [])
o = dead("0", "--apply", "--yes", reads=[dead1, dead1, dead2[:1] + [pg("1.1", [6, 8, 12])]])
check("remove dead OSD: a move that CRUSH takes back (up = acting, clean) is pinned to its target again",
      ["ceph", "osd", "pg-upmap-items", "1.1", "12", "10"] in ran)
o = dead("0", "--apply", "--yes", reads=[dead1] * 6 + [dead2])     # the PG stats come late: the old up sets for a while
check("remove dead OSD: nothing changed after the reweight yet: it waits longer, then pins", len(idx(PIN)) == 2)
o = dead("0", "--apply", "--yes", reads=[dead1])
check("remove dead OSD: CRUSH moves nothing at all: it ends without pins, flags unset", not idx(PIN) and len(idx(UNSET)) == 3 and "stopped" not in o)
hole = dead1 + [pg("1.3", [3, 5], state="active+undersized+degraded")]   # another OSD is down but in: up misses it
o = dead("0", reads=[hole])
check("remove dead OSD, dry run: says how many PGs it cannot pin", "# 1 PG cannot be pinned" in o and "EXIT" not in o)
check("remove dead OSD, dry run: no such line when all can be pinned", "cannot be pinned (another OSD" not in dead("0"))
stale = [pg("1.0", [0, 2, 4], state="stale+active+clean"), pg("1.1", [6, 8, 10])]
o = dead("0", reads=[stale])
check("remove dead OSD that an old PG still lists: says to wait or --force", "EXIT osd.0 is out, but 1 PG still" in o and "--force" in o)
o = dead("0", "--force", "--apply", "--yes", reads=[stale])
check("remove dead OSD that an old PG still lists, --force: runs", len(idx(RW)) == 1 and len(idx(UNSET)) == 3)
interrupt_once("k")
def first_wait(x):                             # Ctrl-C while it waits for the new map
    bg.time.sleep = lambda s: None
    raise KeyboardInterrupt
bg.time.sleep = first_wait
bg.busy_pgs, BUSY = (lambda *a: 1), bg.busy_pgs
o = dead("0", "--apply", "--yes")
bg.busy_pgs = BUSY
check("remove dead OSD: Ctrl-C, k: state file kept", len(states()) == 1 and not idx(UNSET))
def rerun_dead(w):
    for f in states():
        d = json.load(open(f)); d["time"] = bg.time.time() - 60; json.dump(d, open(f, "w"))
    t = copy.deepcopy(TREE)
    next(n for n in t["nodes"] if n["id"] == 0)["crush_weight"] = w
    global ran
    ran = []
    fake([dead2], down=(0,), out=(0,), tree=t)
    real = flags_set()
    bg.run_cmd = lambda c: (ran.append(c), (True, ""))[1]
    sys.argv = ["x", "remove", "0", "--apply"]
    with contextlib.redirect_stdout(io.StringIO()) as out:
        try:
            bg.main()
        except SystemExit as e:
            print(f"EXIT {e}")
    bg.ceph = real
    return out.getvalue()
kept = {f: open(f).read() for f in states()}
o = rerun_dead(1)
check("remove dead OSD rerun after its weight was put back: not resumed, it takes the weight away again",
      "not resumed: osd.0 has weight again" in o and len(idx(RW)) == 1)
for f, x in kept.items():
    open(f, "w").write(x)
o = rerun_dead(0)
check("remove dead OSD rerun: resumes, pins both, unsets the flags, purge text",
      "found an unfinished remove" in o and not idx(RW) and len(idx(PIN)) == 2 and len(idx(UNSET)) == 3 and "ceph osd purge 0" in o)
clear_states()
o = dead("0", "--apply", "--yes", out=())
check("remove: down but still in stops, names ceph osd out", "ceph osd out 0" in o and "EXIT" in o and ran == [])
o = dead("0", "--apply", "--yes", down=())
check("remove: out but up (still weight) works like a dead one", len(idx(RW)) == 1 and len(idx(PIN)) == 2 and "EXIT" not in o)
real_state, n_reads = bg.State, []
class Flap(real_state):                        # the OSD boots between the plan and --apply: Ceph marks it in again
    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        n_reads.append(1)
        if len(n_reads) > 1:
            self.out, self.marked_out = set(), set()
bg.State = Flap
o = dead("0", "--apply", "--yes")
bg.State = real_state
check("remove dead OSD: it came back in after the plan: nothing changed", "nothing changed" in o and "EXIT" in o and ran == [])
clean0 = [pg("1.0", [1, 2, 4]), pg("1.1", [6, 8, 10])]    # host h0 with osd.0 dead (rebuilt already) and osd.1 alive
clean1 = [pg("1.0", [14, 2, 4], [1, 2, 4], "active+remapped+backfill_wait"), pg("1.1", [6, 8, 11], [6, 8, 10], "active+remapped+backfill_wait")]
o = dead("0,1", "--to", "12", "--apply", "--yes", reads=[clean0, clean0, clean1])
check("remove a host with a dead and a live OSD: both get weight 0, the live one's PG goes to its target, the other PG stays",
      [ran[i][-2] for i in idx(RW)] == ["osd.0", "osd.1"] and ["ceph", "osd", "pg-upmap-items", "1.0", "14", "12"] in ran
      and ["ceph", "osd", "pg-upmap-items", "1.1", "11", "10"] in ran and "ceph osd purge 0" in o and "ceph orch osd rm 1 --zap" in o)
o = dead("0,1", "--to", "12", reads=[dead1])
check("remove a host with a live OSD while PGs are degraded: still stops without --force", "EXIT stopped: 1 PG" in o)
clear_states()
# 46b. a ceph child killed by the Ctrl-C of the terminal (return code -2) counts as Ctrl-C for the script
import signal
bg.subprocess = SimpleNamespace(run=lambda *a, **k: SimpleNamespace(returncode=-signal.SIGINT, stdout="", stderr=""),
                                TimeoutExpired=subprocess.TimeoutExpired)
for fn, args in ((RUN_CEPH, ("osd", "dump")), (RUN_CMD, ["ceph", "osd", "set", "x"])):
    try:
        fn(*args) if fn is RUN_CEPH else fn(args)
        hit = False
    except KeyboardInterrupt:
        hit = True
    check(f"a ceph child killed by SIGINT raises KeyboardInterrupt ({'ceph()' if fn is RUN_CEPH else 'run_cmd()'})", hit)
# 46c. 18.2.0-18.2.4 and 19.2.0-19.2.6 write inf/-inf/nan/-nan (read_balance); an inf in a string stays
INF = r'{"pools":[{"pool_name":"inf-pool \" :inf, -nan]","read_balance":{"a":inf,"b":-inf,"c":nan,"d":-nan},"inf":1}]}'
bg.subprocess = SimpleNamespace(run=lambda *a, **k: SimpleNamespace(returncode=0, stdout=INF, stderr=""),
                                TimeoutExpired=subprocess.TimeoutExpired)
p = RUN_CEPH("osd", "dump")["pools"][0]
check("ceph() reads inf, -inf, nan, -nan as None; inf inside a string or a key is not touched",
      p["pool_name"] == 'inf-pool " :inf, -nan]' and p["inf"] == 1 and set(p["read_balance"].values()) == {None})
bg.subprocess = subprocess

# 47. Ctrl-C while pinning asks too: c pins on, s stops pinning and unsets the flags, k keeps the flags
def pin_interrupt(choice):
    hit = []
    def cmd(c):
        if PIN(c) and not hit:
            hit.append(1)
            raise KeyboardInterrupt
        ran.append(c)
        return True, ""
    bg.pause = lambda zero, srcs: choice
    return cmd
clear_states()
o = remove2("0,3", "--to", "10", "--apply", "--yes", "--concurrency", "1", cmd=pin_interrupt("c"))
check("remove: Ctrl-C while pinning, c: pins go on, flags unset", idx(PIN) and len(idx(UNSET)) == 3 and "EXIT" not in o)
o = remove2("0,3", "--to", "10", "--apply", "--yes", "--concurrency", "1", cmd=pin_interrupt("s"))
check("remove: Ctrl-C while pinning, s: no more pins, flags unset", not idx(PIN) and len(idx(UNSET)) == 3)
clear_states()
o = remove2("0,3", "--to", "10", "--apply", "--yes", "--concurrency", "1", cmd=pin_interrupt("k"))
check("remove: Ctrl-C while pinning, k: flags NOT unset, state file kept, exit", not idx(UNSET) and len(states()) == 1 and "EXIT 1" in o)
clear_states()

# 47a. remove of several hosts: a PG with copies on more than one of them gets a target for every copy, in one pin
def planned(*a, **kw):
    """(output, the planned moves, {pg: the up set after all its moves}) of a remove"""
    got = []
    bg.finish = lambda args, moves, *x, **k: (got.extend(moves), FINISH(args, moves, *x, **k))
    o = remove2(*a, **kw)
    bg.finish = FINISH
    return o, got, {m["pg"]: m["want"] for m in got}
apart = lambda up: len({o // 2 for o in up}) == len(up)      # every copy on another host
two = [pg("1.0", [0, 2, 4]), pg("1.1", [1, 3, 6])]           # both have a copy on h0 and on h1
o, got, end = planned("h0,h1", reads=[two])
check("remove h0,h1: all 4 copies of the 2 PGs get a target, on hosts apart",
      len(got) == 4 and "found no target" not in o and all(apart(u) and not set(u) & {0, 1, 2, 3} for u in end.values()))
check("remove h0,h1: the copies that stay keep their place", end["1.0"][2] == 4 and end["1.1"][2] == 6)
o, got, end = planned("h0,h1,h2", reads=[[pg("1.0", [0, 2, 4])]])
check("remove h0,h1,h2: a PG with all 3 copies on them moves all 3", len(got) == 3 and apart(end["1.0"]) and min(end["1.0"]) >= 6)
ec6 = [pg("3.0", [0, 2, 4, 6, 8, 10], gb=8), pg("3.1", [10, 3, 8, 1, 4, 6], gb=8)]
o, got, end = planned("h0,h1", reads=[ec6])
check("remove h0,h1, EC 4+2 on 8 hosts: both shards go to the 2 free hosts, the other shards keep their position",
      len(got) == 4 and all(map(apart, end.values())) and end["3.0"][2:] == [4, 6, 8, 10]
      and [end["3.1"][i] for i in (0, 2, 4, 5)] == [10, 8, 4, 6])
o, got, end = planned("h0,h1", reads=[[pg("1.0", [0, 2, 4], gb=0), pg("1.1", [3, 1, 6], gb=0), pg("1.2", [4, 6, 8])]])
check("remove h0,h1: empty PGs move every copy too", len(got) == 4 and all(map(apart, end.values())) and "found no target" not in o)
o, got, end = planned("h0,h1", reads=[two], items={"1.0": [(8, 0)], "1.1": [(10, 3), (12, 6)]})
check("remove h0,h1: PGs that have upmap pairs already", len(got) == 4 and all(map(apart, end.values())) and end["1.1"][2] == 6)
o, got, end = planned("0", "--to", "10", reads=[[pg("1.0", [0, 2, 4])]], items={"1.0": [(10, 4)]})
check("remove: a target that is the From of an old pair is fine (the pairs are worked out again after the reweight)",
      end == {"1.0": [10, 2, 4]})
o, got, end = planned("h0,h1", "--to", "10,12", reads=[[pg("1.0", [0, 2, 4], gb=10)]], use={10: 40, 12: 60})
check("remove h0,h1: the plan counts both copies in the %USE of the targets", "40.0 → 50.0" in o and "60.0 → 70.0" in o)
o, got, end = planned("h0,h1,h2", "--apply", "--yes", reads=[ec6[:1]])
check("remove h0,h1,h2, EC 4+2: 5 hosts are left for 6 shards: it stops and says there is no free host",
      "EXIT stopped: 1 PG copy found no target" in o and "no free host" in o and "--max-use" not in o.split("EXIT")[0].split("no free host")[0]
      and len(got) == 2 and ran == [])
o, got, end = planned("h0,h1", "--to", "10,12", "--apply", "--yes", reads=[two[:1]], use={12: 84.5})
check("remove h0,h1: the only other host is too full: it stops and names --max-use, not the failure domain",
      "EXIT stopped: 1 PG copy found no target" in o and "--max-use 85" in o and "no free host" not in o and ran == [])
# the same 2 hosts, with --apply. After the reweights CRUSH has 1.0 on [6, 8, 4]; it must end on 10 and 12
one = [pg("1.0", [0, 2, 4])]
one_after = [pg("1.0", [6, 8, 4], [0, 2, 4], "active+remapped+backfill_wait")]
ends = lambda c, up: bg.apply_items(up, list(zip(map(int, c[4::2]), map(int, c[5::2]))))    # the up set that a pin gives
o, got, end = planned("0,2", "--to", "10,12", "--apply", "--yes", reads=[one, one, one_after], items={"1.0": [(14, 0)]})
pins = [ran[i] for i in idx(PIN)]
check("remove 0,2 --apply: one pin with both moves of the PG", {tuple(p) for p in pins} == {tuple(pins[0])} and ends(pins[0], [6, 8, 4]) == end["1.0"]
      and sorted(end["1.0"]) == [4, 10, 12])
undo = open(max(glob.glob(os.path.join(tempfile.gettempdir(), bg.NAME + "-undo-remove-*.sh")), key=os.path.getmtime)).read().splitlines()
check("remove 0,2: the undo file has both weights and one line with the old pairs of the PG",
      undo[0].startswith("ceph osd crush reweight osd.0 ") and undo[1].startswith("ceph osd crush reweight osd.2 ")
      and undo[2:] == ["ceph osd pg-upmap-items 1.0 14 0"])
gone8 = [pg("1.0", [0, 2, 8], [0, 2, 4], "active+remapped+backfilling")]
o, got, end = planned("0,2", "--to", "10,12", "--apply", "--yes", reads=[one, gone8, one_after])
check("remove 0,2: a PG that changed since the plan is dropped once, with both moves", o.count("# drop 1.0") == 1
      and not any({"10", "12"} & set(ran[i]) for i in idx(PIN)))
# a stop after osd.0: osd.2 keeps its weight, so its copy of 1.0 stays
half = [pg("1.0", [6, 2, 4], [0, 2, 4], "active+remapped+backfill_wait")]
SLOW, bg.slow_ops = bg.slow_ops, iter([False, True]).__next__
o, got, end = planned("0,2", "--to", "10,12", "--apply", "--yes", reads=[one, one, half])
bg.slow_ops = SLOW
check("remove 0,2, stopped after osd.0: only that copy goes to its target, the one on osd.2 stays",
      len(idx(RW)) == 1 and idx(PIN) and ends(ran[idx(PIN)[0]], [6, 2, 4]) == [end["1.0"][0], 2, 4])
clear_states()
o, got, end = planned("0,2", "--to", "10,12", "--apply", "--yes", reads=[one, one, one_after], cmd=pin_interrupt("k"))
check("remove 0,2, Ctrl-C while pinning, k: nothing pinned, state file kept", not idx(PIN) and len(states()) == 1)
for f in states():
    d = json.load(open(f)); d["time"] = bg.time.time() - 60; json.dump(d, open(f, "w"))
zero02 = copy.deepcopy(TREE)
for n in zero02["nodes"]:
    if n["id"] in (0, 2):
        n["crush_weight"] = 0
ran = []
fake([one_after], tree=zero02)
real = flags_set()
bg.run_cmd = lambda c: (ran.append(c), (True, ""))[1]
sys.argv = ["x", "remove", "0,2", "--to", "10,12", "--apply"]
with contextlib.redirect_stdout(io.StringIO()) as out:
    bg.main()
bg.ceph = real
check("remove 0,2 rerun after k: both copies of the PG are pinned to their planned targets, flags unset",
      "found an unfinished remove" in out.getvalue() and idx(PIN) and ends(ran[idx(PIN)[0]], [6, 8, 4]) == end["1.0"] and len(idx(UNSET)) == 3)
clear_states()
fake(two)
m = bg.drain_plan(bg.State(full=True), {o: None for o in range(4)}, None, per_target=math.inf, max_in=math.inf)[0]
check("drain --from h0,h1: still one move per PG in a run", sorted(x["pg"] for x in m) == ["1.0", "1.1"])

# 47b. remove of a drained OSD: no PG has osd.0 in up, so that check is true at once, but pg dump shows the side move
# of 1.1 (10 -> 11) only ~10 s after the reweight (OSDs report every ~5 s). Seen in production: no pin, 0.75% misplaced.
now, rw_at = [0], []
bg.time = SimpleNamespace(time=lambda: now[0], sleep=lambda x: now.__setitem__(0, now[0] + x), strftime=time.strftime)
B = [pg("1.0", [2, 4, 6]), pg("1.1", [6, 8, 10])]
A = [B[0], pg("1.1", [6, 8, 11], [6, 8, 10], "active+remapped+backfill_wait")]
fake(B)
pgs_now = lambda: A if rw_at and now[0] >= rw_at[0] + 10 else B
real = bg.ceph
bg.ceph = lambda *x: {"pg_stats": pgs_now()} if x[:2] == ("pg", "dump") else real(*x)
ran = []
bg.run_cmd = lambda c: (ran.append(c), RW(c) and rw_at.append(now[0]), (True, ""))[2]
sys.argv = ["x", "remove", "0", "--apply", "--yes"]
with contextlib.redirect_stdout(io.StringIO()):
    bg.main()
check("remove of a drained OSD: waits for pg dump to catch up, the side move 1.1 is pinned back to osd.10",
      ["ceph", "osd", "pg-upmap-items", "1.1", "11", "10"] in ran and UNSET(ran[-1]))
clear_states()

bg.time = TIME

# 48. cancel, replicated, a lost copy and a move at once (acting [0,4], up [6,8,4]): one new OSD is the
# rebuild (never stopped), the other the move from 0. The one that holds more (pg query) stays.
deg = [pg("1.0", [6, 8, 4], [0, 4], "active+undersized+degraded+remapped+backfilling"),
       pg("1.1", [6, 2, 4], [0, 2, 4], "active+remapped+backfilling"),            # one move: clear, no query
       pg("1.2", [0, 2, 4], [0, 2], "active+undersized+degraded+backfilling")]    # only a rebuild: no query
asked = []
def has(d):
    def f(pgs):
        asked.append(list(pgs))
        return {p: d for p in pgs}
    return f
bg.held = has({})
m, _ = cb(deg, {})
check("cancel: nothing known, the lower id is the move (as before): stop 6, keep 8",
      m["1.0"][2] == [0, 8, 4] and asked == [["1.0"]])
bg.held = has({6: 1.5, 8: 0})
m, _ = cb(deg, {})
check("cancel: osd.6 has part of a backfill, osd.8 nothing: stop 8, keep 6", m["1.0"][2] == [6, 0, 4])
bg.held = has({6: 0, 8: 2})
m, _ = cb(deg, {})
check("cancel: osd.8 is an async recovery target (full copy): keep 8", m["1.0"][2] == [0, 8, 4])
bg.held = has({6: 1.2, 8: 1.7})
m, _ = cb(deg, {})
check("cancel: both partial, osd.8 further: keep 8", m["1.0"][2] == [0, 8, 4])
asked.clear()
bg.held = has({})
cb(deg, {}, include="10")
check("cancel: no query when the filter hits no move of the PG", asked == [[]])
bg.held = has({6: 1.5, 8: 0})
fake(deg)
st = bg.State(full=True, df=True)
todo = bg.plan(st, "cancel-backfill", dict(include=None, exclude=None, source=False, target=False), None)[0]
out = io.StringIO()
with contextlib.redirect_stdout(out):
    bg.change_table(st, [t for t in todo if t[0] == "1.0"])
o = out.getvalue()
check("change table pairs like the plan: osd.8 loses its incoming move, osd.6 is not touched",
      "osd.8 " in o and "osd.6 " not in o)
bg.held = lambda pgs: {}

# 50. --batch / --concurrency / --sleep defaults by the device class of the OSDs a change touches (PACE)
args = SimpleNamespace(batch=None, concurrency=None, sleep=None)
fake([pg("1.0", [0, 2, 4])], tree=ssd)
st = bg.State()
bg.pace(args, st, {0, 2})
p_ssd = (bg.BATCH, bg.WORKERS, bg.SLEEP, bg.PACED)
fake([pg("1.0", [0, 2, 4])])
st = bg.State()
bg.pace(args, st, {0, 2})
p_hdd = (bg.BATCH, bg.WORKERS, bg.SLEEP, bg.PACED)
bg.pace(SimpleNamespace(batch=0, concurrency=0, sleep=3), st, {0})
p_set = (bg.BATCH, bg.WORKERS, bg.SLEEP, bg.PACED)
mix = copy.deepcopy(TREE)
next(n for n in mix["nodes"] if n["id"] == 0)["device_class"] = "ssd"
fake([pg("1.0", [0, 2, 4])], tree=mix)
bg.pace(args, bg.State(), {0, 2})
check("pace: ssd and hdd OSDs in one change: the ssd values (small batches, a sleep)", (bg.BATCH, bg.WORKERS, bg.SLEEP) == (10, 10, 20))
check("pace: ssd 10/10/20, hdd 50/5/0, given values win (concurrency 0 -> 1, batch 0 = all)",
      p_ssd == (10, 10, 20, "default for ssd; ") and p_hdd == (50, 5, 0, "") and p_set == (0, 1, 3, ""))
bg.BATCH, bg.WORKERS, bg.SLEEP, bg.PACED = 50, 5, 0, ""

# 49. held(): reads peer_info of pg query; empty info says MAX too, so last_update 0'0 = nothing
Q = {"peer_info": [{"peer": "6", "last_backfill": "MAX", "last_update": "0'0"},
                   {"peer": "8", "last_backfill": "1:80000000:::o:head", "last_update": "7'10"},
                   {"peer": "4", "last_backfill": "MAX", "last_update": "7'9"},
                   {"peer": "2(1)", "last_backfill": "MIN", "last_update": "7'10"}]}
Q["peer_info"].append({"last_backfill": "MAX"})                 # a bad entry: skipped, the others kept
RUN = subprocess.run
subprocess.run = lambda *a, **k: SimpleNamespace(returncode=0, stdout=json.dumps(Q) if "1.0" in a[0] else "not json")
try:
    h = HELD(["1.0", "1.1"])
finally:
    subprocess.run = RUN
check("held: MAX + 0'0 = 0, key 80000000 = 1.5, MAX = 2, MIN = 0, '2(1)' read as osd 2, bad PG left out",
      h == {"1.0": {6: 0, 8: 1.5, 4: 2, 2: 0}})
subprocess.run = lambda *a, **k: SimpleNamespace(returncode=-2, stdout="")
try:
    HELD(["1.0"])
    stopped = False
except KeyboardInterrupt:
    stopped = True
finally:
    subprocess.run = RUN
check("held: a ceph child killed by Ctrl-C stops the queries", stopped)

# 50. mgr balancer on in upmap mode: commands that write upmaps exit 1 (dry run too), check only warns; pg_num changing
def cli(*argv, bal={"active": False, "mode": "upmap"}, pools=POOLS):
    fake([pg("1.0", [0, 2, 4])])
    real, ran = bg.ceph, []
    def ceph(*a):
        if a == ("balancer", "status"):
            return bal() if callable(bal) else bal
        return dict(real(*a), pools=pools) if a == ("osd", "dump") else real(*a)
    bg.ceph, bg.run_cmd = ceph, lambda cmd: (ran.append(cmd), (True, ""))[1]
    sys.argv, out, code = ["x", *argv], io.StringIO(), 0
    try:
        with contextlib.redirect_stdout(out):
            bg.main()
    except SystemExit as e:
        code = e.code
    finally:
        bg.ceph = real
    return code, out.getvalue(), ran
OFF = "the mgr balancer is on: turn it off first with `ceph balancer off`"
for argv in (("drain", "--from", "0", "--to", "10"), ("remap", "1.0", "0", "10"), ("cancel-backfill",)):
    code, o, _ = cli(*argv, bal={"active": True, "mode": "upmap"})
    check(f"balancer on (upmap): {argv[0]} dry run exits 1 with the line, before planning", code == OFF and "PG" not in o)
code, o, _ = cli("drain", "--from", "0", "--to", "10", bal={"active": True, "mode": "upmap-read"})
check("balancer on (upmap-read, 19+): drain exits 1 too", code == OFF)
code, o, _ = cli("check", "--to", "10", bal={"active": True, "mode": "upmap"})
check("balancer on: check only warns and goes on", code == 0 and "# warning: " + OFF in o and "copies moving" in o)
code, o, _ = cli("drain", "--from", "0", "--to", "10")
check("balancer off: drain plans, no warning", code == 0 and "dry run" in o and "warning" not in o)
code, o, _ = cli("drain", "--from", "0", "--to", "10", bal=lambda: sys.exit("ceph balancer status failed: timeout"))
check("balancer status fails: a warning, drain still plans", code == 0 and "cannot read ceph balancer status" in o and "dry run" in o)
grow = copy.deepcopy(POOLS)
grow[0].update(pool_name="rep", pg_num=32, pg_num_target=64, pg_placement_num=32, pg_placement_num_target=64)
code, o, _ = cli("drain", "--usage-ge", "36")
check("drain --usage-ge 36 without --goal: goal 34 (2 below), not a fixed 88", code == 0 and "to below 34%" in o)
code, o, _ = cli("drain", "--usage-ge", "90", "--goal", "80")
check("drain --goal given: used as is", code == 0 and "to below 80%" in o)
code, o, _ = cli("drain", "--from", "0", "--to", "10", pools=grow)
check("pg_num 32 -> 64: drain warns and plans", code == 0 and "pool rep: pg_num 32 → 64" in o and "dry run" in o)
code, o, ran = cli("remove", "0", "--to", "10", "--apply", "--yes", pools=grow)
check("pg_num 32 -> 64: remove --apply stops without --force, runs nothing",
      code == "stopped: pg_num or pgp_num is changing (--force to run anyway)" and ran == [])
code, o, _ = cli("remove", "0", "--to", "10", "--force", pools=grow)
check("pg_num 32 -> 64: remove --force goes on (dry run)", code == 0 and "dry run" in o)

# 51. cancel --exclude-backfilling (pgremapper): a PG that copies now keeps its move, only backfill_wait ones stop
def cancel_out(*flags):
    fake([pg("1.0", [1, 2, 4], [0, 2, 4], "active+remapped+backfilling"),
          pg("1.1", [0, 2, 5], [0, 2, 4], "active+remapped+backfill_wait")], {"1.0": [(0, 1)], "1.1": [(4, 5)]})
    sys.argv, out = ["x", "cancel-backfill", "-v", *flags], io.StringIO()
    with contextlib.redirect_stdout(out):
        bg.main()
    return out.getvalue()
LOST = "1 of these PGs are backfilling now: their copied part is lost (--exclude-backfilling keeps them)"
o = cancel_out()
check("cancel: the backfilling and the waiting PG are stopped, the line says 1", "items 1.0\n" in o and "items 1.1\n" in o and LOST in o)
o = cancel_out("--exclude-backfilling")
check("cancel --exclude-backfilling: only the waiting PG, no line", "items 1.0\n" not in o and "items 1.1\n" in o and "backfilling now" not in o)


# 52. balance-degraded: move waiting rebuilds of a missing copy off a crowded OSD; existing copies never move
W, RUN = "active+undersized+degraded+remapped+backfill_wait", "active+undersized+degraded+remapped+backfilling"
def bd(pgs, items=None, use=None, **kw):
    fake(pgs, items, use)
    return bg.degraded_plan(bg.State(full=True), **kw)
pile = [pg("1.0", [0, 2, 4], [2, 4], RUN)] + [pg(f"1.{i}", [0, 2 * i + 2, 2 * i + 4], [2 * i + 2, 2 * i + 4], W) for i in (1, 2, 3)]
r = bd(pile, max_in=2)
mv = {m["pg"]: m for m in r.moves}
check("balance-degraded: osd.0 keeps the running rebuild and 1 waiting, 2 move", sorted(mv) == ["1.2", "1.3"])
check("balance-degraded: only the rebuild target changes, the copies stay",
      all(m["want"][1:] == m["up"][1:] and m["want"][0] == m["t"] for m in mv.values()))
check("balance-degraded: new OSDs on other hosts than osd.0, spread one each",
      all(m["t"] not in (0, 1) for m in mv.values()) and len({m["t"] for m in mv.values()}) == 2)
check("balance-degraded: a rebuild adds no misplaced objects", all(m["objs"] == 0 for m in mv.values()))
check("balance-degraded: osd.0 row 4 -> 2 incoming", r.rows[0][2:] == (4, 2))
r = bd(pile, max_in=9, use={0: 84})
check("balance-degraded --max-use: waiting rebuilds move until osd.0 is below 85%, the running one stays",
      sorted(m["pg"] for m in r.moves) == ["1.1", "1.2", "1.3"])
r = bd(pile, max_in=9, osds={5})
check("balance-degraded --osds: rebuilds to other OSDs are left alone", r.moves == [] and r.count == 0)
r = bd(pile, max_in=2, exclude=set(range(2, 16)))
check("balance-degraded: no new OSD left (--exclude-osds) -> they stay", r.moves == [] and r.nowhere == 2)
r = bd(pile, max_in=0)
check("balance-degraded: every OSD at --max-in 0, rebuilds still move to OSDs with fewer incoming moves",
      len(r.moves) == 3 and r.rows[0][3] == 1 and all(r.rows[m["t"]][3] == 1 for m in r.moves))
r = bd([pg("1.0", [0, 2, 4], [2, 4], RUN), pg("1.1", [0, 6, 8], [6, 8], W)]
       + [pg(f"1.{i}", [o, 2, 4], [3, 2, 4], "active+remapped+backfill_wait") for i, o in ((5, 10), (6, 12), (7, 14))], max_in=0,
       targets={10, 12, 14})
check("balance-degraded: no move when the new OSD would end with as many incoming moves as the old one", r.moves == [])

NONE = bg.NONE
ec = [pg(f"2.{i}", [0, 2 * i + 2, 2 * i + 3], [NONE, 2 * i + 2, 2 * i + 3], W) for i in range(3)]
r = bd(ec, max_in=1)
check("balance-degraded EC: 2 of 3 rebuilds in slot 0 move, one pair 0->t each",
      len(r.moves) == 2 and all(m["new"] == [(0, m["t"])] and m["want"][1:] == m["up"][1:] for m in r.moves))

r = bd([pg("1.5", [0, 2, 4], state="active+recovery_wait+degraded"),
        pg("1.6", [0, 2], [0, 2], "active+undersized+degraded"),
        pg("1.7", [0, 6, 4], [4], W), pg("1.8", [0, 2, 4])], max_in=0)
check("balance-degraded: skips in-place recovery, no OSD for the copy, two new OSDs; ignores clean PGs",
      r.moves == [] and r.count == 0 and sorted(r.skip.values()) == [1, 1, 1] and len(r.skip) == 3)

r = bd([pg("1.0", [0, 2, 4], [2, 4], RUN), pg("1.1", [0, 8, 4], [8, 4], W)], items={"1.1": [(6, 0), (12, 8)]}, max_in=1)
m = r.moves[0] if r.moves else {}
check("balance-degraded: the pin x->0 becomes x->t, the other pin stays", m.get("new") == [(6, m.get("t")), (12, 8)])

def bd_cli(reads, *argv):
    fake(reads)
    ran = []
    bg.run_cmd, bg.time.sleep = (lambda cmd: (ran.append(cmd), (True, ""))[1]), (lambda s: None)
    sys.argv, out, code = ["x", "balance-degraded", *argv], io.StringIO(), 0
    try:
        with contextlib.redirect_stdout(out):
            bg.main()
    except SystemExit as e:
        code = e.code
    return code, out.getvalue(), ran
code, o, ran = bd_cli([pile], "--max-in", "2")
check("balance-degraded dry run: summary, table, no command", code == 0 and "4 rebuilds of a missing copy to 1 OSD: 2 move" in o
      and "osd.0" in o and "dry run" in o and ran == [])
now = copy.deepcopy(pile); now[2]["state"] = RUN
code, o, ran = bd_cli([pile, now, now], "--max-in", "2", "--apply", "--yes")
check("balance-degraded --apply: a PG that started backfilling since the plan is dropped, the other runs",
      "drop 1.2" in o and [c[3] for c in ran] == ["1.3"])
busy = [pg(f"1.{i}", [o, 6, 8], [3, 6, 8], "active+remapped+backfill_wait") for i, o in ((20, 10), (21, 10), (22, 12), (23, 12))]
code, o, ran = bd_cli([pile + busy], "--max-in", "2", "--to", "10,12", "--apply", "--yes")
check("balance-degraded --apply: new OSDs already at --max-in (fewer than the old one) still get their move (lab bug)",
      "drop" not in o and len(ran) == 1 and ran[0][-1] in ("10", "12"))

# 29. shard size on disk: `ceph pg dump osds` allocated / logical bytes, per OSD, and the middle OSD of each pool
def disk(pool, **osds):                     # disk(3, o0=4.4) = osd.0 has 4.4 GiB allocated for pool 3
    return {"pool_statfs": [{"poolid": pool, "osd": int(n[1:]), "allocated": int(v * GB)} for n, v in osds.items()]}
EC = [0, 2, 4, 6, 8, 10]
ec8 = [pg(f"3.{i}", EC, gb=8) for i in range(2)]                      # 2 PGs * 8 GiB / k 4 = 4 GiB on each OSD
at11 = {f"o{o}": 4.4 for o in EC}                                     # 1.1 times that on disk
near = lambda r, want: r.keys() == want.keys() and all(abs(r[i] - want[i]) < 1e-6 for i in r)
check("on_disk: EC 4+2 at 1.1", near(on_disk(disk(3, **at11), ec8, {3: 4}), {3: 1.1}))
dead = [pg(f"3.{i}", EC, EC[:5] + [bg.NONE], gb=8) for i in range(2)]
check("on_disk: a dead OSD that is not purged does not count (Ceph keeps its last numbers)",
      near(on_disk(disk(3, **at11), dead, {3: 4}), {3: 1.1}))
moving = [pg("3.0", [12, 14] + EC[2:], EC, "active+remapped+backfilling", gb=8), pg("3.1", [12, 14] + EC[2:], gb=8)]
check("on_disk: the half copied PG on the targets of a running move does not count",
      near(on_disk(disk(3, o0=2.2, o2=2.2, o4=4.4, o6=4.4, o8=4.4, o10=4.4, o12=3.3, o14=3.3), moving, {3: 4}), {3: 1.1}))
check("on_disk: old PGs still being deleted on a few OSDs do not count",
      near(on_disk(disk(3, **dict(at11, o0=6.6, o2=5)), ec8, {3: 4}), {3: 1.1}))
allin = [pg("3.0", [12, 14, 13, 15, 1, 3], EC, "active+remapped+backfilling", gb=8),
         pg("3.1", EC, [12, 14, 13, 15, 1, 3], "active+remapped+backfilling", gb=8)]
check("on_disk: every OSD is a target: all of them are used, better than no ratio",
      near(on_disk(disk(3, **{f"o{o}": 2.4 for o in EC + [12, 14, 13, 15, 1, 3]}), allin, {3: 4}), {3: 1.2}))
check("on_disk: OSDs without per pool numbers (made before Nautilus): the others are used, or no ratio",
      near(on_disk(disk(3, o0=4.4), ec8, {3: 4}), {3: 1.1}) and on_disk({"pool_statfs": []}, ec8, {3: 4}) == {})
check("on_disk: nothing allocated yet and an omap only pool are left out",
      on_disk({"pool_statfs": disk(3, o0=0)["pool_statfs"] + disk(1, o0=5)["pool_statfs"]},
              ec8 + [pg("1.0", [0, 2, 4], gb=0)], {3: 4}) == {})
omap = pg("3.0", EC, gb=8)
omap["stat_sum"]["num_omap_bytes"] = 4 * GB
for full_df in (False, True):                 # load() reads pg dump osds itself, or State read it
    fake([omap], disk=disk(3, **{f"o{o}": 2.2 for o in EC}))
    size = bg.load(bg.State(full=True, df=full_df))[1](omap)
    check(f"load(), State df={full_df}: shard = (bytes * 1.1 + omap, not scaled) / k", abs(size - (8 * 1.1 + 4) / 4 * GB) < 1)

sys.exit(1 if check.failed else 0)
