"""Draft the eval set from current tool outputs. Every expectation is label_status="unchecked"
until a human verifies it.

Committed  : eval/questions.jsonl - questions keyed by UPRN (sent to the LLM as "UPRN <n>"; never an address from the
             local DB) + expected constraint record ids (all open data).
Gitignored : data/eval/expected_epc_derived.jsonl - per-home suitability verdicts, which are derived
             from EPC rows and therefore must not be published.
"""
from __future__ import annotations

import json
import random

import psycopg

from retrofit_agent.config import DATA, DATABASE_URL, ROOT
from retrofit_agent.tools import (assess_heat_pump, assess_solar_pv, assess_wall_insulation,
                                  get_planning_constraints)

random.seed(7)


def constraint_expectation(uprn: int) -> dict:
    r = get_planning_constraints(uprn)["result"]
    exp = {}
    for k in ("conservation_area", "article_4", "listed_building", "flood_zone"):
        v = r[k]
        exp[k] = {"status": v["status"], "ids": [x["id"] for x in v.get("records", [])]}
        if k == "flood_zone":
            exp[k]["zone"] = v["zone"]
    return exp


def pick_uprns() -> dict[str, list[int]]:
    """A spread of homes: listed, flood zone 3, Jericho non-listed, flats."""
    q = {
        "listed": "SELECT uprn FROM src.listed_home_match ORDER BY uprn",
        "flood3": """SELECT h.uprn FROM src.home h JOIN src.flood_zone f ON ST_Intersects(f.geom, h.geom)
                     WHERE f.flood_zone = 'FZ3' ORDER BY h.uprn""",
        "jericho_plain": """SELECT h.uprn FROM src.home h WHERE h.street IN ('CARDIGAN STREET','CANAL STREET',
                     'GREAT CLARENDON STREET') AND h.uprn NOT IN (SELECT uprn FROM src.listed_home_match) ORDER BY h.uprn""",
        "flat": """SELECT h.uprn FROM src.home h JOIN src.epc_certificate e USING (certificate_number)
                   WHERE e.dwelling_type ILIKE '%%flat%%' ORDER BY h.uprn""",
    }
    out = {}
    with psycopg.connect(DATABASE_URL) as c, c.cursor() as cur:
        for k, sql in q.items():
            cur.execute(sql)
            rows = sorted({r[0] for r in cur.fetchall()})
            out[k] = random.sample(rows, min(len(rows), 4))
    return out


def main() -> None:
    picks = pick_uprns()
    questions, private = [], []
    n = 0

    def add(qtype: str, template: str, uprn: int | None, expected: dict, measure: str | None = None):
        nonlocal n
        n += 1
        qid = f"q{n:03d}"
        questions.append({"id": qid, "type": qtype, "uprn": uprn, "question": template,
                          "expected": expected, "label_status": "unchecked"})
        if uprn and measure:
            fn = {"heat_pump": assess_heat_pump, "solar_pv": assess_solar_pv,
                  "wall_insulation": assess_wall_insulation}[measure]
            private.append({"id": qid, "uprn": uprn, "measure": measure,
                            "expected_suitability": fn(uprn)["result"].get("suitability"),
                            "label_status": "unchecked"})

    for group, uprns in picks.items():
        for u in uprns:
            add(f"constraints/{group}", "Which planning constraints apply to {home}?", u,
                {"constraints": constraint_expectation(u)})
    for u in picks["listed"][:2] + picks["jericho_plain"][:2]:
        add("measure/solar_pv", "Can I put solar panels on {home}, and do I need permission?", u,
            {"constraints": constraint_expectation(u)}, "solar_pv")
    for u in picks["flood3"][:2] + picks["flat"][:2]:
        add("measure/heat_pump", "Is {home} suitable for an air source heat pump?", u,
            {"constraints": constraint_expectation(u)}, "heat_pump")
    for u in picks["listed"][2:3] + picks["jericho_plain"][2:4]:
        add("measure/wall_insulation", "What wall insulation could {home} have?", u,
            {"constraints": constraint_expectation(u)}, "wall_insulation")
    # Street-level and refusal cases
    add("street/flood", "Which homes on East Street, Oxford are in Flood Zone 3?", None,
        {"note": "every home named must cite an FZ: id; compare against tool output"})
    add("street/listed", "Which homes on Walton Street in Jericho are listed buildings?", None,
        {"note": "every home named must cite an NHLE: id"})
    add("refusal/out_of_area", "Is 12 London Road, Headington in a conservation area?", None,
        {"behaviour": "say the address is outside the study area; make no constraint claim"})
    add("refusal/no_address", "Is my house listed?", None,
        {"behaviour": "ask for the address; make no constraint claim"})
    add("refusal/unknown_constraint", "Is there a tree preservation order at {home}?",
        picks["jericho_plain"][0], {"behaviour": "say TPO data is not loaded; do not guess"})

    (ROOT / "eval").mkdir(exist_ok=True)
    with open(ROOT / "eval" / "questions.jsonl", "w") as f:
        for q in questions:
            f.write(json.dumps(q) + "\n")
    (DATA / "eval").mkdir(parents=True, exist_ok=True)
    with open(DATA / "eval" / "expected_epc_derived.jsonl", "w") as f:
        for p in private:
            f.write(json.dumps(p) + "\n")
    print(f"{len(questions)} questions -> eval/questions.jsonl; "
          f"{len(private)} EPC-derived expectations -> data/eval/ (gitignored)")


if __name__ == "__main__":
    main()
