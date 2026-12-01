"""Tool tests against the loaded PostGIS (skipped if the DB is not reachable). No LLM."""
import psycopg
import pytest

from retrofit_agent import tools
from retrofit_agent.config import DATABASE_URL

try:
    with psycopg.connect(DATABASE_URL, connect_timeout=2) as c:
        ALL_UPRNS = [r[0] for r in c.execute("SELECT uprn FROM src.home ORDER BY uprn")]
except psycopg.OperationalError:
    ALL_UPRNS = []
pytestmark = pytest.mark.skipif(not ALL_UPRNS, reason="PostGIS not reachable / not loaded")

LISTED_WALTON = 100120841598     # in NHLE 1047101 '4-15, WALTON STREET'
OSNEY_FZ3 = 100120816370         # East Street, Osney Town CA, Flood Zone 3
JERICHO = 100120810558           # Cardigan Street, Jericho CA + Article 4 (removes 14A)


def assert_well_cited(out):
    for f in out["facts"]:
        assert f["cite"], f
        for c in f["cite"]:
            assert c in out["citations"], (c, f)


def test_every_home_constraints_are_cited():
    prefixes = {"conservation_area": "CA:", "article_4": "A4:", "listed_building": "NHLE:", "flood_zone": "FZ:"}
    for u in ALL_UPRNS:
        out = tools.get_planning_constraints(u)
        assert_well_cited(out)
        for k, p in prefixes.items():
            v = out["result"][k]
            if v["status"] == "applies":
                assert v["records"] and all(r["id"].startswith(p) for r in v["records"])
            else:
                assert v["status"] == "none_found" and v["checked"].startswith("DS:")


def test_known_constraints():
    r = tools.get_planning_constraints(JERICHO)["result"]
    assert [x["id"] for x in r["conservation_area"]["records"]] == ["CA:44015795"]
    assert "A4:7010009961" in [x["id"] for x in r["article_4"]["records"]]
    assert r["listed_building"]["status"] == "none_found"
    r = tools.get_planning_constraints(OSNEY_FZ3)["result"]
    assert r["flood_zone"]["zone"] == "FZ3"
    assert [x["id"] for x in r["conservation_area"]["records"]] == ["CA:44015797"]
    r = tools.get_planning_constraints(LISTED_WALTON)["result"]
    assert [x["id"] for x in r["listed_building"]["records"]] == ["NHLE:1047101"]


def test_assessments_cited_and_consistent():
    for u in (LISTED_WALTON, OSNEY_FZ3, JERICHO):
        for fn in (tools.assess_heat_pump, tools.assess_wall_insulation, tools.assess_solar_pv):
            out = fn(u)
            assert_well_cited(out)
    assert tools.assess_solar_pv(JERICHO)["result"]["suitability"] == "needs_planning_permission"  # A4 removes 14A
    assert tools.assess_heat_pump(LISTED_WALTON)["result"]["suitability"] == "constrained"


def test_search_and_unknown_uprn():
    homes = tools.search_homes(street="East Street")["result"]["homes"]
    assert homes and all("East Street".lower() in h["address"].lower() for h in homes)
    with pytest.raises(ValueError):
        tools.get_planning_constraints(1)


HMO_A4 = "A4:7010009964"   # Oxford city-wide HMO direction (Part 3 Class L only)


def test_listed_internal_insulation_needs_consent():
    out = tools.assess_wall_insulation(LISTED_WALTON)
    r = out["result"]
    assert r["internal_wall_insulation"] == "needs_listed_building_consent"
    assert any("internal wall insulation" in f["claim"] and "NHLE:1047101" in f["cite"] for f in out["facts"])
    assert all("listed building consent" in o for o in r["options"])


def test_hmo_article4_in_lookup_but_not_in_verdicts():
    k = tools.get_planning_constraints(JERICHO)
    hmo = [r for r in k["result"]["article_4"]["records"] if r["id"] == HMO_A4]
    assert hmo and hmo[0]["relevant_to_retrofit"] is False
    assert any(HMO_A4 in f["cite"] and "RULE:ART4-SCOPE" in f["cite"] for f in k["facts"])
    for u in (LISTED_WALTON, OSNEY_FZ3, JERICHO):
        for fn in (tools.assess_heat_pump, tools.assess_solar_pv, tools.assess_wall_insulation):
            out = fn(u)
            assert HMO_A4 not in out["citations"]
            assert not any(HMO_A4 in f["cite"] or "PDR:3L" in f["cite"] for f in out["facts"])
