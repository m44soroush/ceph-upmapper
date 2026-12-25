import json, os, re, sys
from collections import Counter

NONE = 2147483647
# --device-class names: a CRUSH device class, or your own name for one from CEPH_TIERS ("fast=ssd,big=hdd")
ALIAS = dict(x.strip().split("=", 1) for x in os.environ.get("CEPH_TIERS", "").split(",") if "=" in x)


def loads(s):             # JSON of a ceph call: one place for the quirks of its output
    try:
        return json.loads(s)
    except ValueError:    # 18.2.0-18.2.4, 19.2.0-19.2.6 write a float that is not finite as inf, -inf, nan, -nan
        return json.loads(re.sub(r'("(?:\\.|[^"\\])*")|-?(?:inf|nan)\b', lambda m: m[1] or "null", s))


def on_disk(df, pgs, k):   # {pool id: real / logical bytes} from `ceph df detail`; no entry = use 1
    s = df.get("stats", {})
    if s.get("num_per_pool_osds") != s.get("num_osds"):  # PGMap use_per_pool_stats: it reports logical sizes then
        return {}
    logical = Counter()
    for p in pgs:
        pool = int(p["pgid"].split(".")[0])
        logical[pool] += p.get("stat_sum", {}).get("num_bytes", 0) / k.get(pool, 1) * sum(o != NONE for o in p["acting"])
    real = {x["id"]: x["stats"].get("data_bytes_used") for x in df.get("pools", [])}
    # a pool average (OSD allocation units are not told apart); too big by the share of copies in flight or being deleted
    return {i: real[i] / n for i, n in logical.items() if n and real.get(i)}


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
