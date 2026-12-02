"""Structured claims: validation, rendering, and the second-line checker. No LLM."""
from retrofit_agent import grounding, llm
from retrofit_agent.agent import render, validate_claims

KNOWN = {"CA:1", "A4:2", "NHLE:3", "EPC:9", "RULE:LBC", "DS:flood-zone@2026-12-01", "UPRN:5"}


def test_valid_claim_kept_and_rendered():
    kept, unsup, stripped = validate_claims(
        [{"section": "constraints", "text": "The home is in a conservation area.", "ids": ["CA:1"]}], KNOWN)
    assert kept == [{"section": "constraints", "text": "The home is in a conservation area.", "ids": ["CA:1"]}]
    assert not unsup and not stripped
    text = render(kept)
    assert text == "**Constraints**\n- The home is in a conservation area. [CA:1]"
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
