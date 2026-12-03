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
        return f"applies {r['fz']}" if r["fz"] else "none_found"
    return "applies" if r["ca" if kind == "conservation_area" else "a4"] else "none_found"


def after_str(v):
    if v["status"] != "near_boundary" and not v.get("near_boundary"):
        return v["status"] + (f" {v['zone']}" if v["status"] == "applies" and "zone" in v else "")
    if "distance_m" in v:  # flood
        return f"near_boundary of {v['edge']}: {v['distance_m']} m, {v['side']}"
    near = "; ".join(f"{n['id']} {n['distance_m']} m {n['side']}" for n in v["near_boundary"])
    return f"{v['status']} (near: {near})"


with psycopg.connect(DATABASE_URL, row_factory=psycopg.rows.dict_row) as c:
    rows = c.execute(BEFORE).fetchall()
out = []
for r in rows:
    k = tools.get_planning_constraints(r["uprn"])["result"]
    for kind in ("conservation_area", "article_4", "flood_zone"):
        v = k[kind]
        if v["status"] == "near_boundary" or v.get("near_boundary"):
            out.append({"uprn": r["uprn"], "constraint": kind, "before": before_str(kind, r), "after": after_str(v)})
path = DATA / "reports" / "near_boundary.csv"
path.parent.mkdir(parents=True, exist_ok=True)
with open(path, "w", newline="") as f:
    w = csv.DictWriter(f, ["uprn", "constraint", "before", "after"])
    w.writeheader()
    w.writerows(out)
print(f"NEAR_BOUNDARY_M = {NEAR_BOUNDARY_M:g} m: {len({o['uprn'] for o in out})} homes, {len(out)} rows -> {path}")
for o in out:
    print(f"{o['uprn']:>13}  {o['constraint']:<18} {o['before']:<14} -> {o['after']}")
