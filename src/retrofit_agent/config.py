"""Project-wide settings. Secrets come from .env and are never logged."""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[2]
load_dotenv(ROOT / ".env")

DATA = ROOT / "data"
RAW = DATA / "raw"
EXTRACT = DATA / "extract"   # clipped open-data extracts (gitignored, reproducible)
EPC_DIR = DATA / "epc"       # EPC certificate JSON - NEVER committed
CACHE_DIR = DATA / "cache"   # PVGIS + LLM result caches

DATABASE_URL = os.environ.get(
    "RETROFIT_DATABASE_URL", "postgresql://retrofit:retrofit@127.0.0.1:5433/retrofit"
)

# Study area in EPSG:27700 (British National Grid): Jericho + Osney Town, Oxford.
BBOX_27700 = (449800.0, 205600.0, 451100.0, 207400.0)  # minx, miny, maxx, maxy
SRID = 27700

# Streets in scope. Jericho CA: Walton St, Cardigan St, Canal St, Great Clarendon St.
# Osney Town CA (Flood Zone 3): East St, Bridge St.
STUDY_STREETS = [
    "WALTON STREET",
    "CARDIGAN STREET",
    "CANAL STREET",
    "GREAT CLARENDON STREET",
    "EAST STREET",
    "BRIDGE STREET",
]


def secret(name: str) -> str | None:
    """Read a secret from the environment. Never print the return value."""
    v = os.environ.get(name, "").strip()
    return v or None
