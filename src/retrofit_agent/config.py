"""Project-wide settings. Secrets come from .env and are never logged."""
from __future__ import annotations

import os
import re
from pathlib import Path

from dotenv import load_dotenv
from psycopg.conninfo import make_conninfo

ROOT = Path(__file__).resolve().parents[2]
load_dotenv(ROOT / ".env")

DATA = ROOT / "data"
RAW = DATA / "raw"
EXTRACT = DATA / "extract"   # clipped open-data extracts (gitignored, reproducible)
EPC_DIR = DATA / "epc"       # EPC certificate JSON - NEVER committed
CACHE_DIR = DATA / "cache"   # PVGIS + LLM result caches


def secret(name: str) -> str | None:
    """Read a secret from the environment. Never print the return value."""
    v = os.environ.get(name, "").strip()
    return v or None


# Two roles, both with random passwords from .env (POSTGRES_PASSWORD, RETROFIT_RO_PASSWORD; placeholders
# in .env.example, nothing hard-coded). The app, tools, tests and report scripts connect as
# `retrofit_ro`: no superuser, SELECT on schema src only, read-only transactions. Only the loader
# (scripts/load.py) uses the owner role `retrofit` (the container's POSTGRES_USER), and it (re)creates
# the read-only role and its grants on every load (`make db-roles` does only that step).
# RETROFIT_DATABASE_URL / RETROFIT_ADMIN_DATABASE_URL override the whole connection string.
_DB = {"host": "127.0.0.1", "port": 5433, "dbname": "retrofit"}   # retrofit-db; never planning-db / 5432
DATABASE_URL = os.environ.get("RETROFIT_DATABASE_URL") or make_conninfo(
    **_DB, user="retrofit_ro", password=secret("RETROFIT_RO_PASSWORD") or "")
ADMIN_DATABASE_URL = os.environ.get("RETROFIT_ADMIN_DATABASE_URL") or make_conninfo(
    **_DB, user="retrofit", password=secret("POSTGRES_PASSWORD") or "")


# Study area in EPSG:27700 (British National Grid): Jericho + Osney Town, Oxford.
BBOX_27700 = (449800.0, 205600.0, 451100.0, 207400.0)  # minx, miny, maxx, maxy
SRID = 27700

# Near-boundary rule: a home whose UPRN point is within this distance of the edge of a flood zone,
# conservation area or Article 4 area is reported as "on the boundary - check" (with the distance),
# never as a clean in/out. 5 m: confirmed by the owner 2026-12-03. Override: RETROFIT_NEAR_BOUNDARY_M.
NEAR_BOUNDARY_M = float(os.environ.get("RETROFIT_NEAR_BOUNDARY_M", "5"))

# Web map flood display (not used by the tools): EA flood zones fetched for the study bbox + 2.5 km and
# clipped to the study bbox + 2 km, which is also the map's pan limit, so the cut is never on screen.
FLOOD_DISPLAY_FETCH_M = 2500.0
FLOOD_DISPLAY_CLIP_M = 2000.0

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


def study_street_of(address: str) -> str | None:
    """The study street an address is on, or None.

    The street name must follow the start, a comma or a house number, so a longer street that ends
    the same way does not count: "10 Hythe Bridge Street" is not Bridge Street (Osney)."""
    up = address.upper()
    for s in STUDY_STREETS:
        if re.search(rf"(?:^|,|\b\d+[A-Z]?)\s*{re.escape(s)}\b", up):
            return s
    return None

