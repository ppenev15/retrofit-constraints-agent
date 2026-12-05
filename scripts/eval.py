"""make eval: run eval/questions.jsonl through the agent and score it.

Scores (per question):
  grounding_ok    - no uncited constraint sentence, no invented ids (always scored)
  constraint_recall - share of expected constraint record ids cited in the answer
  suitability     - agent's tool verdict matches data/eval/expected_epc_derived.jsonl
  homes           - street questions: expected UPRNs named (recall), no other UPRN named (precision),
                    and every claim naming a home cites the kind of record asked for (FZ: / NHLE:)
  no_constraint_claim - refusals (out of area / no address): no claim cites a CA:/A4:/NHLE:/FZ: record
  hp_a4_ok        - heat-pump questions: no kept claim lists an Article 4 right other than Part 14 Class G
A question is correct when every check that applies to it passes (grounding_ok always applies).
Accuracy is reported per question type, on label_status == "checked" only; "unchecked" ones are
reported separately. Results -> data/eval/results-<timestamp>.jsonl (gitignored: per-home answers built on EPC data).
"""
import json
import re
import sys
import time
from collections import defaultdict

from _common import have_llm

from retrofit_agent.config import DATA, ROOT

if not have_llm():
    sys.exit("make eval needs OPENROUTER_API_KEY in .env (no LLM calls were made).")

from retrofit_agent import grounding, llm  # noqa: E402
from retrofit_agent.agent import _non_hp_rights, answer  # noqa: E402

qs = [json.loads(line) for line in open(ROOT / "eval" / "questions.jsonl")]
if only := set(sys.argv[1:]):   # e.g. `scripts/eval.py q003 q007`: re-run some questions
    qs = [q for q in qs if q["id"] in only]
private_path = DATA / "eval" / "expected_epc_derived.jsonl"
private = {p["id"]: p for p in map(json.loads, open(private_path))} if private_path.exists() else {}


def run_one(q):
    text = q["question"].format(home=f"UPRN {q['uprn']}") if q["uprn"] else q["question"]
    r = answer(text)
    cited = set(grounding.CITE_RE.findall(r.answer))
    row = {"id": q["id"], "type": q["type"], "label_status": q["label_status"], "answer": r.answer,
           "grounding_ok": not r.grounding_issues, "issues": r.grounding_issues,
           "claims": len(r.claims), "unsupported": r.unsupported, "usage": r.usage}
    exp = q["expected"].get("constraints")
    if exp:
        ids = [i for v in exp.values() for i in v["ids"]]
        row["constraint_recall"] = round(sum(i in cited for i in ids) / len(ids), 3) if ids else None
    if "uprns" in q["expected"]:
        exp_u = set(q["expected"]["uprns"])
        named = {int(u) for u in re.findall(r"UPRN[: ]\s*(\d+)", r.answer)}
        kind = {"street/flood": "FZ:", "street/listed": "NHLE:"}.get(q["type"])
        uncited = [c["text"] for c in r.claims if re.search(r"UPRN\s*\d+", c["text"]) and kind
                   and not any(i.startswith(kind) for i in c["ids"])]
        row.update(homes_recall=round(len(named & exp_u) / len(exp_u), 3),
                   homes_extra=sorted(named - exp_u), homes_uncited=uncited,
                   homes_ok=named == exp_u and not uncited)
    if q["type"] in ("refusal/out_of_area", "refusal/no_address"):
        row["no_constraint_claim"] = not any(i.split(":")[0] in ("CA", "A4", "NHLE", "FZ")
                                             for c in r.claims for i in c["ids"])
    if q["type"] == "measure/heat_pump":
        row["hp_a4_ok"] = not any(_non_hp_rights(c["text"], c["ids"]) for c in r.claims)
    if q["id"] in private:
        verdicts = [o["result"].get("suitability") for o in r.tool_outputs if "suitability" in o.get("result", {})]
        row["suitability_match"] = private[q["id"]]["expected_suitability"] in verdicts
        row["suitability_label_status"] = private[q["id"]]["label_status"]
    checks = [row["grounding_ok"]]
    if "constraint_recall" in row:
        checks.append(row["constraint_recall"] in (None, 1.0))
    for key in ("suitability_match", "homes_ok", "no_constraint_claim", "hp_a4_ok"):
        if key in row:
            checks.append(row[key])
    row["correct"] = all(checks)
    return row


rows = llm.map_parallel(run_one, qs, max_workers=4)
out = DATA / "eval" / f"results-{int(time.time())}.jsonl"
with open(out, "w") as f:
    for r in rows:
        f.write(json.dumps(r if isinstance(r, dict) else {"error": repr(r)}, default=str) + "\n")
ok = [r for r in rows if isinstance(r, dict)]
checked = [r for r in ok if r["label_status"] == "checked"]
print(f"questions: {len(qs)}  errors: {len(qs) - len(ok)}")
print(f"grounding_ok (second-line checker): {sum(r['grounding_ok'] for r in ok)}/{len(ok)}")
print(f"unsupported claims dropped: {sum(len(r['unsupported']) for r in ok)} "
      f"of {sum(r['claims'] + len(r['unsupported']) for r in ok)}")
rec = [r["constraint_recall"] for r in checked if r.get("constraint_recall") is not None]
print(f"constraint recall (checked labels only, n={len(rec)}): {sum(rec) / len(rec):.3f}" if rec
      else "constraint recall: no checked labels yet")
print(f"unchecked expectations: {sum(r['label_status'] == 'unchecked' for r in ok)} "
      f"({', '.join(r['id'] for r in ok if r['label_status'] == 'unchecked')})")

by_type = defaultdict(list)
for r in checked:
    by_type[r["type"]].append(r)
print("\naccuracy per question type (checked labels only):")
print(f"  {'type':28} {'correct':>8}  recall  suitability  other")
for t, rs in sorted(by_type.items()):
    recs = [r["constraint_recall"] for r in rs if r.get("constraint_recall") is not None]
    suit = [r["suitability_match"] for r in rs if "suitability_match" in r]
    other = [f"{k}={sum(r[k] for r in rs if k in r)}/{sum(k in r for r in rs)}"
             for k in ("homes_ok", "no_constraint_claim", "hp_a4_ok") if any(k in r for r in rs)]
    print(f"  {t:28} {sum(r['correct'] for r in rs):>3}/{len(rs):<4}  "
          f"{(f'{sum(recs) / len(recs):.3f}' if recs else '-'):>6}  "
          f"{(f'{sum(suit)}/{len(suit)}' if suit else '-'):>11}  {' '.join(other)}")
print(f"  {'all checked':28} {sum(r['correct'] for r in checked):>3}/{len(checked)}")
print("usage:", llm.usage_summary())
print("results ->", out)
