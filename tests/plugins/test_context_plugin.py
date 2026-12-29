"""D9 prototype tests: ContextBudget strategies, guarantees and plugin protocol."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from terminus.plugins.context import (
    ALLOWED_ROLES,
    DEFAULT_CONFIG,
    RECOMMENDED_STRATEGY,
    STRATEGIES,
    ContextBudget,
    compare_strategies,
    demo_messages,
    estimate_tokens,
    fit_messages,
    message_tokens,
)
from terminus.plugins.skill import PluginCtx


def test_empty_messages_returns_empty_result():
    cb = ContextBudget(budget_tokens=100)
    plan = cb.plan([])
    assert plan.messages == []
    assert plan.before_tokens == 0
    assert plan.after_tokens == 0
    assert plan.kept_indices == []
    assert plan.dropped_indices == []
    assert plan.fits is True
    assert cb.fit([]) == []


def test_under_budget_passthrough_and_input_not_mutated():
    msgs = demo_messages()
    snapshot = json.loads(json.dumps(msgs))
    plan = ContextBudget(budget_tokens=10_000, strategy="trim_tool_outputs").plan(msgs)
    assert plan.fits is True
    assert plan.after_tokens == plan.before_tokens
    assert plan.messages == msgs
    assert plan.kept_indices == list(range(len(msgs)))
    assert plan.dropped_indices == []
    assert plan.trimmed_indices == []
    assert plan.compression_ratio == 0.0
    assert msgs == snapshot


@pytest.mark.parametrize("strategy", STRATEGIES)
def test_mandatory_system_and_last_user_always_kept(strategy):
    msgs = demo_messages()
    plan = ContextBudget(budget_tokens=600, strategy=strategy).plan(msgs)
    last_user = max(i for i, m in enumerate(msgs) if m["role"] == "user")
    system_idx = [i for i, m in enumerate(msgs) if m["role"] == "system"]
    assert 0 in system_idx
    assert all(i in plan.kept_indices for i in system_idx)
    assert last_user in plan.kept_indices
    assert plan.messages[plan.kept_indices.index(last_user)] == msgs[last_user]


def test_drop_oldest_keeps_newest_suffix_and_drops_oldest_first():
    msgs = demo_messages()
    plan = ContextBudget(budget_tokens=600, strategy="drop_oldest").plan(msgs)
    assert plan.fits is True
    assert plan.after_tokens <= 600
    assert plan.trimmed_indices == []
    assert plan.dropped_indices
    # kept indices are the mandatory set plus a suffix of the non-mandatory ones
    assert plan.kept_indices == sorted(plan.kept_indices)
    assert 0 in plan.kept_indices  # system
    assert len(msgs) - 1 in plan.kept_indices  # last user
    assert 1 not in plan.kept_indices  # earliest non-mandatory message dropped
    assert sorted(plan.kept_indices + plan.dropped_indices) == list(range(len(msgs)))


def test_trim_tool_outputs_trims_oldest_tools_and_keeps_last_tool_intact():
    msgs = demo_messages()
    plan = ContextBudget(
        budget_tokens=600, strategy="trim_tool_outputs", keep_recent_tools=1
    ).plan(msgs)
    assert plan.fits is True
    assert plan.after_tokens <= 600
    assert plan.dropped_indices == []
    assert len(plan.trimmed_indices) == len([i for i, m in enumerate(msgs) if m["role"] == "tool"]) - 1
    tool_idx = [i for i, m in enumerate(msgs) if m["role"] == "tool"]
    assert tool_idx[-1] not in plan.trimmed_indices
    by_index = {i: m for i, m in zip(plan.kept_indices, plan.messages)}
    for i in tool_idx[:-1]:
        assert "trimmed by context budget" in by_index[i]["content"]
        assert by_index[i]["role"] == "tool"
        assert by_index[i]["name"] == msgs[i]["name"]
    assert by_index[tool_idx[-1]]["content"] == msgs[tool_idx[-1]]["content"]


def test_head_tail_keeps_head_first_user_and_recent_k():
    msgs = demo_messages()
    plan = ContextBudget(budget_tokens=600, strategy="head_tail", keep_recent=2).plan(msgs)
    assert plan.fits is True
    assert plan.after_tokens <= 600
    assert plan.trimmed_indices == []
    first_user = next(i for i, m in enumerate(msgs) if m["role"] == "user")
    last_user = max(i for i, m in enumerate(msgs) if m["role"] == "user")
    assert first_user in plan.kept_indices
    assert last_user in plan.kept_indices
    assert 0 in plan.kept_indices
    # newest keep_recent non-mandatory messages are the tail; middle is dropped
    assert len(plan.kept_indices) < len(msgs)
    assert plan.dropped_indices


def test_tiny_budget_returns_mandatory_and_reports_overflow():
    msgs = [
        {"role": "system", "content": "s" * 400},
        {"role": "user", "content": "u" * 400},
        {"role": "assistant", "content": "old"},
    ]
    snapshot = json.loads(json.dumps(msgs))
    for strategy in STRATEGIES:
        plan = ContextBudget(budget_tokens=5, strategy=strategy).plan(msgs)
        assert [m["role"] for m in plan.messages] == ["system", "user"]
        assert plan.kept_indices == [0, 1]
        assert plan.fits is False
        assert plan.dropped_indices == [2]
        assert plan.after_tokens > plan.budget_tokens
    assert msgs == snapshot


def test_no_user_message_falls_back_to_last_message_as_mandatory():
    msgs = [
        {"role": "system", "content": "sys"},
        {"role": "assistant", "content": "a" * 200},
        {"role": "tool", "name": "read_file", "content": "t" * 200},
    ]
    plan = ContextBudget(budget_tokens=80, strategy="drop_oldest").plan(msgs)
    assert 0 in plan.kept_indices
    # a trailing tool may not be kept as a mandatory orphan: if the assistant is dropped the tool goes too
    for pos, idx in enumerate(plan.kept_indices):
        if msgs[idx]["role"] == "tool":
            assert pos > 0 and msgs[plan.kept_indices[pos - 1]]["role"] == "assistant"
            assert len(msgs) - 1 == idx
        else:
            assert idx != len(msgs) - 1
    assert plan.after_tokens <= 80


@pytest.mark.parametrize("strategy", STRATEGIES)
@pytest.mark.parametrize("budget", [200, 600])
def test_role_order_validity_and_partition(strategy, budget):
    msgs = demo_messages()
    plan = ContextBudget(budget_tokens=budget, strategy=strategy).plan(msgs)
    assert plan.kept_indices == sorted(plan.kept_indices)
    assert len(plan.kept_indices) == len(set(plan.kept_indices))
    assert len(plan.messages) == len(plan.kept_indices)
    assert sorted(plan.kept_indices + plan.dropped_indices) == list(range(len(msgs)))
    assert not set(plan.kept_indices) & set(plan.dropped_indices)
    assert set(plan.trimmed_indices) <= set(plan.kept_indices)
    assert [m["role"] for m in plan.messages] == [msgs[i]["role"] for i in plan.kept_indices]
    assert all(m["role"] in ALLOWED_ROLES for m in plan.messages)
    assert plan.after_tokens == sum(message_tokens(m) for m in plan.messages)


def test_determinism_same_input_same_output():
    msgs = demo_messages()
    for strategy in STRATEGIES:
        a = ContextBudget(budget_tokens=600, strategy=strategy).plan(msgs)
        b = ContextBudget(budget_tokens=600, strategy=strategy).plan(msgs)
        assert a.messages == b.messages
        assert a.after_tokens == b.after_tokens
        assert a.kept_indices == b.kept_indices
        assert a.trimmed_indices == b.trimmed_indices
        assert a.dropped_indices == b.dropped_indices
    # input list order/contents untouched by repeated planning
    assert msgs == demo_messages()


def test_compare_strategies_reports_numbers_and_recommended_wins():
    reports = compare_strategies(demo_messages(), budget_tokens=600)
    assert [r.strategy for r in reports] == list(STRATEGIES)
    by_name = {r.strategy: r for r in reports}
    assert all(r.fits for r in reports)
    assert all(r.before_tokens == reports[0].before_tokens for r in reports)
    assert all(r.after_tokens <= 600 for r in reports)
    assert all(0.0 <= r.compression_ratio <= 1.0 for r in reports)
    assert all(0.0 <= r.key_retention <= 1.0 for r in reports)
    assert RECOMMENDED_STRATEGY == "trim_tool_outputs"
    best = by_name[RECOMMENDED_STRATEGY]
    assert best.key_retention == 1.0
    assert best.dropped_messages == 0
    assert best.trimmed_messages > 0
    # IT-D1 directional target: >=30% token reduction at full key retention
    assert best.compression_ratio >= 0.30
    assert best.key_retention > by_name["drop_oldest"].key_retention
    assert best.key_retention > by_name["head_tail"].key_retention


def test_plugin_protocol_loads_config_health_and_teardown(tmp_path: Path):
    cfg = tmp_path / "plugins" / "context" / "config.json"
    cfg.parent.mkdir(parents=True)
    cfg.write_text(
        json.dumps(
            {
                "budget_tokens": 500,
                "strategy": "drop_oldest",
                "keep_recent": 3,
                "keep_recent_tools": 0,
            }
        ),
        encoding="utf-8",
    )
    plugin = ContextBudget()
    assert plugin.kind == "context"
    plugin.load(PluginCtx(root=tmp_path))
    assert plugin.budget_tokens == 500
    assert plugin.strategy == "drop_oldest"
    assert plugin.keep_recent == 3
    assert plugin.keep_recent_tools == 0
    health = plugin.health()
    assert health["ok"] is True
    assert health["errors"] == []
    assert health["config_path"].endswith("plugins/context/config.json")
    plan = plugin.plan(demo_messages())
    assert plan.strategy == "drop_oldest"
    assert plan.budget_tokens == 500
    assert plan.after_tokens <= 500
    plugin.teardown()
    assert plugin.budget_tokens == DEFAULT_CONFIG["budget_tokens"]
    assert plugin.strategy == DEFAULT_CONFIG["strategy"]
    assert plugin.health()["ok"] is True


def test_plugin_missing_config_uses_defaults(tmp_path: Path):
    plugin = ContextBudget(budget_tokens=321)
    plugin.load(PluginCtx(root=tmp_path))
    assert plugin.budget_tokens == 321
    assert plugin.health()["ok"] is True


def test_plugin_invalid_config_surfaces_health_errors(tmp_path: Path):
    cfg = tmp_path / "plugins" / "context" / "config.json"
    cfg.parent.mkdir(parents=True)
    cfg.write_text("{not json", encoding="utf-8")
    plugin = ContextBudget()
    plugin.load(PluginCtx(root=tmp_path))
    health = plugin.health()
    assert health["ok"] is False
    assert health["errors"] and "config.json" in health["errors"][0]
    assert plugin.strategy == RECOMMENDED_STRATEGY  # defaults retained

    cfg.write_text(
        json.dumps({"budget_tokens": -1, "strategy": "bogus", "extra": 1}), encoding="utf-8"
    )
    plugin.load(PluginCtx(root=tmp_path))
    health = plugin.health()
    assert health["ok"] is False
    assert any("unknown key" in e for e in health["errors"])
    assert any("budget_tokens" in e for e in health["errors"])
    assert any("unknown strategy" in e for e in health["errors"])
    assert plugin.health()["budget_tokens"] == DEFAULT_CONFIG["budget_tokens"]
    assert plugin.strategy == RECOMMENDED_STRATEGY


def test_validation_rejects_bad_inputs():
    cb = ContextBudget()
    with pytest.raises(ValueError):
        cb.plan([{"role": "narrator", "content": "x"}])
    with pytest.raises(ValueError):
        cb.plan(["not-a-dict"])
    with pytest.raises(ValueError):
        cb.plan([{"role": "user", "content": ["multimodal"]}])
    with pytest.raises(ValueError):
        cb.plan("not-a-list")
    with pytest.raises(ValueError):
        ContextBudget(budget_tokens=-1)
    with pytest.raises(ValueError):
        ContextBudget(budget_tokens=True)
    with pytest.raises(ValueError):
        ContextBudget(strategy="magic")
    with pytest.raises(ValueError):
        ContextBudget(keep_recent=-1)
    with pytest.raises(ValueError):
        ContextBudget(keep_recent_tools=-2)
    with pytest.raises(ValueError):
        cb.plan([], budget_tokens=-5)


def test_fit_messages_helper_is_equivalent_and_returns_copies():
    msgs = demo_messages()
    out = fit_messages(msgs, 600)
    assert out == ContextBudget(budget_tokens=600).fit(msgs)
    assert len(out) == len(msgs)
    out[0]["content"] = "mutated"
    assert msgs[0]["content"] != "mutated"


def test_token_estimate_is_declared_approximation():
    assert estimate_tokens("") == 0
    assert estimate_tokens("abcd") == 1
    assert estimate_tokens("abcde") == 2
    assert estimate_tokens("中") == 1  # 3 utf-8 bytes -> ceil(3/4) = 1
    assert message_tokens({"role": "user", "content": ""}) == 4
    assert message_tokens({"role": "user", "content": "abcd"}) == 5


def _over_budget_tool_msgs():
    """Long user (est > budget) + one big tool result: the B-25 regression shape."""
    return [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "u" * 8000},
        {"role": "assistant", "content": "[call read_text]"},
        {"role": "tool", "name": "read_text", "content": "L" * 40000},
    ]


def test_trim_tool_outputs_keeps_recent_tool_when_user_over_budget():
    msgs = _over_budget_tool_msgs()
    plan = ContextBudget(budget_tokens=1000, strategy="trim_tool_outputs", keep_recent_tools=1).plan(msgs)
    assert "tool" in [m["role"] for m in plan.messages]
    assert plan.dropped_tool_indices == []
    assert plan.fits is False  # mandatory (system+user) already over budget
    assert 3 in plan.trimmed_indices
    out = plan.messages[-1]
    assert out["role"] == "tool"
    assert "truncated by context budget" in out["content"]
    assert len(out["content"]) < len(msgs[3]["content"])
    assert message_tokens(out) <= 800 + 16


def test_trim_tool_outputs_excerpt_cut_fits_under_budget():
    msgs = _over_budget_tool_msgs()
    plan = ContextBudget(budget_tokens=5000, strategy="trim_tool_outputs", keep_recent_tools=1).plan(msgs)
    assert plan.fits is True
    assert plan.dropped_tool_indices == []
    # 445649: the assistant turn is kept together with its (protected, excerpted) tool result;
    # an orphan role=tool message would be rejected by OpenAI-compatible providers.
    assert [m["role"] for m in plan.messages] == ["system", "user", "assistant", "tool"]


def test_trim_tool_outputs_excerpt_zero_restores_legacy_drop():
    msgs = _over_budget_tool_msgs()
    plan = ContextBudget(
        budget_tokens=1000, strategy="trim_tool_outputs", keep_recent_tools=1, tool_excerpt_tokens=0
    ).plan(msgs)
    assert [m["role"] for m in plan.messages] == ["system", "user"]
    assert plan.dropped_tool_indices == [3]


def test_dropped_tool_indices_reported_when_no_protection():
    msgs = _over_budget_tool_msgs()
    plan = ContextBudget(budget_tokens=1000, strategy="trim_tool_outputs", keep_recent_tools=0).plan(msgs)
    assert plan.dropped_tool_indices == [3]


def test_tool_excerpt_tokens_config_and_teardown(tmp_path: Path):
    cfg = tmp_path / "plugins" / "context" / "config.json"
    cfg.parent.mkdir(parents=True)
    cfg.write_text(json.dumps({"budget_tokens": 100, "tool_excerpt_tokens": 400}), encoding="utf-8")
    plugin = ContextBudget()
    plugin.load(PluginCtx(root=tmp_path))
    assert plugin.tool_excerpt_tokens == 400 and plugin.health()["ok"] is True
    plugin.teardown()
    assert plugin.tool_excerpt_tokens == DEFAULT_CONFIG["tool_excerpt_tokens"]
