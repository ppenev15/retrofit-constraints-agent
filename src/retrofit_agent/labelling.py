"""Eval labelling: export a CSV for the owner to label, and import it back.

Export  data/eval/labelling.csv (gitignored: it holds EPC-derived facts and verdicts). One row per question:
  id, type, question, uprn, tool_facts, drafted_expected, draft_check, my_verdict, my_note, status
Import  validates every row (all-or-nothing) and writes
  eval/questions.jsonl                  label_status + public expectations (open-data ids, UPRNs, behaviour)
  data/eval/expected_epc_derived.jsonl  per-measure suitability expectations + label_status (private)
  data/eval/labels.jsonl                the owner's notes and raw verdicts (private)

Expectation syntax (drafted_expected and my_verdict): items separated by " | ", each "key=value".
  conservation_area=applies CA:44015806 | article_4=applies A4:7010009961 A4:7010009964
  listed_building=none_found | flood_zone=applies FZ:Flood_Zones_2_3_Rivers_and_Sea.116654
  conservation_area=near_boundary CA:... (within NEAR_BOUNDARY_M of its edge: "on the boundary - check")
  flood_zone is always the zone at the point (applies FZ:... / none_found); a near zone edge is shown
  in tool_facts as a check note beside it, e.g. "Flood Zone 3 (4.0 m inside the Zone 2 edge - check)".
  heat_pump=possible | solar_pv=needs_planning_permission | wall_insulation=constrained
  uprns=100120816370 100120816371 (street questions) | behaviour=free text (refusals, street questions)
my_verdict: "agree" accepts the drafted expectation; otherwise give only the keys you change.
See LABELLING.md.
"""
from __future__ import annotations

import csv
import json
import re
from dataclasses import dataclass
from pathlib import Path

from retrofit_agent import privacy
from retrofit_agent.config import DATA, ROOT

QUESTIONS = ROOT / "eval" / "questions.jsonl"
PRIVATE = DATA / "eval" / "expected_epc_derived.jsonl"
CSV_PATH = DATA / "eval" / "labelling.csv"
NOTES = DATA / "eval" / "labels.jsonl"
COLUMNS = ["id", "type", "question", "uprn", "tool_facts", "drafted_expected", "draft_check",
           "my_verdict", "my_note", "status"]

CONSTRAINT_KEYS = {"conservation_area": ("CA:",), "article_4": ("A4:",), "listed_building": ("NHLE:",),
                   "flood_zone": ("FZ:",)}
CONSTRAINT_STATUS = {"applies", "near_boundary", "none_found"}   # near_boundary: RULE:NEAR-BOUNDARY
MEASURES = {
    "heat_pump": {"good", "possible", "constrained", "already_installed"},
    "solar_pv": {"good", "needs_planning_permission", "constrained", "poor", "no_own_roof", "unknown"},
    "wall_insulation": {"good", "possible", "constrained", "already_insulated", "unknown"},
}
STATUS = {"unchecked", "checked"}
SEP = " | "


# --------------------------------------------------------------------------- drafting (tools, no LLM)

def constraint_expectation(uprn: int) -> dict:
    from retrofit_agent.tools import get_planning_constraints
    r = get_planning_constraints(uprn)["result"]
    exp = {}
    for k in CONSTRAINT_KEYS:
        v = r[k]
        if k == "flood_zone":   # the zone at the point; a near edge is a note beside it, not a status
            exp[k] = {"status": v["status"], "ids": [x["id"] for x in v.get("records", [])],
                      "zone": v["zone"], "summary": v["summary"]}
        else:
            exp[k] = {"status": v["status"],
                      "ids": [x["id"] for x in v.get("records", []) + v.get("near_boundary", [])]}
    return exp


def _facts_text(outputs: list[dict]) -> str:
    seen, lines = set(), []
    for o in outputs:
        for f in o.get("facts", []):
            if f["claim"].startswith("Address:"):
                continue
            line = f"{f['claim']} " + " ".join(f"[{c}]" for c in f["cite"])
            if line not in seen:
                seen.add(line)
                lines.append(line)
    return privacy.pseudonymize("\n".join(lines))


def _measure_of(qtype: str) -> str | None:
    m = qtype.removeprefix("measure/")
    return m if m in MEASURES else None


def format_expected(exp: dict) -> str:
    items = []
    for k in CONSTRAINT_KEYS:
        if k in exp.get("constraints", {}):
            c = exp["constraints"][k]
            items.append(f"{k}={c['status']}" + "".join(f" {i}" for i in c["ids"]))
    for m in MEASURES:
        if m in exp:
            items.append(f"{m}={exp[m]}")
    if exp.get("uprns") is not None:
        items.append("uprns=" + " ".join(str(u) for u in exp["uprns"]))
    if exp.get("behaviour"):
        items.append(f"behaviour={exp['behaviour']}")
    return SEP.join(items)


def _street_draft(qid: str, qtype: str, question: str) -> tuple[list[dict], list[int]]:
    from retrofit_agent.tools import get_planning_constraints, search_homes
    street = re.search(r"on (\w[\w ]*? Street)", question).group(1)
    homes = search_homes(street=street, limit=500)["result"]["homes"]
    outs, hits = [], []
    for h in homes:
        o = get_planning_constraints(h["uprn"])
        r = o["result"]
        if qtype == "street/flood" and r["flood_zone"]["status"] == "applies" and r["flood_zone"]["zone"] == "FZ3":
            hits.append(h["uprn"])
            outs.append({"facts": [{"claim": f"UPRN {h['uprn']}: {r['flood_zone']['summary']}",
                                    "cite": [x["id"] for x in r["flood_zone"]["records"]]}]})
        if qtype == "street/listed" and r["listed_building"]["status"] == "applies":
            hits.append(h["uprn"])
            outs.append({"facts": [{"claim": f"UPRN {h['uprn']}: listed",
                                    "cite": [x["id"] for x in r["listed_building"]["records"]]}]})
    return outs, hits


def export(csv_path: Path = CSV_PATH) -> int:
    """Write the labelling CSV from current tool outputs. Keeps nothing from an earlier CSV."""
    from retrofit_agent import tools
    qs = [json.loads(line) for line in open(QUESTIONS)]
    private = {p["id"]: p for p in map(json.loads, open(PRIVATE))} if PRIVATE.exists() else {}
    rows = []
    for q in qs:
        u, qtype, exp = q["uprn"], q["type"], {}
        question = q["question"].format(home=f"UPRN {u}") if u else q["question"]
        outputs, check = [], "matches current tools"
        if u:
            outputs.append(tools.get_planning_constraints(u))
            exp["constraints"] = q["expected"].get("constraints") or constraint_expectation(u)
            current = constraint_expectation(u)
            diff = [k for k in CONSTRAINT_KEYS if (current[k]["status"], current[k]["ids"])
                    != (exp["constraints"][k]["status"], exp["constraints"][k]["ids"])]
            if diff:
                check = "differs from current tools: " + ", ".join(diff)
        if m := _measure_of(qtype):
            out = tools.TOOLS[f"assess_{m}"](uprn=u)
            outputs.append(out)
            drafted = private.get(q["id"], {}).get("expected_suitability")
            exp[m] = drafted or out["result"].get("suitability")
            if out["result"].get("suitability") != exp[m]:
                check += f"; {m} now {out['result'].get('suitability')}"
        if qtype.startswith("street/"):
            outputs, hits = _street_draft(q["id"], qtype, question)
            exp["uprns"] = q["expected"].get("uprns", hits)
            exp["behaviour"] = q["expected"].get("behaviour") or q["expected"].get("note")
        if qtype.startswith("refusal/"):
            exp = {"behaviour": q["expected"]["behaviour"]}  # no constraint claim expected
        rows.append({"id": q["id"], "type": qtype, "question": question, "uprn": u or "",
                     "tool_facts": _facts_text(outputs), "drafted_expected": format_expected(exp),
                     "draft_check": check, "my_verdict": "", "my_note": "",
                     "status": q.get("label_status", "unchecked")})
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    with open(csv_path, "w", newline="", encoding="utf-8-sig") as f:  # BOM: opens cleanly in Excel
        w = csv.DictWriter(f, fieldnames=COLUMNS)
        w.writeheader()
        w.writerows(rows)
    return len(rows)


# --------------------------------------------------------------------------- import

@dataclass
class ImportResult:
    checked: int
    unchecked: int
    corrected: int
    errors: list[str]


def parse_expected(text: str) -> dict[str, str]:
    """'a=x | b=y' -> {'a': 'x', 'b': 'y'}; raises ValueError on a malformed item."""
    out = {}
    for item in filter(None, (s.strip() for s in text.split(SEP.strip()))):
        if "=" not in item:
            raise ValueError(f"item {item!r} is not key=value")
        k, v = item.split("=", 1)
        out[k.strip()] = v.strip()
    return out


def _validate_item(qtype: str, key: str, value: str) -> str | None:
    if key in CONSTRAINT_KEYS:
        if qtype.startswith(("refusal/", "street/")):
            return f"{key} not expected for a {qtype} question"
        status, *ids = value.split()
        if status not in CONSTRAINT_STATUS:
            return f"{key}: status must be one of {sorted(CONSTRAINT_STATUS)}, got {status!r}"
        if status in ("applies", "near_boundary") and not ids:
            return f"{key}={status} needs at least one record id"
        if status == "none_found" and ids:
            return f"{key}=none_found takes no ids"
        bad = [i for i in ids if not i.startswith(CONSTRAINT_KEYS[key])]
        if bad:
            return f"{key}: ids must start with {CONSTRAINT_KEYS[key][0]}, got {bad}"
        return None
    if key in MEASURES:
        if _measure_of(qtype) != key:
            return f"{key} not expected for a {qtype} question"
        if value not in MEASURES[key]:
            return f"{key}: must be one of {sorted(MEASURES[key])}, got {value!r}"
        return None
    if key == "uprns":
        if not qtype.startswith("street/"):
            return "uprns only applies to street questions"
        if not value.split() or not all(re.fullmatch(r"\d{6,13}", x) for x in value.split()):
            return "uprns must be space-separated UPRNs"
        return None
    if key == "behaviour":
        return None if value else "behaviour needs text"
    return f"unknown key {key!r}"


def import_labels(csv_path: Path = CSV_PATH, questions_path: Path = QUESTIONS, private_path: Path = PRIVATE,
                  notes_path: Path = NOTES, write: bool = True) -> ImportResult:
    """Validate every row; write nothing unless all rows are valid."""
    qs = [json.loads(line) for line in open(questions_path)]
    by_id = {q["id"]: q for q in qs}
    private = [json.loads(line) for line in open(private_path)] if private_path.exists() else []
    priv_by_id = {p["id"]: p for p in private}
    errors, notes, corrected, seen = [], [], 0, set()
    updates: dict[str, tuple[str, dict]] = {}
    with open(csv_path, newline="", encoding="utf-8-sig") as f:
        for n, row in enumerate(csv.DictReader(f), start=2):
            where = f"row {n} ({row.get('id')})"
            q = by_id.get(row.get("id", ""))
            if not q:
                errors.append(f"{where}: unknown question id")
                continue
            if q["id"] in seen:
                errors.append(f"{where}: duplicate id")
            seen.add(q["id"])
            status = (row.get("status") or "").strip().lower() or "unchecked"
            if status not in STATUS:
                errors.append(f"{where}: status must be unchecked or checked, got {row.get('status')!r}")
                continue
            verdict = (row.get("my_verdict") or "").strip()
            try:
                drafted = parse_expected(row.get("drafted_expected") or "")
                given = {} if verdict.lower() in ("", "agree") else parse_expected(verdict)
            except ValueError as e:
                errors.append(f"{where}: {e}")
                continue
            if status == "checked" and not verdict:
                errors.append(f"{where}: a checked row needs my_verdict ('agree' or corrections)")
                continue
            final = {**drafted, **given}
            for k, v in final.items():
                if msg := _validate_item(q["type"], k, v):
                    errors.append(f"{where}: {msg}")
            if given and any(drafted.get(k) != v for k, v in given.items()):
                corrected += 1
            updates[q["id"]] = (status, final)
            if verdict or (row.get("my_note") or "").strip():
                notes.append({"id": q["id"], "status": status, "my_verdict": verdict,
                              "my_note": (row.get("my_note") or "").strip()})
    missing = sorted(set(by_id) - seen)
    if missing:
        errors.append(f"questions missing from the CSV: {missing}")
    res = ImportResult(sum(s == "checked" for s, _ in updates.values()),
                       sum(s == "unchecked" for s, _ in updates.values()), corrected, errors)
    if errors or not write:
        return res

    for qid, (status, final) in updates.items():
        q = by_id[qid]
        q["label_status"] = status
        if any(k in final for k in CONSTRAINT_KEYS):
            cons = q["expected"].setdefault("constraints", {})
            for k in CONSTRAINT_KEYS:
                if k in final:
                    st, *ids = final[k].split()
                    cons[k] = {**cons.get(k, {}), "status": st, "ids": ids}
        if "uprns" in final:
            q["expected"]["uprns"] = [int(x) for x in final["uprns"].split()]
        if "behaviour" in final:
            q["expected"]["behaviour"] = final["behaviour"]
        if (m := _measure_of(q["type"])) and m in final:
            p = priv_by_id.setdefault(qid, {"id": qid, "uprn": q["uprn"], "measure": m})
            p.update(expected_suitability=final[m], label_status=status)
    questions_path.write_text("".join(json.dumps(q) + "\n" for q in qs))
    private_path.parent.mkdir(parents=True, exist_ok=True)
    private_path.write_text("".join(json.dumps(p) + "\n" for p in priv_by_id.values()))
    notes_path.parent.mkdir(parents=True, exist_ok=True)
    notes_path.write_text("".join(json.dumps(x) + "\n" for x in notes))
    return res
