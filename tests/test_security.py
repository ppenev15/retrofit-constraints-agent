"""Fixes from docs/security-review.md (2026-12-04). No LLM calls: fake providers only.

- EPC certificate numbers never go to the LLM (local aliases, mapped back in code); the pre-send check
  refuses real certificate numbers.
- A billed LLM response without usage.cost is an error and stops later calls (never counted as $0).
- Tool arguments are checked against TOOL_SCHEMAS; tool calls and tool output size are capped.
- Web: security headers, same-origin only for /api and /tiles, image-only tile proxy, generic errors.
- The app's DB role is read-only and not a superuser.

Real certificate numbers and addresses are read from the local DB at run time and never written into
this file; assertions report counts, not values.
"""
import json

import psycopg
import pytest
from fastapi.testclient import TestClient

from retrofit_agent import agent, llm, privacy, tools
from retrofit_agent.config import ADMIN_DATABASE_URL, DATABASE_URL
from retrofit_agent.web import app as web

try:
    with psycopg.connect(DATABASE_URL, connect_timeout=2) as _c:
        _c.execute("SELECT 1 FROM src.home LIMIT 1")
    DB = True
except psycopg.OperationalError:
    DB = False
needs_db = pytest.mark.skipif(not DB, reason="PostGIS not reachable / not loaded")

JERICHO = 100120810558
BASE = "http://127.0.0.1:8765"
UI = {"X-Retrofit-UI": "1"}


def real_cert(uprn=JERICHO) -> str:
    with psycopg.connect(DATABASE_URL) as c:
        return c.execute("SELECT certificate_number FROM src.home WHERE uprn = %s", (uprn,)).fetchone()[0]


@pytest.fixture
def isolated_llm(monkeypatch, tmp_path):
    monkeypatch.setattr(llm, "_budget", {"limit": None, "spent": 0.0})
    monkeypatch.setattr(llm, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(llm, "USAGE_LOG", tmp_path / "usage.jsonl")

    def install(provider):
        monkeypatch.setattr(llm, "provider", lambda: provider)
        return provider
    return install


# --------------------------------------------------------------------------- certificate aliases

@needs_db
def test_tool_output_for_llm_has_aliases_not_certificate_numbers():
    cert = real_cert()
    raw = json.dumps(tools.get_home_profile(JERICHO), default=str)
    assert cert in raw                                   # sanity: the raw output has it
    sent = privacy.for_llm(tools.get_home_profile(JERICHO))
    assert cert not in sent and cert.replace("-", "") not in sent
    alias = privacy.cert_alias(cert)
    assert f"EPC:{alias}" in sent and alias.startswith("local-") and len(alias) == len("local-") + 16
    assert privacy.cert_alias(cert) == alias             # stable (LLM result cache keys stay valid)
    assert privacy.unalias(f"EPC:{alias}") == f"EPC:{cert}"
    assert privacy.unalias("EPC:local-0000000000000000") == "EPC:local-0000000000000000"   # unknown stays
    assert not privacy.find_leaks(sent)


@needs_db
@pytest.mark.parametrize("form", ["dashes", "no_dashes", "spaces", "in_json"])
def test_pre_send_check_refuses_certificate_numbers(isolated_llm, form):
    cert = real_cert()
    text = {"dashes": f"certificate {cert}", "no_dashes": f"cert {cert.replace('-', '')}",
            "spaces": f"cert {cert.replace('-', ' ')}", "in_json": json.dumps({"ids": [f"EPC:{cert}"]})}[form]
    isolated_llm(type("P", (), {"chat": lambda *a, **k: pytest.fail("sent")})())
    with pytest.raises(llm.PrivacyViolation) as e:
        llm.complete("answer", [{"role": "user", "content": text}])
    assert cert not in str(e.value) and "certificate" in str(e.value)


@needs_db
def test_agent_sends_aliases_and_maps_claims_back(isolated_llm):
    cert = real_cert()
    alias = privacy.cert_alias(cert)

    class Fake:
        requests: list = []

        def chat(self, model, messages, tools_, temperature, max_tokens, **kw):
            self.requests.append(json.loads(json.dumps(messages)))
            if kw.get("response_format"):
                content = json.dumps({"claims": [{"section": "verdict", "text": "The certificate was read.",
                                                  "ids": [f"EPC:{alias}", f"UPRN:{JERICHO}"]}]})
                msg = {"role": "assistant", "content": content}
            elif not tools_:
                msg = {"role": "assistant", "content": "{}"}
            elif not any(m["role"] == "tool" for m in messages):
                msg = {"role": "assistant", "content": None, "tool_calls": [
                    {"id": "c0", "type": "function",
                     "function": {"name": "get_home_profile", "arguments": json.dumps({"uprn": JERICHO})}}]}
            else:
                msg = {"role": "assistant", "content": "DONE"}
            return {"choices": [{"message": msg}], "usage": {"prompt_tokens": 1, "completion_tokens": 1, "cost": 0}}
    f = isolated_llm(Fake())
    run = agent.answer(f"What is the EPC of UPRN {JERICHO} (certificate {cert})?")
    sent = json.dumps(f.requests)
    assert cert not in sent and cert.replace("-", "") not in sent and alias in sent
    assert cert not in run.question_sent
    assert run.claims and run.claims[0]["ids"] == [f"EPC:{cert}", f"UPRN:{JERICHO}"]   # local display
    assert not run.unsupported


# --------------------------------------------------------------------------- missing cost

def test_missing_cost_is_an_error_and_stops_later_calls(isolated_llm):
    class NoCost:
        calls = 0

        def chat(self, *a, **k):
            self.calls += 1
            return {"choices": [{"message": {"role": "assistant", "content": "ok"}}],
                    "usage": {"prompt_tokens": 5, "completion_tokens": 1}}
    p = isolated_llm(NoCost())
    with pytest.raises(llm.CostUnknown):
        llm.complete("extract", [{"role": "user", "content": "hi"}], use_cache=False)
    assert p.calls == 1 and not list((llm.CACHE_DIR / "llm").glob("*.json"))   # not cached
    row = json.loads(llm.USAGE_LOG.read_text().splitlines()[-1])
    assert row["cost_usd"] is None and row["cost_unknown"]
    with pytest.raises(llm.BudgetExceeded):             # CostUnknown is a BudgetExceeded
        llm.complete("extract", [{"role": "user", "content": "again"}], use_cache=False)
    assert p.calls == 1                                  # refused before sending


def test_zero_cost_is_fine(isolated_llm):
    isolated_llm(type("P", (), {"chat": lambda *a, **k: {
        "choices": [{"message": {"role": "assistant", "content": "ok"}}],
        "usage": {"prompt_tokens": 1, "completion_tokens": 1, "cost": 0}}})())
    assert llm.complete("extract", [{"role": "user", "content": "hi"}], use_cache=False).cost_usd == 0


# --------------------------------------------------------------------------- tool arguments and caps

@pytest.mark.parametrize("name,raw,msg", [
    ("drop_tables", "{}", "unknown tool"),
    ("get_home_profile", "{not json", "not valid JSON"),
    ("get_home_profile", "[1]", "JSON object"),
    ("get_home_profile", "{}", "missing"),
    ("get_home_profile", '{"uprn": "100120810558"}', "integer"),
    ("get_home_profile", '{"uprn": true}', "integer"),
    ("get_home_profile", '{"uprn": 1, "sql": "x"}', "unknown argument"),
    ("search_homes", '{"street": "Walton Street", "query": "7 Example"}', "unknown argument"),
    ("search_homes", '{"street": "Walton Street", "limit": 500}', "between 1 and 50"),
    ("search_homes", '{"street": ""}', "non-empty string"),
    ("search_homes", json.dumps({"street": "x" * 101}), "at most 100"),
    ("homes_with_constraint", '{"street": "Walton Street"}', "missing"),
    ("homes_with_constraint", '{"street": "Walton Street", "constraint": "tpo"}', "must be one of"),
])
def test_tool_arguments_checked_against_schema(name, raw, msg):
    with pytest.raises(agent.ToolArgError) as e:
        agent.parse_tool_args(name, raw)
    assert msg in str(e.value)


def test_valid_tool_arguments_pass():
    assert agent.parse_tool_args("get_home_profile", '{"uprn": 100120810558}') == {"uprn": 100120810558}
    assert agent.parse_tool_args("search_homes", {"street": "Walton Street", "limit": 50})["limit"] == 50
    assert agent.parse_tool_args("homes_with_constraint", {"street": "Walton Street", "constraint": "flood_zone"})
    with pytest.raises(agent.ToolArgError):
        agent.parse_tool_args("search_homes", None)     # no arguments: street is required


def _loop_fake(calls_per_step):
    class Fake:
        def __init__(self):
            self.requests = []

        def chat(self, model, messages, tools_, temperature, max_tokens, **kw):
            self.requests.append(messages)
            if kw.get("response_format"):
                msg = {"role": "assistant", "content": '{"claims": []}'}
            elif not tools_:
                msg = {"role": "assistant", "content": "{}"}
            elif not any(m["role"] == "tool" for m in messages):
                msg = {"role": "assistant", "content": None, "tool_calls": calls_per_step}
            else:
                msg = {"role": "assistant", "content": "DONE"}
            return {"choices": [{"message": msg}], "usage": {"prompt_tokens": 1, "completion_tokens": 1, "cost": 0}}
    return Fake()


def test_tool_call_cap_and_bad_arguments_go_back_to_the_model(isolated_llm, monkeypatch):
    executed = []
    monkeypatch.setitem(agent.TOOLS, "get_planning_constraints",
                        lambda uprn: executed.append(uprn) or {"result": {}, "facts": [], "citations": {}})
    calls = [{"id": f"c{i}", "type": "function",
              "function": {"name": "get_planning_constraints", "arguments": json.dumps({"uprn": i + 1})}}
             for i in range(agent.MAX_TOOL_CALLS + 5)]
    calls += [{"id": "bad", "type": "function", "function": {"name": "get_planning_constraints",
                                                             "arguments": "{oops"}}]
    f = isolated_llm(_loop_fake(calls))
    run = agent.answer("Which constraints apply to UPRN 1?")       # no exception on malformed JSON
    assert len(executed) == len(run.tool_calls) == agent.MAX_TOOL_CALLS
    tool_msgs = [m for m in f.requests[2] if m["role"] == "tool"]
    assert len(tool_msgs) == len(calls)                             # every call id gets an answer
    assert sum("tool call limit" in m["content"] for m in tool_msgs) == 6


def test_oversized_tool_output_is_withheld(isolated_llm, monkeypatch):
    monkeypatch.setattr(agent, "MAX_TOOL_OUTPUT_CHARS", 200)
    big = {"result": {"x": "y" * 500}, "facts": [{"claim": "big", "cite": ["CA:1"]}], "citations": {"CA:1": {}}}
    monkeypatch.setitem(agent.TOOLS, "get_planning_constraints", lambda uprn: big)
    f = isolated_llm(_loop_fake([{"id": "c0", "type": "function", "function": {
        "name": "get_planning_constraints", "arguments": '{"uprn": 1}'}}]))
    run = agent.answer("Which constraints apply to UPRN 1?")
    assert "too large" in run.tool_outputs[0]["error"]
    assert "y" * 500 not in json.dumps(f.requests)
    assert "CA:1" not in agent.grounding.known_ids_from(run.tool_outputs)   # never seen, never citable


def test_total_tool_output_cap(isolated_llm, monkeypatch):
    monkeypatch.setattr(agent, "MAX_TOTAL_OUTPUT_CHARS", 1000)
    out = {"result": {"x": "y" * 300}, "facts": [], "citations": {}}
    monkeypatch.setitem(agent.TOOLS, "get_planning_constraints", lambda uprn: out)
    calls = [{"id": f"c{i}", "type": "function", "function": {
        "name": "get_planning_constraints", "arguments": json.dumps({"uprn": i + 1})}} for i in range(6)]
    isolated_llm(_loop_fake(calls))
    run = agent.answer("Which constraints apply to UPRN 1?")
    assert sum("error" in o for o in run.tool_outputs) >= 3


def test_tool_schemas_are_closed():
    for t in tools.TOOL_SCHEMAS:
        assert t["function"]["parameters"].get("additionalProperties") is False, t["function"]["name"]
    limit = next(t for t in tools.TOOL_SCHEMAS if t["function"]["name"] == "search_homes")
    assert limit["function"]["parameters"]["properties"]["limit"]["maximum"] == 50


# --------------------------------------------------------------------------- web

class FakeHTTP:
    def __init__(self, ctype="image/png", body=b"\x89PNG fake"):
        self.ctype, self.body, self.calls = ctype, body, []

    def get(self, url, params=None, headers=None):
        self.calls.append(url)
        return type("R", (), {"status_code": 200, "content": self.body, "headers": {"content-type": self.ctype}})()


@pytest.fixture
def make_client(monkeypatch, tmp_path):
    monkeypatch.setattr(llm, "_budget", {"limit": None, "spent": 0.0})
    monkeypatch.setattr(llm, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(llm, "USAGE_LOG", tmp_path / "usage.jsonl")

    def make(**kw):
        kw.setdefault("precompute_verdicts", False)
        kw.setdefault("llm_enabled", False)
        kw.setdefault("os_api_key", "fake-os-key-for-tests")
        c = TestClient(web.create_app(web.Settings(**kw)), base_url=BASE, raise_server_exceptions=False)
        c.app.state.http = FakeHTTP()
        return c
    return make


OX16 = "16/32536/21719"


@needs_db
@pytest.mark.parametrize("path", ["/", "/static/app.js", "/api/config", "/api/nope", f"/tiles/os/light/{OX16}.png"])
def test_security_headers_everywhere(make_client, path):
    r = make_client().get(path)
    assert r.headers["x-frame-options"] == "DENY"
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["referrer-policy"] == "no-referrer"
    csp = r.headers["content-security-policy"]
    assert "frame-ancestors 'none'" in csp and "object-src 'none'" in csp and "'unsafe-inline'" not in csp
    assert "'unsafe-eval'" not in csp and "script-src 'self' https://unpkg.com/maplibre-gl@5.24.1/dist/" in csp


@needs_db
def test_csp_allows_what_the_page_loads(make_client):
    c = make_client()
    html = c.get("/").text
    csp = c.get("/").headers["content-security-policy"]
    assert "https://unpkg.com/maplibre-gl@5.24.1/dist/maplibre-gl.js" in html and web.MAPLIBRE in csp
    assert "<style" not in html and " style=" not in html and "<script>" not in html   # no inline code/styles
    js = c.get("/static/app.js").text
    assert "innerHTML" not in js and "e.style.cssText" in js


@needs_db
@pytest.mark.parametrize("headers,ok", [
    ({}, True),                                            # non-browser client (tests, curl)
    ({"sec-fetch-site": "same-origin"}, True),
    ({"sec-fetch-site": "cross-site"}, False),             # <img> on another web page
    ({"sec-fetch-site": "same-site"}, False),
    ({"sec-fetch-site": "none"}, False),                   # tiles: only the page's own requests
    ({"referer": "https://evil.example/page"}, False),      # old browser without Sec-Fetch-Site
    ({"referer": f"{BASE}/"}, True),
])
def test_tiles_only_for_same_origin_requests(make_client, headers, ok):
    c = make_client()
    r = c.get(f"/tiles/os/light/{OX16}.png", headers=headers)
    assert (r.status_code == 200) is ok and (len(c.app.state.http.calls) == 1) is ok


@needs_db
@pytest.mark.parametrize("site,ok", [("same-origin", True), ("none", True), ("cross-site", False), ("same-site", False)])
def test_api_refuses_cross_site(make_client, site, ok):
    assert (make_client().get(f"/api/home/{JERICHO}", headers={"sec-fetch-site": site}).status_code == 200) is ok


@needs_db
def test_page_itself_can_be_opened_from_a_link(make_client):
    assert make_client().get("/", headers={"sec-fetch-site": "cross-site"}).status_code == 200


@needs_db
@pytest.mark.parametrize("ctype,ok", [("image/png", True), ("image/jpeg", True), ("IMAGE/PNG; charset=x", True),
                                      ("text/html", False), ("application/javascript", False),
                                      ("image/svg+xml", False), ("", False)])
def test_tile_proxy_serves_images_only(make_client, ctype, ok):
    c = make_client()
    c.app.state.http = FakeHTTP(ctype=ctype, body=b"<script>alert(1)</script>")
    r = c.get(f"/tiles/os/light/{OX16}.png")
    assert (r.status_code == 200) is ok
    if ok:
        assert r.headers["content-type"] in ("image/png", "image/jpeg")
    else:
        assert r.status_code == 502 and b"<script>" not in r.content


@needs_db
def test_unhandled_errors_are_generic(make_client, monkeypatch, caplog):
    def boom(uprn):
        raise RuntimeError("secret detail /home/someone/path password=x")
    monkeypatch.setattr(web.tools, "get_planning_constraints", boom)
    r = make_client().get(f"/api/home/{JERICHO}")
    assert r.status_code == 500 and r.json() == {"detail": "internal error; see the server log"}
    assert "secret detail" in caplog.text                  # in the server log only
    assert r.headers["x-frame-options"] == "DENY"


@needs_db
def test_verdict_errors_are_generic(make_client, monkeypatch):
    monkeypatch.setattr(web, "MEASURES", {"solar_pv": lambda u: (_ for _ in ()).throw(RuntimeError("psycopg host=x"))})
    c = make_client()
    v = c.app.state.verdicts
    v._compute()
    assert v.status == "error" and v.error == "verdicts failed; see the server log"


@needs_db
def test_privacy_violation_message_is_generic(make_client, monkeypatch):
    def refuse(q, **kw):
        raise llm.PrivacyViolation("1 EPC address/postcode/certificate-number match(es)")
    monkeypatch.setattr(web.agent, "answer", refuse)
    c = make_client(llm_enabled=True, budget_usd=0.1, min_interval_s=0)
    r = c.post("/api/ask", json={"uprn": JERICHO}, headers=UI)
    assert r.status_code == 500 and r.json()["detail"] == "refused by the privacy guard; nothing was sent"


# --------------------------------------------------------------------------- DB roles

@needs_db
def test_app_role_is_read_only_and_not_superuser():
    from psycopg.conninfo import conninfo_to_dict
    assert conninfo_to_dict(DATABASE_URL)["user"] != conninfo_to_dict(ADMIN_DATABASE_URL)["user"]
    with psycopg.connect(DATABASE_URL, autocommit=True) as c:
        r = c.execute("SELECT rolsuper, rolcreatedb, rolcreaterole FROM pg_roles WHERE rolname = current_user").fetchone()
        assert r == (False, False, False)
        assert c.execute("SHOW default_transaction_read_only").fetchone()[0] == "on"
        c.execute("SET default_transaction_read_only = off")   # even then: privileges refuse writes
        for q in ("INSERT INTO src.dataset VALUES ('x','x','x','2026-01-01','x',0)", "DELETE FROM src.os_uprn",
                  "CREATE TABLE src.x (i int)", "CREATE TABLE public.x (i int)",
                  "REFRESH MATERIALIZED VIEW src.home", "COPY src.home TO PROGRAM 'true'"):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                c.execute(q)
