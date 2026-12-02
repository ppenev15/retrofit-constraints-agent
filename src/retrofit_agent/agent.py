"""Tool-use agent. Small model extracts intent; large model runs the tool loop and writes the answer;
the deterministic grounding check rejects uncited constraint claims (one repair round, then flagged)."""
from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field

from retrofit_agent import grounding, llm, privacy
from retrofit_agent.tools import TOOL_SCHEMAS, TOOLS, search_homes

SYSTEM = """You answer questions about retrofit (air source heat pump, solar PV, wall insulation) and
planning constraints (conservation area, Article 4 direction, listed building, flood zone) for homes on a
few streets in Jericho and Osney Town, Oxford.

Rules:
- Homes are identified by UPRN only. You never see addresses or postcodes; refer to a home as
  "UPRN <number>" and never ask for or guess its address.
- Use the tools. Only state facts that appear in tool output "facts"/"result".
- After every factual sentence, cite the supporting ids in square brackets exactly as given, e.g.
  [CA:44015795] [EPC:0000-0000-0000-0000-0000].
- Never say a constraint applies without its record id. If a tool says "none_found", say it was not found
  in the dataset checked and cite the DS: id.
- Article 4 records with "relevant_to_retrofit": false (e.g. Oxford's city-wide HMO direction) may be
  listed as constraints but must not be used to justify a retrofit verdict.
- RULE: ids are summaries, not legal advice; say the user should confirm with Oxford City Council.
- If the home is not found, say so. Do not guess.
Keep the answer short: a verdict per measure, then constraints, then caveats."""

EXTRACT = """Extract the request as JSON with keys: "uprn" (integer or null), "street" (string or null),
"measures" (subset of ["heat_pump","solar_pv","wall_insulation","constraints"]; all if unspecified).
Reply with JSON only."""


@dataclass
class AgentRun:
    run_id: str
    question: str               # as typed (local only)
    question_sent: str = ""     # pseudonymized: what the LLM saw
    answer: str = ""
    intent: dict = field(default_factory=dict)
    tool_calls: list[dict] = field(default_factory=list)
    tool_outputs: list[dict] = field(default_factory=list)
    grounding_issues: list[dict] = field(default_factory=list)
    usage: dict = field(default_factory=dict)


def extract_intent(question: str, run_id: str) -> dict:
    r = llm.complete("extract", [{"role": "system", "content": EXTRACT},
                                 {"role": "user", "content": question}], max_tokens=200, run_id=run_id)
    text = (r.message.get("content") or "").strip().removeprefix("```json").removesuffix("```")
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return {}


def _call_tool(name: str, args: dict) -> dict:
    if name not in TOOLS:
        return {"error": f"unknown tool {name}"}
    try:
        return TOOLS[name](**args)
    except Exception as e:  # noqa: BLE001 - errors go back to the model
        return {"error": str(e)}


def answer(question: str, max_steps: int = 8) -> AgentRun:
    run = AgentRun(run_id=uuid.uuid4().hex[:12], question=question)
    run.question_sent = privacy.pseudonymize(question)  # a typed address becomes "UPRN <n>" locally
    run.intent = extract_intent(run.question_sent, run.run_id)
    messages = [{"role": "system", "content": SYSTEM},
                {"role": "user", "content": f"{run.question_sent}\n\n(parsed intent: {json.dumps(run.intent)})"}]
    for _ in range(max_steps):
        r = llm.complete("answer", messages, tools=TOOL_SCHEMAS, run_id=run.run_id)
        msg = r.message
        messages.append({k: v for k, v in msg.items() if k in ("role", "content", "tool_calls")})
        calls = msg.get("tool_calls") or []
        if not calls:
            run.answer = msg.get("content") or ""
            break
        for c in calls:
            args = json.loads(c["function"].get("arguments") or "{}")
            out = _call_tool(c["function"]["name"], args)
            run.tool_calls.append({"name": c["function"]["name"], "args": args})
            run.tool_outputs.append(out)
            messages.append({"role": "tool", "tool_call_id": c["id"], "content": privacy.for_llm(out)})

    known = grounding.known_ids_from(run.tool_outputs)
    issues = grounding.check(run.answer, known)
    if issues:  # one repair round
        messages.append({"role": "user", "content": "Your answer failed the citation check:\n"
                         + "\n".join(f"- {i.detail}: {i.sentence}" for i in issues)
                         + "\nRewrite it, citing only ids returned by tools; drop any claim you cannot cite."})
        r = llm.complete("answer", messages, run_id=run.run_id)
        run.answer = r.message.get("content") or ""
        issues = grounding.check(run.answer, known)
    run.grounding_issues = [i.__dict__ for i in issues]
    run.usage = llm.usage_summary(run.run_id)
    return run


def run_area(street: str, question_template: str = "What retrofit options and planning constraints apply to {home}?",
             max_workers: int = 6) -> list[AgentRun | Exception]:
    """Answer the same question for every home on a street, in parallel (homes referred to by UPRN)."""
    homes = search_homes(street=street, limit=500)["result"]["homes"]
    qs = [question_template.format(home=f"UPRN {h['uprn']}") for h in homes]
    return llm.map_parallel(answer, qs, max_workers=max_workers)
