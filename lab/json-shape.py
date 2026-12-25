# Prints the JSON shape (key paths and types) of the ceph commands the tools use. Run inside the container: python3 - < json-shape.py
import json, subprocess, sys
def sh(cmd):
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    return r.returncode, r.stdout, r.stderr
def walk(o, path, out):
    if isinstance(o, dict):
        out.setdefault(path, set()).add("object")
        for k, v in o.items():
            walk(v, f"{path}.{k}" if path else k, out)
    elif isinstance(o, list):
        out.setdefault(path, set()).add("list")
        for v in o: walk(v, path + "[]", out)
    else:
        out.setdefault(path, set()).add(type(o).__name__)
def shape(title, cmd):
    rc, so, se = sh(["ceph", *cmd, "-f", "json"])
    print(f"## {title}: ceph {' '.join(cmd)}  rc={rc}")
    if rc: print("  ERROR", se.strip()[:300]); return None
    try: j = json.loads(so)
    except Exception as e: print("  NOT JSON", e, so[:200]); return None
    out = {}; walk(j, "", out)
    for p in sorted(out): print(f"  {p or '<root>'}: {'/'.join(sorted(out[p]))}")
    return j
shape("osd dump", ["osd", "dump"])
shape("osd tree", ["osd", "tree"])
shape("crush rule dump", ["osd", "crush", "rule", "dump"])
shape("pg dump pgs_brief", ["pg", "dump", "pgs_brief"])
d = shape("pg dump pgs", ["pg", "dump", "pgs"])
shape("osd df", ["osd", "df"])
shape("pg dump osds", ["pg", "dump", "osds"])
j = shape("pg ls", ["pg", "ls"])
shape("osd metadata", ["osd", "metadata"])
shape("pool ls detail", ["osd", "pool", "ls", "detail"])
shape("ec profile get", ["osd", "erasure-code-profile", "get", "ec21"])
shape("health", ["health"])
# config show-with-defaults: only the shape of the 3 options the tools read
rc, so, se = sh(["ceph", "config", "show-with-defaults", "osd.0", "-f", "json"])
print(f"## config show-with-defaults osd.0 rc={rc}")
if rc: print("  ERROR", se.strip()[:300])
else:
    c = json.loads(so); print("  type", type(c).__name__, "len", len(c))
    for k in ("osd_max_backfills", "osd_recovery_max_active", "osd_recovery_sleep_hdd", "osd_recovery_sleep"):
        v = c.get(k) if isinstance(c, dict) else None
        print(f"  {k} = {json.dumps(v)[:120]}")
rc, so, se = sh(["ceph", "tell", "osd.0", "dump_recovery_reservations", "-f", "json"])
print(f"## tell osd.0 dump_recovery_reservations rc={rc}")
if rc: print("  ERROR", se.strip()[:300])
else:
    out = {}; walk(json.loads(so), "", out)
    for p in sorted(out): print(f"  {p or '<root>'}: {'/'.join(sorted(out[p]))}")
bfl = [p["pgid"] for p in (j if isinstance(j, list) else (j or {}).get("pg_stats", [])) if "backfill" in p.get("state", "")]
print("## backfilling PGs:", bfl[:6])
for pre in ("2.", "3."):
    one = [x for x in bfl if x.startswith(pre)]
    if one: shape("pg query " + one[0] + (" (replicated)" if pre == "2." else " (EC)"), ["pg", one[0], "query"])
