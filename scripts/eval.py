"""make eval: run eval/questions.jsonl through the agent and score it.

Checks (per question; a question is correct when every check that applies passes):
  answered          - the answer has at least one kept claim (an empty answer is a failure)
  grounding_ok      - no uncited constraint sentence, no invented ids
  constraint recall - share of expected constraint record ids cited in the answer, scored two ways:
                        strict:        every labelled id
                        relevant-only: for measure questions, without the Article 4 directions the tools
                                       mark RULE:ART4-SCOPE (not relevant to retrofit, e.g. the
                                       city-wide HMO direction); other questions are the same as strict
                      A question passes recall only at 1.0.
  suitability       - the agent's tool verdict matches data/eval/expected_epc_derived.jsonl
  homes             - street questions: exactly the expected UPRNs named, and every claim naming a home
                      cites the kind of record asked for (FZ: / NHLE:)
  refusal           - out of area / no address: a "refusal" or "clarification" claim, and no claim
                      cites a CA:/A4:/NHLE:/FZ: record
  hp_a4_ok          - heat-pump questions: no kept claim lists an Article 4 right other than Part 14 Class G
Accuracy is reported per question type, strict and relevant-only, on label_status == "checked" only.
Labels are never changed here.

  scripts/eval.py                      run every question (LLM; RETROFIT_BUDGET_USD caps spend)
  scripts/eval.py q003 q007            run some questions
  scripts/eval.py --rescore A.jsonl [B.jsonl ...]
                                       no LLM: score saved results (later files override earlier ones
                                       per question) with the current labels and scoring
Results -> data/eval/results-<timestamp>.jsonl (gitignored: per-home answers built on EPC data).
"""
import json
import re
import sys
import time
from collections import defaultdict
from functools import cache

from retrofit_agent import grounding, tools
from retrofit_agent.agent import _non_hp_rights
from retrofit_agent.config import DATA, ROOT

qs = {q["id"]: q for q in map(json.loads, open(ROOT / "eval" / "questions.jsonl"))}
private_path = DATA / "eval" / "expected_epc_derived.jsonl"
private = {p["id"]: p for p in map(json.loads, open(private_path))} if private_path.exists() else {}
CONSTRAINT_PREFIXES = ("CA", "A4", "NHLE", "FZ")


@cache
def art4_scope_ids(uprn: int) -> frozenset[str]:
    """Article 4 directions at this home that the tools mark not relevant to retrofit (RULE:ART4-SCOPE)."""
    a4 = tools.get_planning_constraints(uprn)["result"].get("article_4", {})
    return frozenset(r["id"] for r in a4.get("records", []) + a4.get("near_boundary", [])
                     if r.get("relevant_to_retrofit") is False)


def run_one(q: dict) -> dict:
    """Ask the agent; keep the raw outcome. Scoring is separate (score) so saved runs can be rescored."""
    from retrofit_agent.agent import answer
    text = q["question"].format(home=f"UPRN {q['uprn']}") if q["uprn"] else q["question"]
    r = answer(text)
    return {"id": q["id"], "type": q["type"], "answer": r.answer, "claims": r.claims,
            "grounding_ok": not r.grounding_issues, "issues": r.grounding_issues,
            "unsupported": r.unsupported, "usage": r.usage,
            "verdicts": [o["result"].get("suitability") for o in r.tool_outputs
                         if "suitability" in o.get("result", {})]}


def score(row: dict) -> dict:
    """Score one saved row against the current label. Older result files stored the claim count and
    some checks instead of the claims; those values are used when the claims are missing."""
    q = qs[row["id"]]
    claims = row["claims"] if isinstance(row["claims"], list) else None
    n_claims = len(claims) if claims is not None else row["claims"]
    cited = set(grounding.CITE_RE.findall(row["answer"]))
    s = {"id": q["id"], "type": q["type"], "label_status": q["label_status"],
         "answered": n_claims > 0, "grounding_ok": row["grounding_ok"]}
    checks = [s["answered"], s["grounding_ok"]]
    if exp := q["expected"].get("constraints"):
        ids = [i for v in exp.values() for i in v["ids"]]
        scope = art4_scope_ids(q["uprn"]) if q["type"].startswith("measure/") else frozenset()
        rel = [i for i in ids if i not in scope]
        s["recall_strict"] = round(sum(i in cited for i in ids) / len(ids), 3) if ids else None
        s["recall_relevant"] = round(sum(i in cited for i in rel) / len(rel), 3) if rel else None
        s["excluded_art4_scope"] = sorted(set(ids) - set(rel))
    if q["id"] in private:
        if "verdicts" in row:
            s["suitability_match"] = private[q["id"]]["expected_suitability"] in row["verdicts"]
        else:
            s["suitability_match"] = row.get("suitability_match", False)
        checks.append(s["suitability_match"])
    if "uprns" in q["expected"]:
        exp_u = set(q["expected"]["uprns"])
        named = {int(u) for u in re.findall(r"UPRN[: ]\s*(\d+)", row["answer"])}
        kind = {"street/flood": "FZ:", "street/listed": "NHLE:"}.get(q["type"])
        if claims is not None:
            uncited = [c["text"] for c in claims if kind and re.search(r"UPRN\s*\d+", c["text"])
                       and not any(i.startswith(kind) for i in c["ids"])]
        else:
            uncited = row.get("homes_uncited", [])
        s.update(homes_recall=round(len(named & exp_u) / len(exp_u), 3), homes_named=len(named),
                 homes_expected=len(exp_u), homes_extra=sorted(named - exp_u), homes_uncited=uncited,
                 homes_ok=named == exp_u and not uncited)
        checks.append(s["homes_ok"])
    if q["type"] in ("refusal/out_of_area", "refusal/no_address"):
        has_refusal = claims is not None and any(c["section"] in ("refusal", "clarification") for c in claims)
        cites_constraint = any(i.split(":")[0] in CONSTRAINT_PREFIXES for i in cited)
        s["refusal_ok"] = has_refusal and not cites_constraint
        checks.append(s["refusal_ok"])
    if q["type"] == "measure/heat_pump":
        s["hp_a4_ok"] = (not any(_non_hp_rights(c["text"], c["ids"]) for c in claims) if claims is not None
                         else row.get("hp_a4_ok", False))
        checks.append(s["hp_a4_ok"])
    s["correct_strict"] = all(checks) and s.get("recall_strict") in (None, 1.0)
    s["correct_relevant"] = all(checks) and s.get("recall_relevant") in (None, 1.0)
    return s


def mean(xs):
    xs = [x for x in xs if x is not None]
    return f"{sum(xs) / len(xs):.3f}" if xs else "-"


def report(rows: list[dict]) -> list[dict]:
    scored = [score(r) for r in rows]
    checked = [s for s in scored if s["label_status"] == "checked"]
    print(f"grounding_ok (second-line checker): {sum(s['grounding_ok'] for s in scored)}/{len(scored)}")
    print(f"empty answers: {sum(not s['answered'] for s in scored)}")
    print(f"unsupported claims dropped: {sum(len(r['unsupported']) for r in rows)} of "
          f"{sum((len(r['claims']) if isinstance(r['claims'], list) else r['claims']) + len(r['unsupported']) for r in rows)}")
    unchecked = [s["id"] for s in scored if s["label_status"] != "checked"]
    print(f"unchecked expectations (not scored): {len(unchecked)} {' '.join(unchecked)}")
    by_type = defaultdict(list)
    for s in checked:
        by_type[s["type"]].append(s)
    print("\naccuracy per question type (checked labels only; strict / relevant-only):")
    print(f"  {'type':28} {'correct':>13}  {'recall':>13}  {'verdict':>7}  other")
    for t, ss in sorted(by_type.items()):
        suit = [s["suitability_match"] for s in ss if "suitability_match" in s]
        other = [f"{k}={sum(s[k] for s in ss if k in s)}/{sum(k in s for s in ss)}"
                 for k in ("homes_ok", "refusal_ok", "hp_a4_ok") if any(k in s for s in ss)]
        print(f"  {t:28} {sum(s['correct_strict'] for s in ss):>3}/{len(ss)} / {sum(s['correct_relevant'] for s in ss)}/{len(ss):<3}"
              f"  {mean(s.get('recall_strict') for s in ss):>5} / {mean(s.get('recall_relevant') for s in ss):>5}"
              f"  {(f'{sum(suit)}/{len(suit)}' if suit else '-'):>7}  {' '.join(other)}")
    print(f"  {'all checked':28} {sum(s['correct_strict'] for s in checked):>3}/{len(checked)} / "
          f"{sum(s['correct_relevant'] for s in checked)}/{len(checked):<3}"
          f"  {mean(s.get('recall_strict') for s in checked):>5} / {mean(s.get('recall_relevant') for s in checked):>5}")
    failed = [s for s in checked if not s["correct_relevant"]]
    if failed:
        print("\nfailing (relevant-only):")
        for s in failed:
            why = [k for k in ("answered", "grounding_ok", "suitability_match", "homes_ok", "refusal_ok", "hp_a4_ok")
                   if s.get(k) is False]
            if s.get("recall_relevant") not in (None, 1.0):
                why.append(f"recall_relevant={s['recall_relevant']}")
            extra = (f" homes {s['homes_named']} named / {s['homes_expected']} expected"
                     if "homes_named" in s else "")
            print(f"  {s['id']} {s['type']}: {', '.join(why)}{extra}")
    return scored


def main() -> None:
    args = sys.argv[1:]
    if args[:1] == ["--rescore"]:
        rows: dict[str, dict] = {}
        for path in args[1:]:
            rows.update({r["id"]: r for r in map(json.loads, open(path)) if "id" in r})
        print(f"rescored (no LLM): {', '.join(args[1:])}  questions: {len(rows)}")
        report([rows[i] for i in qs if i in rows])
        return

    from _common import have_llm
    if not have_llm():
        sys.exit("make eval needs OPENROUTER_API_KEY in .env (no LLM calls were made).")
    from retrofit_agent import llm

    run = [q for q in qs.values() if not args or q["id"] in args]
    results = llm.map_parallel(run_one, run, max_workers=4)
    rows = [r for r in results if isinstance(r, dict)]
    print(f"questions: {len(run)}  errors: {len(run) - len(rows)}")
    for q, r in zip(run, results):
        if not isinstance(r, dict):
            print(f"  {q['id']}: {r!r}")
    scored = report(rows)
    out = DATA / "eval" / f"results-{int(time.time())}.jsonl"
    with open(out, "w") as f:
        for r, s in zip(rows, scored):
            f.write(json.dumps({**r, "score": s}, default=str) + "\n")
    print("usage:", llm.usage_summary())
    print("results ->", out)


if __name__ == "__main__":
    main()
