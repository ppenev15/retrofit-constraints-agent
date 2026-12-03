"""PVGIS (EU JRC) PVcalc at runtime, on a 100 m grid.

Privacy: a home's own coordinates are never sent. Each home is snapped to the centre of its 100 m
British National Grid cell, and PVGIS is asked for a 1 kWp system there. PV output scales linearly with
peak power, so one cached response per (cell, aspect) serves every home in that cell:
annual kWh = cell kWh/kWp x the home's kWp. Cache: data/cache/pvgis/<cell key>.json.
"""
from __future__ import annotations

import functools
import hashlib
import json
import math

import httpx
from pyproj import Transformer

from retrofit_agent.config import CACHE_DIR

PVCALC = "https://re.jrc.ec.europa.eu/api/v5_3/PVcalc"
CELL_M = 100
_TO_WGS84 = Transformer.from_crs(27700, 4326, always_xy=True)


def cell_centre(x: float, y: float) -> tuple[float, float]:
    """Centre of the 100 m BNG cell containing (x, y), EPSG:27700."""
    return (math.floor(x / CELL_M) * CELL_M + CELL_M / 2, math.floor(y / CELL_M) * CELL_M + CELL_M / 2)


@functools.lru_cache(maxsize=4096)
def _cell_lonlat(cx: float, cy: float) -> tuple[float, float]:
    # Memoised per cell: pyproj sets up a PROJ context per thread (about 45 ms on first use there).
    return _TO_WGS84.transform(cx, cy)


def cell_request(x: float, y: float, aspect: int, angle: int = 35, loss: float = 14.0) -> dict:
    cx, cy = cell_centre(x, y)
    lon, lat = _cell_lonlat(cx, cy)
    return {"lat": round(lat, 5), "lon": round(lon, 5), "peakpower": 1, "loss": loss, "angle": angle,
            "aspect": aspect, "outputformat": "json"}


def pvcalc(x: float, y: float, peakpower_kwp: float, aspect: int, angle: int = 35, loss: float = 14.0) -> dict:
    """Annual PV yield for a fixed plane. x, y: EPSG:27700 (snapped to the cell before anything is sent).
    aspect: 0=south, -90=east, 90=west (PVGIS convention)."""
    params = cell_request(x, y, aspect, angle, loss)
    key = hashlib.sha256(json.dumps(params, sort_keys=True).encode()).hexdigest()[:12]
    path = CACHE_DIR / "pvgis" / f"{key}.json"
    if path.exists():
        body = json.loads(path.read_text())
    else:
        r = httpx.get(PVCALC, params=params, timeout=60)
        r.raise_for_status()
        body = r.json()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(body))
    per_kwp = body["outputs"]["totals"]["fixed"]["E_y"]
    return {
        "id": f"PVGIS:{key}",
        "request": params,
        "cell_m": CELL_M,
        "kwh_per_kwp": round(per_kwp, 1),
        "annual_kwh": round(per_kwp * peakpower_kwp),
        "radiation_db": body["inputs"]["meteo_data"].get("radiation_db"),
        "url": str(httpx.URL(PVCALC, params=params)),
    }
