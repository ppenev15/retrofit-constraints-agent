import pytest

from retrofit_agent import llm


def test_no_key_means_no_call(monkeypatch, tmp_path):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.setattr(llm, "_provider", None)
    monkeypatch.setattr(llm, "CACHE_DIR", tmp_path)
    with pytest.raises(llm.LLMUnavailable):
        llm.complete("extract", [{"role": "user", "content": "hi"}])


def test_kill_switch(monkeypatch, tmp_path):
    monkeypatch.setenv("OPENROUTER_API_KEY", "dummy")
    monkeypatch.setenv("RETROFIT_ALLOW_LLM", "0")
    monkeypatch.setattr(llm, "_provider", None)
    monkeypatch.setattr(llm, "CACHE_DIR", tmp_path)
    with pytest.raises(llm.LLMUnavailable):
        llm.complete("answer", [{"role": "user", "content": "hi"}])


def test_cache_hit_avoids_provider(monkeypatch, tmp_path):
    monkeypatch.setattr(llm, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(llm, "USAGE_LOG", tmp_path / "usage.jsonl")
    msgs = [{"role": "user", "content": "hi"}]
    key = llm._cache_key(llm.MODELS["extract"], msgs, None, 0.0, 1500)
    (tmp_path / "llm").mkdir()
    (tmp_path / "llm" / f"{key}.json").write_text(
        '{"choices":[{"message":{"role":"assistant","content":"ok"}}],"usage":{"prompt_tokens":3,"completion_tokens":1,"cost":0.0001}}')
    monkeypatch.setattr(llm, "provider", lambda: (_ for _ in ()).throw(AssertionError("provider called")))
    r = llm.complete("extract", msgs)
    assert r.cached and r.message["content"] == "ok"
    assert llm.usage_summary()["cached"] == 1
