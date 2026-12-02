"""The only module that talks to an LLM provider. Swap providers by adding a Provider class.

Features: model routing (small model for extraction, large for the final answer), on-disk
result cache, parallel requests, token + cost logging to logs/llm_usage.jsonl.

Privacy guard: every request is scanned with privacy.find_leaks before it is sent; a request that
contains an EPC address or postcode raises PrivacyViolation and nothing is sent.

Hard safety switch: no network call is made unless OPENROUTER_API_KEY is set AND
RETROFIT_ALLOW_LLM is not "0". With no key every call raises LLMUnavailable.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, Protocol

import httpx

from retrofit_agent.config import CACHE_DIR, ROOT, secret

# Model routing. Ids are OpenRouter slugs; check them against https://openrouter.ai/models
# before the first real run and override via env without touching code.
MODELS = {
    "extract": os.environ.get("RETROFIT_MODEL_SMALL", "anthropic/claude-haiku-5.5"),
    "answer": os.environ.get("RETROFIT_MODEL_LARGE", "anthropic/claude-sonnet-5.5"),
}
USAGE_LOG = ROOT / "logs" / "llm_usage.jsonl"


class LLMUnavailable(RuntimeError):
    pass


class PrivacyViolation(RuntimeError):
    """An outgoing request contained an EPC address or postcode. Nothing was sent."""


def check_outgoing(messages: list[dict], tools: list[dict] | None) -> None:
    from retrofit_agent import privacy
    hits = privacy.find_leaks([messages, tools])
    if hits:  # count only: the message itself may end up in logs or screenshots
        raise PrivacyViolation(f"{len(hits)} EPC address/postcode match(es) in outgoing LLM request; not sent")


@dataclass
class LLMResult:
    message: dict           # OpenAI-style assistant message (content and/or tool_calls)
    model: str
    prompt_tokens: int
    completion_tokens: int
    cost_usd: float | None
    cached: bool
    latency_s: float


class Provider(Protocol):
    name: str

    def chat(self, model: str, messages: list[dict], tools: list[dict] | None,
             temperature: float, max_tokens: int) -> dict: ...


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

    def chat(self, model, messages, tools, temperature, max_tokens) -> dict:
        body: dict[str, Any] = {"model": model, "messages": messages, "temperature": temperature,
                                "max_tokens": max_tokens, "usage": {"include": True}}
        if tools:
            body["tools"] = tools
        for attempt in range(4):
            r = self._http.post(self.URL, json=body)
            if r.status_code in (429, 502, 503):
                time.sleep(2 ** attempt)
                continue
            r.raise_for_status()
            return r.json()
        r.raise_for_status()
        return r.json()


_provider: Provider | None = None


def provider() -> Provider:
    global _provider
    if _provider is None:
        _provider = OpenRouter()
    return _provider


def _cache_key(model: str, messages: list[dict], tools, temperature: float, max_tokens: int) -> str:
    blob = json.dumps([model, messages, tools, temperature, max_tokens], sort_keys=True, default=str)
    return hashlib.sha256(blob.encode()).hexdigest()


def complete(role: str, messages: list[dict], tools: list[dict] | None = None,
             temperature: float = 0.0, max_tokens: int = 1500, run_id: str | None = None,
             use_cache: bool = True) -> LLMResult:
    """role: 'extract' (small model) or 'answer' (large model)."""
    model = MODELS[role]
    key = _cache_key(model, messages, tools, temperature, max_tokens)
    path = CACHE_DIR / "llm" / f"{key}.json"
    t0 = time.time()
    if use_cache and path.exists():
        raw, cached = json.loads(path.read_text()), True
    else:
        p = provider()                      # raises LLMUnavailable first when there is no key
        check_outgoing(messages, tools)     # raises PrivacyViolation; nothing is sent
        raw, cached = p.chat(model, messages, tools, temperature, max_tokens), False
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(raw))
    usage = raw.get("usage") or {}
    res = LLMResult(
        message=raw["choices"][0]["message"], model=raw.get("model", model),
        prompt_tokens=usage.get("prompt_tokens", 0), completion_tokens=usage.get("completion_tokens", 0),
        cost_usd=usage.get("cost"), cached=cached, latency_s=round(time.time() - t0, 3))
    _log(role, res, run_id)
    return res


def _log(role: str, r: LLMResult, run_id: str | None) -> None:
    USAGE_LOG.parent.mkdir(parents=True, exist_ok=True)
    with open(USAGE_LOG, "a") as f:
        f.write(json.dumps({"ts": time.time(), "run_id": run_id, "role": role, "model": r.model,
                            "prompt_tokens": r.prompt_tokens, "completion_tokens": r.completion_tokens,
                            "cost_usd": 0.0 if r.cached else r.cost_usd, "cached": r.cached,
                            "latency_s": r.latency_s}) + "\n")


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
            "cost_usd": round(sum(r["cost_usd"] or 0 for r in rows), 6)}
