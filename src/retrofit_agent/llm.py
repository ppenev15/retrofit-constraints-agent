"""The only module that talks to an LLM provider. Swap providers by adding a Provider class.

Features: model routing (small model for extraction and the tool loop, large for the final answer),
on-disk result cache, prompt caching (Anthropic models on OpenRouter), parallel requests, and token +
cost logging to logs/llm_usage.jsonl. Cost is OpenRouter's own per-request `usage.cost` (what the
request was billed), never computed from a local price table; the generation id is logged so each row
can be checked against GET /api/v1/generation.

Privacy guard: every request is scanned with privacy.find_leaks before it is sent; a request that
contains an EPC address, postcode or real certificate number raises PrivacyViolation and nothing is sent.

Spend: a billed response without `usage.cost` raises CostUnknown and stops every later billed call in
the process (it is never counted as $0).

Hard safety switch: no network call is made unless OPENROUTER_API_KEY is set AND
RETROFIT_ALLOW_LLM is not "0". With no key every call raises LLMUnavailable.
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, Protocol

import httpx

from retrofit_agent.config import CACHE_DIR, ROOT, secret

# Model routing. Ids are OpenRouter slugs; check them against https://openrouter.ai/models
# before the first real run and override via env without touching code.
_SMALL = os.environ.get("RETROFIT_MODEL_SMALL", "anthropic/claude-haiku-5.5")
_LARGE = os.environ.get("RETROFIT_MODEL_LARGE", "anthropic/claude-sonnet-5.5")
MODELS = {
    "extract": _SMALL,
    "loop": os.environ.get("RETROFIT_MODEL_LOOP", _SMALL),   # tool selection
    "answer": _LARGE,                                         # final structured answer
}
USAGE_LOG = ROOT / "logs" / "llm_usage.jsonl"


class LLMUnavailable(RuntimeError):
    pass


class PrivacyViolation(RuntimeError):
    """An outgoing request contained an EPC address, postcode or certificate number. Nothing was sent."""


def check_outgoing(messages: list[dict], tools: list[dict] | None) -> None:
    from retrofit_agent import privacy
    hits = privacy.find_leaks([messages, tools])
    if hits:  # count only: the message itself may end up in logs or screenshots
        raise PrivacyViolation(f"{len(hits)} EPC address/postcode/certificate-number match(es) in outgoing "
                               "LLM request; not sent")


@dataclass
class LLMResult:
    message: dict           # OpenAI-style assistant message (content and/or tool_calls)
    model: str
    prompt_tokens: int
    completion_tokens: int
    cost_usd: float | None
    cached: bool
    latency_s: float
    generation_id: str | None = None
    upstream: str | None = None          # provider OpenRouter routed to (e.g. "Google", "Anthropic")
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0


class Provider(Protocol):
    name: str

    def chat(self, model: str, messages: list[dict], tools: list[dict] | None,
             temperature: float, max_tokens: int, response_format: dict | None = None,
             cache: bool | str = False, provider_pin: str | None = None) -> dict: ...


class OpenRouter:
    """OpenAI-compatible chat completions on OpenRouter."""
    name = "openrouter"
    URL = "https://openrouter.ai/api/v1/chat/completions"

    def __init__(self) -> None:
        key = secret("OPENROUTER_API_KEY")
        if not key or os.environ.get("RETROFIT_ALLOW_LLM") == "0":
            raise LLMUnavailable("OPENROUTER_API_KEY not set (or RETROFIT_ALLOW_LLM=0); no LLM calls made")
        self._http = httpx.Client(timeout=120, headers={
            "Authorization": f"Bearer {key}",
            "X-Title": "retrofit-constraints-agent",
        })

    def chat(self, model, messages, tools, temperature, max_tokens, response_format=None, cache=False,
             provider_pin=None) -> dict:
        if cache and model.startswith("anthropic/"):
            messages = _cache_breakpoints(messages, last=cache != "system")
        body: dict[str, Any] = {"model": model, "messages": messages, "temperature": temperature,
                                "max_tokens": max_tokens, "usage": {"include": True}}
        if tools:
            body["tools"] = tools
        if response_format:  # structured output (JSON schema)
            body["response_format"] = response_format
        if provider_pin:  # one upstream provider, no fallback: prompt cache reads only work per provider
            body["provider"] = {"order": [provider_pin], "allow_fallbacks": False}
        for attempt in range(4):
            r = self._http.post(self.URL, json=body)
            if r.status_code in (429, 502, 503):
                time.sleep(2 ** attempt)
                continue
            if r.is_error:  # provider error text, no request body
                raise httpx.HTTPStatusError(f"{r.status_code}: {r.text[:500]}", request=r.request, response=r)
            return r.json()
        r.raise_for_status()
        return r.json()


def _cache_breakpoints(messages: list[dict], last: bool = True) -> list[dict]:
    """Anthropic prompt caching via OpenRouter: mark the system prompt (caches tools + system) and, with
    last=True, the last text message (caches the conversation so far for the next loop step). A one-off
    call (the final answer) uses last=False: its tail is never reused, so writing it only costs."""
    def mark(m: dict) -> dict:
        return {**m, "content": [{"type": "text", "text": m["content"], "cache_control": {"type": "ephemeral"}}]}
    out = list(messages)
    idx = [i for i, m in enumerate(out) if isinstance(m.get("content"), str) and m["content"]]
    marks = {i for i in idx if out[i]["role"] == "system"} | ({idx[-1]} if idx and last else set())
    return [mark(m) if i in marks else m for i, m in enumerate(out)]


_provider: Provider | None = None


def provider() -> Provider:
    global _provider
    if _provider is None:
        _provider = OpenRouter()
    return _provider


def _cache_key(model: str, messages: list[dict], tools, temperature: float, max_tokens: int,
               response_format: dict | None = None) -> str:
    parts = [model, messages, tools, temperature, max_tokens] + ([response_format] if response_format else [])
    blob = json.dumps(parts, sort_keys=True, default=str)
    return hashlib.sha256(blob.encode()).hexdigest()


def complete(role: str, messages: list[dict], tools: list[dict] | None = None,
             temperature: float = 0.0, max_tokens: int = 1500, run_id: str | None = None,
             use_cache: bool = True, response_format: dict | None = None,
             prompt_cache: bool | str = True, provider_pin: str | None = None) -> LLMResult:
    """role: 'extract' / 'loop' (small model) or 'answer' (large model).
    prompt_cache: True (system + latest message), "system" (system prompt only) or False.
    provider_pin: OpenRouter provider slug (e.g. "anthropic") to route this call to, without fallback.
    RETROFIT_LLM_CACHE=0 bypasses the local result cache (still writes it), e.g. to measure cost.
    A spend budget (set_budget) is checked before every billed call."""
    use_cache = use_cache and os.environ.get("RETROFIT_LLM_CACHE") != "0"
    model = MODELS[role]
    key = _cache_key(model, messages, tools, temperature, max_tokens, response_format)
    path = CACHE_DIR / "llm" / f"{key}.json"
    t0 = time.time()
    if use_cache and path.exists():
        raw, cached = json.loads(path.read_text()), True
    else:
        p = provider()                      # raises LLMUnavailable first when there is no key
        _check_budget()
        check_outgoing(messages, tools)     # raises PrivacyViolation; nothing is sent
        raw, cached = p.chat(model, messages, tools, temperature, max_tokens,
                             response_format=response_format, cache=prompt_cache,
                             provider_pin=provider_pin), False
        if not isinstance((raw.get("usage") or {}).get("cost"), (int, float)):
            # Billed, but the spend is unknown: stop here rather than count it as $0. Not cached.
            with _budget_lock:
                _budget["cost_unknown"] = True
            _log_unknown_cost(role, model, raw, run_id)
            raise CostUnknown(f"{model} response has no usage.cost; spend unknown, further LLM calls refused "
                              "in this process")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(raw))
    usage = raw.get("usage") or {}
    res = LLMResult(
        message=raw["choices"][0]["message"], model=raw.get("model", model),
        prompt_tokens=usage.get("prompt_tokens", 0), completion_tokens=usage.get("completion_tokens", 0),
        cost_usd=usage.get("cost"), cached=cached, latency_s=round(time.time() - t0, 3),
        generation_id=raw.get("id"), upstream=raw.get("provider"),
        cache_read_tokens=(usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0,
        cache_write_tokens=(usage.get("prompt_tokens_details") or {}).get("cache_write_tokens") or 0)
    _log(role, res, run_id)
    return res


class BudgetExceeded(RuntimeError):
    pass


class CostUnknown(BudgetExceeded):
    """A billed response carried no usage.cost. Raised for that call and for every later billed call."""


# RETROFIT_BUDGET_USD sets a per-process spend cap (e.g. for make demo); set_budget() overrides it.
_budget: dict = {"limit": float(os.environ["RETROFIT_BUDGET_USD"]) if os.environ.get("RETROFIT_BUDGET_USD")
                 else None, "spent": 0.0}
_budget_lock = threading.Lock()


def set_budget(usd: float | None) -> None:
    """Refuse further billed calls in this process once `usd` has been spent (per usage.cost).
    Parallel calls already in flight can overshoot by one call each."""
    with _budget_lock:
        _budget.update(limit=usd, spent=0.0)


def _check_budget() -> None:
    with _budget_lock:
        if _budget.get("cost_unknown"):
            raise CostUnknown("an earlier LLM response had no usage.cost; spend unknown, not sent")
        if _budget["limit"] is not None and _budget["spent"] >= _budget["limit"]:
            raise BudgetExceeded(f"spend budget ${_budget['limit']} reached (${_budget['spent']:.4f}); not sent")


def _log(role: str, r: LLMResult, run_id: str | None) -> None:
    if not r.cached:
        with _budget_lock:
            _budget["spent"] += r.cost_usd or 0.0
    USAGE_LOG.parent.mkdir(parents=True, exist_ok=True)
    with open(USAGE_LOG, "a") as f:
        f.write(json.dumps({"ts": time.time(), "run_id": run_id, "role": role, "model": r.model,
                            "prompt_tokens": r.prompt_tokens, "completion_tokens": r.completion_tokens,
                            "cache_read_tokens": 0 if r.cached else r.cache_read_tokens,
                            "cache_write_tokens": 0 if r.cached else r.cache_write_tokens,
                            "cost_usd": 0.0 if r.cached else r.cost_usd, "cached": r.cached,
                            "generation_id": r.generation_id, "upstream": r.upstream,
                            "latency_s": r.latency_s}) + "\n")


def _log_unknown_cost(role: str, model: str, raw: dict, run_id: str | None) -> None:
    usage = raw.get("usage") or {}
    USAGE_LOG.parent.mkdir(parents=True, exist_ok=True)
    with open(USAGE_LOG, "a") as f:
        f.write(json.dumps({"ts": time.time(), "run_id": run_id, "role": role, "model": raw.get("model", model),
                            "prompt_tokens": usage.get("prompt_tokens", 0),
                            "completion_tokens": usage.get("completion_tokens", 0),
                            "cost_usd": None, "cost_unknown": True, "cached": False,
                            "generation_id": raw.get("id"), "upstream": raw.get("provider")}) + "\n")


def map_parallel(fn, items: list, max_workers: int = 6) -> list:
    """Run fn over items concurrently (an 'area run'); preserves order, returns exceptions in place."""
    def safe(x):
        try:
            return fn(x)
        except Exception as e:  # noqa: BLE001 - surfaced to caller per item
            return e
    with ThreadPoolExecutor(max_workers=max_workers) as ex:
        return list(ex.map(safe, items))


def usage_summary(run_id: str | None = None) -> dict:
    if not USAGE_LOG.exists():
        return {"calls": 0}
    rows = [json.loads(line) for line in USAGE_LOG.read_text().splitlines()]
    if run_id:
        rows = [r for r in rows if r["run_id"] == run_id]
    return {"calls": len(rows), "cached": sum(r["cached"] for r in rows),
            "prompt_tokens": sum(r["prompt_tokens"] for r in rows),
            "completion_tokens": sum(r["completion_tokens"] for r in rows),
            "cache_read_tokens": sum(r.get("cache_read_tokens", 0) for r in rows),
            "cache_write_tokens": sum(r.get("cache_write_tokens", 0) for r in rows),
            "cost_usd": round(sum(r["cost_usd"] or 0 for r in rows), 6)}
