"""Tests for the OpenAI-compatible provider adapter (offline; no network)."""
from __future__ import annotations

import asyncio
import json

import pytest

from terminus.providers.openai_compat import (
    OpenAICompatProvider,
    ProviderConfigError,
    ProviderError,
    messages_to_openai,
    parse_response,
    tool_to_openai,
)


class _T:
    name = "write_file"
    risk = "write"
    read_only = False
    schema = {"args": {"path": "str", "content": "str"}}


def test_tool_to_openai_schema():
    out = tool_to_openai(_T())
    assert out["type"] == "function"
    fn = out["function"]
    assert fn["name"] == "write_file"
    assert "risk=write" in fn["description"]
    params = fn["parameters"]
    assert params["type"] == "object"
    assert set(params["properties"]) == {"path", "content"}
    assert params["properties"]["path"]["type"] == "string"


def test_messages_to_openai_pairs_tool_call():
    msgs = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "go"},
        {"role": "assistant", "content": "[call write_file]"},
        {"role": "tool", "name": "write_file", "content": "ok"},
        {"role": "assistant", "content": "done"},
    ]
    issued = [{"name": "write_file", "args": {"path": "logs/a.txt", "content": "x"}}]
    out = messages_to_openai(msgs, issued)
    assert [m["role"] for m in out] == ["system", "user", "assistant", "tool", "assistant"]
    a = out[2]
    assert a["tool_calls"][0]["id"] == "call_0"
    assert a["tool_calls"][0]["function"]["name"] == "write_file"
    assert '"path": "logs/a.txt"' in a["tool_calls"][0]["function"]["arguments"] or '"path":"logs/a.txt"' in a["tool_calls"][0]["function"]["arguments"]
    assert out[3]["tool_call_id"] == "call_0"
    assert out[3]["name"] == "write_file"
    assert out[4] == {"role": "assistant", "content": "done"}


def test_messages_tool_without_issued_raises():
    msgs = [
        {"role": "user", "content": "go"},
        {"role": "assistant", "content": "[call x]"},
        {"role": "tool", "name": "x", "content": "ok"},
    ]
    with pytest.raises(ProviderError):
        messages_to_openai(msgs, [])


def test_parse_response_content_only():
    payload = {
        "choices": [{"message": {"role": "assistant", "content": "hello"}}],
        "usage": {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10},
    }
    content, tool_call, usage, finish_reason = parse_response(payload)
    assert content == "hello" and tool_call is None
    assert usage == {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10}
    assert finish_reason == ""


def test_parse_response_tool_call():
    payload = {
        "choices": [{
            "message": {
                "role": "assistant",
                "content": None,
                "tool_calls": [{
                    "id": "abc",
                    "type": "function",
                    "function": {"name": "read_file", "arguments": "{\"path\": \"README.md\"}"},
                }],
            }
        }],
        "usage": {"prompt_tokens": 5, "completion_tokens": 2, "total_tokens": 7},
    }
    payload["choices"][0]["finish_reason"] = "tool_calls"
    content, tool_call, _, finish_reason = parse_response(payload)
    assert content == ""
    assert tool_call == {"name": "read_file", "args": {"path": "README.md"}}
    assert finish_reason == "tool_calls"


def test_parse_response_bad_arguments_raises():
    payload = {"choices": [{"message": {"tool_calls": [{"function": {"name": "x", "arguments": "{not json"}}]}}]}
    with pytest.raises(ProviderError):
        parse_response(payload)


def test_from_env_requires_key(monkeypatch):
    for k in ("TERMINUS_PROVIDER_API_KEY", "DEEPSEEK_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    with pytest.raises(ProviderConfigError):
        OpenAICompatProvider.from_env("deepseek")


def test_from_env_defaults_and_key_not_in_repr(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test-secret-0000")
    p = OpenAICompatProvider.from_env("deepseek")
    assert p.base_url == "https://api.deepseek.com/v1"
    assert p.model == "deepseek-chat"
    assert "sk-test-secret" not in repr(p)
    assert p.cost_known is False and p.cost_usd == 0.0


def test_complete_accumulates_usage_and_cost(monkeypatch):
    monkeypatch.setenv("TERMINUS_PROVIDER_API_KEY", "k")
    monkeypatch.setenv("TERMINUS_PRICE_IN_PER_M", "1.0")
    monkeypatch.setenv("TERMINUS_PRICE_OUT_PER_M", "2.0")
    p = OpenAICompatProvider.from_env("deepseek")
    calls = []

    def fake_request(payload):
        calls.append(payload)
        if len(calls) == 1:
            return {
                "choices": [{"message": {"content": "", "tool_calls": [
                    {"id": "c1", "type": "function", "function": {"name": "read_file", "arguments": "{\"path\": \"a\"}"}}
                ]}}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150},
            }
        return {"choices": [{"message": {"content": "done"}}],
                "usage": {"prompt_tokens": 200, "completion_tokens": 100, "total_tokens": 300}}

    monkeypatch.setattr(p, "_request", fake_request)
    msgs = [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}]
    r1 = asyncio.run(p.complete(msgs, [_T()]))
    assert r1["tool_call"] == {"name": "read_file", "args": {"path": "a"}}
    msgs2 = msgs + [
        {"role": "assistant", "content": "[call read_file]"},
        {"role": "tool", "name": "read_file", "content": "ok"},
    ]
    r2 = asyncio.run(p.complete(msgs2, [_T()]))
    assert r2["content"] == "done" and r2["tool_call"] is None
    assert p.usage_total == {"prompt_tokens": 300, "completion_tokens": 150, "total_tokens": 450}
    # 300/1e6*1.0 + 150/1e6*2.0 = 0.0006
    assert abs(p.cost_usd - 0.0006) < 1e-9
    assert "tools" in calls[0] and calls[0]["tools"][0]["function"]["name"] == "write_file"


def test_unknown_provider_raises():
    with pytest.raises(ProviderConfigError):
        OpenAICompatProvider.from_env("nonexistent")


def _profile_table(tmp_path, models):
    t = tmp_path / "mw.json"
    t.write_text(json.dumps({"models": models}), encoding="utf-8")
    return t


def test_from_env_uses_model_profile_and_env_precedence(monkeypatch, tmp_path):
    table = _profile_table(tmp_path, {"my-model": {
        "base_url": "https://example.invalid/v1",
        "key_env": "MY_MODEL_KEY",
        "price_in_per_m": 0.5,
        "price_out_per_m": 1.5,
        "timeout_s": 12.5,
        "window_tokens": 8000,
        "verified_at": "2026-12-26",
    }})
    monkeypatch.setenv("TERMINUS_MODEL_TABLE", str(table))
    monkeypatch.setenv("TERMINUS_PROVIDER_MODEL", "my-model")
    monkeypatch.setenv("MY_MODEL_KEY", "k-profile-secret")
    for k in ("TERMINUS_PROVIDER_API_KEY", "DEEPSEEK_API_KEY", "TERMINUS_PROVIDER_BASE_URL",
              "TERMINUS_PRICE_IN_PER_M", "TERMINUS_PRICE_OUT_PER_M", "TERMINUS_PROVIDER_TIMEOUT"):
        monkeypatch.delenv(k, raising=False)
    p = OpenAICompatProvider.from_env("deepseek")
    assert p.model == "my-model"
    assert p.base_url == "https://example.invalid/v1"
    assert p.timeout == 12.5
    assert p.cost_known is True and p._price_in == 0.5 and p._price_out == 1.5
    assert "k-profile-secret" not in repr(p)
    # explicit env wins over the profile
    monkeypatch.setenv("TERMINUS_PROVIDER_BASE_URL", "https://env.invalid/v1")
    monkeypatch.setenv("TERMINUS_PRICE_IN_PER_M", "2.0")
    q = OpenAICompatProvider.from_env("deepseek")
    assert q.base_url == "https://env.invalid/v1"
    assert q._price_in == 2.0 and q._price_out == 1.5


def test_from_env_rejects_bad_profile_values(monkeypatch, tmp_path):
    table = _profile_table(tmp_path, {"bad": {"base_url": "   "}})
    monkeypatch.setenv("TERMINUS_MODEL_TABLE", str(table))
    monkeypatch.setenv("TERMINUS_PROVIDER_MODEL", "bad")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "k")
    monkeypatch.delenv("TERMINUS_PROVIDER_BASE_URL", raising=False)
    with pytest.raises(ProviderConfigError):
        OpenAICompatProvider.from_env("deepseek")
    table2 = _profile_table(tmp_path, {"bad2": {"price_in_per_m": "cheap"}})
    monkeypatch.setenv("TERMINUS_MODEL_TABLE", str(table2))
    monkeypatch.setenv("TERMINUS_PROVIDER_MODEL", "bad2")
    monkeypatch.delenv("TERMINUS_PRICE_IN_PER_M", raising=False)
    with pytest.raises(ProviderConfigError):
        OpenAICompatProvider.from_env("deepseek")


def _reasoning_reply(reasoning, content="", tool=False):
    msg = {"content": content}
    if reasoning:
        msg["reasoning_content"] = reasoning
    if tool:
        msg["tool_calls"] = [{"id": "c1", "type": "function",
                              "function": {"name": "read_file", "arguments": "{\"path\": \"a\"}"}}]
    return {"choices": [{"message": msg}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}}


def test_thinking_reasoning_content_passed_back_with_tools(monkeypatch):
    monkeypatch.setenv("TERMINUS_PROVIDER_API_KEY", "k")
    p = OpenAICompatProvider.from_env("deepseek")
    captured = []

    def fake_request(payload):
        captured.append(payload)
        if len(captured) == 1:
            return _reasoning_reply("think-step-1", tool=True)
        return _reasoning_reply("think-step-2", content="done")

    monkeypatch.setattr(p, "_request", fake_request)
    msgs = [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}]
    r1 = asyncio.run(p.complete(msgs, [_T()]))
    assert r1.get("reasoning_content") == "think-step-1" and r1["tool_call"]["name"] == "read_file"
    msgs2 = msgs + [{"role": "assistant", "content": "[call read_file]"},
                    {"role": "tool", "name": "read_file", "content": "ok"}]
    r2 = asyncio.run(p.complete(msgs2, [_T()]))
    assert r2["content"] == "done"
    sent = captured[1]["messages"]
    asst = [m for m in sent if m["role"] == "assistant"]
    assert len(asst) == 1 and asst[0].get("reasoning_content") == "think-step-1"
    assert asst[0]["tool_calls"][0]["id"] == "call_0"


def test_empty_reasoning_content_still_passed_for_deepseek_tools(monkeypatch):
    # DeepSeek thinking mode requires the field on previous assistant turns whenever
    # tools are sent, even when the captured reasoning string is empty.
    monkeypatch.setenv("TERMINUS_PROVIDER_API_KEY", "k")

    def run_two_turns(provider):
        captured = []

        def fake_request(payload):
            captured.append(payload)
            if len(captured) == 1:
                return _reasoning_reply("", tool=True)
            return _reasoning_reply("", content="done")

        monkeypatch.setattr(provider, "_request", fake_request)
        msgs = [{"role": "user", "content": "u"}]
        asyncio.run(provider.complete(msgs, [_T()]))
        msgs2 = msgs + [{"role": "assistant", "content": "[call read_file]"},
                        {"role": "tool", "name": "read_file", "content": "ok"}]
        asyncio.run(provider.complete(msgs2, [_T()]))
        return [m for m in captured[1]["messages"] if m["role"] == "assistant"][0]

    p = OpenAICompatProvider.from_env("deepseek")
    assert p.include_reasoning_field is True
    assert run_two_turns(p).get("reasoning_content") == ""

    p_off = OpenAICompatProvider.from_env("deepseek")
    p_off.thinking = "disabled"
    p_off.include_reasoning_field = False
    assert "reasoning_content" not in run_two_turns(p_off)


def test_thinking_controls_from_profile_and_env(monkeypatch, tmp_path):
    table = _profile_table(tmp_path, {"m-think": {
        "thinking": "disabled", "reasoning_effort": "low",
        "base_url": "https://example.invalid/v1", "key_env": "MY_KEY",
    }})
    monkeypatch.setenv("TERMINUS_MODEL_TABLE", str(table))
    monkeypatch.setenv("TERMINUS_PROVIDER_MODEL", "m-think")
    monkeypatch.setenv("MY_KEY", "k")
    monkeypatch.delenv("TERMINUS_PROVIDER_API_KEY", raising=False)
    monkeypatch.delenv("TERMINUS_THINKING", raising=False)
    monkeypatch.delenv("TERMINUS_REASONING_EFFORT", raising=False)
    p = OpenAICompatProvider.from_env("deepseek")
    assert p.thinking == "disabled" and p.reasoning_effort == "low"
    captured = []
    monkeypatch.setattr(p, "_request", lambda payload: captured.append(payload) or _reasoning_reply("", content="ok"))
    asyncio.run(p.complete([{"role": "user", "content": "u"}], []))
    assert captured[0]["thinking"] == {"type": "disabled"}
    assert captured[0]["reasoning_effort"] == "low"
    # env overrides profile
    monkeypatch.setenv("TERMINUS_THINKING", "enabled")
    q = OpenAICompatProvider.from_env("deepseek")
    assert q.thinking == "enabled"
