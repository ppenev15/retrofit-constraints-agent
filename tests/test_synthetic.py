"""Public demo mode (DEMO_SYNTHETIC_EPC=1): every EPC attribute synthetic, labelled, real EPC never read.

The SQL trace records every statement the web app and tools run through retrofit_agent.db and checks
that none reads the EPC table or an EPC-derived column (address, postcode, certificate number). The
privacy guard's address list (privacy.identifiers) is loaded before tracing starts: it is the one
deliberate read, used only to block addresses from leaving the machine.

No LLM calls except test_live_ask_synthetic (RETROFIT_WEB_LIVE=1, budget $0.05).
"""
import json
import os
import re
from collections import Counter

import psycopg
import pytest
from fastapi.testclient import TestClient

from retrofit_agent import agent, db, llm, privacy, synthetic, tools
from retrofit_agent.config import DATABASE_URL
from retrofit_agent.web import app as web

BASE = "http://127.0.0.1:8765"
UI = {"X-Retrofit-UI": "1"}
JERICHO = 100120810558           # Jericho CA + Article 4
LISTED_WALTON = 100120841598     # in NHLE 1047101


# --------------------------------------------------------------------------- generator (no DB)

def test_draw_and_allocate_are_pure_and_deterministic(monkeypatch):
    def no_db(*a, **k):
        raise AssertionError("synthetic.draw / allocate must not touch the database")
    monkeypatch.setattr(psycopg, "connect", no_db)
    a, b = synthetic.draw(100000000001, None), synthetic.draw(100000000001, None)
    assert a == b and a["certificate_number"] == "SYNTH-100000000001"
    rows = [synthetic.draw(100000000000 + i, None) for i in range(300)]
    for col in ("dwelling_type", "walls", "roof", "main_heating", "band"):
        assert len({r[col] for r in rows}) >= 3, col
    for r in rows:
        assert set(r) >= {"band", "rating", "dwelling_type", "floor_area_m2", "walls", "roof", "main_heating"}
        assert r["band"] == synthetic._band(r["rating"])
    # synthetic street: 7 Example Street-style fixture, no real data
    agg = [{"street": "EXAMPLE STREET", "homes_with_epc": "40", "band_a_to_c": "12", "band_d": "20",
            "band_e_to_g": "8", "mean_sap_rating": "63", "solid_wall_uninsulated": "25", "cavity_unfilled": "<5",
            "mains_gas_heating": "30", "heat_pump": "0", "flats": "10"}]
    homes = [(900000000000 + i, "EXAMPLE STREET") for i in range(40)]
    x, y = synthetic.allocate(homes, agg), synthetic.allocate(list(reversed(homes)), agg)
    assert x == y                                        # order-independent, deterministic per UPRN
    cats = Counter(v["walls"] for v in x.values())
    assert cats["solid_uninsulated"] == 25 and 1 <= cats["cavity_unfilled"] <= 4      # "<5" stays "<5"
    assert Counter(v["band"] for v in x.values()) == {"ac": 12, "d": 20, "eg": 8}
    assert sum(v["heating"] == "heat_pump" for v in x.values()) == 0
    assert abs(sum(v["rating"] for v in x.values()) / 40 - 63) < 0.5
    assert synthetic.allocate(homes[:39], agg) == {}     # count mismatch: no false match, free draw instead


def test_enabled_only_by_exact_flag(monkeypatch):
    monkeypatch.delenv("DEMO_SYNTHETIC_EPC", raising=False)
    assert not synthetic.enabled()
    for v, on in (("1", True), ("0", False), ("true", False), ("", False)):
        monkeypatch.setenv("DEMO_SYNTHETIC_EPC", v)
        assert synthetic.enabled() is on


# --------------------------------------------------------------------------- DB-backed

try:
    with psycopg.connect(DATABASE_URL, connect_timeout=2) as _c:
        _c.execute("SELECT src.to_wgs84(geom) FROM src.home LIMIT 1")
    DB = True
except psycopg.Error:
    DB = False
needs_db = pytest.mark.skipif(not DB, reason="PostGIS (retrofit-db with the OSTN15 grid) not reachable / not loaded")

SQL_LOG: list[str] = []


class TracingCursor(psycopg.Cursor):
    def execute(self, query, params=None, **kw):
        SQL_LOG.append(query if isinstance(query, str) else query.as_string(self))
        return super().execute(query, params, **kw)


_EPC_READ = re.compile(r"epc_certificate|\b(address|postcode|certificate_number)\b|\braw\b", re.I)


def epc_reads(log):
    """Statements that read EPC data. "NULL AS address" placeholders are not reads."""
    return [q for q in log if _EPC_READ.search(re.sub(r"NULL(::text)?\s+AS\s+\w+", "", q, flags=re.I))]


def real_cert_numbers() -> set[str]:
    with psycopg.connect(DATABASE_URL) as c:
        return {r[0] for r in c.execute("SELECT certificate_number FROM src.epc_certificate")}


@pytest.fixture
def synth(monkeypatch, tmp_path):
    """Synthetic mode + SQL trace on a fresh per-thread connection; isolated LLM budget/cache/log."""
    privacy.identifiers()                                 # the guard's list, loaded before tracing
    monkeypatch.setenv("DEMO_SYNTHETIC_EPC", "1")
    monkeypatch.setattr(llm, "_budget", {"limit": None, "spent": 0.0})
    monkeypatch.setattr(llm, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(llm, "USAGE_LOG", tmp_path / "usage.jsonl")
    import threading
    monkeypatch.setattr(db, "_local", threading.local())
    real_new = db._new

    def traced():
        c = real_new()
        c.cursor_factory = TracingCursor
        return c
    monkeypatch.setattr(db, "_new", traced)
    SQL_LOG.clear()

    def make(**kw):
        kw.setdefault("precompute_verdicts", False)
        kw.setdefault("llm_enabled", False)
        kw.setdefault("os_api_key", "")
        return TestClient(web.create_app(web.Settings(**kw)), base_url=BASE)
    return make


def street_aggregates(rows):
    """Same rules as scripts/epc_aggregates.py, applied to synthetic rows."""
    def w(r): return r["walls"].lower()
    def h(r): return r["main_heating"].lower()
    got = {"homes_with_epc": len(rows), "band_a_to_c": sum(r["band"] in "ABC" for r in rows),
           "band_d": sum(r["band"] == "D" for r in rows), "band_e_to_g": sum(r["band"] in "EFG" for r in rows),
           "solid_wall_uninsulated": sum("solid" in w(r) and ("no insulation" in w(r) or "as built" in w(r)) for r in rows),
           "cavity_unfilled": sum("cavity" in w(r) and "no insulation" in w(r) for r in rows),
           "mains_gas_heating": sum("mains gas" in h(r) for r in rows),
           "heat_pump": sum("heat pump" in h(r) for r in rows),
           "flats": sum(("flat" in r["dwelling_type"].lower()) or ("maisonette" in r["dwelling_type"].lower())
                        for r in rows)}
    shown = {k: str(v) if v >= 5 or v == 0 else "<5" for k, v in got.items()}
    return shown, sum(r["rating"] for r in rows) / len(rows)


@needs_db
def test_synthetic_streets_match_the_published_aggregates():
    """Every street: the same counts as reports/epc_aggregates.csv, "<5" cells still "<5", mean SAP within 1."""
    with psycopg.connect(DATABASE_URL) as c:
        homes = c.execute("SELECT uprn, street FROM src.home").fetchall()
    published = synthetic.read_aggregates()
    assert published
    for row in published:
        rows = [synthetic.epc_row(u) for u, st in homes if st == row["street"]]
        shown, mean = street_aggregates(rows)
        assert shown == {k: row[k] for k in shown}, row["street"]
        assert abs(mean - float(row["mean_sap_rating"])) <= 1, row["street"]


@needs_db
def test_home_panel_is_synthetic_and_labelled(synth):
    c = synth()
    assert c.get("/api/config").json()["synthetic_epc"] is True
    r = c.get(f"/api/home/{LISTED_WALTON}")
    assert r.status_code == 200
    h = r.json()
    assert h["synthetic_epc"] is True
    syn = synthetic.epc_row(LISTED_WALTON)
    assert h["profile"]["epc"]["certificate_number"] == syn["certificate_number"]
    assert h["profile"]["epc"]["walls"] == syn["walls"] and h["profile"]["epc"]["band"] == syn["band"]
    facts = h["profile"]["facts"] + [f for a in h["assessments"].values() for f in a["facts"]]
    epc_facts = [f for f in facts if any(i.startswith("EPC:") for i in f["cite"])]
    assert epc_facts and all(f["claim"].startswith("Synthetic EPC data:") for f in epc_facts)
    assert all(i == f"EPC:SYNTH-{LISTED_WALTON}" for f in epc_facts for i in f["cite"] if i.startswith("EPC:"))
    # constraints are open data and unchanged
    assert h["constraints"]["result"]["listed_building"]["status"] == "applies"
    assert not any(n in r.text for n in real_cert_numbers())
    assert not privacy.find_leaks(r.text)
    meta = c.get(f"/api/cite/EPC:SYNTH-{LISTED_WALTON}").json()
    assert meta["meta"]["source"] == synthetic.LABEL and meta["geometry"]["type"] == "Point"
    assert c.get(f"/api/cite/EPC:{next(iter(real_cert_numbers()))}").status_code == 404
    assert epc_reads(SQL_LOG) == []


@needs_db
def test_building_list_and_verdicts_never_read_real_epc(synth, monkeypatch):
    c = synth()
    with psycopg.connect(DATABASE_URL) as cx:
        bid = cx.execute("SELECT building_id FROM src.home WHERE building_id IS NOT NULL GROUP BY 1 "
                         "ORDER BY count(*) DESC, 1 LIMIT 1").fetchone()[0]
    b = c.get(f"/api/building/{bid}").json()
    assert b["synthetic_epc"] is True and len(b["homes"]) > 1
    for home in b["homes"]:
        assert home["dwelling_type"] == synthetic.epc_row(home["uprn"])["dwelling_type"]
    v = c.app.state.verdicts
    v._compute()                                   # the real tools, all homes, all three measures
    assert v.status == "ready", v.error
    for m in web.MEASURES:                         # a demo map worth looking at: verdicts vary
        assert len(Counter(v.homes[m].values())) >= 2, m
    assert epc_reads(SQL_LOG) == []


@needs_db
def test_search_is_uprn_only_and_addresses_refused(synth):
    c = synth()
    assert c.post("/api/search", json={"q": "7 Example Street"}, headers=UI).status_code == 400
    r = c.post("/api/search", json={"q": str(JERICHO)}, headers=UI)
    assert r.status_code == 200 and JERICHO in [x["uprn"] for x in r.json()["results"]]
    with pytest.raises(ValueError):
        synth(show_addresses=True)
    with pytest.raises(ValueError):
        tools.search_homes(query="Example")
    assert all(h["address"] is None and h["postcode"] is None
               for h in tools.search_homes(street="Walton Street", limit=5)["result"]["homes"])
    assert epc_reads(SQL_LOG) == []


@needs_db
def test_sources_say_synthetic(synth):
    s = synth().get("/api/sources").json()["sources"]
    names = [x["name"] for x in s]
    assert "Synthetic EPC data (public demo mode)" in names
    assert not any("epc-domestic" in n for n in names)


class FakeProvider:
    name = "fake"

    def __init__(self, uprn):
        self.uprn, self.requests = uprn, []

    def chat(self, model, messages, tools, temperature, max_tokens, **kw):
        self.requests.append(json.loads(json.dumps(messages)))
        if kw.get("response_format"):
            msg = {"role": "assistant", "content": json.dumps({"claims": [
                {"section": "verdict", "text": "Synthetic EPC data: walls as recorded.", "ids": [f"EPC:SYNTH-{self.uprn}"]}]})}
        elif not tools:
            msg = {"role": "assistant", "content": json.dumps({"uprn": self.uprn, "street": None, "measures": []})}
        elif not any(m["role"] == "tool" for m in messages):
            msg = {"role": "assistant", "content": None, "tool_calls": [
                {"id": "c0", "type": "function", "function": {"name": "assess_wall_insulation",
                                                              "arguments": json.dumps({"uprn": self.uprn})}}]}
        else:
            msg = {"role": "assistant", "content": "DONE"}
        return {"choices": [{"message": msg}], "usage": {"prompt_tokens": 10, "completion_tokens": 5, "cost": 0.001}}


@needs_db
def test_ask_in_synthetic_mode_is_labelled_and_sends_synthetic_facts(synth, monkeypatch):
    p = FakeProvider(JERICHO)
    monkeypatch.setattr(llm, "provider", lambda: p)
    c = synth(llm_enabled=True, budget_usd=0.05)
    r = c.post("/api/ask", json={"uprn": JERICHO, "measure": "wall_insulation"}, headers=UI)
    assert r.status_code == 200, r.text
    a = r.json()
    assert a["synthetic_epc"] is True and a["synthetic_notice"] == synthetic.NOTICE
    assert a["claims"] and a["claims"][0]["ids"] == [f"EPC:SYNTH-{JERICHO}"]
    assert a["claims"][0]["synthetic_epc"] is True
    sent = json.dumps(p.requests)
    assert "Synthetic EPC data:" in sent and f"EPC:SYNTH-{JERICHO}" in sent
    assert not any(n in sent for n in real_cert_numbers())
    assert not privacy.find_leaks(p.requests)
    assert epc_reads(SQL_LOG) == []


@needs_db
@pytest.mark.skipif(os.environ.get("RETROFIT_WEB_LIVE") != "1" or os.environ.get("RETROFIT_ALLOW_LLM") == "0",
                    reason="live LLM test: set RETROFIT_WEB_LIVE=1 (budget $0.05)")
def test_live_ask_synthetic(synth, monkeypatch):
    """One real agent run in synthetic mode. Budget $0.05; local result cache bypassed."""
    monkeypatch.setenv("RETROFIT_LLM_CACHE", "0")
    c = synth(llm_enabled=None, budget_usd=0.05)
    r = c.post("/api/ask", json={"uprn": JERICHO, "measure": "wall_insulation"}, headers=UI)
    assert r.status_code == 200, r.text
    a = r.json()
    print(f"\nlive synthetic ask: {len(a['claims'])} claims kept, {len(a['unsupported'])} dropped, "
          f"cost ${a['cost_usd']}")
    for cl in a["claims"]:
        print(f"  [{cl['section']}] {cl['text']}  {cl['ids']}")
    assert a["synthetic_epc"] is True and a["caveat"] == agent.CAVEAT
    assert a["claims"] and all(cl["ids"] for cl in a["claims"])
    assert all(cl["synthetic_epc"] == any(i.startswith("EPC:SYNTH-") for i in cl["ids"]) for cl in a["claims"])
    epc_ids = {i for cl in a["claims"] for i in cl["ids"] if i.startswith("EPC:")}
    assert epc_ids <= {f"EPC:SYNTH-{JERICHO}"}
    assert not any(n in r.text for n in real_cert_numbers())
    assert 0 < a["cost_usd"] <= 0.05
    assert not privacy.find_leaks(r.text)
    assert epc_reads(SQL_LOG) == []
