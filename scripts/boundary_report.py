"""make boundary-report: homes the near-boundary rule affects, before/after (UPRNs only, no LLM).

before = plain point-in-polygon at the UPRN point (the tools' behaviour until 2026-12-03)
after  = tools.get_planning_constraints (RULE:NEAR-BOUNDARY, NEAR_BOUNDARY_M from config)
Writes data/reports/near_boundary.csv (gitignored) and prints the table. Open data + UPRNs only.
"""
import csv

import psycopg

from retrofit_agent import tools
from retrofit_agent.config import DATA, DATABASE_URL, NEAR_BOUNDARY_M

BEFORE = """
SELECT h.uprn,
  EXISTS (SELECT 1 FROM src.conservation_area c WHERE ST_Intersects(c.geom, u.geom)) AS ca,
  EXISTS (SELECT 1 FROM src.article4_area a WHERE ST_Intersects(a.geom, u.geom)) AS a4,
  (SELECT max(flood_zone) FROM src.flood_zone f WHERE ST_Intersects(f.geom, u.geom)) AS fz
FROM src.home h JOIN src.os_uprn u USING (uprn) ORDER BY h.uprn"""


def before_str(kind, r):
    if kind == "flood_zone":
        return f"Flood Zone {r['fz'][-1]}" if r["fz"] else "Flood Zone 1"
    return "in" if r["ca" if kind == "conservation_area" else "a4"] else "not in"


def after_str(kind, v):
    """What the tools report now: the zone / designations the home is in, plus any near-edge note."""
    if kind == "flood_zone":
        return v["summary"]               # e.g. "Flood Zone 3 (4.0 m inside the Zone 2 edge - check)"
    near = {n["id"] for n in v["near_boundary"]}
    parts = [f"in {r['id']}" for r in v.get("records", []) if r["id"] not in near]
    parts += [f"{'in' if n['side'] == 'inside' else 'not in'} {n['id']} ({n['distance_m']} m {n['side']} its edge - check)"
              for n in v["near_boundary"]]
    return "; ".join(parts)


with psycopg.connect(DATABASE_URL, row_factory=psycopg.rows.dict_row) as c:
    rows = c.execute(BEFORE).fetchall()
out = []
for r in rows:
    k = tools.get_planning_constraints(r["uprn"])["result"]
    for kind in ("conservation_area", "article_4", "flood_zone"):
        v = k[kind]
        if v.get("near_boundary"):
            out.append({"uprn": r["uprn"], "constraint": kind, "before": before_str(kind, r),
                        "after": after_str(kind, v)})
path = DATA / "reports" / "near_boundary.csv"
path.parent.mkdir(parents=True, exist_ok=True)
with open(path, "w", newline="") as f:
    w = csv.DictWriter(f, ["uprn", "constraint", "before", "after"])
    w.writeheader()
    w.writerows(out)
print(f"NEAR_BOUNDARY_M = {NEAR_BOUNDARY_M:g} m: {len({o['uprn'] for o in out})} homes, {len(out)} rows -> {path}")
for o in out:
    print(f"{o['uprn']:>13}  {o['constraint']:<18} {o['before']:<12} -> {o['after']}")
