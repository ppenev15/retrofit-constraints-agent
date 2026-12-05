"""Tool-use agent.

1. extract (small model): parse the request.
2. loop    (small model): choose and call tools until it has the evidence.
3. answer  (large model): structured output (strict JSON schema) {"claims": [{section, text, ids}]},
   given the question and the (trimmed) tool facts.
4. Code validates every claim (no LLM): each id must have been returned by a tool, and a claim that
   mentions a constraint must cite a record of that kind. Invalid ids are stripped; a claim left with
   no valid id, or failing the constraint rule, is dropped and listed as "unsupported". A claim citing
   a designation the home is on the boundary of (a near_boundary entry; for flood, any flood id once a
   zone edge is near) must say "boundary", or it is dropped: a near-boundary designation is never stated as a clean in/out (RULE:NEAR-BOUNDARY).
   Street answers are one "homes" claim per home (a claim naming more or fewer than one home is
   dropped), so a near-boundary home only affects its own line. "refusal" / "clarification" claims
   may have no ids but are dropped if they mention or cite any constraint. Heat-pump claims may not
   list Article 4 rights other than Part 14 Class G.
5. Code renders the kept claims as text; the sentence-level grounding checker runs on that text as a
   second line of defence.

Homes go to the LLM by UPRN only (see privacy.py); EPC certificate numbers go as local aliases
("EPC:local-<hash>") and are mapped back to the real ids in code before validation. llm.complete
refuses any request with an EPC address, postcode or certificate number in it.

Tool calls from the model are checked against TOOL_SCHEMAS (unknown tools or arguments, wrong types and
missing required arguments are refused and the error goes back to the model). A run makes at most
MAX_TOOL_CALLS tool calls; one tool output sent to the LLM is at most MAX_TOOL_OUTPUT_CHARS and all of
them together at most MAX_TOTAL_OUTPUT_CHARS. Past a limit, the model gets an error instead of the output.
"""
from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass, field

from retrofit_agent import grounding, llm, privacy
from retrofit_agent.tools import TOOL_SCHEMAS, TOOLS, search_homes

MAX_TOOL_CALLS = 40             # per run; a street question (East Street, 26 homes) needs about 27
MAX_TOOL_OUTPUT_CHARS = 8_000    # one tool output as sent to the LLM; the largest normal one is ~4.4K
MAX_TOTAL_OUTPUT_CHARS = 100_000  # all tool outputs of one run (they are sent again to the final call)
MAX_STRING_ARG = 100
_PARAMS = {t["function"]["name"]: t["function"]["parameters"] for t in TOOL_SCHEMAS}

SCOPE = """Questions are about retrofit (air source heat pump, solar PV, wall insulation) and planning
constraints (conservation area, Article 4 direction, listed building, flood zone) for homes on a few
streets in Jericho and Osney Town, Oxford. Homes are identified by UPRN only: you never see addresses
or postcodes; refer to a home as "UPRN <number>" and never ask for or guess an address."""

LOOP_SYSTEM = SCOPE + """

Your job is only to gather evidence with the tools; another step writes the answer.
- For a question about one home: call get_planning_constraints and the assess_* tool for each measure
  asked about (all three if none is named); call get_home_profile if building or energy facts are asked.
- For a street question about a constraint (which homes are listed / in a flood zone / in a
  conservation area / under Article 4): call homes_with_constraint once; it covers every home on the
  street. Do not call search_homes and per-home tools for this.
- For other street questions: call search_homes, then the tools needed for the homes listed.
- Call independent tools in parallel. When you have the evidence (or the home is not found, or the
  question is out of scope), reply with the single word DONE."""

ANSWER_SYSTEM = SCOPE + """

Write the answer as JSON: {"claims": [...]}. Each claim is ONE sentence of plain
text (no ids or brackets in the text) plus "ids": the record ids from the tool facts that support it,
copied exactly (e.g. CA:44015795, EPC:local-0123456789abcdef, RULE:LBC, DS:flood-zone@2026-12-01).
- Only state what the tool facts/results say. A claim with no supporting id will be dropped.
- A claim that mentions a conservation area, Article 4, a listing or a flood zone must cite that
  record (CA:, A4:, NHLE:, FZ:), or the DS: id when the tool found none.
- Article 4 records with "relevant_to_retrofit": false (e.g. the city-wide HMO direction) may be listed
  as constraints but must not be used to justify a retrofit verdict.
- Heat pumps: only an Article 4 direction that removes Part 14 Class G (PDR:14G) bears on a heat pump.
  When the answer is about heat pumps, name an Article 4 direction with its A4: id only; never list or
  cite the other rights it removes (PDR: ids other than PDR:14G).
- Do not write caveats, disclaimers or "confirm with the council" advice: the app adds a fixed caveat.
  Exception: a constraint with "near_boundary" entries must be stated as "on the boundary - check", with
  its distance, citing its record id and RULE:NEAR-BOUNDARY; never say the home is clearly in or out.
  For a flood zone, give the zone the data puts the home in and the near edge, e.g. "Flood Zone 3, on
  the boundary - check: 4.0 m inside the Zone 2 edge".
- Street questions: write one claim per home in section "homes", only for the homes that answer the
  question (e.g. the listed ones). Each claim is about that one home: start the text with "UPRN <n>" and
  cite its record ids. A home with "near_boundary" entries keeps its "on the boundary - check" note,
  with the distance, in its own claim. Code renders the list. If search_homes returned
  "truncated": true, add a claim saying only part of the street was checked.
- If the question is out of scope (e.g. outside the study area, or about data the tools do not have),
  write one claim in section "refusal" saying so. If the home cannot be identified, write one claim
  in section "clarification" asking which home. These two sections may have "ids": [] and must not
  name or state any constraint (no conservation area, Article 4, listing or flood zone). Never
  submit an empty answer.
- Sections: "verdict" (one or two per measure), "constraints", "homes", "refusal", "clarification".
  Keep it short."""

EXTRACT = """Extract the request as JSON with keys: "uprn" (integer or null), "street" (string or null),
"measures" (subset of ["heat_pump","solar_pv","wall_insulation","constraints"]; all if unspecified).
Reply with JSON only."""

CLAIMS_FORMAT = {"type": "json_schema", "json_schema": {"name": "answer", "strict": True, "schema": {
    "type": "object", "additionalProperties": False, "required": ["claims"], "properties": {"claims": {
        "type": "array", "items": {
            "type": "object", "additionalProperties": False, "required": ["section", "text", "ids"],
            "properties": {
                "section": {"type": "string", "enum": ["verdict", "constraints", "homes", "refusal",
                                                       "clarification"]},
                "text": {"type": "string", "description": "one sentence, no ids"},
                "ids": {"type": "array", "items": {"type": "string"}}}}}}}}}
SECTIONS = {"verdict": "Verdict", "constraints": "Constraints", "homes": "Homes",
            "refusal": "Not answered", "clarification": "Clarification needed"}
NO_ID_SECTIONS = {"refusal", "clarification"}   # may carry no ids, but may never state a constraint
CONSTRAINT_PREFIXES = ("CA:", "A4:", "NHLE:", "FZ:")
_UPRN_RE = re.compile(r"\bUPRN[: ]\s*(\d+)")


def claim_uprns(text: str, ids: list[str]) -> set[str]:
    """Homes a claim names, from its text ("UPRN 123") and its UPRN: ids."""
    return set(_UPRN_RE.findall(text)) | {i.split(":", 1)[1] for i in ids if i.startswith("UPRN:")}
# Appended by code to every answer; not a claim, so it carries no ids and is not written by the model.
CAVEAT = ("These are rule summaries, not legal advice. "
          "Confirm with the local planning authority before starting work.")


@dataclass
class AgentRun:
    run_id: str
    question: str               # as typed (local only)
    question_sent: str = ""     # pseudonymized: what the LLM saw
    answer: str = ""            # rendered from the kept claims
    claims: list[dict] = field(default_factory=list)       # kept: {section, text, ids}
    unsupported: list[dict] = field(default_factory=list)  # dropped: {section, text, ids, reason}
    stripped_ids: list[str] = field(default_factory=list)  # invalid ids removed from kept claims
    intent: dict = field(default_factory=dict)
    tool_calls: list[dict] = field(default_factory=list)
    tool_outputs: list[dict] = field(default_factory=list)
    grounding_issues: list[dict] = field(default_factory=list)  # second-line checker on rendered text
    usage: dict = field(default_factory=dict)


def extract_intent(question: str, run_id: str) -> dict:
    r = llm.complete("extract", [{"role": "system", "content": EXTRACT},
                                 {"role": "user", "content": question}], max_tokens=200, run_id=run_id)
    text = (r.message.get("content") or "").strip().removeprefix("```json").removesuffix("```").strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return {}


class ToolArgError(ValueError):
    pass


def parse_tool_args(name: str, raw) -> dict:
    """The model's arguments for tool `name`, checked against its JSON schema in TOOL_SCHEMAS.
    Raises ToolArgError (sent back to the model) for an unknown tool, malformed JSON, unknown or missing
    arguments, a wrong type or a value out of range."""
    if name not in TOOLS or name not in _PARAMS:
        raise ToolArgError(f"unknown tool {name!r}")
    if isinstance(raw, str) or raw is None:
        try:
            args = json.loads(raw or "{}")
        except json.JSONDecodeError:
            raise ToolArgError("arguments are not valid JSON") from None
    else:
        args = raw
    if not isinstance(args, dict):
        raise ToolArgError("arguments must be a JSON object")
    schema = _PARAMS[name]
    props = schema.get("properties", {})
    if unknown := sorted(set(args) - set(props)):
        raise ToolArgError(f"unknown argument(s) {unknown} for {name}")
    if missing := sorted(set(schema.get("required", [])) - set(args)):
        raise ToolArgError(f"missing argument(s) {missing} for {name}")
    for k, v in args.items():
        spec = props[k]
        if spec["type"] == "integer":
            if not isinstance(v, int) or isinstance(v, bool):
                raise ToolArgError(f"{k} must be an integer")
            if not spec.get("minimum", v) <= v <= spec.get("maximum", v):
                raise ToolArgError(f"{k} must be between {spec.get('minimum')} and {spec.get('maximum')}")
        elif spec["type"] == "string":
            if not isinstance(v, str) or not v.strip() or len(v) > MAX_STRING_ARG:
                raise ToolArgError(f"{k} must be a non-empty string of at most {MAX_STRING_ARG} characters")
            if "enum" in spec and v not in spec["enum"]:
                raise ToolArgError(f"{k} must be one of {spec['enum']}")
    return args


def _call_tool(name: str, args: dict) -> dict:
    """Run a tool with arguments already checked by parse_tool_args."""
    try:
        return TOOLS[name](**args)
    except Exception as e:  # noqa: BLE001 - errors go back to the model
        return {"error": str(e)}


def _unalias_claims(claims: list) -> list:
    """Local only: the model cites certificates by alias; map them back to the real ids before
    validation (known ids come from the raw tool outputs)."""
    out = []
    for c in claims:
        if isinstance(c, dict):   # anything else is not a claim
            out.append({**c, "text": privacy.unalias(str(c.get("text", ""))),
                        "ids": [privacy.unalias(str(i)) for i in (c.get("ids") or [])]})
    return out


HP_RIGHT = "PDR:14G"
# A permitted-development right code in claim text, e.g. "1A", "Class 14A", "2C", "3L" (not 14G).
_RIGHT_CODE_RE = re.compile(r"\b(?i:class\s+)?(?!14G\b)(?:[1-9]|1[0-9]|2[0-9])[A-Z]\b")  # "4.0m" is not one
MEASURES = {"heat_pump", "solar_pv", "wall_insulation", "constraints"}
_MEASURE_TOOLS = {"assess_heat_pump": "heat_pump", "assess_solar_pv": "solar_pv",
                  "assess_wall_insulation": "wall_insulation", "get_planning_constraints": "constraints"}


def heat_pump_only(intent: dict, tool_calls: list[dict]) -> bool:
    """True when the question is about heat pumps alone: from the parsed intent, or (if that has no
    valid measures) from the assessment tools called. Planning constraints fetched only as evidence
    for a heat-pump verdict do not count as a request for constraints."""
    measures = set(intent.get("measures") or []) & MEASURES if isinstance(intent, dict) else set()
    if not measures:
        measures = {_MEASURE_TOOLS[c["name"]] for c in tool_calls if c["name"] in _MEASURE_TOOLS} - {"constraints"}
    return measures == {"heat_pump"}


def _non_hp_rights(text: str, ids: list[str]) -> list[str]:
    """Article 4 rights other than Part 14 Class G that a claim lists (by id or by code in the text)."""
    cited = [i for i in ids if i.startswith("PDR:") and i != HP_RIGHT]
    if re.search(r"article\s*4|permitted development|\bPD\b", text, re.I):
        cited += [m.group(0) for m in _RIGHT_CODE_RE.finditer(text)]
    return cited


def _statements(text: str) -> str:
    """The text without its questions, direct ("Is it listed?") or embedded ("... so I can check whether
    it is listed."): what is left states something."""
    sents = [x for x in grounding.SENT_RE.split(text) if x and not x.rstrip().endswith("?")]
    return " ".join(re.sub(r"\b(?:whether|if)\b[^.!?]*", "", x, flags=re.I) for x in sents)


def validate_claims(claims: list[dict], known: set[str], near_ids: frozenset[str] | set[str] = frozenset(),
                    hp_only: bool = False, near_by_home: dict[str, set[str]] | None = None
                    ) -> tuple[list[dict], list[dict], list[str]]:
    """-> (kept, unsupported, stripped ids). Deterministic; see module docstring.
    near_ids: record ids of designations the home is on the boundary of (grounding.near_boundary_ids).
    near_by_home: {uprn: near ids} (grounding.near_boundary_ids_by_home). A "homes" claim is about one
    home, so it is checked against that home's boundary ids only, not those of the other homes.
    hp_only: the question is about heat pumps alone (heat_pump_only); then no claim may list an
    Article 4 right other than Part 14 Class G. In any answer, a verdict claim about heat pumps may not
    either. A constraints claim in a broader answer may ("... removes 3L and does not control heat pumps")."""
    kept, unsupported, stripped = [], [], []
    for c in claims:
        text = grounding.CITE_RE.sub("", str(c.get("text", ""))).strip()
        text = re.sub(r"\s+([.,;:])", r"\1", re.sub(r"\s{2,}", " ", text))
        ids = [str(i).strip().strip("[]") for i in (c.get("ids") or [])]
        good = list(dict.fromkeys(i for i in ids if i in known))
        bad = [i for i in ids if i not in known]
        section = c.get("section")
        claim = {"section": section, "text": text, "ids": good}
        if not text:
            continue
        if section not in SECTIONS:
            unsupported.append({**claim, "ids": ids, "reason": f"unknown section {section!r}"})
            continue
        if section in NO_ID_SECTIONS:
            # a question ("Which home? Is it listed?") states nothing; any other sentence may not
            # mention a constraint
            kinds = [n for n, (pat, _) in grounding.CONSTRAINTS.items() if pat.search(_statements(text))]
            if kinds or any(i.startswith(CONSTRAINT_PREFIXES) for i in good):
                unsupported.append({**claim, "reason": f"a {section} may not state a constraint "
                                                       f"({', '.join(kinds) or 'constraint record cited'})"})
                continue
            stripped += bad
            kept.append(claim)
            continue
        if not good:
            unsupported.append({**claim, "ids": ids, "reason": "no valid id" + (f" (unknown: {bad})" if bad else "")})
            continue
        if section == "homes" and len(homes := claim_uprns(text, good)) != 1:
            unsupported.append({**claim, "reason": f"a homes claim must be about exactly one home "
                                                   f"(names {len(homes)})"})
            continue
        missing = grounding.missing_constraint_kinds(text, good)
        if missing:
            unsupported.append({**claim, "reason": f"mentions {', '.join(missing)} without a matching record id"})
            continue
        hp_claim = hp_only or (section == "verdict" and re.search(r"heat\s*pump", text, re.I))
        if hp_claim and (wrong := _non_hp_rights(text, good)):
            unsupported.append({**claim, "reason": f"lists Article 4 rights that do not cover heat pumps "
                                                   f"({', '.join(dict.fromkeys(wrong))}); only Part 14 Class G does"})
            continue
        claim_near = near_ids
        if section == "homes" and near_by_home is not None:
            claim_near = near_by_home.get(next(iter(claim_uprns(text, good))), set())
        if (near := [i for i in good if i in claim_near]) and not re.search(r"\bboundar", text, re.I):
            unsupported.append({**claim, "reason": f"states {', '.join(near)} as a clean in/out, but the home "
                                                   "is on its boundary (RULE:NEAR-BOUNDARY)"})
            continue
        stripped += bad
        kept.append(claim)
    return kept, unsupported, stripped


def second_line_check(claims: list[dict], known: set[str]) -> list:
    """The sentence-level grounding checker on the rendered answer. Refusal / clarification lines carry
    no ids, so they are checked without their questions ("... so I can check whether it is listed.")."""
    issues = grounding.check(render([c for c in claims if c["section"] not in NO_ID_SECTIONS]), known)
    for c in claims:
        if c["section"] in NO_ID_SECTIONS:
            issues += grounding.check(_statements(c["text"]), known)
    return issues


def _home_key(c: dict) -> int:
    return min((int(u) for u in claim_uprns(c["text"], c["ids"])), default=0)


def render(claims: list[dict]) -> str:
    """Claims grouped by section; street answers ("homes") as one line per home, ordered by UPRN."""
    out = []
    for sec, title in SECTIONS.items():
        cs = [c for c in claims if c["section"] == sec]
        if sec == "homes":
            cs.sort(key=_home_key)
        lines = [f"- {c['text']} " + " ".join(f"[{i}]" for i in c["ids"]) for c in cs]
        lines = [line.rstrip() for line in lines]
        if lines:
            out += [f"**{title}**", *lines, ""]
    out += ["**Caveat**", CAVEAT]
    return "\n".join(out).strip()


def answer(question: str, max_steps: int = 6, final_provider: str | None = None,
           final_cache: bool = False) -> AgentRun:
    """final_provider: pin the final (large-model) call to one OpenRouter provider, e.g. "anthropic".
    final_cache: cache the final call's system prompt. Off by default: on single questions OpenRouter
    routes across providers and the cache was never read (see README, Inference engineering)."""
    run = AgentRun(run_id=uuid.uuid4().hex[:12], question=question)
    # a typed address becomes "UPRN <n>", a certificate number its local alias
    run.question_sent = privacy.alias_certs(privacy.pseudonymize(question))
    run.intent = extract_intent(run.question_sent, run.run_id)
    user = f"{run.question_sent}\n\n(parsed intent: {json.dumps(run.intent)})"

    # Tool loop (small model).
    messages = [{"role": "system", "content": LOOP_SYSTEM}, {"role": "user", "content": user}]
    sent: list[str] = []   # for_llm(output) of each executed call, as the model saw it
    for _ in range(max_steps):
        r = llm.complete("loop", messages, tools=TOOL_SCHEMAS, max_tokens=800, run_id=run.run_id)
        msg = r.message
        messages.append({k: v for k, v in msg.items() if k in ("role", "content", "tool_calls")})
        calls = msg.get("tool_calls") or []
        if not calls:
            break
        for c in calls:
            fn = c.get("function") or {}
            name = str(fn.get("name"))
            if len(run.tool_calls) >= MAX_TOOL_CALLS:
                content = json.dumps({"error": f"tool call limit ({MAX_TOOL_CALLS}) reached; reply DONE"})
            else:
                try:
                    args = parse_tool_args(name, fn.get("arguments"))
                except ToolArgError as e:
                    content = json.dumps({"error": str(e)})
                else:
                    out = _call_tool(name, args)
                    content = privacy.for_llm(out)
                    if len(content) > MAX_TOOL_OUTPUT_CHARS or \
                            sum(map(len, sent)) + len(content) > MAX_TOTAL_OUTPUT_CHARS:
                        # The model never sees this output, so none of its ids count as known.
                        out = {"error": f"tool output too large ({len(content)} characters); ask for fewer homes"}
                        content = json.dumps(out)
                    run.tool_calls.append({"name": name, "args": args})
                    run.tool_outputs.append(out)
                    sent.append(content)
            messages.append({"role": "tool", "tool_call_id": c.get("id"), "content": content})

    # Final answer (large model): question + trimmed tool evidence -> structured claims (JSON schema).
    evidence = "\n".join(f"{tc['name']}({json.dumps(tc['args'])}) -> {content}"
                         for tc, content in zip(run.tool_calls, sent))
    r = llm.complete("answer", [{"role": "system", "content": ANSWER_SYSTEM},
                                {"role": "user", "content": f"{user}\n\nTool results:\n{evidence or '(none)'}"}],
                     response_format=CLAIMS_FORMAT, max_tokens=4000, run_id=run.run_id,
                     prompt_cache="system" if final_cache else False, provider_pin=final_provider)
    try:
        text = (r.message.get("content") or "").strip().removeprefix("```json").removesuffix("```").strip()
        claims = _unalias_claims(json.loads(text).get("claims") or [])
    except (json.JSONDecodeError, AttributeError, TypeError):
        claims = []  # unparseable answer: nothing is shown
    known = grounding.known_ids_from(run.tool_outputs)
    run.claims, run.unsupported, run.stripped_ids = validate_claims(
        claims, known, grounding.near_boundary_ids(run.tool_outputs),
        hp_only=heat_pump_only(run.intent, run.tool_calls),
        near_by_home=grounding.near_boundary_ids_by_home(run.tool_outputs))
    run.answer = render(run.claims)
    run.grounding_issues = [i.__dict__ for i in second_line_check(run.claims, known)]
    run.usage = llm.usage_summary(run.run_id)
    return run


def run_area(street: str, question_template: str = "What retrofit options and planning constraints apply to {home}?",
             max_workers: int = 6, limit: int | None = None, final_provider: str | None = None,
             final_cache: bool = False) -> list[AgentRun | Exception]:
    """Answer the same question for every home on a street, in parallel (homes referred to by UPRN).

    With final_cache, the first home runs alone so its final call writes the cached system prompt
    before the parallel calls try to read it (pin final_provider too, or reads land elsewhere)."""
    homes = search_homes(street=street, limit=limit or 500)["result"]["homes"]
    qs = [question_template.format(home=f"UPRN {h['uprn']}") for h in homes]

    def one(q):
        return answer(q, final_provider=final_provider, final_cache=final_cache)
    if final_cache and qs:
        first = llm.map_parallel(one, qs[:1], max_workers=1)
        return first + llm.map_parallel(one, qs[1:], max_workers=max_workers)
    return llm.map_parallel(one, qs, max_workers=max_workers)
