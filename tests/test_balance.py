#!/usr/bin/env python3
"""Random clusters for `ceph-upmapper balance`: plan, put the moves into the fake cluster (some finish, some keep
running), plan again, and check the invariants every round. Run: python3 tests/test_balance.py [seed ...]"""
import importlib.util, math, os, random, sys, time
from collections import Counter

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))
sys.dont_write_bytecode = True
import ceph_upmapper.upmap as bg
bg.removing = lambda osds: {}                   # the sim deletes old PGs at once
bg.pri_slots = lambda osds: {o: (random.Random(o).randint(0, 1), 1) for o in osds}

TIB = 1 << 40
SEEDS = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12]
PLAN = dict(band=2, max_moves=60, max_out=3, max_in=8, per_target=2, max_use=95)

class Sim:
    def __init__(self, seed):
        rnd = self.rnd = random.Random(seed)
        nh = rnd.randint(6, 24)
        new = set(rnd.sample(range(nh), rnd.randint(0, min(3, nh - 6))))   # empty hosts: CRUSH wants them, pins say no
        self.host, self.size, o = {}, {}, 0
        for h in range(nh):
            for _ in range(rnd.randint(2, 10)):
                self.host[o], self.size[o] = h, rnd.choice([9.1, 14.6, 18.2, 21.8]) * TIB
                o += 1
        self.new = new
        osds, old = list(self.host), [x for x in self.host if self.host[x] not in new]
        fill = rnd.uniform(0.5, 0.8) * sum(self.size[x] for x in old)
        n_ec, n_rep = len(osds) * 50 // 6, max(32, len(osds) * 10 // 3)
        self.raw, self.items, self.pgs, self.bytes = {}, {}, {}, {}
        for pool, n, width, share in ((1, n_ec, 6, 0.9), (2, n_rep, 3, 0.1)):
            for i in range(n):
                pg = f"{pool}.{i:x}"
                raw = self.crush(osds, width)
                up, pairs = list(raw), []
                for j, x in enumerate(raw):             # members on an empty host: pinned to an old host
                    if self.host[x] in new or rnd.random() < 0.03:
                        t = self.pick([y for y in old if self.host[y] not in {self.host[z] for z in up}])
                        pairs.append((x, t)); up[j] = t
                self.raw[pg], self.items[pg] = raw, pairs
                assert bg.apply_items(raw, pairs) == up
                avg = share * fill / (n * width)
                self.bytes[pg] = avg * (rnd.uniform(0.85, 1.15) if pool == 1 else rnd.uniform(0.3, 1.7)) * (4 if pool == 1 else 1)
                self.pgs[pg] = dict(pgid=pg, up=up, acting=list(up), acting_primary=up[0], up_primary=up[0], state="active+clean",
                                    stat_sum={"num_bytes": self.bytes[pg]})
        self.copied = 0                             # share of every running move that is on its target already
        self.base = {x: 0.005 * self.size[x] for x in osds}  # bluestore overhead that never moves

    def pick(self, osds):
        return self.rnd.choices(osds, weights=[self.size[x] for x in osds])[0]

    def crush(self, osds, width):
        out, hosts = [], set()
        while len(out) < width:
            x = self.pick([y for y in osds if self.host[y] not in hosts])
            out.append(x); hosts.add(self.host[x])
        return out

    def chunk(self, pg):                            # real bytes of a shard: on disk the EC pool takes 10% over its PG stats
        return self.bytes[pg] / 4 * 1.10 if pg.startswith("1.") else self.bytes[pg]

    def half(self):                                 # {(pool, osd): bytes} the running moves copied so far
        u = Counter()
        for pg, p in self.pgs.items():
            for x in set(p["up"]) - set(p["acting"]):
                u[bg.pool_of(pg), x] += self.chunk(pg) * self.copied
        return u

    def used(self, by="acting"):
        u = dict(self.base)
        for pg, p in self.pgs.items():
            for x in p[by]:
                u[x] += self.chunk(pg)
        return u

    def ceph(self, *a):
        a = " ".join(a)
        if a == "osd dump":
            return {"epoch": 1, "osds": [{"osd": x, "up": 1, "in": 1} for x in self.host],
                    "pools": [{"pool": 1, "crush_rule": 0, "type": 3, "erasure_code_profile": "ec42"},
                              {"pool": 2, "crush_rule": 0, "type": 1}],
                    "pg_upmap_items": [{"pgid": pg, "mappings": [{"from": f, "to": t} for f, t in v]}
                                       for pg, v in self.items.items() if v]}
        if a == "osd tree":
            hosts = sorted(set(self.host.values()))
            return {"nodes": [{"id": -1, "name": "default", "type": "root", "children": [-10 - h for h in hosts]}]
                    + [{"id": -10 - h, "name": f"h{h}", "type": "host",
                        "children": [x for x in self.host if self.host[x] == h]} for h in hosts]
                    + [{"id": x, "name": f"osd.{x}", "type": "osd", "device_class": "hdd",
                        "crush_weight": self.size[x] / TIB} for x in self.host]}
        if a == "osd crush rule dump":
            return [{"rule_id": 0, "steps": [{"op": "take", "item_name": "default"}, {"op": "chooseleaf_indep", "type": "host"}, {"op": "emit"}]}]
        if a.startswith("pg dump pgs"):
            return {"pg_stats": [dict(p) for p in self.pgs.values()]}
        if a == "osd df":
            u = self.used()
            for x, v in self.half().items():
                u[x[1]] += v
            return {"nodes": [{"id": x, "kb": self.size[x] / 1024, "kb_used": u[x] / 1024} for x in self.host]}
        if a == "pg dump osds":
            u = self.half()
            for pg, p in self.pgs.items():
                for x in p["acting"]:
                    u[bg.pool_of(pg), x] += self.chunk(pg)
            return {"pool_statfs": [{"poolid": i, "osd": x, "allocated": v} for (i, x), v in u.items()]}
        if a == "balancer status":
            return {"active": False, "mode": "upmap"}
        if a == "osd erasure-code-profile get ec42":
            return {"k": "4", "m": "2"}
        raise KeyError(a)

    def move(self, m):                              # what the mon does with pg-upmap-items, then backfill_wait
        p = self.pgs[m["pg"]]
        self.items[m["pg"]] = m["new"]
        p["acting"], p["up"] = list(p["up"]), bg.apply_items(self.raw[m["pg"]], m["new"])
        p["state"], p["up_primary"] = "active+remapped+backfill_wait", p["up"][0]

    def finish(self, share):                        # some running moves end: acting = up, data moved
        for p in self.pgs.values():
            if p["up"] != p["acting"] and self.rnd.random() < share:
                p["acting"], p["state"] = list(p["up"]), "active+clean"
                p["acting_primary"] = p["up"][0]

def stats(sim, mean):
    u = sim.used("up")                              # projected: running moves done
    pct = {x: 100 * u[x] / sim.size[x] for x in u}
    return (max(abs(v - mean) for v in pct.values()),
            sum(sim.size[x] * (pct[x] - mean) ** 2 for x in pct) / sum(sim.size.values()), pct)

def run(seed, rounds=400):
    sim = Sim(seed)
    bg.ceph = sim.ceph
    tier = set(sim.host)
    fails, moved, n_moves = [], 0, 0
    for p in list(sim.pgs.values())[::97]:          # a few PGs already moving at the start
        st = bg.State(full=True)
        for s in p["up"]:
            t = sim.rnd.choice(list(tier))
            m = bg.drain_move(st, p, s, t)
            if m:
                sim.move(dict(pg=p["pgid"], new=m[0]))
                break
    r0 = None
    for rnd in range(1, rounds + 1):
        st = bg.State(full=True)
        clean = {pg for pg, p in sim.pgs.items() if bg.is_clean(p)}
        r = bg.balance_plan(st, tier, **PLAN)
        r0 = r0 or r
        mean, hi, lo = (next(iter(d.values())) for d in (r.mean, r.hi, r.lo))   # one CRUSH root
        dev0, var0, _ = stats(sim, mean)
        if abs(mean - r0.mean[0]) > 1e-6:
            fails.append(f"round {rnd}: mean moved {r0.mean[0]} -> {mean}")
        pgs = [m["pg"] for m in r.moves]
        if len(set(pgs)) != len(pgs):
            fails.append(f"round {rnd}: a PG twice")
        for m in r.moves:
            raw, want = sim.raw[m["pg"]], m["want"]
            if m["pg"] not in clean:
                fails.append(f"round {rnd}: {m['pg']} was not clean")
            if bg.apply_items(raw, m["new"]) != want:
                fails.append(f"round {rnd}: {m['pg']} up {bg.apply_items(raw, m['new'])} != plan {want}")
            if len({sim.host[x] for x in want}) != len(want):
                fails.append(f"round {rnd}: {m['pg']} {want} breaks the host domain")
            if any(f not in raw for f, _ in m["new"]) or len({f for f, _ in m["new"]}) != len(m["new"]):
                fails.append(f"round {rnd}: {m['pg']} pairs {m['new']} the mon would drop (raw {raw})")
            if m["tu"] > hi + 1e-6 or m["su"] < lo - 1e-6:
                fails.append(f"round {rnd}: {m['pg']} overshoots: from {m['su']:.2f}% to {m['tu']:.2f}%")
            sim.move(m)
            moved += m["size"]; n_moves += 1
        dev1, var1, pct = stats(sim, mean)
        if dev1 > dev0 + 1e-6 or var1 > var0 + 1e-9:
            fails.append(f"round {rnd}: max deviation {dev0:.3f} -> {dev1:.3f}, variance {var0:.4f} -> {var1:.4f}")
        if not r.moves and not any(p["up"] != p["acting"] for p in sim.pgs.values()):
            break
        sim.finish(1.0 if not r.moves else 0.6)
    else:
        fails.append(f"no convergence in {rounds} rounds")
    out = {x for x, v in pct.items() if abs(v - mean) > PLAN["band"] + 1e-6}
    if set(r.left) != out or any(w != "no valid clean PG/target left" for w in r.left.values()):
        fails.append(f"end: outside the band {sorted(out)}, reasons {set(r.left.values())}")
    excess = sum(max(0, r0.before[x] - r0.hi[x]) / 100 * sim.size[x] for x in tier)
    deficit = sum(max(0, r0.lo[x] - r0.before[x]) / 100 * sim.size[x] for x in tier)
    b0 = bg.spread(r0.before, r0)
    return dict(seed=seed, hosts=len(set(sim.host.values())), new=len(sim.new), osds=len(tier), pgs=len(sim.pgs),
                rounds=rnd, moves=n_moves, dev=(max(abs(v - r0.mean[0]) for v in r0.before.values()), dev1),
                sd=(b0[4], math.sqrt(sum((v - mean) ** 2 for v in pct.values()) / len(pct))),
                moved=moved, excess=excess, deficit=deficit, left=len(out), fails=fails)

def uneven(sim):
    """how far the primaries are from the fair share (PGs / copies): sum of squares over every pool and OSD"""
    x = Counter()
    for pg, p in sim.pgs.items():
        x[pg[0], p["up_primary"]] += 1
        for o in p["up"]:
            x[pg[0], o] -= 1 / len(p["up"])
    return sum(v * v for v in x.values())

def fill_new_hosts(seed):
    """One plan with no limits on a cluster with empty hosts, all moves done: (moves, the worst gap in %USE points
    between the real %USE of an OSD and the plan's AFTER, the worst gap of a new plan made while the moves run,
    uneven primaries before and after), or None without one."""
    sim = Sim(seed)
    if not sim.new:
        return None
    bg.ceph, pri = sim.ceph, uneven(sim)
    r = bg.balance_plan(bg.State(full=True), set(sim.host),
                        **dict(PLAN, max_moves=None, max_out=math.inf, max_in=math.inf, per_target=math.inf))
    for m in r.moves:
        sim.move(m)
    used = sim.used("up")
    gap = lambda r: max(abs(100 * used[x] / sim.size[x] - after) for x, after in r.after.items())
    run = 0
    for sim.copied in (0.5, 0.95):
        for pg, p in sim.pgs.items():
            n = len(set(p["up"]) - set(p["acting"]))
            p["stat_sum"].update(num_objects=1000, num_objects_misplaced=round(1000 * (1 - sim.copied)) * n)
        run = max(run, gap(bg.balance_plan(bg.State(full=True), set(sim.host), **dict(PLAN, max_moves=0))))
    return len(r.moves), gap(r), run, pri, uneven(sim)

if __name__ == "__main__":
    seeds = [int(s) for s in sys.argv[1:]] or SEEDS
    print(f"{'seed':>4} {'hosts':>5} {'new':>3} {'OSDs':>4} {'PGs':>5} {'rounds':>6} {'moves':>5} {'max dev %':>13} "
          f"{'stddev':>12} {'moved TiB':>9} {'over TiB':>8} {'under TiB':>9} {'ratio':>5} {'left':>4} {'fails':>5} {'sec':>4}")
    bad = 0
    for seed in seeds:
        t0 = time.time()
        x = run(seed)
        low = max(x["excess"], x["deficit"])
        print(f"{seed:>4} {x['hosts']:>5} {x['new']:>3} {x['osds']:>4} {x['pgs']:>5} {x['rounds']:>6} {x['moves']:>5} "
              f"{x['dev'][0]:6.2f}->{x['dev'][1]:5.2f} {x['sd'][0]:5.2f}->{x['sd'][1]:5.2f} {x['moved'] / TIB:9.1f} "
              f"{x['excess'] / TIB:8.1f} {x['deficit'] / TIB:9.1f} {x['moved'] / low if low else 0:5.2f} {x['left']:>4} "
              f"{len(x['fails']):>5} {time.time() - t0:4.0f}", flush=True)
        for f in x["fails"][:5]:
            print("     FAIL " + f)
        bad += bool(x["fails"])
    print("ratio = moved / max(bytes above mean+band, bytes missing below mean-band), both at the start")
    pri = [0, 0]
    for seed in seeds:
        x = fill_new_hosts(seed)
        if x:
            pri = [pri[0] + x[3], pri[1] + x[4]]
            ok = x[1] <= 0.2 and x[2] <= 0.2
            print(f"{'ok  ' if ok else 'FAIL'} seed {seed}: empty host filled by one plan of {x[0]} moves, real %USE at most "
                  f"{x[1]:.2f} points from AFTER, {x[2]:.2f} for a plan made while the moves run", flush=True)
            bad += not ok
    if pri[0]:                                      # 1.01 when balance does not look at primaries
        ok = pri[1] <= 0.7 * pri[0]
        print(f"{'ok  ' if ok else 'FAIL'} primaries: distance from the fair share after / before these plans "
              f"{pri[1] / pri[0]:.2f} (at most 0.70)")
        bad += not ok
    sys.exit(1 if bad else 0)
