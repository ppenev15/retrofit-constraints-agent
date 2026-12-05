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
            else:   # never a bare near_boundary status: the note sits beside applies / none_found
                assert v["status"] == "none_found" and v["checked"].startswith("DS:")
            for r in v.get("near_boundary", []):
                assert r["id"].startswith(p)
                # CA/A4: inside its edge <=> the designation is among the records at the point
                assert k == "flood_zone" or (r["side"] == "inside") == (r["id"] in [x["id"] for x in v.get("records", [])])
            if v.get("near_boundary"):
                assert "RULE:NEAR-BOUNDARY" in out["citations"]
        fz = out["result"]["flood_zone"]         # flood: the zone is never replaced by the near-edge note
        assert fz["status"] in ("applies", "none_found") and fz["summary"].startswith("Flood Zone ")
        assert bool(fz.get("near_boundary")) == bool(fz.get("edges")) == ("- check)" in fz["summary"])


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


# --------------------------------------------------------------------------- near-boundary rule
# UPRNs from make boundary-report (NEAR_BOUNDARY_M = 5 m, OSTN15 load). Open data only.
FZ2_EDGE_OUTSIDE = 10012798000    # Flood Zone 1, 1.0 m outside the Zone 2 edge
FZ2_EDGE_INSIDE = 10012798001     # Flood Zone 2, 1.0 m inside the Zone 2 edge
FZ3_NEAR_FZ2_EDGE = 200002470928  # Flood Zone 3, 4.0 m inside the Zone 2 edge (2.0 m inside the Zone 3 edge)
FZ2_NEAR_FZ3_EDGE = 200002470930  # Flood Zone 2, 2.0 m outside the Zone 3 edge
CA_EDGE = 100120849505            # 2.9 m inside CA:44015792's edge; 2.5 m inside A4:7010009961's edge
A4_EDGE_OUTSIDE = 100120841643    # 4.4 m outside A4:7010009961 (still in the city-wide HMO direction)


def _flood(u):
    out = tools.get_planning_constraints(u)
    fz = out["result"]["flood_zone"]
    fact = next(f for f in out["facts"] if "Flood Zone" in f["claim"])
    return out, fz, fact


def test_near_boundary_is_never_a_clean_in_or_out():
    from retrofit_agent.config import NEAR_BOUNDARY_M
    assert NEAR_BOUNDARY_M == 5
    for u, side, status, zone in ((FZ2_EDGE_OUTSIDE, "outside", "none_found", "1"),
                                  (FZ2_EDGE_INSIDE, "inside", "applies", "2")):
        out, fz, fact = _flood(u)
        assert fz["status"] == status and fz["edges"] == [{"edge": "FZ2", "distance_m": 1.0, "side": side}]
        assert fz["near_boundary"] and fz["summary"] == f"Flood Zone {zone} (1.0 m {side} the Zone 2 edge - check)"
        assert f"Flood Zone {zone}" in fact["claim"] and "on the boundary - check" in fact["claim"]
        assert f"1.0 m {side} the Zone 2 edge" in fact["claim"]
        assert "RULE:NEAR-BOUNDARY" in fact["cite"] and any(c.startswith("FZ:") for c in fact["cite"])
        assert not any(f["claim"].startswith(("In Environment Agency Flood Zone 2 (", "Not in Environment"))
                       and "boundary" not in f["claim"] for f in out["facts"])


def test_flood_zone_3_near_the_zone_2_edge_keeps_zone_3():
    """Near-boundary ADDS to the zone: a Zone 3 home near the Zone 2 edge is still Flood Zone 3."""
    out, fz, fact = _flood(FZ3_NEAR_FZ2_EDGE)
    assert fz["status"] == "applies" and fz["zone"] == "FZ3"
    assert fz["records"][0]["zone"] == "FZ3"
    assert fz["edges"] == [{"edge": "FZ2", "distance_m": 4.0, "side": "inside"},
                           {"edge": "FZ3", "distance_m": 2.0, "side": "inside"}]
    assert fz["summary"] == "Flood Zone 3 (4.0 m inside the Zone 2 edge; 2.0 m inside the Zone 3 edge - check)"
    assert fact["claim"].startswith("In Environment Agency Flood Zone 3 (")
    assert "on the boundary - check: 4.0 m inside the Zone 2 edge" in fact["claim"]
    assert {r["id"] for r in fz["records"] if r["zone"] == "FZ3"} <= set(fact["cite"])
    assert "RULE:NEAR-BOUNDARY" in fact["cite"]


def test_flood_zone_2_near_the_zone_3_edge_keeps_zone_2():
    out, fz, fact = _flood(FZ2_NEAR_FZ3_EDGE)
    assert fz["status"] == "applies" and fz["zone"] == "FZ2"
    assert fz["edges"] == [{"edge": "FZ3", "distance_m": 2.0, "side": "outside"}]
    assert fz["summary"] == "Flood Zone 2 (2.0 m outside the Zone 3 edge - check)"
    assert all(r["zone"] == "FZ3" for r in fz["near_boundary"])        # the records forming the Zone 3 edge
    assert fact["claim"].startswith("In Environment Agency Flood Zone 2 (")
    assert "on the boundary - check: 2.0 m outside the Zone 3 edge" in fact["claim"]
    # every flood id (zone at the point and the near edge) now needs "boundary" in an AI claim
    from retrofit_agent import grounding
    near = grounding.near_boundary_ids([out])
    assert {r["id"] for r in fz["records"] + fz["near_boundary"]} <= near


def test_near_boundary_conservation_area_and_article_4():
    out = tools.get_planning_constraints(CA_EDGE)
    ca, a4 = out["result"]["conservation_area"], out["result"]["article_4"]
    # status from the UPRN point; the near-edge note is added beside it
    assert ca["status"] == "applies" and [r["id"] for r in ca["records"]] == ["CA:44015792"]
    assert ca["near_boundary"] == [{"id": "CA:44015792", "name": ca["records"][0]["name"],
                                    "distance_m": 2.9, "side": "inside"}]
    f = next(f for f in out["facts"] if "Conservation Area" in f["claim"])
    assert f["claim"].endswith("Conservation Area in the data, on the boundary - check: 2.9 m inside its edge")
    assert {"CA:44015792", "RULE:NEAR-BOUNDARY"} <= set(f["cite"])
    assert not any(f["claim"].startswith("In the ") and "boundary" not in f["claim"] for f in out["facts"])
    assert a4["status"] == "applies" and {"A4:7010009961", HMO_A4} <= {r["id"] for r in a4["records"]}
    assert [(r["id"], r["side"], r["distance_m"]) for r in a4["near_boundary"]] == [("A4:7010009961", "inside", 2.5)]

    out = tools.get_planning_constraints(A4_EDGE_OUTSIDE)
    a4 = out["result"]["article_4"]
    assert a4["status"] == "applies" and [r["id"] for r in a4["records"]] == [HMO_A4]   # the HMO direction
    assert [(r["id"], r["side"], r["distance_m"]) for r in a4["near_boundary"]] == [("A4:7010009961", "outside", 4.4)]
    f = next(f for f in out["facts"] if "A4:7010009961" in f["cite"] and "RULE:NEAR-BOUNDARY" in f["cite"])
    assert f["claim"].startswith("Not covered by ") and "on the boundary - check: 4.4 m outside its edge" in f["claim"]


def test_no_bare_near_boundary_status_and_labels_follow():
    from retrofit_agent import labelling
    assert labelling.CONSTRAINT_STATUS == {"applies", "none_found"}
    assert "near_boundary" in labelling._validate_item("constraints/listed", "article_4", "near_boundary A4:1")
    exp = labelling.constraint_expectation(A4_EDGE_OUTSIDE)
    assert exp["article_4"] == {"status": "applies", "ids": [HMO_A4]}
    exp = labelling.constraint_expectation(CA_EDGE)
    assert exp["conservation_area"] == {"status": "applies", "ids": ["CA:44015792"]}


def test_assessments_assume_a_boundary_designation_may_apply():
    """Conservative verdicts: the Jericho Article 4 (removes 14A) at 2.5 m/4.4 m from its edge still makes
    solar need planning permission, stated as a boundary check."""
    for u in (CA_EDGE, A4_EDGE_OUTSIDE):
        out = tools.assess_solar_pv(u)
        assert_well_cited(out)
        r = out["result"]
        assert "article_4" in r["boundary_check"]
        if r["suitability"] not in ("no_own_roof", "poor", "unknown", "constrained"):
            assert r["suitability"] == "needs_planning_permission"
            f = next(f for f in out["facts"] if f["claim"].startswith("On the boundary - check: an Article 4"))
            assert {"A4:7010009961", "RULE:NEAR-BOUNDARY", "RULE:ART4"} <= set(f["cite"])
    for u in (FZ2_EDGE_OUTSIDE, FZ3_NEAR_FZ2_EDGE, FZ2_NEAR_FZ3_EDGE):
        hp = tools.assess_heat_pump(u)
        assert_well_cited(hp)
        assert hp["result"]["boundary_check"] == ["flood_zone"]
        assert any(f["claim"].startswith("On the boundary - check: a flood zone") for f in hp["facts"])
        assert not any(f["claim"].startswith("Flood zone:") for f in hp["facts"])
    assert tools.assess_heat_pump(JERICHO)["result"]["boundary_check"] == []


def test_near_boundary_ids_feed_the_claim_check():
    from retrofit_agent import grounding
    outs = [tools.get_planning_constraints(CA_EDGE), tools.assess_solar_pv(CA_EDGE)]
    near = grounding.near_boundary_ids(outs)
    assert {"CA:44015792", "A4:7010009961"} <= near
    assert HMO_A4 not in near   # a clear hit of the same kind is not part of the boundary check


OSNEY_A4 = 100120809183          # East Street, Osney Town A4 (removes 1A/1C/1D/1H/2C, not 14G)


def test_outline_uprn_matcher_agrees_with_the_name_matchers():
    """Oxford City Council's listed-building outlines give each listed building a UPRN. Every home they
    match is also matched by the NHLE polygon / entry-name matchers, and vice versa (make listed-report)."""
    with psycopg.connect(DATABASE_URL) as c:
        by_outline = set(c.execute("SELECT o.list_entry, h.uprn FROM src.listed_building_outline o "
                                   "JOIN src.home h USING (uprn)").fetchall())
        matched = set(c.execute("SELECT list_entry, uprn FROM src.listed_home_match").fetchall())
        n_outlines = c.execute("SELECT count(*) FROM src.listed_building_outline").fetchone()[0]
    assert n_outlines > 200 and len(matched) == 11
    assert by_outline == matched


def test_solar_in_conservation_area_names_the_highway_wall_condition():
    facts = [f["claim"] for f in tools.assess_solar_pv(JERICHO)["facts"]]
    ca = [f for f in facts if f.startswith("Conservation area")]
    assert ca and "Part 14 Class A" in ca[0] and "wall fronting a highway" in ca[0]
    assert not any("visib" in f for f in facts)


def test_heat_pump_names_article_4_directions_without_their_other_rights():
    out = tools.assess_heat_pump(OSNEY_A4)
    assert out["result"]["suitability"] == "possible"
    a4 = [f for f in out["facts"] if any(c.startswith("A4:") for c in f["cite"])]
    assert a4 and all("Part 14 Class G" in f["claim"] for f in a4)
    assert not [c for f in out["facts"] for c in f["cite"] if c.startswith("PDR:") and c != "PDR:14G"]


def test_near_boundary_ids_per_home_on_a_street():
    from retrofit_agent import grounding
    outs = [tools.get_planning_constraints(h["uprn"])
            for h in tools.search_homes(street="East Street")["result"]["homes"]]
    pooled, by_home = grounding.near_boundary_ids(outs), grounding.near_boundary_ids_by_home(outs)
    assert len(by_home) == len(outs) == 26
    near_homes = [u for u, ids in by_home.items() if ids]
    assert 0 < len(near_homes) < 26 and pooled == set().union(*by_home.values())


def test_homes_with_constraint_covers_the_whole_street():
    """Street questions never depend on search_homes' 50-result cap."""
    from retrofit_agent import privacy
    from retrofit_agent.agent import MAX_TOOL_OUTPUT_CHARS
    from retrofit_agent.config import STUDY_STREETS
    with psycopg.connect(DATABASE_URL) as c:
        listed = sorted(r[0] for r in c.execute(
            "SELECT DISTINCT m.uprn FROM src.listed_home_match m JOIN src.home h USING (uprn) "
            "WHERE h.street = 'WALTON STREET'"))
    out = tools.homes_with_constraint("Walton Street", "listed_building")
    got = sorted(u for r in out["result"]["applies"] for u in r["uprns"])
    assert got == listed and len(got) == 11 and out["result"]["homes_on_street"] == 176
    assert {r["id"] for r in out["result"]["applies"]} == {"NHLE:1047101", "NHLE:1392942"}
    for street in STUDY_STREETS:
        for kind in tools.CONSTRAINT_KINDS:
            o = tools.homes_with_constraint(street, kind)
            assert len(privacy.for_llm(o)) < MAX_TOOL_OUTPUT_CHARS, (street, kind)
            assert_well_cited(o)


def test_homes_with_constraint_matches_each_home_and_its_boundary_notes():
    from retrofit_agent import grounding
    out = tools.homes_with_constraint("East Street", "flood_zone")
    per_home = [tools.get_planning_constraints(h["uprn"])
                for h in tools.search_homes(street="East Street")["result"]["homes"]]
    every = {h["uprn"] for h in tools.search_homes(street="East Street")["result"]["homes"]}
    applies = {u for r in out["result"]["applies"] for u in (every if r["uprns"] == "all" else r["uprns"])}
    assert applies == every and out["result"]["not_found_count"] == 0   # all 26 in Flood Zone 3 records
    expected_near = {u: ids for u, ids in grounding.near_boundary_ids_by_home(per_home).items() if ids}
    assert expected_near and \
        {str(e["uprn"]): set(e["check_ids"]) for e in out["result"]["on_boundary"]} == expected_near
    assert grounding.near_boundary_ids_by_home([out]) == expected_near
    notes = [f["claim"] for f in out["facts"] if "on the boundary" in f["claim"]]
    assert len(notes) == len(expected_near) and all(n.startswith("UPRN ") for n in notes)
    with pytest.raises(ValueError):
        tools.homes_with_constraint("Hythe Bridge Street", "flood_zone")
    with pytest.raises(ValueError):
        tools.homes_with_constraint("East Street", "tree_preservation_order")


def test_search_homes_says_when_it_is_truncated():
    out = tools.search_homes(street="Walton Street")["result"]
    assert out["count"] == 50 and out["total"] == 176 and out["truncated"] and "homes_with_constraint" in out["note"]
    out = tools.search_homes(street="East Street")["result"]
    assert out["count"] == out["total"] == 26 and not out["truncated"] and "note" not in out
