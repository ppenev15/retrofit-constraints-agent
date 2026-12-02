"""make eval: run eval/questions.jsonl through the agent and score it.

Scores (per question):
  grounding_ok    - no uncited constraint sentence, no invented ids (always scored)
  constraint_recall - share of expected constraint record ids cited in the answer
  suitability     - agent's tool verdict matches data/eval/expected_epc_derived.jsonl
Only expectations with label_status == "checked" count toward accuracy; "unchecked" ones are reported
separately. Results -> data/eval/results-<timestamp>.jsonl (gitignored: per-home answers built on EPC data).
"""
import json
import sys
import time

from _common import have_llm

from retrofit_agent.config import DATA, ROOT

if not have_llm():
    sys.exit("make eval needs OPENROUTER_API_KEY in .env (no LLM calls were made).")

from retrofit_agent import grounding, llm  # noqa: E402
from retrofit_agent.agent import answer  # noqa: E402

qs = [json.loads(line) for line in open(ROOT / "eval" / "questions.jsonl")]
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
    if q["id"] in private:
        verdicts = [o["result"].get("suitability") for o in r.tool_outputs if "suitability" in o.get("result", {})]
        row["suitability_match"] = private[q["id"]]["expected_suitability"] in verdicts
        row["suitability_label_status"] = private[q["id"]]["label_status"]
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
print(f"unchecked expectations: {sum(r['label_status'] == 'unchecked' for r in ok)}")
print("usage:", llm.usage_summary())
print("results ->", out)
