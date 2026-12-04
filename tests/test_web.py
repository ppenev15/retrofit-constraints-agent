"""Web map API (src/retrofit_agent/web). Needs the loaded PostGIS; skipped without it.

No LLM calls here except test_live_ask, which runs only with RETROFIT_WEB_LIVE=1 (budget $0.10).
Real addresses are read from the local DB at run time and never written into this file.
"""
import datetime
import json
import logging
import os
import re

import httpx
import psycopg
import pytest
from fastapi.testclient import TestClient
from pyproj import Geod
from pyproj.transformer import TransformerGroup

from retrofit_agent import agent, llm, privacy
from retrofit_agent.config import BBOX_27700, DATABASE_URL, ROOT
from retrofit_agent.web import app as web

try:
    with psycopg.connect(DATABASE_URL, connect_timeout=2) as _c:
        _c.execute("SELECT 1 FROM src.home LIMIT 1")
    DB = True
except psycopg.OperationalError:
    DB = False
pytestmark = pytest.mark.skipif(not DB, reason="PostGIS not reachable / not loaded")

LISTED_WALTON = 100120841598     # in NHLE 1047101
FZ2_EDGE_OUTSIDE = 10012798000   # 1.0 m outside the Flood Zone 2 extent (near-boundary rule)
CA_EDGE = 100120849505           # 2.9 m inside CA:44015792's edge
OSNEY_FZ3 = 100120816370         # Osney Town CA, Flood Zone 3
JERICHO = 100120810558           # Jericho CA + Article 4
BASE = "http://127.0.0.1:8765"
UI = {"X-Retrofit-UI": "1"}


def db_one(sql, *args):
    with psycopg.connect(DATABASE_URL) as c:
        return c.execute(sql, args).fetchone()


def db_all(sql, *args):
    with psycopg.connect(DATABASE_URL) as c:
        return c.execute(sql, args).fetchall()


@pytest.fixture
def make_client(monkeypatch, tmp_path):
    """Client factory. Isolates the LLM budget, result cache and usage log from the real ones."""
    monkeypatch.setattr(llm, "_budget", {"limit": None, "spent": 0.0})
    monkeypatch.setattr(llm, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(llm, "USAGE_LOG", tmp_path / "usage.jsonl")

    def make(**kw):
        kw.setdefault("precompute_verdicts", False)
        kw.setdefault("llm_enabled", False)
        kw.setdefault("os_api_key", "")
        return TestClient(web.create_app(web.Settings(**kw)), base_url=BASE)
    return make


@pytest.fixture
def client(make_client):
    return make_client()


# --------------------------------------------------------------------------- layers + transform

@pytest.mark.parametrize("name", list(web.LAYERS))
def test_layers_are_geojson_in_oxford(client, name):
    r = client.get(f"/api/layers/{name}")
    assert r.status_code == 200
    fc = r.json()
    assert fc["type"] == "FeatureCollection" and fc["features"]
    for f in fc["features"]:
        p = f["properties"]
        if name == "flood_zones":     # dissolved: lists the EA records merged into the shape
            assert p["zone"] in ("FZ2", "FZ3") and p["records"]
        elif name == "study_area":
            assert p["name"]
        else:
            assert p["cite"].split(":")[0] in ("OSB", "CA", "A4", "NHLE", "UPRN")
        c = f["geometry"]["coordinates"]
        while isinstance(c[0], list):
            c = c[0]
        lon, lat = c
        assert -1.40 < lon < -1.15 and 51.70 < lat < 51.82, (name, c)
    assert not privacy.find_leaks(r.text)


def test_buildings_layer_counts_homes(client):
    fc = client.get("/api/layers/buildings").json()
    assert sum(f["properties"]["homes"] for f in fc["features"]) == db_one(
        "SELECT count(*) FROM src.home WHERE building_id IS NOT NULL")[0]


def test_unknown_layer_404(client):
    assert client.get("/api/layers/epc_certificate").status_code == 404


# A fixed BNG point in the study area and its OSTN15 result: PROJ 9.8.1 (pyproj 3.8.0), operation
# "OSGB36 to WGS 84 (9)" with uk_os_OSTN15_NTv2_OSGBtoETRS.tif (sha256 5d6ed64d...4384fa).
KNOWN_BNG = (450500.0, 206500.0)
KNOWN_OSTN15 = (-1.2697791812, 51.7549269465)
GRID = ROOT / "data" / "proj" / "uk_os_OSTN15_NTv2_OSGBtoETRS.tif"
_GEOD = Geod(ellps="WGS84")


def metres(a, b):
    return _GEOD.inv(a[0], a[1], b[0], b[1])[2]


def db_to_wgs84(x, y):
    return db_one("SELECT ST_X(g), ST_Y(g) FROM (SELECT src.to_wgs84(ST_SetSRID(ST_MakePoint(%s, %s), 27700)) g) t", x, y)


@pytest.mark.filterwarnings("ignore:Best transformation is not available")
def test_transform_is_ostn15_known_point():
    """PostGIS (PROJ 7.2.1 + grid in retrofit-db) gives the OSTN15 result for a known point, to 1 cm,
    and is clearly not the EPSG:1314 Helmert it replaced (about 1.4 m away here)."""
    got = db_to_wgs84(*KNOWN_BNG)
    assert metres(got, KNOWN_OSTN15) < 0.01, got
    helmert = next(t for t in TransformerGroup(27700, 4326, always_xy=True).transformers
                   if "OSGB36 to WGS 84 (6)" in t.description)
    assert metres(got, helmert.transform(*KNOWN_BNG)) > 1.0


@pytest.mark.skipif(not GRID.exists(), reason="local copy of the OSTN15 grid not in data/proj (make proj-grid)")
def test_transform_matches_pyproj_with_the_same_grid():
    """Independent PROJ (pyproj, PROJ 9.x) with the same grid file agrees with PostGIS at several points."""
    import pyproj
    pyproj.datadir.append_data_dir(str(GRID.parent))
    ostn = next(t for t in TransformerGroup(27700, 4326, always_xy=True).transformers
                if "uk_os_OSTN15_NTv2_OSGBtoETRS" in t.to_proj4())
    for x, y in [KNOWN_BNG, (449800.0, 205600.0), (451100.0, 207400.0), (450000.0, 206000.0)]:
        assert metres(db_to_wgs84(x, y), ostn.transform(x, y)) < 0.01, (x, y)


def test_map_geometry_uses_the_grid(client):
    x, y = db_one("SELECT ST_X(geom), ST_Y(geom) FROM src.os_uprn WHERE uprn = %s", JERICHO)
    g = client.get(f"/api/cite/UPRN:{JERICHO}").json()["geometry"]
    assert g["type"] == "Point" and metres(g["coordinates"], db_to_wgs84(x, y)) < 0.01
    assert "OSTN15" in client.get("/api/config").json()["transform"]


def test_transform_never_falls_back_to_helmert():
    """src.to_wgs84 names its grid explicitly: a missing grid is an error, not a silent Helmert."""
    src = db_one("SELECT prosrc FROM pg_proc WHERE proname = 'to_wgs84'")[0]
    assert "hgridshift" in src and "uk_os_OSTN15_NTv2_OSGBtoETRS.tif" in src


# --------------------------------------------------------------------------- display layers + initial view

def test_flood_layer_dissolved_and_clipped(client):
    fc = client.get("/api/layers/flood_zones").json()
    assert sorted(f["properties"]["zone"] for f in fc["features"]) == ["FZ2", "FZ3"]  # one shape per zone
    ids = {r[0] for r in db_all("SELECT id FROM src.flood_zone")}
    for f in fc["features"]:
        assert f["geometry"]["type"] == "MultiPolygon"
        assert set(f["properties"]["records"].split(",")) <= ids
    # Clipped to the box (study bbox + FLOOD_DISPLAY_CLIP_M), not to the study area: within the box, every
    # edge is the data's own (the wide extract reaches past the box on every side).
    from retrofit_agent.config import FLOOD_DISPLAY_CLIP_M as M
    x0, y0, x1, y1 = BBOX_27700
    box = (x0 - M, y0 - M, x1 + M, y1 + M)
    assert db_one("SELECT ST_Extent(geom)::box2d = ST_MakeEnvelope(%s, %s, %s, %s)::box2d FROM src.flood_zone_display",
                  *box)[0]
    assert db_one("SELECT ST_Contains(ST_Envelope(ST_Collect(geom)), ST_MakeEnvelope(%s, %s, %s, %s, 27700)) "
                  "FROM src.flood_zone_wide", *box)[0]
    # the box in the SQL view is the one in config.py
    sql = (ROOT / "sql" / "schema.sql").read_text()
    assert f"ST_MakeEnvelope({x0:g} - {M:g}, {y0:g} - {M:g}, {x1:g} + {M:g}, {y1:g} + {M:g}, 27700)" in sql
    # Dissolved: no two parts of one zone touch along an edge (a seam would leave them as separate parts).
    assert not db_one("""SELECT bool_or(ST_Length(ST_Intersection(a.geom, b.geom)) > 0.5)
                         FROM (SELECT zone, (ST_Dump(geom)).path p, (ST_Dump(geom)).geom FROM src.flood_zone_display) a
                         JOIN (SELECT zone, (ST_Dump(geom)).path p, (ST_Dump(geom)).geom FROM src.flood_zone_display) b
                           ON a.zone = b.zone AND a.p < b.p""")[0]


def test_flood_display_does_not_change_constraints(client):
    """The tools still read src.flood_zone: Osney's Flood Zone 3 record ids are EA feature ids."""
    k = client.get(f"/api/home/{OSNEY_FZ3}").json()["constraints"]["result"]["flood_zone"]
    assert k["zone"] == "FZ3" and all(db_one("SELECT 1 FROM src.flood_zone WHERE 'FZ:' || id = %s", r["id"])
                                      for r in k["records"])


def test_pan_limit_is_the_flood_clip_box(client):
    """maxBounds sits just inside the clip box, so the flood layer's cut edge can never be on screen."""
    from retrofit_agent.config import FLOOD_DISPLAY_CLIP_M as M
    (w, s_), (e, n) = client.get("/api/config").json()["max_bounds"]
    x0, y0, x1, y1 = BBOX_27700
    inside = db_one("SELECT ST_Covers(src.to_wgs84(ST_MakeEnvelope(%s, %s, %s, %s, 27700)), "
                    "ST_MakeEnvelope(%s, %s, %s, %s, 4326)) ", x0 - M, y0 - M, x1 + M, y1 + M, w, s_, e, n)[0]
    assert inside
    bw, bs = db_to_wgs84(x0 - M, y0 - M)
    assert w - bw < 0.002 and s_ - bs < 0.002            # and not much smaller than the box


def test_flood_records_at_a_point(client):
    lon, lat = db_one("SELECT ST_X(g), ST_Y(g) FROM (SELECT src.to_wgs84(geom) g FROM src.os_uprn WHERE uprn = %s) t",
                      OSNEY_FZ3)
    recs = client.get("/api/flood_records", params={"lon": lon, "lat": lat}).json()["records"]
    k = client.get(f"/api/home/{OSNEY_FZ3}").json()["constraints"]["result"]["flood_zone"]
    assert {r["id"] for r in k["records"]} <= {r["id"] for r in recs}
    assert client.get("/api/flood_records", params={"lon": 0, "lat": 0}).status_code == 422


def test_study_area_outline_unchanged(client):
    """Owner: leave the study-area outline exactly as it is (convex hull of footprints + 20 m)."""
    assert [round(r[0]) for r in db_all("SELECT ST_Area(geom) FROM src.study_area ORDER BY area")] == [259978, 50836]


def test_listed_layer_limited_to_study_area_plus_100m(client):
    fc = client.get("/api/layers/listed_buildings").json()
    shown = {f["properties"]["cite"] for f in fc["features"]}
    near = {f"NHLE:{r[0]}" for r in db_all(
        "SELECT list_entry FROM src.listed_building WHERE geom_point IS NOT NULL AND "
        "ST_DWithin(geom_point, (SELECT ST_Union(geom) FROM src.study_area), 100)")}
    assert shown == near and "NHLE:1047101" in shown
    assert len(shown) < db_one("SELECT count(*) FROM src.listed_building WHERE geom_point IS NOT NULL")[0]


def test_study_area_outline_covers_every_home(client):
    fc = client.get("/api/layers/study_area").json()
    assert len(fc["features"]) == 2   # Jericho and Osney Town
    assert db_one("SELECT bool_and(ST_Within(h.geom, (SELECT ST_Union(geom) FROM src.study_area))) FROM src.home h")[0]


def test_initial_view_is_the_study_streets(client):
    (w, s_), (e, n) = client.get("/api/config").json()["bounds"]
    lon_lat = db_all("SELECT ST_X(g), ST_Y(g) FROM (SELECT src.to_wgs84(geom) g FROM src.home) t")
    assert all(w <= x <= e and s_ <= y <= n for x, y in lon_lat)
    # tighter than the old whole-bbox view (449800,205600 - 451100,207400)
    bw, bs = db_to_wgs84(449800.0, 205600.0)
    be, bn = db_to_wgs84(451100.0, 207400.0)
    assert (e - w) * (n - s_) < (be - bw) * (bn - bs)


# --------------------------------------------------------------------------- home / building / search

def test_home_constraints_and_tool_facts(client):
    r = client.get(f"/api/home/{LISTED_WALTON}")
    assert r.status_code == 200
    h = r.json()
    assert h["label"] == f"UPRN {LISTED_WALTON}"
    k = h["constraints"]["result"]
    assert k["listed_building"]["status"] == "applies"
    assert "NHLE:1047101" in [x["id"] for x in k["listed_building"]["records"]]
    assert set(h["assessments"]) == {"heat_pump", "solar_pv", "wall_insulation"}
    facts = h["constraints"]["facts"] + h["profile"]["facts"] + [f for a in h["assessments"].values() for f in a["facts"]]
    for f in facts:
        assert f["cite"] and all(c in h["citations"] for c in f["cite"]), f
    assert not any(f["claim"].startswith("Address:") for f in facts)
    assert not privacy.find_leaks(r.text, certs=False)


def test_home_flood_zone(client):
    k = client.get(f"/api/home/{OSNEY_FZ3}").json()["constraints"]["result"]
    assert k["flood_zone"]["status"] == "applies" and k["flood_zone"]["zone"] == "FZ3"


def test_home_unknown_404(client):
    assert client.get("/api/home/1").status_code == 404


def test_show_addresses_mode_is_opt_in(make_client):
    address = db_one("SELECT address FROM src.home WHERE uprn = %s", LISTED_WALTON)[0]
    shown = make_client(show_addresses=True).get(f"/api/home/{LISTED_WALTON}").json()
    assert address in shown["label"]
    hidden = make_client().get(f"/api/home/{LISTED_WALTON}").json()
    assert address not in json.dumps(hidden)


def test_building_lists_flats(client):
    bid, n = db_one("SELECT building_id, count(*) FROM src.home WHERE building_id IS NOT NULL "
                    "GROUP BY building_id ORDER BY count(*) DESC, building_id LIMIT 1")
    assert n > 1
    r = client.get(f"/api/building/{bid}")
    b = r.json()
    assert len(b["homes"]) == n and b["cite"] == f"OSB:{bid}"
    assert all(h["label"] == f"UPRN {h['uprn']}" for h in b["homes"])
    assert not privacy.find_leaks(r.text, certs=False)
    assert client.get("/api/building/nope").status_code == 404


def test_search_by_uprn_and_address(client):
    r = client.post("/api/search", json={"q": str(LISTED_WALTON)[:9]}, headers=UI)
    assert LISTED_WALTON in [x["uprn"] for x in r.json()["results"]]
    address = db_one("SELECT address FROM src.home WHERE uprn = %s", LISTED_WALTON)[0]
    r = client.post("/api/search", json={"q": address}, headers=UI)
    assert r.json()["results"][0]["uprn"] == LISTED_WALTON
    number = address.split()[0].strip(",")
    got = [x["uprn"] for x in client.post("/api/search", json={"q": number}, headers=UI).json()["results"]]
    assert LISTED_WALTON in got
    for u in got:  # a whole-number match only: "14" must not find "114"
        assert db_one("SELECT address ~* %s FROM src.home WHERE uprn = %s", rf"\m{number}\M", u)[0], u
    assert not privacy.find_leaks(r.text, certs=False)  # labels are UPRNs unless show_addresses


def test_search_is_post_only_and_same_origin(client):
    assert client.get("/api/search", params={"q": "x"}).status_code == 405
    assert client.post("/api/search", json={"q": "walton"}).status_code == 403        # no UI header
    assert client.post("/api/search", json={"q": "walton"},
                       headers={**UI, "Origin": "http://evil.example"}).status_code == 403
    assert client.post("/api/search", json={"q": "walton"},
                       headers={**UI, "Origin": BASE}).status_code == 200


def test_foreign_host_header_refused(client):
    assert client.get("/api/config", headers={"Host": "evil.example"}).status_code == 400


# --------------------------------------------------------------------------- citations

@pytest.mark.parametrize("cid,kind,geom", [
    ("NHLE:1047101", "NHLE", "Point"), (f"UPRN:{JERICHO}", "UPRN", "Point"),
    ("RULE:LBC", "RULE", None), ("PDR:14A", "PDR", None)])
def test_cite_lookup(client, cid, kind, geom):
    r = client.get(f"/api/cite/{cid}")
    assert r.status_code == 200
    j = r.json()
    assert j["kind"] == kind and (j["geometry"] or {}).get("type") == geom
    assert j["meta"]


def test_cite_lookup_for_every_constraint_kind(client):
    h = client.get(f"/api/home/{JERICHO}").json()
    ids = list(h["citations"])
    for prefix in ("CA:", "A4:", "OSB:", "EPC:", "DS:", "PVGIS:"):
        cid = next((i for i in ids if i.startswith(prefix)), None)
        if prefix in ("DS:", "PVGIS:") and cid is None:
            continue
        assert cid, prefix
        r = client.get(f"/api/cite/{cid}")
        assert r.status_code == 200, cid
        if prefix in ("CA:", "A4:", "OSB:", "EPC:"):
            assert r.json()["geometry"]["type"] in ("Point", "MultiPolygon", "Polygon"), cid
        assert not privacy.find_leaks(r.text, certs=False)
    fz = client.get(f"/api/home/{OSNEY_FZ3}").json()["constraints"]["result"]["flood_zone"]["records"][0]["id"]
    assert client.get(f"/api/cite/{fz}").json()["geometry"]["type"] == "MultiPolygon"


def test_cite_unknown(client):
    for cid in ("NHLE:1", "RULE:NOPE", "XX:1", "CA:abc"):
        assert client.get(f"/api/cite/{cid}").status_code == 404, cid


# --------------------------------------------------------------------------- verdicts

def test_verdicts_roll_up_per_building(client, monkeypatch):
    bid, uprns = db_one("SELECT building_id, array_agg(uprn ORDER BY uprn) FROM src.home "
                        "WHERE building_id IS NOT NULL GROUP BY building_id HAVING count(*) > 1 "
                        "ORDER BY building_id LIMIT 1")
    fake = {m: (lambda m: lambda u: {"result": {"suitability": "good" if u != uprns[0] or m != "solar_pv" else "poor"}})(m)
            for m in web.MEASURES}
    monkeypatch.setattr(web, "MEASURES", fake)
    v = client.app.state.verdicts
    v._compute()
    assert v.status == "ready", v.error
    r = client.get("/api/verdicts").json()
    assert r["status"] == "ready"
    assert len(r["homes"]["heat_pump"]) == db_one("SELECT count(*) FROM src.home")[0]
    assert r["buildings"]["heat_pump"][bid] == {"verdict": "good", "counts": {"good": len(uprns)}}
    assert r["buildings"]["solar_pv"][bid]["verdict"] == "mixed"
    assert r["homes"]["solar_pv"][str(uprns[0])] == "poor"


def test_verdicts_flag_homes_on_a_boundary(client):
    """Real tools, all homes: the map's dashed outline comes from these flags (RULE:NEAR-BOUNDARY)."""
    v = client.app.state.verdicts
    v._compute()
    assert v.status == "ready", v.error
    r = client.get("/api/verdicts").json()
    assert r["near_boundary_m"] == 5
    assert len(r["boundary"]) == 34                      # make boundary-report, 5 m
    assert r["boundary"][str(FZ2_EDGE_OUTSIDE)] == ["flood_zone"]
    assert set(r["boundary"][str(CA_EDGE)]) == {"conservation_area", "article_4"}
    for bid, uprns in r["boundary_buildings"].items():
        assert all(u in r["boundary"] for u in uprns)


def test_panel_shows_boundary_check(client):
    h = client.get(f"/api/home/{FZ2_EDGE_OUTSIDE}").json()
    fz = h["constraints"]["result"]["flood_zone"]
    assert fz["status"] == "none_found" and fz["edges"] == [{"edge": "FZ2", "distance_m": 1.0, "side": "outside"}]
    assert fz["summary"] == "Flood Zone 1 (1.0 m outside the Zone 2 edge - check)"
    assert "RULE:NEAR-BOUNDARY" in h["citations"]
    assert all(a["result"]["boundary_check"] == ["flood_zone"] for a in h["assessments"].values())


# --------------------------------------------------------------------------- Ask the AI

class FakeProvider:
    """Stands in for OpenRouter: records requests, returns tool calls then one cited claim."""
    name = "fake"

    def __init__(self, uprn):
        self.uprn, self.requests = uprn, []

    def chat(self, model, messages, tools, temperature, max_tokens, **kw):
        self.requests.append({"messages": json.loads(json.dumps(messages)), "tools": tools})
        if kw.get("response_format"):
            claims = {"claims": [
                {"section": "verdict", "text": f"UPRN {self.uprn} was assessed.", "ids": [f"UPRN:{self.uprn}"]},
                {"section": "verdict", "text": "It is listed.", "ids": ["NOPE:1"]}]}
            msg = {"role": "assistant", "content": json.dumps(claims)}
        elif not tools:
            msg = {"role": "assistant", "content": json.dumps({"uprn": self.uprn, "street": None, "measures": []})}
        elif not any(m["role"] == "tool" for m in messages):
            msg = {"role": "assistant", "content": None, "tool_calls": [
                {"id": f"c{i}", "type": "function", "function": {"name": n, "arguments": json.dumps({"uprn": self.uprn})}}
                for i, n in enumerate(["get_home_profile", "get_planning_constraints", "assess_heat_pump"])]}
        else:
            msg = {"role": "assistant", "content": "DONE"}
        return {"choices": [{"message": msg}], "usage": {"prompt_tokens": 10, "completion_tokens": 5, "cost": 0.001}}


@pytest.fixture
def fake_llm(monkeypatch):
    def install(uprn):
        p = FakeProvider(uprn)
        monkeypatch.setattr(llm, "provider", lambda: p)
        return p
    return install


def test_ask_refused_without_llm_or_budget(make_client):
    assert make_client().post("/api/ask", json={"uprn": JERICHO}, headers=UI).status_code == 503
    c = make_client(llm_enabled=True)
    r = c.post("/api/ask", json={"uprn": JERICHO}, headers=UI)
    assert r.status_code == 403 and "BUDGET" in r.json()["detail"]
    assert make_client(llm_enabled=True, budget_usd=0.1).post("/api/ask", json={"uprn": JERICHO}).status_code == 403


def test_ask_runs_agent_with_uprn_only(make_client, fake_llm):
    p = fake_llm(JERICHO)
    c = make_client(llm_enabled=True, budget_usd=0.10)
    r = c.post("/api/ask", json={"uprn": JERICHO, "measure": "solar_pv"}, headers=UI)
    assert r.status_code == 200, r.text
    a = r.json()
    assert a["question_sent"] == web.ASK_TEMPLATES["solar_pv"].format(home=f"UPRN {JERICHO}")
    assert a["caveat"] == agent.CAVEAT
    assert a["cost_usd"] == pytest.approx(0.004)        # 4 fake calls x $0.001
    assert a["session_spent_usd"] == pytest.approx(0.004) and a["budget_usd"] == 0.10
    kept = {c["text"]: c["ids"] for c in a["claims"]}
    assert kept[f"UPRN {JERICHO} was assessed."] == [f"UPRN:{JERICHO}"]
    assert [u["text"] for u in a["unsupported"]] == ["It is listed."]
    for c_ in a["claims"]:
        assert all(i in a["citations"] for i in c_["ids"])
    assert p.requests and all(not privacy.find_leaks(req) for req in p.requests)
    assert '"address"' not in json.dumps(p.requests)
    assert not privacy.find_leaks(r.text, certs=False)


def test_ask_sends_boundary_facts_and_drops_clean_claims(make_client, fake_llm, monkeypatch):
    """A near-boundary home: the LLM gets the "On the boundary - check" fact with its ids, and a claim
    stating that flood zone as a clean in/out is dropped by code."""
    p = fake_llm(FZ2_EDGE_OUTSIDE)
    fz_id = client_fz = None
    c = make_client(llm_enabled=True, budget_usd=0.10)
    fz_id = c.get(f"/api/home/{FZ2_EDGE_OUTSIDE}").json()["constraints"]["result"]["flood_zone"]["near_boundary"][0]["id"]
    orig = p.chat

    def chat(model, messages, tools, temperature, max_tokens, **kw):
        out = orig(model, messages, tools, temperature, max_tokens, **kw)
        if kw.get("response_format"):
            out["choices"][0]["message"]["content"] = json.dumps({"claims": [
                {"section": "constraints", "text": "The home is not in a flood zone.", "ids": [fz_id]},
                {"section": "constraints", "text": "The home is on the boundary of Flood Zone 2, 1.0 m from its "
                 "edge, so check.", "ids": [fz_id, "RULE:NEAR-BOUNDARY"]}]})
        return out
    monkeypatch.setattr(p, "chat", chat)
    p.requests.clear()
    r = c.post("/api/ask", json={"uprn": FZ2_EDGE_OUTSIDE, "measure": "heat_pump"}, headers=UI)
    assert r.status_code == 200, r.text
    a = r.json()
    sent = json.dumps(p.requests)
    assert "on the boundary - check: 1.0 m outside the Zone 2 edge" in sent and "RULE:NEAR-BOUNDARY" in sent
    assert [c_["text"][:30] for c_ in a["claims"]] == ["The home is on the boundary of"]
    assert a["unsupported"][0]["text"] == "The home is not in a flood zone." and "NEAR-BOUNDARY" in a["unsupported"][0]["reason"]
    assert client_fz is None


def test_ask_rate_limited(make_client, fake_llm):
    fake_llm(JERICHO)
    c = make_client(llm_enabled=True, budget_usd=0.10, min_interval_s=60, max_per_hour=5)
    assert c.post("/api/ask", json={"uprn": JERICHO}, headers=UI).status_code == 200
    r = c.post("/api/ask", json={"uprn": JERICHO}, headers=UI)
    assert r.status_code == 429 and "Retry-After" in r.headers
    c = make_client(llm_enabled=True, budget_usd=0.10, min_interval_s=0, max_per_hour=2)
    assert [c.post("/api/ask", json={"uprn": JERICHO}, headers=UI).status_code for _ in range(3)] == [200, 200, 429]


def test_ask_stops_at_budget(make_client, fake_llm):
    fake_llm(JERICHO)
    c = make_client(llm_enabled=True, budget_usd=0.002, min_interval_s=0)
    first = c.post("/api/ask", json={"uprn": JERICHO}, headers=UI)
    assert first.status_code == 402          # budget runs out between the agent's calls
    assert c.post("/api/ask", json={"uprn": JERICHO}, headers=UI).status_code == 402


def test_ask_validates_input(make_client, fake_llm):
    p = fake_llm(JERICHO)
    c = make_client(llm_enabled=True, budget_usd=0.10, min_interval_s=0)
    assert c.post("/api/ask", json={"uprn": 1}, headers=UI).status_code == 404
    assert c.post("/api/ask", json={"uprn": JERICHO, "measure": "x"}, headers=UI).status_code == 422
    assert c.post("/api/ask", json={"uprn": "7 Example Street"}, headers=UI).status_code == 422
    assert c.post("/api/ask", json={"uprn": JERICHO, "question": "free text"}, headers=UI).status_code in (200, 422)
    assert all("free text" not in json.dumps(r) for r in p.requests)


# --------------------------------------------------------------------------- OS basemap proxy, static, binding

class FakeHTTP:
    """Stands in for OS: records (url, params, headers)."""
    def __init__(self, status=200, exc=None):
        self.status, self.exc, self.calls = status, exc, []

    def get(self, url, params=None, headers=None):
        self.calls.append((url, params, headers))
        if self.exc:
            raise self.exc
        return type("R", (), {"status_code": self.status, "content": b"\x89PNG fake",
                              "headers": {"content-type": "image/png"}})()


OS_KEY = "test-os-key-9f3c1a"   # fake key for the offline tests
OX16 = "16/32536/21719"         # zoom-16 tile over Jericho


def test_os_tiles_off_without_key(client):
    assert client.get(f"/tiles/os/light/{OX16}.png").status_code == 404
    cfg = client.get("/api/config").json()
    assert cfg["basemaps"] == ["osm"] and cfg["os"] is None


def test_os_branding_logo_and_links(make_client):
    """docs.os.uk "OS API branding": logo in the map, copyright statement + terms + error-reporting links."""
    c = make_client(os_api_key=OS_KEY)
    os_cfg = c.get("/api/config").json()["os"]
    assert os_cfg["terms_url"] == "https://osdatahub.os.uk/support/legal/api-terms"
    assert os_cfg["error_url"].startswith("https://www.ordnancesurvey.co.uk/")
    logo = c.get(os_cfg["logo"])
    assert logo.status_code == 200 and logo.text.lstrip().startswith("<svg") and 'width="90"' in logo.text
    assert not re.search(r"<script|on\w+=|javascript:|href=", logo.text, re.I)   # vendored, inert
    js = c.get("/static/app.js").text
    assert "os-logo" in js and "terms_url" in js and "error_url" in js


def test_os_light_default_road_offered_osm_fallback(make_client):
    cfg = make_client(os_api_key=OS_KEY).get("/api/config").json()
    assert cfg["basemaps"] == ["os-light", "os-road", "osm"]          # first = default
    assert (cfg["os"]["min_zoom"], cfg["os"]["max_zoom"]) == (7, 16)
    assert cfg["os"]["statement"] == f"Contains OS data © Crown copyright and database rights {datetime.date.today().year}"


@pytest.mark.parametrize("style,layer", [("light", "Light_3857"), ("road", "Road_3857")])
def test_os_tiles_proxied_with_key_in_header(make_client, style, layer):
    c = make_client(os_api_key=OS_KEY)
    c.app.state.http = fake = FakeHTTP()
    r = c.get(f"/tiles/os/{style}/{OX16}.png")
    assert r.status_code == 200 and r.content == b"\x89PNG fake"
    url, params, headers = fake.calls[0]
    assert url == f"https://api.os.uk/maps/raster/v1/zxy/{layer}/{OX16}.png"
    assert headers == {"key": OS_KEY} and not params and OS_KEY not in url


@pytest.mark.parametrize("path", ["light/17/65072/43438", "road/20/520580/347510", "light/6/31/21",
                                  "leisure/12/2033/1357", "light/16/70000/1"])
def test_os_premium_or_bad_tiles_never_reach_os(make_client, path):
    c = make_client(os_api_key=OS_KEY)
    c.app.state.http = fake = FakeHTTP()
    assert c.get(f"/tiles/os/{path}.png").status_code == 404
    assert fake.calls == []


def test_os_upstream_errors_hide_the_key(make_client):
    c = make_client(os_api_key=OS_KEY)
    for fake, code in [(FakeHTTP(status=401), 502), (FakeHTTP(status=429), 429),
                       (FakeHTTP(exc=httpx.ConnectError(f"boom https://x?key={OS_KEY}")), 502)]:
        c.app.state.http = fake
        r = c.get(f"/tiles/os/light/{OX16}.png")
        assert r.status_code == code and OS_KEY not in r.text + json.dumps(dict(r.headers))


def test_os_key_never_reaches_the_browser_or_logs(make_client, caplog):
    """Every browser-facing GET (page, static, API, tiles incl. errors): no body or header holds the key,
    and nothing logged while serving them does either."""
    caplog.set_level(logging.DEBUG)
    c = make_client(os_api_key=OS_KEY)
    c.app.state.http = FakeHTTP()
    paths = ["/", "/static/app.js", "/static/app.css", "/static/index.html", "/api/config", "/api/sources",
             "/api/verdicts", f"/api/home/{JERICHO}", f"/api/cite/UPRN:{JERICHO}", "/tiles/os/light/17/1/1.png",
             f"/tiles/os/light/{OX16}.png", f"/tiles/os/road/{OX16}.png", "/tiles/os/nope/1/1/1.png"]
    paths += [f"/api/layers/{n}" for n in web.LAYERS]
    for path in paths:
        r = c.get(path)
        assert OS_KEY not in r.text and OS_KEY not in json.dumps(dict(r.headers)), path
    c.app.state.http = FakeHTTP(status=403)
    r = c.get(f"/tiles/os/light/{OX16}.png")
    assert OS_KEY not in r.text
    assert OS_KEY not in caplog.text


@pytest.mark.skipif(os.environ.get("RETROFIT_OS_LIVE") != "1" or not os.environ.get("OS_API_KEY"),
                    reason="live OS test: set RETROFIT_OS_LIVE=1 (needs OS_API_KEY; fetches 4 tiles)")
def test_live_os_tiles(caplog):
    """The real OS Maps API, 4 OpenData tiles only (zooms 7, 12, 16), through the proxy. A premium zoom
    is refused without calling OS. Responses and logs never contain the key."""
    caplog.set_level(logging.DEBUG)
    key = os.environ["OS_API_KEY"]
    c = TestClient(web.create_app(web.Settings(precompute_verdicts=False, llm_enabled=False)), base_url=BASE)
    real, upstream = c.app.state.http, []

    class Counting:
        def get(self, url, **kw):
            upstream.append(url)
            return real.get(url, **kw)
    c.app.state.http = Counting()
    for path in ["light/7/63/42", "light/12/2033/1357", f"light/{OX16}", f"road/{OX16}"]:
        r = c.get(f"/tiles/os/{path}.png")
        assert r.status_code == 200, (path, r.status_code, r.text[:200])
        assert r.content[:8] == b"\x89PNG\r\n\x1a\n" and r.headers["content-type"].startswith("image/png")
        assert key not in r.text and key not in json.dumps(dict(r.headers))
    assert c.get("/tiles/os/light/17/65072/43438.png").status_code == 404   # premium: never requested
    assert len(upstream) == 4 and not any(key in u for u in upstream)
    for path in ["/api/config", "/api/sources", "/", "/static/app.js"]:
        assert key not in c.get(path).text
    assert key not in caplog.text


def test_index_and_static(client):
    r = client.get("/")
    assert r.status_code == 200 and "maplibre-gl@" in r.text and 'integrity="sha384-' in r.text
    assert client.get("/static/app.js").status_code == 200
    assert client.get("/docs").status_code == 404


def test_sources_list_every_dataset(client):
    s = client.get("/api/sources").json()
    names = " ".join(x["name"] for x in s["sources"])
    n = db_one("SELECT count(*) FROM src.dataset")[0]
    assert sum("[" in x["name"] for x in s["sources"]) == n
    for word in ("OpenStreetMap", "PVGIS", "MapLibre", "OSTN15"):
        assert word in names
    assert "OSTN15" in s["transform"] and "BSD-2-Clause" in s["transform"]


def test_serve_binds_loopback_only(monkeypatch):
    import uvicorn
    seen = {}
    monkeypatch.setattr(uvicorn, "run", lambda app, **kw: seen.update(kw))
    web.serve(web.Settings(precompute_verdicts=False, llm_enabled=False, os_api_key=""))
    assert seen["host"] == "127.0.0.1" == web.HOST


def test_config_exposes_no_secrets(client):
    body = client.get("/api/config").text
    for name in ("OPENROUTER_API_KEY", "EPC_BEARER_TOKEN", "OS_API_KEY"):
        v = os.environ.get(name)
        if v:
            assert v not in body


# --------------------------------------------------------------------------- live (opt-in, billed)

@pytest.mark.skipif(os.environ.get("RETROFIT_WEB_LIVE") != "1" or os.environ.get("RETROFIT_ALLOW_LLM") == "0",
                    reason="live LLM test: set RETROFIT_WEB_LIVE=1 (budget $0.10)")
def test_live_ask(monkeypatch, tmp_path):
    """One real agent run through the API. Budget $0.10; local result cache bypassed so cost is real."""
    monkeypatch.setattr(llm, "_budget", {"limit": None, "spent": 0.0})
    monkeypatch.setenv("RETROFIT_LLM_CACHE", "0")
    c = TestClient(web.create_app(web.Settings(budget_usd=0.10, precompute_verdicts=False, os_api_key="")),
                   base_url=BASE)
    r = c.post("/api/ask", json={"uprn": JERICHO, "measure": "solar_pv"}, headers=UI)
    assert r.status_code == 200, r.text
    a = r.json()
    print(f"\nlive ask: {len(a['claims'])} claims kept, {len(a['unsupported'])} dropped, cost ${a['cost_usd']}")
    assert a["claims"] and a["caveat"] == agent.CAVEAT
    assert all(c_["ids"] and all(i in a["citations"] for i in c_["ids"]) for c_ in a["claims"])
    assert 0 < a["cost_usd"] <= 0.10 and a["session_spent_usd"] <= 0.10 + 0.05
    assert not privacy.find_leaks(r.text, certs=False)
