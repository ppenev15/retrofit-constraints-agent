"""Owner rule: no EPC address or postcode ever leaves this machine in an LLM request.

These tests fail if any outgoing LLM request (as handed to the provider) contains an EPC address or
postcode. A recording fake provider stands in for OpenRouter: no network, no LLM calls.
Real addresses are read from the local DB at run time and never written into this file.
"""
import json

import psycopg
import pytest

from retrofit_agent import agent, llm, privacy, tools
from retrofit_agent.config import DATABASE_URL

EXAMPLES = [100120810558, 100120816370, 100120841598]  # Jericho, Osney FZ3, listed Walton St


class Recorder:
    name = "fake"

    def __init__(self, uprns):
        self.requests: list[dict] = []
        self.uprns = uprns

    def chat(self, model, messages, tools, temperature, max_tokens, **kw):
        self.requests.append({"model": model, "messages": json.loads(json.dumps(messages)), "tools": tools})
        if kw.get("response_format"):
            u = self.uprns[0]
            claims = {"claims": [{"section": "verdict", "text": f"Checked UPRN {u}.", "ids": [f"UPRN:{u}"]}]}
            msg = {"role": "assistant", "content": json.dumps(claims)}
        elif not tools:
            msg = {"role": "assistant", "content": '{"uprn": null, "street": null, "measures": []}'}
        elif not any(m["role"] == "tool" for m in messages):
            calls = [{"id": f"c{i}", "type": "function",
                      "function": {"name": name, "arguments": json.dumps(args)}}
                     for i, (name, args) in enumerate(
                         [(n, {"uprn": u}) for u in self.uprns for n in tools_for_llm()]
                         + [("search_homes", {"street": s}) for s in ("Walton Street", "Bridge Street",
                                                                     "Canal Street")])]
            msg = {"role": "assistant", "content": None, "tool_calls": calls}
        else:
            msg = {"role": "assistant", "content": "DONE"}
        return {"choices": [{"message": msg}], "usage": {"prompt_tokens": 1, "completion_tokens": 1, "cost": 0}}


def tools_for_llm():
    return ["get_home_profile", "get_planning_constraints", "assess_heat_pump", "assess_solar_pv",
            "assess_wall_insulation"]


@pytest.fixture
def fake(monkeypatch, tmp_path):
    monkeypatch.setattr(llm, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(llm, "USAGE_LOG", tmp_path / "usage.jsonl")

    def install(uprns):
        rec = Recorder(uprns)
        monkeypatch.setattr(llm, "provider", lambda: rec)
        return rec
    return install


def home(uprn):
    with psycopg.connect(DATABASE_URL) as c:
        return c.execute("SELECT address, postcode FROM src.home WHERE uprn = %s", (uprn,)).fetchone()


def test_detector_sees_raw_tool_output():
    """Sanity: unfiltered tool output DOES contain the address, so the checks below mean something."""
    raw = tools.get_home_profile(EXAMPLES[2])
    assert privacy.find_leaks(json.dumps(raw, default=str))
    assert not privacy.find_leaks(privacy.for_llm(raw))


def test_guard_blocks_address_and_postcode(fake):
    rec = fake(EXAMPLES)
    address, postcode = home(EXAMPLES[2])
    for text in (f"Is {address} listed?", f"homes near {postcode.lower().replace(' ', '')}?"):
        with pytest.raises(llm.PrivacyViolation):
            llm.complete("answer", [{"role": "user", "content": text}])
    with pytest.raises(llm.PrivacyViolation):  # hidden inside a tool message's JSON
        llm.complete("answer", [{"role": "tool", "tool_call_id": "x",
                                 "content": json.dumps({"result": {"a": address.upper()}})}])
    assert rec.requests == []  # nothing reached the provider


def test_agent_run_sends_no_epc_address_or_postcode(fake):
    rec = fake(EXAMPLES)
    address, postcode = home(EXAMPLES[2])
    run = agent.answer(f"What retrofit options suit {address}, Oxford {postcode}?")
    assert len(rec.requests) >= 3 and run.tool_outputs
    assert f"UPRN {EXAMPLES[2]}" in run.question_sent
    for req in rec.requests:
        assert not privacy.find_leaks(req), "EPC address/postcode in an outgoing LLM request"
    sent = json.dumps(rec.requests)
    for key in ('"address"', '"postcode"'):
        assert key not in sent


def test_tool_output_for_llm_is_clean_for_many_homes():
    """Every tool except PVGIS-backed solar, for a deterministic sample of 40 homes incl. named blocks."""
    with psycopg.connect(DATABASE_URL) as c:
        uprns = [r[0] for r in c.execute(
            "(SELECT uprn FROM src.home ORDER BY md5(uprn::text) LIMIT 25) UNION "
            "(SELECT uprn FROM src.home WHERE address !~ ('\\d+[A-Za-z]?,?\\s+' || initcap(street) || '$') "
            " AND upper(address) !~ ('\\d+[A-Z]?,?\\s+' || street || '$') ORDER BY md5(uprn::text) LIMIT 15)")]
    assert len(uprns) >= 30
    for u in uprns:
        for name in ("get_home_profile", "get_planning_constraints", "assess_heat_pump", "assess_wall_insulation"):
            assert not privacy.find_leaks(privacy.for_llm(tools.TOOLS[name](uprn=u))), (name, u)


def test_named_block_addresses_are_covered():
    """Homes with no house number right before the study street (e.g. '3 X Court, Walton Street')."""
    ids = privacy.identifiers()
    missed = [u for u, a, _, pc in ids.homes
              if not privacy.find_leaks(a, ids) or (pc and not privacy.find_leaks(pc, ids))]
    assert not missed, f"addresses/postcodes not detectable for UPRNs {missed[:10]}"  # UPRNs only in output
