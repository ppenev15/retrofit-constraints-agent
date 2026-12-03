"""Flood zones for the web map only: EA Flood Zones 2/3 for the study bbox + 2.5 km.

The tools read data/extract/flood_zone.geojson (study bbox). This wider extract feeds only the map's
display layer (src.flood_zone_wide -> src.flood_zone_display), so the EA tiles' own edges lie outside the
map's pan limit (study bbox + 2 km). Writes data/extract/flood_zone_wide.geojson and adds an entry to
manifest.json.
"""
from __future__ import annotations

import datetime as dt
import json

import httpx
from fetch_constraints import EA_FZ, T, UA, ea_flood

from retrofit_agent.config import BBOX_27700, EXTRACT, FLOOD_DISPLAY_FETCH_M

m = FLOOD_DISPLAY_FETCH_M
w, s = T.transform(BBOX_27700[0] - m, BBOX_27700[1] - m)
e, n = T.transform(BBOX_27700[2] + m, BBOX_27700[3] + m)
with httpx.Client(headers=UA, timeout=120, follow_redirects=True) as c:
    fc = ea_flood(c, (w, s, e, n))
(EXTRACT / "flood_zone_wide.geojson").write_text(json.dumps(fc))
mf = json.loads((EXTRACT / "manifest.json").read_text())
mf["flood_zone_wide"] = {"source_url": EA_FZ, "retrieved": dt.date.today().isoformat(),
                         "features": len(fc["features"]), "bbox_wgs84": [w, s, e, n],
                         "use": "web map display only"}
(EXTRACT / "manifest.json").write_text(json.dumps(mf, indent=2))
print("flood_zone_wide", len(fc["features"]))
