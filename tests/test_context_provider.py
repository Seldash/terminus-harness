"""ContextBudgetProvider tests: wrap_provider + trimming delegation (offline)."""
from __future__ import annotations

import asyncio

import pytest

from terminus.context_provider import ContextBudgetProvider, wrap_provider
from terminus.plugins.context import ContextBudget


class Inner:
    def __init__(self):
        self.seen = []
        self.usage_total = {"prompt_tokens": 12, "completion_tokens": 3, "total_tokens": 15}
        self.cost_known = False
        self.cost_usd = 0.0

    async def complete(self, messages, tools):
        self.seen.append(messages)
        return {"content": "ok", "tool_call": None}


def test_wrap_provider_no_context_returns_inner():
    inner = Inner()
    assert wrap_provider(inner, {}) is inner
    assert wrap_provider(inner, None) is inner
    assert wrap_provider(inner, {"context": {"max_tokens": 0}}) is inner
    assert wrap_provider(inner, {"context": {"max_tokens": None}}) is inner


@pytest.mark.parametrize("bad", [
    {"context": "x"},
    {"context": {"max_tokens": -5}},
    {"context": {"max_tokens": True}},
    {"context": {"max_tokens": 100, "strategy": "nope"}},
])
def test_wrap_provider_rejects_bad_config(bad):
    with pytest.raises(ValueError):
        wrap_provider(Inner(), bad)


def test_wrap_provider_returns_budget_wrapper():
    w = wrap_provider(Inner(), {"context": {"max_tokens": 50, "strategy": "drop_oldest"}})
    assert isinstance(w, ContextBudgetProvider)
    assert w.budget.budget_tokens == 50 and w.budget.strategy == "drop_oldest"


def test_complete_trims_and_proxies_usage():
    inner = Inner()
    w = ContextBudgetProvider(inner, ContextBudget(budget_tokens=40, strategy="trim_tool_outputs"))
    msgs = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "u" * 200},
        {"role": "assistant", "content": "[call t]"},
        {"role": "tool", "name": "t", "content": "X" * 2000},
        {"role": "user", "content": "next"},
    ]
    asyncio.run(w.complete(msgs, []))
    sent = inner.seen[0]
    assert len(sent) <= len(msgs)
    assert sent[0] == {"role": "system", "content": "sys"}
    assert any(m.get("role") == "user" and m.get("content") == "next" for m in sent), "最新 user 必须保留"
    assert w.calls == 1 and w.last_after_tokens <= 40
    assert w.usage_total is inner.usage_total
    assert w.cost_usd == 0.0 and w.cost_known is False


def test_wrap_provider_passes_keep_recent_tools():
    w = wrap_provider(Inner(), {"context": {"max_tokens": 50, "keep_recent_tools": 2}})
    assert isinstance(w, ContextBudgetProvider)
    assert w.budget.keep_recent_tools == 2
    # 缺省仍是 1（与 ContextBudget 默认一致）
    w2 = wrap_provider(Inner(), {"context": {"max_tokens": 50}})
    assert w2.budget.keep_recent_tools == 1


@pytest.mark.parametrize("bad_krt", [-1, True, "2", 1.5])
def test_wrap_provider_rejects_bad_keep_recent_tools(bad_krt):
    with pytest.raises(ValueError):
        wrap_provider(Inner(), {"context": {"max_tokens": 50, "keep_recent_tools": bad_krt}})


def test_provider_counts_excerpt_and_no_tool_drop():
    inner = Inner()
    w = ContextBudgetProvider(inner, ContextBudget(budget_tokens=1000, strategy="trim_tool_outputs"))
    msgs = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "u" * 8000},
        {"role": "assistant", "content": "[call t]"},
        {"role": "tool", "name": "t", "content": "L" * 40000},
    ]
    asyncio.run(w.complete(msgs, []))
    assert w.trimmed_calls == 1
    assert w.tool_drop_calls == 0 and w.dropped_tool_messages == 0
    sent = inner.seen[-1]
    assert any(m.get("role") == "tool" and "truncated by context budget" in m.get("content", "") for m in sent)


def test_provider_counts_legacy_tool_drop_when_excerpt_disabled():
    inner = Inner()
    w = ContextBudgetProvider(
        inner, ContextBudget(budget_tokens=1000, strategy="trim_tool_outputs", tool_excerpt_tokens=0)
    )
    msgs = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "u" * 8000},
        {"role": "assistant", "content": "[call t]"},
        {"role": "tool", "name": "t", "content": "L" * 40000},
    ]
    asyncio.run(w.complete(msgs, []))
    assert w.tool_drop_calls == 1 and w.dropped_tool_messages == 1


@pytest.mark.parametrize("bad", [-1, True, "1", 1.5])
def test_wrap_provider_rejects_bad_tool_excerpt_tokens(bad):
    with pytest.raises(ValueError):
        wrap_provider(Inner(), {"context": {"max_tokens": 50, "tool_excerpt_tokens": bad}})
