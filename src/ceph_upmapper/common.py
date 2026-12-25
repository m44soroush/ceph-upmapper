import json, os, re, sys
from collections import Counter
from statistics import median

NONE = 2147483647
# --device-class names: a CRUSH device class, or your own name for one from CEPH_TIERS ("fast=ssd,big=hdd")
ALIAS = dict(x.strip().split("=", 1) for x in os.environ.get("CEPH_TIERS", "").split(",") if "=" in x)


def loads(s):             # JSON of a ceph call: one place for the quirks of its output
    try:
        return json.loads(s)
    except ValueError:    # 18.2.0-18.2.4, 19.2.0-19.2.6 write a float that is not finite as inf, -inf, nan, -nan
        return json.loads(re.sub(r'("(?:\\.|[^"\\])*")|-?(?:inf|nan)\b', lambda m: m[1] or "null", s))


def on_disk(dump, pgs, k):   # {pool id: real / logical bytes} from `ceph pg dump osds`; no entry = use 1
    real = {(x["poolid"], x["osd"]): x["allocated"] for x in dump.get("pool_statfs", [])}
    logical, targets, ratios = Counter(), set(), {}
    for p in pgs:
        pool = int(p["pgid"].split(".")[0])
        targets |= {(pool, o) for o in p["up"] if o not in p["acting"]}
        for o in p["acting"]:
            logical[pool, o] += p.get("stat_sum", {}).get("num_bytes", 0) / k.get(pool, 1)
    for (pool, o), n in logical.items():      # a dead OSD is in no acting set: its old numbers are not used
        if n and real.get((pool, o)):
            ratios.setdefault(pool, []).append(((pool, o) in targets, real[pool, o] / n))
    # the middle OSD: a few that still delete old PGs do not change it; targets hold half copied PGs, so only if all are
    return {i: median([r for t, r in v if not t] or [r for _, r in v]) for i, v in ratios.items()}


def resolve(nodes, spec):  # an OSD list (ids, ranges, any CRUSH bucket name) -> OSD ids; nodes = ceph osd tree by id
    names = {n["name"]: n for n in nodes.values()}
    def under(n):
        return {n["id"]} if n["type"] == "osd" else \
            set().union(*[under(nodes[c]) for c in n.get("children", []) if c in nodes])
    parts = [s.strip().removeprefix("bucket:") for s in spec.split(",") if s.strip()]  # pgremapper style
    if not parts:
        sys.exit("empty list of OSDs / hosts (keep: --to none stops every move)")
    out = set()
    for s in parts:
        if s == "none":
            continue
        if s.isdigit():
            if nodes.get(int(s), {}).get("type") != "osd":
                sys.exit(f"unknown OSD: {s}")
            out.add(int(s))
        elif s.replace("-", "").isdigit() and s.count("-") == 1:
            a, b = map(int, s.split("-"))
            out |= {o for o in range(a, b + 1) if nodes.get(o, {}).get("type") == "osd"}
        elif s in names:
            out |= under(names[s])
        else:
            sys.exit(f"unknown CRUSH bucket or OSD: {s}")
    if not out and "none" not in parts:
        sys.exit(f"{spec}: no OSD in it")
    return out
