"""Rule records the assessments cite as RULE:<id>.

These are short, deliberately conservative summaries with a link to the primary text.
They are NOT legal advice; every answer tells the user to confirm with the LPA.
Heuristic (non-legal) rules are marked kind="heuristic".
"""
from __future__ import annotations

from retrofit_agent.config import NEAR_BOUNDARY_M

GPDO = "https://www.legislation.gov.uk/uksi/2015/596"

RULES: dict[str, dict] = {
    # Added 2026-12-03 at the owner's request (near-boundary rule); existing rule texts unchanged.
    "NEAR-BOUNDARY": {
        "kind": "heuristic",
        "text": f"Mapped boundaries are approximate: the UPRN point, the boundary data and the coordinate "
                f"transformation each carry metre-level error. A home within {NEAR_BOUNDARY_M:g} m of the edge of a "
                f"flood zone, conservation area or Article 4 area is treated as on the boundary: whether the "
                f"designation applies must be checked with the local planning authority (or the Environment "
                f"Agency for flood zones), and assessments assume it may apply.",
        "url": "https://www.gov.uk/guidance/flood-risk-and-coastal-change",
    },
    "LBC": {
        "kind": "law",
        "text": "Works that affect the character of a listed building as a building of special architectural "
                "or historic interest - inside or out, including internal wall insulation - need listed "
                "building consent; permitted development does not remove this requirement.",
        "url": "https://www.legislation.gov.uk/ukpga/1990/9/section/7",
    },
    "ART4": {
        "kind": "law",
        "text": "An Article 4 direction withdraws the named permitted development rights in its area, so "
                "those works need a planning application.",
        "url": f"{GPDO}/article/4",
    },
    "ART4-SCOPE": {
        "kind": "law",
        "text": "An Article 4 direction only withdraws the permitted development rights it names. Oxford's "
                "city-wide HMO direction withdraws Part 3 Class L (change of use between a dwellinghouse and "
                "a small HMO); it does not control heat pumps, solar panels or insulation, so it is reported "
                "as a constraint but not used in retrofit verdicts.",
        "url": f"{GPDO}/schedule/2/part/3",
    },
    "GPDO-P14": {
        "kind": "law",
        "text": "Solar panels (Class A) and air source heat pumps (Class G) on dwellinghouses are permitted "
                "development subject to limits and conditions, which are tighter on article 2(3) land "
                "(conservation areas). Permitted development does not remove the separate need for listed "
                "building consent.",
        "url": f"{GPDO}/schedule/2/part/14",
    },
    "GPDO-P1": {
        "kind": "law",
        "text": "Householder alterations (Part 1, e.g. Class A enlargement/alteration) are permitted "
                "development subject to conditions; on article 2(3) land (conservation areas) external "
                "cladding is not permitted development.",
        "url": f"{GPDO}/schedule/2/part/1",
    },
    "FLOOD-KIT": {
        "kind": "heuristic",
        "text": "In Flood Zones 2/3, site external plant (heat pump units, inverters, batteries) above the "
                "expected flood level and avoid ground-floor-only installations where possible.",
        "url": "https://www.gov.uk/guidance/flood-risk-and-coastal-change",
    },
    "HP-FABRIC": {
        "kind": "heuristic",
        "text": "Heat pumps work in older homes, but uninsulated walls/roofs raise the heat demand, so emitter "
                "upgrades or fabric improvements usually come first or alongside.",
        "url": "https://www.gov.uk/apply-boiler-upgrade-scheme",
    },
    "HP-FLAT": {
        "kind": "heuristic",
        "text": "Flats often lack a suitable private outdoor location for an air source unit; feasibility "
                "depends on freeholder consent and siting.",
        "url": f"{GPDO}/schedule/2/part/14",
    },
    "PV-ROOF": {
        "kind": "heuristic",
        "text": "Usable PV roof area estimated as 40% of the home's roof share (OS building footprint divided by "
                "the OS UPRNs inside it; for houses at most half the EPC floor area, assuming two storeys), at "
                "~0.2 kWp per m2, capped at 4 kWp. Roof orientation is unknown, so PVGIS is run for a south "
                "and an east-facing plane to give a range.",
        "url": "https://joint-research-centre.ec.europa.eu/photovoltaic-geographical-information-system-pvgis_en",
    },
    "PV-NOROOF": {
        "kind": "heuristic",
        "text": "Where the EPC records another dwelling above, the home has no roof of its own for panels.",
        "url": "https://get-energy-performance-data.communities.gov.uk",
    },
    "WALL-CAVITY": {
        "kind": "heuristic",
        "text": "Unfilled cavity walls are usually suited to cavity wall insulation (low cost, no external "
                "change).",
        "url": "https://www.gov.uk/improve-energy-efficiency",
    },
    "WALL-SOLID": {
        "kind": "heuristic",
        "text": "Uninsulated solid walls need internal (IWI) or external (EWI) insulation; EWI changes the "
                "external appearance, IWI loses floor area and needs moisture-safe (breathable) design in "
                "traditional buildings.",
        "url": "https://historicengland.org.uk/advice/technical-advice/retrofit-and-energy-efficiency-in-historic-buildings/",
    },
}


def rule_citation(rule_id: str) -> dict:
    r = RULES[rule_id]
    return {"source": f"rule ({r['kind']})", "text": r["text"], "url": r["url"]}
