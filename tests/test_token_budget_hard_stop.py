"""B-57: cumulative token hard stop in provider wrapper + policy/env config."""
from __future__ import annotations

import asyncio

import pytest

from terminus.budget import BudgetExceeded
from terminus.context_provider import TokenBudgetProvider, wrap_provider


class FakeProvider:
    def __init__(self, per_call=40):
        self.per_call, self.calls = per_call, 0
        self.usage_total = {"total_tokens": 0}

    async def complete(self, messages, tools):
        self.calls += 1
        self.usage_total["total_tokens"] += self.per_call
        return {"content": "ok", "tool_call": None,
                "usage": {"total_tokens": self.per_call, "prompt_tokens": self.per_call}}


def test_token_budget_aborts_before_next_call_after_cap():
    inner = FakeProvider(40)
    tp = TokenBudgetProvider(inner, 100)
    for _ in range(3):
        assert (asyncio.run(tp.complete([], [])))["content"] == "ok"
    assert inner.calls == 3 and tp.total_tokens == 120
    with pytest.raises(BudgetExceeded) as ei:
        asyncio.run(tp.complete([], []))
    assert "max_total_tokens 100" in str(ei.value)
    assert inner.calls == 3  # no provider call after the cap was reached
    assert tp.hard_stops == 1


def test_token_budget_usage_fallback_when_total_missing():
    class P(FakeProvider):
        async def complete(self, messages, tools):
            self.calls += 1
            return {"content": "x", "tool_call": None, "usage": {"prompt_tokens": 7, "completion_tokens": 5}}

    tp = TokenBudgetProvider(P(), 10)
    asyncio.run(tp.complete([], []))
    assert tp.total_tokens == 12
    with pytest.raises(BudgetExceeded):
        asyncio.run(tp.complete([], []))


def test_wrap_provider_reads_policy_and_env_and_validates(monkeypatch):
    monkeypatch.delenv("TERMINUS_MAX_TOTAL_TOKENS", raising=False)
    inner = FakeProvider()
    assert isinstance(wrap_provider(inner, {"budget": {"max_total_tokens": 80}}), TokenBudgetProvider)
    assert wrap_provider(inner, {}).__class__ is FakeProvider
    monkeypatch.setenv("TERMINUS_MAX_TOTAL_TOKENS", "50")
    tp = wrap_provider(inner, {"budget": {"max_total_tokens": 80}})
    assert isinstance(tp, TokenBudgetProvider) and tp.max_tokens == 50  # min(policy, env)
    monkeypatch.setenv("TERMINUS_MAX_TOTAL_TOKENS", "abc")
    with pytest.raises(ValueError):
        wrap_provider(inner, {})
    monkeypatch.delenv("TERMINUS_MAX_TOTAL_TOKENS")
    with pytest.raises(ValueError):
        wrap_provider(inner, {"budget": {"max_total_tokens": 0}})
    with pytest.raises(ValueError):
        wrap_provider(inner, {"budget": {"max_total_tokens": True}})
