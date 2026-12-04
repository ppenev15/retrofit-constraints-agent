"""Local web map: FastAPI backend for a single-page MapLibre GL JS frontend (static/, no build step).

Served on 127.0.0.1 only (see `serve`). Endpoints:
  GET  /api/config                 basemaps, flags, budget state
  GET  /api/sources                attribution for every source shown or used
  GET  /api/layers/{name}          GeoJSON (EPSG:4326) from PostGIS
  GET  /api/verdicts               tool verdicts per home and per building (computed once, no LLM)
  GET  /api/building/{id}          homes in one OS building (flats listed to choose from)
  GET  /api/home/{uprn}            constraints + tool facts for one home (no LLM)
  POST /api/search                 address / UPRN lookup in the local DB (POST: keeps typed addresses
                                   out of the access log)
  GET  /api/cite/{id}              geometry + metadata of a cited record (for highlighting)
  POST /api/ask                    runs the agent for one UPRN (rate-limited, budgeted)
  GET  /tiles/os/{style}/{z}/{x}/{y}.png
                                   OS Maps API ZXY proxy, style light|road (only with OS_API_KEY; the key
                                   stays server-side and is sent to OS as a header, never in a URL)

Coordinate transform: geometries are stored in EPSG:27700 and sent as EPSG:4326 through
src.to_wgs84 (sql/schema.sql): an explicit PROJ pipeline with the OSTN15 grid, which the retrofit-db
image ships (docker/db/Dockerfile). Without the grid the query fails; it never falls back to the
EPSG:1314 Helmert (about 2 m). TRANSFORM_NOTE below is shown in the attribution panel.

Public demo mode (DEMO_SYNTHETIC_EPC=1, see synthetic.py): every EPC attribute is synthetic and
labelled as such in /api/config, /api/home, /api/ask and the UI; address search and show_addresses
are refused.

Browser hardening (every response): a Content-Security-Policy (scripts only from this server and the
pinned MapLibre build; frame-ancestors 'none'), X-Frame-Options DENY, X-Content-Type-Options nosniff,
Referrer-Policy no-referrer. /api/* and /tiles/* refuse cross-site requests (Sec-Fetch-Site; /tiles only
same-origin), so another web page cannot use the server, e.g. spend the OS key through <img> tags.
Errors: the browser gets short generic messages; details go to the server log only.

Privacy:
- Ask the AI sends only a fixed question template with the UPRN. The browser cannot send free text
  to the LLM, and llm.check_outgoing still refuses any request with an EPC address or postcode.
- By default responses carry no EPC address or postcode (labels are "UPRN n"). Addresses are shown only
  with show_addresses (make web SHOW_ADDRESSES=1), for private local use. Address search works in
  both modes, against the local DB only.
"""
from __future__ import annotations

import copy
import datetime
import json
import logging
import os
import re
import threading
import time
from collections import Counter, deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from retrofit_agent import agent, llm, privacy, synthetic, tools
from retrofit_agent.config import BBOX_27700, FLOOD_DISPLAY_CLIP_M, NEAR_BOUNDARY_M, secret
from retrofit_agent.db import connect as _conn
from retrofit_agent.rules import RULES, rule_citation

HOST = "127.0.0.1"   # never bind anything else: EPC data and a paid LLM key sit behind this server
log = logging.getLogger("retrofit_agent.web")

MAPLIBRE = "https://unpkg.com/maplibre-gl@5.24.1/dist/"   # index.html loads it with SRI hashes
OSM_TILES = "https://tile.openstreetmap.org"
CSP = "; ".join([
    "default-src 'self'",
    f"script-src 'self' {MAPLIBRE}",
    f"style-src 'self' {MAPLIBRE}",                      # no inline styles: app.js sets el.style (CSSOM)
    f"img-src 'self' data: blob: {OSM_TILES}",
    f"connect-src 'self' {OSM_TILES}",                   # MapLibre fetches raster tiles
    "worker-src blob:", "child-src blob:",               # MapLibre's worker is a blob: URL
    "object-src 'none'", "base-uri 'none'", "form-action 'self'", "frame-ancestors 'none'",
])
SECURITY_HEADERS = {"Content-Security-Policy": CSP, "X-Frame-Options": "DENY",
                    "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer"}
TILE_TYPES = {"image/png", "image/jpeg"}   # the only upstream content types the OS proxy passes on
STATIC = Path(__file__).parent / "static"

TRANSFORM_NOTE = ("EPSG:27700 to EPSG:4326 in PostGIS with OSTN15 (PROJ grid uk_os_OSTN15_NTv2_OSGBtoETRS.tif, "
                  "BSD-2-Clause, derived from Ordnance Survey data): OSGB36 to ETRS89 by the OSTN15 NTv2 grid, "
                  "about 0.1 m; ETRS89 taken as WGS 84 (EPSG:1149), as in EPSG 'OSGB36 to WGS 84 (9)'.")

MEASURES = {"heat_pump": tools.assess_heat_pump, "solar_pv": tools.assess_solar_pv,
            "wall_insulation": tools.assess_wall_insulation}
ASK_TEMPLATES = {
    "all": "What retrofit options (heat pump, solar PV, wall insulation) and planning constraints apply to {home}?",
    "heat_pump": "Is {home} suitable for an air source heat pump, and which planning constraints apply?",
    "solar_pv": "Can I put solar panels on {home}, and which planning constraints apply?",
    "wall_insulation": "What wall insulation could {home} have, and which planning constraints apply?",
}

# GeoJSON layers. Every feature carries "cite": the id the tools cite for that record.
# Display layers without a source record (study_area) or merging several (flood_zones) carry no "cite";
# flood shapes list their EA records in "records".
_GJ = "ST_AsGeoJSON(src.to_wgs84({g}), 7)::json"
_STUDY = "(SELECT ST_Union(geom) FROM src.study_area)"
LISTED_SHOWN_M = 100   # listed buildings shown within the study area + 100 m
LAYERS: dict[str, str] = {
    "study_area": f"""
        SELECT area, name, {_GJ.format(g='geom')} AS geometry FROM src.study_area ORDER BY area""",
    "buildings": f"""
        SELECT b.id, 'OSB:' || b.id AS cite, coalesce(n.homes, 0) AS homes,
               {_GJ.format(g='b.geom')} AS geometry
        FROM src.os_building b
        LEFT JOIN (SELECT building_id, count(*) AS homes FROM src.home GROUP BY building_id) n
               ON n.building_id = b.id""",
    "conservation_areas": f"""
        SELECT entity, 'CA:' || entity AS cite, name, reference, designation_date::text AS designated,
               {_GJ.format(g='geom')} AS geometry
        FROM src.conservation_area""",
    "article4_areas": f"""
        SELECT entity, 'A4:' || entity AS cite, name, reference, start_date::text AS start_date,
               array_to_string(pd_rights, ', ') AS pd_rights,
               pd_rights && %(retrofit_pd)s::text[] AS relevant_to_retrofit,
               {_GJ.format(g='geom')} AS geometry
        FROM src.article4_area""",
    "listed_buildings": f"""
        SELECT list_entry, 'NHLE:' || list_entry AS cite, name, grade, list_date::text AS listed,
               {_GJ.format(g='geom_point')} AS geometry
        FROM src.listed_building
        WHERE geom_point IS NOT NULL AND ST_DWithin(geom_point, {_STUDY}, {LISTED_SHOWN_M})""",
    # Dissolved and clipped to the study area + 200 m in src.flood_zone_display (display only;
    # /api/cite returns each EA record's full geometry).
    "flood_zones": f"""
        SELECT zone, array_to_string(records, ',') AS records, {_GJ.format(g='geom')} AS geometry
        FROM src.flood_zone_display ORDER BY zone""",
    "uprn_points": f"""
        SELECT u.uprn::text AS uprn, 'UPRN:' || u.uprn AS cite, (h.uprn IS NOT NULL) AS home,
               {_GJ.format(g='u.geom')} AS geometry
        FROM src.os_uprn u LEFT JOIN src.home h ON h.uprn = u.uprn
        WHERE u.geom && ST_MakeEnvelope(%(minx)s, %(miny)s, %(maxx)s, %(maxy)s, 27700)""",
}

# Initial view: the study streets (study area outlines + 40 m).
BOUNDS_SQL = """SELECT ST_XMin(b) AS w, ST_YMin(b) AS s, ST_XMax(b) AS e, ST_YMax(b) AS n
                FROM (SELECT ST_Extent(src.to_wgs84(ST_Buffer(geom, 40)))::box2d AS b FROM src.study_area) x"""

# OS Maps API, ZXY, EPSG:3857. Zooms 7-16 are OS OpenData (Open Zoomstack) at no cost on every plan;
# 17-20 are Premium (OS MasterMap Topography). Source: docs.os.uk OS Maps API "Layers and styles"
# (read 2026-12-03). No premium tile is ever requested: above zoom 16 the browser overzooms the zoom-16
# tiles (source maxzoom) and this proxy refuses anything outside 7-16 without calling OS.
OS_TILE_URL = "https://api.os.uk/maps/raster/v1/zxy/{layer}/{z}/{x}/{y}.png"
OS_STYLES = {"light": "Light_3857", "road": "Road_3857"}   # both OpenData at 7-16 (no Leisure in 3857)
OS_MIN_ZOOM, OS_MAX_FREE_ZOOM = 7, 16
OS_STATEMENT = "Contains OS data © Crown copyright and database rights {year}"  # OS os-api-branding
# Links OS's branding page asks for next to the statement. OS gives no URLs for them, so these are the
# OS pages that fit (DATA_LICENCES.md, "OS Maps API basemap"): the OS API Service Terms, linked from
# docs.os.uk "Authentication", and the support contact linked from docs.os.uk "OS API branding".
OS_TERMS_URL = "https://osdatahub.os.uk/support/legal/api-terms"
OS_ERROR_URL = "https://www.ordnancesurvey.co.uk/contact-us"


@dataclass
class Settings:
    budget_usd: float | None = None      # per-process LLM spend cap; Ask is refused without one
    show_addresses: bool = False          # private local use only
    min_interval_s: float = 20.0          # between two Ask runs
    max_per_hour: int = 15
    allowed_hosts: list[str] = field(default_factory=lambda: ["127.0.0.1", "localhost"])
    port: int = 8765
    llm_enabled: bool | None = None       # None: key present and RETROFIT_ALLOW_LLM != "0"
    os_api_key: str | None = None         # None: read OS_API_KEY from .env
    precompute_verdicts: bool = True


def _feature_collection(rows: list[dict]) -> dict:
    feats = []
    for r in rows:
        g = r.pop("geometry")
        feats.append({"type": "Feature", "geometry": g, "properties": r})
    return {"type": "FeatureCollection", "features": feats}


# --------------------------------------------------------------------------- verdicts (tools only)

class Verdicts:
    """Tool verdict per home for each measure, plus a per-building roll-up. Computed once in the
    background (about 40 s cold, mostly PVGIS cell lookups; seconds once those are cached)."""

    def __init__(self) -> None:
        self.status = "pending"
        self.error: str | None = None
        self.homes: dict[str, dict[str, str]] = {}      # measure -> {uprn: verdict}
        self.buildings: dict[str, dict[str, Any]] = {}  # measure -> {building_id: {verdict, counts}}
        self.boundary: dict[str, list[str]] = {}         # uprn -> constraint kinds on the boundary (check)
        self.boundary_buildings: dict[str, list[str]] = {}  # building_id -> uprns on a boundary
        self._lock = threading.Lock()

    def start(self) -> None:
        with self._lock:
            if self.status in ("running", "ready"):
                return
            self.status = "running"
        threading.Thread(target=self._compute, daemon=True, name="verdicts").start()

    def _compute(self) -> None:
        try:
            with _conn() as c:
                homes = c.execute("SELECT uprn, building_id FROM src.home").fetchall()

            def one(h):
                return h, {m: fn(h["uprn"])["result"] for m, fn in MEASURES.items()}
            with ThreadPoolExecutor(8) as ex:
                results = list(ex.map(one, homes))
            by_home = {m: {} for m in MEASURES}
            by_bldg: dict[str, dict[str, Counter]] = {m: {} for m in MEASURES}
            boundary: dict[str, list[str]] = {}
            bnd_bldg: dict[str, list[str]] = {}
            for h, res in results:
                v = {m: r["suitability"] for m, r in res.items()}
                kinds = sorted({k for r in res.values() for k in r.get("boundary_check", [])})
                if kinds:
                    boundary[str(h["uprn"])] = kinds
                    if h["building_id"]:
                        bnd_bldg.setdefault(h["building_id"], []).append(str(h["uprn"]))
                for m, verdict in v.items():
                    by_home[m][str(h["uprn"])] = verdict
                    if h["building_id"]:
                        by_bldg[m].setdefault(h["building_id"], Counter())[verdict] += 1
            self.homes = by_home
            self.boundary, self.boundary_buildings = boundary, bnd_bldg
            self.buildings = {m: {b: {"verdict": next(iter(cnt)) if len(cnt) == 1 else "mixed",
                                      "counts": dict(cnt)} for b, cnt in d.items()}
                              for m, d in by_bldg.items()}
            self.status = "ready"
        except Exception:  # noqa: BLE001 - details to the server log, a generic message to the UI
            log.exception("tool verdicts failed")
            self.error, self.status = "verdicts failed; see the server log", "error"


# --------------------------------------------------------------------------- Ask the AI guard

class AskGuard:
    """One run at a time, a minimum interval between runs and an hourly cap."""

    def __init__(self, min_interval_s: float, max_per_hour: int) -> None:
        self.min_interval_s, self.max_per_hour = min_interval_s, max_per_hour
        self.started: deque[float] = deque()
        self.busy = threading.Lock()
        self._lock = threading.Lock()

    def acquire(self) -> None:
        now = time.monotonic()
        with self._lock:
            while self.started and now - self.started[0] > 3600:
                self.started.popleft()
            if self.started and now - self.started[-1] < self.min_interval_s:
                wait = self.min_interval_s - (now - self.started[-1])
                raise HTTPException(429, f"rate limited: wait {wait:.0f} s", headers={"Retry-After": f"{wait:.0f}"})
            if len(self.started) >= self.max_per_hour:
                raise HTTPException(429, f"rate limited: {self.max_per_hour} answers per hour reached")
            if not self.busy.acquire(blocking=False):
                raise HTTPException(429, "another answer is running")
            self.started.append(now)

    def release(self) -> None:
        self.busy.release()

    def state(self) -> dict:
        now = time.monotonic()
        last = self.started[-1] if self.started else None
        return {"min_interval_s": self.min_interval_s, "max_per_hour": self.max_per_hour,
                "used_last_hour": sum(1 for t in self.started if now - t <= 3600),
                "wait_s": max(0.0, round(self.min_interval_s - (now - last), 1)) if last else 0.0}


# --------------------------------------------------------------------------- redaction

def _redact(obj: Any, show_addresses: bool) -> Any:
    """Default: drop address/postcode fields and "Address:" facts, then pseudonymize every string
    (a known EPC address becomes "UPRN n", a postcode "<postcode>")."""
    if show_addresses:
        return obj
    out = privacy._drop_address_fields(copy.deepcopy(obj))

    def strip(o):
        if isinstance(o, dict):
            return {k: strip(v) for k, v in o.items()}
        if isinstance(o, list):
            return [strip(v) for v in o if not (isinstance(v, dict) and str(v.get("claim", "")).startswith("Address:"))]
        return o
    return json.loads(privacy.pseudonymize(json.dumps(strip(out), default=str)))


def _label(uprn: int, address: str | None, show: bool) -> str:
    return f"{address} (UPRN {uprn})" if show and address else f"UPRN {uprn}"


# --------------------------------------------------------------------------- app

class SearchIn(BaseModel):
    q: str = Field(min_length=1, max_length=120)


class AskIn(BaseModel):
    uprn: int
    measure: str = "all"


def create_app(settings: Settings | None = None) -> FastAPI:
    s = settings or Settings()
    synth = synthetic.enabled()
    if synth and s.show_addresses:
        raise ValueError("show_addresses is refused in synthetic EPC demo mode (DEMO_SYNTHETIC_EPC=1)")
    if s.budget_usd is not None:
        llm.set_budget(s.budget_usd)
    llm_enabled = s.llm_enabled if s.llm_enabled is not None else (
        secret("OPENROUTER_API_KEY") is not None and os.environ.get("RETROFIT_ALLOW_LLM") != "0")
    os_key = s.os_api_key if s.os_api_key is not None else secret("OS_API_KEY")
    verdicts, guard = Verdicts(), AskGuard(s.min_interval_s, s.max_per_hour)
    origins = {f"http://{h}:{s.port}" for h in s.allowed_hosts}

    @asynccontextmanager
    async def lifespan(_app):
        if s.precompute_verdicts:
            verdicts.start()
        yield

    app = FastAPI(title="retrofit-constraints-agent map", docs_url=None, redoc_url=None, openapi_url=None,
                  lifespan=lifespan)
    app.state.settings, app.state.verdicts, app.state.guard = s, verdicts, guard
    app.state.synthetic_epc = synth
    layer_cache: dict[str, dict] = {}   # layers are static per load; restart the server after make load
    # Host header check: blocks DNS-rebinding pages from reaching this server through a browser.
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=s.allowed_hosts)

    def from_this_page(request: Request, allowed: tuple[str, ...]) -> bool:
        """Browsers send Sec-Fetch-Site; without it (curl, tests, old browsers) a foreign Origin or
        Referer still refuses. The page itself sends no Referer (Referrer-Policy: no-referrer)."""
        site = request.headers.get("sec-fetch-site")
        if site is not None:
            return site in allowed
        for h in ("origin", "referer"):
            v = request.headers.get(h)
            if v and not any(v == o or v.startswith(o + "/") for o in origins):
                return False
        return True

    @app.middleware("http")
    async def same_origin_only(request: Request, call_next):
        path = request.url.path
        # A POST must come from this page: no foreign Origin, and a custom header that cross-site pages
        # can only send after a CORS preflight, which this server never approves.
        if request.method not in ("GET", "HEAD"):
            origin = request.headers.get("origin")
            if (origin and origin not in origins) or request.headers.get("x-retrofit-ui") != "1":
                return JSONResponse({"detail": "cross-origin request refused"}, status_code=403,
                                    headers=SECURITY_HEADERS)
        # Tiles: only this page's own requests. API: also "none" (typed into the address bar).
        if (path.startswith("/tiles/") and not from_this_page(request, ("same-origin",))) or \
                (path.startswith("/api/") and not from_this_page(request, ("same-origin", "none"))):
            return JSONResponse({"detail": "cross-origin request refused"}, status_code=403,
                                headers=SECURITY_HEADERS)
        response = await call_next(request)
        for k, v in SECURITY_HEADERS.items():
            response.headers.setdefault(k, v)
        return response

    @app.exception_handler(Exception)
    async def internal_error(request: Request, exc: Exception):
        # Generic text to the browser (no exception text, paths or stack); the details go to the log.
        log.error("unhandled error on %s %s", request.method, request.url.path, exc_info=exc)
        return JSONResponse({"detail": "internal error; see the server log"}, status_code=500,
                            headers=SECURITY_HEADERS)

    # ------------------------------------------------------------------ static + config

    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.get("/")
    def index():
        return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-store"})

    @app.get("/api/config")
    def config():
        return {"basemaps": ([f"os-{k}" for k in OS_STYLES] if os_key else []) + ["osm"],   # first = default
                "os": {"min_zoom": OS_MIN_ZOOM, "max_zoom": OS_MAX_FREE_ZOOM,
                       "statement": OS_STATEMENT.format(year=datetime.date.today().year),
                       "terms_url": OS_TERMS_URL, "error_url": OS_ERROR_URL,
                       "logo": "/static/os/os-logo-maps.svg"} if os_key else None,
                "max_bounds": max_bounds(), "near_boundary_m": NEAR_BOUNDARY_M,
                "show_addresses": s.show_addresses,
                "llm": {"enabled": llm_enabled, "budget_usd": s.budget_usd,
                        "spent_usd": round(llm._budget["spent"], 6), "models": llm.MODELS,
                        "rate": guard.state()},
                "measures": list(MEASURES), "transform": TRANSFORM_NOTE, "bounds": bounds(),
                "synthetic_epc": synth, "synthetic_notice": synthetic.NOTICE if synth else None}

    def max_bounds() -> list[list[float]]:
        """Pan limit = the flood display clip box (study bbox + FLOOD_DISPLAY_CLIP_M), so the clipped
        flood layer's cut edge is never on screen."""
        if "max_bounds" not in layer_cache:
            m = FLOOD_DISPLAY_CLIP_M
            x0, y0, x1, y1 = BBOX_27700
            with _conn() as c:
                pts = c.execute("SELECT ST_X(g) x, ST_Y(g) y FROM (SELECT src.to_wgs84(ST_SetSRID(ST_MakePoint(px, py), 27700)) g "
                                "FROM (VALUES (%s, %s), (%s, %s), (%s, %s), (%s, %s)) v(px, py)) t",
                                (x0 - m, y0 - m, x0 - m, y1 + m, x1 + m, y0 - m, x1 + m, y1 + m)).fetchall()
            sw, nw, se, ne = pts
            # inner lon/lat rectangle of the (slightly rotated) box, inset ~20 m for its curved edges
            inset = 0.0003
            layer_cache["max_bounds"] = [[round(max(sw["x"], nw["x"]) + inset, 5), round(max(sw["y"], se["y"]) + inset, 5)],
                                         [round(min(se["x"], ne["x"]) - inset, 5), round(min(nw["y"], ne["y"]) - inset, 5)]]
        return layer_cache["max_bounds"]

    def bounds() -> list[list[float]]:
        if "bounds" not in layer_cache:
            with _conn() as c:
                b = c.execute(BOUNDS_SQL).fetchone()
            layer_cache["bounds"] = [[round(b["w"], 5), round(b["s"], 5)], [round(b["e"], 5), round(b["n"], 5)]]
        return layer_cache["bounds"]

    @app.get("/api/sources")
    def sources():
        with _conn() as c:
            ds = c.execute("SELECT dataset, publisher, source_url, retrieved::text, licence, n_features "
                           "FROM src.dataset ORDER BY dataset").fetchall()
        out = [{"name": "OpenStreetMap (basemap tiles)", "licence": "ODbL; © OpenStreetMap contributors",
                "url": "https://www.openstreetmap.org/copyright"}]
        if os_key:
            out.append({"name": "OS Maps API ZXY, Light_3857 and Road_3857 (basemap tiles, proxied)",
                        "licence": OS_STATEMENT.format(year=datetime.date.today().year) + " (OS OpenData)",
                        "url": "https://docs.os.uk/os-apis/accessing-os-apis/os-maps-api/layers-and-styles",
                        "note": f"OpenData zooms {OS_MIN_ZOOM}-{OS_MAX_FREE_ZOOM} only; above {OS_MAX_FREE_ZOOM} "
                                "the zoom-16 tiles are enlarged, premium zooms 17-20 are never requested"})
        for d in ds:
            note = ""
            if d["dataset"] == "flood-zone":
                note = "licence not verified by hand (DATA_LICENCES.md)"
            if d["dataset"] == "epc-domestic":
                if synth:
                    out.append({"name": "Synthetic EPC data (public demo mode)",
                                "licence": "generated per UPRN by this project (synthetic.py); not real certificates",
                                "url": "https://get-energy-performance-data.communities.gov.uk",
                                "note": "the real EPC register data is not used for any EPC value in this mode"})
                    continue
                note = ("address fields: © Ordnance Survey and Royal Mail Group Limited, all rights reserved"
                        if s.show_addresses else "addresses not shown")
            out.append({"name": f"{d['publisher']} [{d['dataset']}]", "licence": d["licence"],
                        "url": d["source_url"], "retrieved": d["retrieved"], "features": d["n_features"],
                        "note": note})
        out += [{"name": "PVGIS v5.3 PVcalc (EU JRC), 1 kWp at 100 m grid cell centres",
                 "licence": "Commission reuse policy", "url": "https://re.jrc.ec.europa.eu/pvg_tools/",
                 "note": "licence not verified by hand (DATA_LICENCES.md)"},
                {"name": "Rule summaries (RULE: ids)", "licence": "project text; links to legislation.gov.uk (OGL)",
                 "url": "https://www.legislation.gov.uk/"},
                {"name": "PROJ grid uk_os_OSTN15_NTv2_OSGBtoETRS.tif (OSTN15, coordinate transform)",
                 "licence": "BSD-2-Clause; derived from work by Ordnance Survey",
                 "url": "https://cdn.proj.org/uk_os_OSTN15_NTv2_OSGBtoETRS.tif"},
                {"name": "MapLibre GL JS 5.24.1", "licence": "BSD-3-Clause",
                 "url": "https://github.com/maplibre/maplibre-gl-js"}]
        return {"sources": out, "transform": TRANSFORM_NOTE}

    # ------------------------------------------------------------------ layers + verdicts

    @app.get("/api/layers/{name}")
    def layer(name: str):
        if name not in LAYERS:
            raise HTTPException(404, "unknown layer")
        if name not in layer_cache:
            minx, miny, maxx, maxy = BBOX_27700
            args = {"retrofit_pd": sorted(tools.RETROFIT_PD_CODES), "minx": minx, "miny": miny, "maxx": maxx, "maxy": maxy}
            with _conn() as c:
                layer_cache[name] = _feature_collection(c.execute(LAYERS[name], args).fetchall())
        return layer_cache[name]

    @app.get("/api/flood_records")
    def flood_records(lon: float, lat: float):
        """EA records (the ones the tools cite) at a clicked map point, for the flood layer popup."""
        if not (-1.4 < lon < -1.1 and 51.65 < lat < 51.85):
            raise HTTPException(422, "point outside the map area")
        with _conn() as c:
            rows = c.execute("SELECT 'FZ:' || id AS id, flood_zone AS zone FROM src.flood_zone WHERE "
                             "ST_Intersects(geom, ST_Transform(ST_SetSRID(ST_MakePoint(%s, %s), 4326), 27700)) "
                             "ORDER BY flood_zone DESC, id", (lon, lat)).fetchall()
        return {"records": rows}

    @app.get("/api/verdicts")
    def get_verdicts():
        if verdicts.status == "pending":
            verdicts.start()
        body = {"status": verdicts.status, "error": verdicts.error}
        if verdicts.status == "ready":
            body |= {"homes": verdicts.homes, "buildings": verdicts.buildings,
                     "boundary": verdicts.boundary, "boundary_buildings": verdicts.boundary_buildings,
                     "near_boundary_m": NEAR_BOUNDARY_M}
        return body

    # ------------------------------------------------------------------ building / home / search

    @app.get("/api/building/{building_id}")
    def building(building_id: str):
        with _conn() as c:
            b = c.execute("SELECT id FROM src.os_building WHERE id = %s", (building_id,)).fetchone()
            if not b:
                raise HTTPException(404, "unknown building")
            if synth:   # no EPC table read: synthetic values per UPRN
                rows = [{"uprn": r["uprn"], "address": None,
                         **{k: synthetic.epc_row(r["uprn"])[k] for k in ("dwelling_type", "floor_area_m2")}}
                        for r in c.execute("SELECT uprn FROM src.home WHERE building_id = %s ORDER BY uprn",
                                           (building_id,)).fetchall()]
            else:
                rows = c.execute("""
                    SELECT h.uprn, h.address, e.dwelling_type, e.floor_area_m2::float AS floor_area_m2
                    FROM src.home h JOIN src.epc_certificate e USING (certificate_number)
                    WHERE h.building_id = %s ORDER BY h.uprn""", (building_id,)).fetchall()
        homes = [{"uprn": r["uprn"], "label": _label(r["uprn"], r["address"], s.show_addresses),
                  "dwelling_type": r["dwelling_type"], "floor_area_m2": r["floor_area_m2"]} for r in rows]
        if s.show_addresses:  # natural order by address when addresses are shown
            homes.sort(key=lambda h: [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", h["label"])])
        return {"building_id": building_id, "cite": f"OSB:{building_id}", "homes": homes, "synthetic_epc": synth}

    @app.get("/api/home/{uprn}")
    def home(uprn: int):
        try:
            k = tools.get_planning_constraints(uprn)
        except ValueError:
            raise HTTPException(404, "not a home in the study area") from None
        p = tools.get_home_profile(uprn)
        a = {m: fn(uprn) for m, fn in MEASURES.items()}
        cites: dict[str, dict] = {}
        for out in (k, p, *a.values()):
            cites.update(out["citations"])
        r = p["result"]
        body = {"uprn": uprn, "label": _label(uprn, r["address"], s.show_addresses),
                "building_id": (r.get("building") or {}).get("os_building_id"),
                "constraints": {"result": k["result"], "facts": k["facts"]},
                "profile": {"facts": p["facts"], "epc": r["epc"], "building": r.get("building")},
                "assessments": {m: {"result": o["result"], "facts": o["facts"]} for m, o in a.items()},
                "citations": cites, "synthetic_epc": synth}
        return _redact(body, s.show_addresses)

    @app.post("/api/search")
    def search(body: SearchIn):
        q = body.q.strip()
        is_uprn = re.fullmatch(r"\d{4,12}", q)
        if synth and not is_uprn:
            raise HTTPException(400, "address search is off in synthetic EPC demo mode: search by UPRN")
        with _conn() as c:
            if is_uprn:
                rows = c.execute(f"SELECT uprn, {'NULL AS address' if synth else 'address'}, building_id "
                                 "FROM src.home WHERE uprn::text LIKE %s ORDER BY uprn LIMIT 20", (q + "%",)).fetchall()
            else:
                # Each word must start a word in the address; a number must match whole ("14" is not "114").
                words = [w for w in re.split(r"[\s,]+", q) if w][:8]
                pats = [r"\m" + re.escape(w) + (r"\M" if w[0].isdigit() else "") for w in words]
                rows = c.execute(
                    "SELECT uprn, address, building_id FROM src.home WHERE "
                    + " AND ".join(["address ~* %s"] * len(pats))
                    + " ORDER BY (lower(address) = lower(%s)) DESC, street,"
                      " NULLIF(regexp_replace(address, '\\D.*$', ''), '')::int NULLS LAST, address LIMIT 20",
                    [*pats, q]).fetchall()
        return {"results": [{"uprn": r["uprn"], "label": _label(r["uprn"], r["address"], s.show_addresses),
                             "building_id": r["building_id"]} for r in rows]}

    # ------------------------------------------------------------------ citations -> map features

    @app.get("/api/cite/{cid:path}")
    def cite(cid: str):
        kind, _, key = cid.partition(":")
        sql = {
            "CA": ("SELECT name, reference, designation_date::text AS designated, {g} AS geometry "
                   "FROM src.conservation_area WHERE entity::text = %s", "geom"),
            "A4": ("SELECT name, reference, start_date::text, array_to_string(pd_rights, ', ') AS pd_rights, "
                   "{g} AS geometry FROM src.article4_area WHERE entity::text = %s", "geom"),
            "NHLE": ("SELECT name, grade, list_date::text AS listed, hyperlink AS url, {g} AS geometry "
                     "FROM src.listed_building WHERE list_entry::text = %s", "coalesce(geom_point, geom)"),
            "FZ": ("SELECT flood_zone AS zone, flood_source, origin, {g} AS geometry FROM src.flood_zone "
                   "WHERE id = %s", "geom"),
            "OSB": ("SELECT featcode, {g} AS geometry FROM src.os_building WHERE id = %s", "geom"),
            "UPRN": ("SELECT 'OS Open UPRN' AS source, u.uprn, (h.uprn IS NOT NULL) AS home_with_epc, "
                     "{g} AS geometry FROM src.os_uprn u LEFT JOIN src.home h USING (uprn) "
                     "WHERE u.uprn::text = %s", "u.geom"),
            "EPC": ("SELECT h.uprn, e.registration_date::text, {g} AS geometry FROM src.home h "
                    "JOIN src.epc_certificate e USING (certificate_number) WHERE h.certificate_number = %s",
                    "h.geom"),
        }
        meta: dict[str, Any] = {}
        geometry = None
        if kind == "EPC" and synth:
            # Only synthetic certificate ids exist in this mode; the EPC table is not read.
            if not synthetic.is_synthetic_cert(key) or not key[len(synthetic.CERT_PREFIX):].isdigit():
                raise HTTPException(404, "unknown record")
            uprn = int(key[len(synthetic.CERT_PREFIX):])
            with _conn() as c:
                row = c.execute(f"SELECT {_GJ.format(g='geom')} AS geometry FROM src.home WHERE uprn = %s",
                                (uprn,)).fetchone()
            if not row:
                raise HTTPException(404, "unknown record")
            e = synthetic.epc_row(uprn)
            return {"id": cid, "kind": kind, "geometry": row["geometry"],
                    "meta": {"source": synthetic.LABEL, "uprn": uprn,
                             "registration_date": str(e["registration_date"])}}
        if kind in sql:
            q, g = sql[kind]
            with _conn() as c:
                row = c.execute(q.format(g=_GJ.format(g=g)), (key,)).fetchone()
            if not row:
                raise HTTPException(404, "unknown record")
            geometry = row.pop("geometry")
            meta = row
        elif kind == "RULE":
            if key not in RULES:
                raise HTTPException(404, "unknown rule")
            meta = rule_citation(key)
        elif kind == "PDR":
            with _conn() as c:
                meta = c.execute("SELECT reference, name FROM src.pd_right WHERE reference = %s", (key,)).fetchone() or {}
        elif kind == "DS":
            with _conn() as c:
                meta = c.execute("SELECT dataset, publisher, source_url AS url, retrieved::text, licence "
                                 "FROM src.dataset WHERE dataset = %s", (key.split("@")[0],)).fetchone() or {}
        elif kind != "PVGIS":
            raise HTTPException(404, "unknown citation kind")
        return _redact({"id": cid, "kind": kind, "geometry": geometry, "meta": meta}, s.show_addresses)

    # ------------------------------------------------------------------ Ask the AI

    @app.post("/api/ask")
    def ask(body: AskIn):
        if body.measure not in ASK_TEMPLATES:
            raise HTTPException(422, "unknown measure")
        if not llm_enabled:
            raise HTTPException(503, "LLM disabled: OPENROUTER_API_KEY not set or RETROFIT_ALLOW_LLM=0")
        if s.budget_usd is None:
            raise HTTPException(403, "no LLM budget set: start with  make web BUDGET=0.20")
        with _conn() as c:
            if not c.execute("SELECT 1 FROM src.home WHERE uprn = %s", (body.uprn,)).fetchone():
                raise HTTPException(404, "not a home in the study area")
        if llm._budget["limit"] is not None and llm._budget["spent"] >= llm._budget["limit"]:
            raise HTTPException(402, f"LLM budget ${s.budget_usd} used up; restart with a new BUDGET")
        guard.acquire()
        try:
            run = agent.answer(ASK_TEMPLATES[body.measure].format(home=f"UPRN {body.uprn}"))
        except llm.BudgetExceeded as e:
            raise HTTPException(402, str(e)) from None
        except llm.PrivacyViolation:
            log.warning("Ask refused by the privacy guard (UPRN %s)", body.uprn)
            raise HTTPException(500, "refused by the privacy guard; nothing was sent") from None
        except llm.LLMUnavailable:
            raise HTTPException(503, "LLM unavailable: OPENROUTER_API_KEY not set or RETROFIT_ALLOW_LLM=0") from None
        finally:
            guard.release()
        cites: dict[str, dict] = {}
        for out in run.tool_outputs:
            cites.update(out.get("citations") or {})
        # Labelled by code, not left to the model's wording: a claim citing a synthetic EPC is tagged.
        claims = [{**c, "synthetic_epc": any(i.startswith("EPC:" + synthetic.CERT_PREFIX) for i in c["ids"])}
                  for c in run.claims]
        resp = {"run_id": run.run_id, "question_sent": run.question_sent, "claims": claims,
                "unsupported": run.unsupported, "stripped_ids": run.stripped_ids,
                "grounding_issues": run.grounding_issues, "caveat": agent.CAVEAT,
                "tools": [c["name"] for c in run.tool_calls],
                "citations": {i: cites.get(i, {}) for c in claims for i in c["ids"]},
                "cost_usd": run.usage.get("cost_usd"), "llm_calls": run.usage.get("calls"),
                "cached_calls": run.usage.get("cached"),
                "session_spent_usd": round(llm._budget["spent"], 6), "budget_usd": s.budget_usd,
                "rate": guard.state(), "synthetic_epc": synth,
                "synthetic_notice": synthetic.NOTICE if synth else None}
        return _redact(resp, s.show_addresses)

    # ------------------------------------------------------------------ OS Maps API proxy

    app.state.http = httpx.Client(timeout=20)   # replaced by a fake in tests

    @app.get("/tiles/os/{style}/{z}/{x}/{y}.png")
    def os_tile(style: str, z: int, x: int, y: int):
        if not os_key:
            raise HTTPException(404, "OS basemap not configured (OS_API_KEY not in .env)")
        if style not in OS_STYLES:
            raise HTTPException(404, "unknown OS style")
        # OpenData zooms only: a premium zoom is refused here and never reaches OS.
        if not (OS_MIN_ZOOM <= z <= OS_MAX_FREE_ZOOM and 0 <= x < 2 ** z and 0 <= y < 2 ** z):
            raise HTTPException(404, "tile outside the OS OpenData zoom range 7-16")
        try:
            # Key in the documented `key` header, not the query string, so no URL (httpx log line,
            # exception text) ever contains it.
            r = app.state.http.get(OS_TILE_URL.format(layer=OS_STYLES[style], z=z, x=x, y=y),
                                   headers={"key": os_key})
        except httpx.HTTPError:
            raise HTTPException(502, "OS tile request failed") from None   # no upstream detail
        if r.status_code == 429:
            raise HTTPException(429, "OS rate limit reached", headers={"Retry-After": "10"})
        if r.status_code != 200:
            raise HTTPException(502, f"OS tile request failed ({r.status_code})")
        # Only an image is passed on, with its type set here: an upstream HTML or script body is never
        # served from this origin.
        ctype = r.headers.get("content-type", "").split(";")[0].strip().lower()
        if ctype not in TILE_TYPES:
            log.warning("OS tile response with content type %r refused", ctype[:60])
            raise HTTPException(502, "OS tile request failed (not an image)")
        return Response(r.content, media_type=ctype, headers={"Cache-Control": "private, max-age=86400"})

    return app


def serve(settings: Settings) -> None:
    import uvicorn
    uvicorn.run(create_app(settings), host=HOST, port=settings.port, log_level="info")
