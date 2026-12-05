"""Structured claims: validation, rendering, and the second-line checker. No LLM."""
from retrofit_agent import grounding, llm
from retrofit_agent.agent import heat_pump_only, render, validate_claims

KNOWN = {"CA:1", "A4:2", "NHLE:3", "EPC:9", "RULE:LBC", "DS:flood-zone@2026-12-01", "UPRN:5"}


def test_valid_claim_kept_and_rendered():
    kept, unsup, stripped = validate_claims(
        [{"section": "constraints", "text": "The home is in a conservation area.", "ids": ["CA:1"]}], KNOWN)
    assert kept == [{"section": "constraints", "text": "The home is in a conservation area.", "ids": ["CA:1"]}]
    assert not unsup and not stripped
    text = render(kept)
    assert text.startswith("**Constraints**\n- The home is in a conservation area. [CA:1]\n\n**Caveat**\n")
    assert grounding.check(text, KNOWN) == []


def test_claim_without_valid_id_is_unsupported():
    kept, unsup, _ = validate_claims([
        {"section": "verdict", "text": "A heat pump is suitable.", "ids": []},
        {"section": "verdict", "text": "Solar is fine.", "ids": ["PVGIS:made-up"]},
    ], KNOWN)
    assert kept == [] and [u["reason"].split(" (")[0] for u in unsup] == ["no valid id", "no valid id"]


def test_invalid_ids_stripped_from_otherwise_valid_claim():
    kept, unsup, stripped = validate_claims(
        [{"section": "verdict", "text": "Walls are solid brick.", "ids": ["EPC:9", "EPC:404"]}], KNOWN)
    assert kept[0]["ids"] == ["EPC:9"] and stripped == ["EPC:404"] and not unsup


def test_constraint_needs_matching_kind():
    kept, unsup, _ = validate_claims([
        {"section": "constraints", "text": "An Article 4 direction covers the home.", "ids": ["CA:1"]},
        {"section": "constraints", "text": "It is not in a flood zone.", "ids": ["DS:flood-zone@2026-12-01"]},
        {"section": "verdict", "text": "Listed building consent is needed. [NHLE:3]", "ids": ["NHLE:3", "RULE:LBC"]},
    ], KNOWN)
    assert [u["reason"] for u in unsup] == ["mentions article_4 without a matching record id"]
    assert [k["text"] for k in kept] == ["It is not in a flood zone.", "Listed building consent is needed."]


def test_cache_breakpoints_mark_system_and_last_text_message():
    msgs = [{"role": "system", "content": "sys"}, {"role": "user", "content": "q"},
            {"role": "assistant", "content": None, "tool_calls": [{"id": "a"}]},
            {"role": "tool", "tool_call_id": "a", "content": "{}"}]
    out = llm._cache_breakpoints(msgs)
    marked = [i for i, m in enumerate(out) if isinstance(m["content"], list)]
    assert marked == [0, 3] and out[0]["content"][0]["cache_control"] == {"type": "ephemeral"}
    assert msgs[0]["content"] == "sys"  # input not mutated


def test_cache_breakpoints_system_only():
    msgs = [{"role": "system", "content": "sys"}, {"role": "user", "content": "q"}]
    out = llm._cache_breakpoints(msgs, last=False)
    assert isinstance(out[0]["content"], list) and out[1]["content"] == "q"


def test_fixed_caveat_and_no_caveats_section():
    from retrofit_agent.agent import CAVEAT, CLAIMS_FORMAT
    sections = CLAIMS_FORMAT["json_schema"]["schema"]["properties"]["claims"]["items"]["properties"]["section"]
    assert sections["enum"] == ["verdict", "constraints"]
    kept, unsup, _ = validate_claims(
        [{"section": "caveats", "text": "Confirm with the council.", "ids": ["RULE:LBC"]}], KNOWN)
    assert not kept and unsup[0]["reason"] == "unknown section 'caveats'"
    assert render([]).endswith(CAVEAT)
    assert CAVEAT == ("These are rule summaries, not legal advice. "
                      "Confirm with the local planning authority before starting work.")
    assert grounding.check(render([]), KNOWN) == []


def test_provider_pin_and_budget(monkeypatch, tmp_path):
    sent = {}

    class FakeHTTP:
        def post(self, url, json):
            sent.update(json)
            import httpx
            body = {"choices": [{"message": {"role": "assistant", "content": "{}"}}],
                    "usage": {"prompt_tokens": 1, "completion_tokens": 1, "cost": 0.3}}
            return httpx.Response(200, json=body, request=httpx.Request("POST", url))
    p = llm.OpenRouter.__new__(llm.OpenRouter)
    p._http = FakeHTTP()
    monkeypatch.setattr(llm, "provider", lambda: p)
    monkeypatch.setattr(llm, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(llm, "USAGE_LOG", tmp_path / "u.jsonl")
    llm.set_budget(0.5)
    try:
        llm.complete("answer", [{"role": "system", "content": "s"}, {"role": "user", "content": "q1"}],
                     provider_pin="anthropic", prompt_cache=False)
        assert sent["provider"] == {"order": ["anthropic"], "allow_fallbacks": False}
        assert sent["messages"][0]["content"] == "s"  # prompt_cache=False: no breakpoints
        llm.complete("answer", [{"role": "user", "content": "q2"}])  # spent 0.6 >= 0.5 after this
        import pytest
        with pytest.raises(llm.BudgetExceeded):
            llm.complete("answer", [{"role": "user", "content": "q3"}])
    finally:
        llm.set_budget(None)


def test_near_boundary_record_must_be_stated_as_boundary():
    """RULE:NEAR-BOUNDARY: a claim citing a designation the home is on the edge of must say so."""
    known = KNOWN | {"FZ:7", "RULE:NEAR-BOUNDARY"}
    kept, unsup, _ = validate_claims([
        {"section": "constraints", "text": "The home is in Flood Zone 2.", "ids": ["FZ:7", "UPRN:5"]},
        {"section": "constraints", "text": "The home is not in a conservation area.", "ids": ["CA:1"]},
        {"section": "constraints", "text": "The home is on the boundary of Flood Zone 2, 1.0 m from its edge; check.",
         "ids": ["FZ:7", "RULE:NEAR-BOUNDARY"]},
        {"section": "constraints", "text": "The home is in a conservation area.", "ids": ["CA:1"]},
    ], known, near_ids={"FZ:7"})
    assert len(kept) == 3     # CA:1 is not near; the FZ:7 claim that says "boundary" is kept
    assert [u["text"] for u in unsup] == ["The home is in Flood Zone 2."]
    assert "RULE:NEAR-BOUNDARY" in unsup[0]["reason"]


HP_KNOWN = KNOWN | {"PDR:1A", "PDR:14G", "RULE:ART4-SCOPE"}


def test_heat_pump_answer_lists_no_article_4_right_but_14g():
    claims = [
        {"section": "constraints", "text": "The home is covered by an Article 4 direction.", "ids": ["A4:2"]},
        {"section": "constraints", "text": "The Article 4 direction removes Class 1A alterations.",
         "ids": ["A4:2", "PDR:1A"]},
        {"section": "constraints", "text": "An Article 4 direction removes rights 1A and 1C.", "ids": ["A4:2"]},
        {"section": "verdict", "text": "An Article 4 direction removes Class 14G, so a heat pump needs "
                                       "planning permission.", "ids": ["A4:2", "PDR:14G"]},
    ]
    kept, unsup, _ = validate_claims(claims, HP_KNOWN, hp_only=True)
    assert [k["ids"] for k in kept] == [["A4:2"], ["A4:2", "PDR:14G"]]
    assert all("only Part 14 Class G" in u["reason"] for u in unsup) and len(unsup) == 2
    # a broader question may list other rights, except in a sentence about heat pumps
    hmo = {"section": "constraints", "ids": ["A4:2", "PDR:3L", "RULE:ART4-SCOPE"],
           "text": "The HMO Article 4 direction removes Class 3L rights and does not control heat pumps."}
    kept, unsup, _ = validate_claims(claims + [hmo,
        {"section": "verdict", "text": "A heat pump is limited because Article 4 removes 1A.", "ids": ["A4:2"]}],
        HP_KNOWN | {"PDR:3L"}, hp_only=False)
    assert len(kept) == 5 and kept[-1]["text"].startswith("The HMO") and \
        [u["text"][:12] for u in unsup] == ["A heat pump "]


def test_heat_pump_only_from_intent_or_tools():
    assert heat_pump_only({"measures": ["heat_pump"]}, [])
    assert not heat_pump_only({"measures": ["heat_pump", "constraints"]}, [])
    calls = [{"name": "get_planning_constraints"}, {"name": "assess_heat_pump"}]
    assert heat_pump_only({}, calls) and heat_pump_only({"measures": ["bogus"]}, calls)
    assert not heat_pump_only({}, calls + [{"name": "assess_solar_pv"}])
