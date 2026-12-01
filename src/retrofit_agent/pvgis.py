"""PVGIS (EU JRC) PVcalc at runtime, with an on-disk cache keyed by the request."""
from __future__ import annotations

import hashlib
import json

import httpx

from retrofit_agent.config import CACHE_DIR

PVCALC = "https://re.jrc.ec.europa.eu/api/v5_3/PVcalc"


def pvcalc(lat: float, lon: float, peakpower_kwp: float, aspect: int, angle: int = 35,
           loss: float = 14.0) -> dict:
    """Annual PV yield for a fixed plane. aspect: 0=south, -90=east, 90=west (PVGIS convention)."""
    params = {"lat": round(lat, 5), "lon": round(lon, 5), "peakpower": round(peakpower_kwp, 2),
              "loss": loss, "angle": angle, "aspect": aspect, "outputformat": "json"}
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
    totals = body["outputs"]["totals"]["fixed"]
    return {
        "id": f"PVGIS:{key}",
        "request": params,
        "annual_kwh": round(totals["E_y"]),
        "radiation_db": body["inputs"]["meteo_data"].get("radiation_db"),
        "url": str(httpx.URL(PVCALC, params=params)),
    }
