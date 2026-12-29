"""445649: trim_tool_outputs fallback must keep assistant(tool_calls) <-> tool pairing.

Bug (B-24b cal9000/cal12000 L3): `_select_trim_tool_outputs` fallback dropped the oldest
non-mandatory message one by one; when it dropped an assistant turn but kept its following
`role=tool` result, OpenAI-compatible providers rejected the request with
`HTTP 400: Messages with role 'tool' must be a response to a preceding message with 'tool_calls'`.
"""

from __future__ import annotations

import json

import pytest

from terminus.plugins.context import ContextBudget
from terminus.providers.openai_compat import messages_to_openai


def _paired_msgs() -> list[dict]:
    return [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "do the task"},
        {"role": "assistant", "content": "[call read_file]"},
        {"role": "tool", "name": "read_file", "content": "X" * 4000},
        {"role": "assistant", "content": "[call write_file]"},
        {"role": "tool", "name": "write_file", "content": "Y" * 4000},
        {"role": "user", "content": "next"},
    ]


def _assert_no_orphan_tool(plan, msgs) -> None:
    kept = plan.kept_indices
    for pos, idx in enumerate(kept):
        if msgs[idx]["role"] == "tool":
            assert pos > 0 and msgs[kept[pos - 1]]["role"] == "assistant", (
                f"orphan tool kept at {idx}; kept={kept}"
            )


def test_fallback_drops_assistant_and_tool_pair_together():
    msgs = _paired_msgs()
    plan = ContextBudget(budget_tokens=40, strategy="trim_tool_outputs", keep_recent_tools=0).plan(msgs)
    _assert_no_orphan_tool(plan, msgs)
    # the oldest pair (assistant 2 + tool 3) is dropped as a unit, not the assistant alone;
    # with keep_recent_tools=0 the newer tool output (5) is excerpted, so that pair can stay
    assert 2 not in plan.kept_indices and 3 not in plan.kept_indices
    assert plan.dropped_indices == [1, 2, 3] and plan.trimmed_indices == [5]
    assert [m["role"] for m in plan.messages] == ["system", "assistant", "tool", "user"]


def test_protected_tool_is_excerpted_not_orphaned():
    msgs = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "u1"},
        {"role": "assistant", "content": "[call read_file]"},
        {"role": "tool", "name": "read_file", "content": "X" * 4000},
        {"role": "user", "content": "next"},
    ]
    plan = ContextBudget(budget_tokens=300, strategy="trim_tool_outputs", keep_recent_tools=1).plan(msgs)
    _assert_no_orphan_tool(plan, msgs)
    roles = [m["role"] for m in plan.messages]
    assert roles == ["system", "assistant", "tool", "user"]
    assert 2 in plan.kept_indices and 3 in plan.kept_indices
    assert plan.fits is True


def test_tiny_budget_drops_protected_pair_when_excerpt_impossible():
    msgs = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "u1"},
        {"role": "assistant", "content": "[call read_file]"},
        {"role": "tool", "name": "read_file", "content": "X" * 2000},
        {"role": "user", "content": "next"},
    ]
    plan = ContextBudget(budget_tokens=40, strategy="trim_tool_outputs", keep_recent_tools=1).plan(msgs)
    _assert_no_orphan_tool(plan, msgs)
    assert [m["role"] for m in plan.messages] == ["system", "user"]
    assert plan.dropped_tool_indices == [3]


@pytest.mark.parametrize("budget", [5, 20, 40, 80, 120, 200, 300, 600, 1000, 3000])
@pytest.mark.parametrize("keep_recent", [0, 1])
@pytest.mark.parametrize("excerpt", [0, 800])
def test_no_orphan_tool_across_budgets(budget, keep_recent, excerpt):
    msgs = _paired_msgs()
    snapshot = json.loads(json.dumps(msgs))
    plan = ContextBudget(
        budget_tokens=budget, strategy="trim_tool_outputs",
        keep_recent_tools=keep_recent, tool_excerpt_tokens=excerpt,
    ).plan(msgs)
    _assert_no_orphan_tool(plan, msgs)
    assert msgs == snapshot  # input untouched
    # kept + dropped partition all original indices
    assert sorted(plan.kept_indices + plan.dropped_indices) == list(range(len(msgs)))


def test_openai_conversion_aligns_issued_calls_after_front_pairs_dropped():
    # pair 1 (t1) was trimmed away; only the t2 pair remains in messages
    msgs = [
        {"role": "system", "content": "s"},
        {"role": "user", "content": "u"},
        {"role": "assistant", "content": "[call t2]"},
        {"role": "tool", "name": "t2", "content": "result-2"},
    ]
    issued = [{"name": "t1", "args": {"a": 1}}, {"name": "t2", "args": {"b": 2}}]
    out = messages_to_openai(msgs, issued)
    asst = [m for m in out if m["role"] == "assistant"][0]
    tool = [m for m in out if m["role"] == "tool"][0]
    assert asst["tool_calls"][0]["function"]["name"] == "t2"
    assert asst["tool_calls"][0]["id"] == tool["tool_call_id"]
    assert tool["content"] == "result-2"


# --- 826479: the same no-orphan-tool invariant across drop_oldest / head_tail ---

def _three_pair_msgs() -> list[dict]:
    return [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "u1"},
        {"role": "assistant", "content": "[call t1]"},
        {"role": "tool", "name": "t1", "content": "A" * 800},
        {"role": "assistant", "content": "[call t2]"},
        {"role": "tool", "name": "t2", "content": "B" * 800},
        {"role": "assistant", "content": "[call t3]"},
        {"role": "tool", "name": "t3", "content": "C" * 800},
        {"role": "assistant", "content": "done"},
        {"role": "user", "content": "next"},
    ]


def _mid_tool_msgs() -> list[dict]:
    return [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "u1"},
        {"role": "assistant", "content": "[call read_file]"},
        {"role": "tool", "name": "read_file", "content": "L" * 2000},
    ]


def test_drop_oldest_no_orphan_at_boundary():
    msgs = _paired_msgs()
    plan = ContextBudget(budget_tokens=320, strategy="drop_oldest", keep_recent=2).plan(msgs)
    _assert_no_orphan_tool(plan, msgs)
    assert 5 not in plan.kept_indices  # the boundary orphan from the 840721 audit


def test_head_tail_no_orphan_at_boundary():
    msgs = _three_pair_msgs()
    for budget in (260, 320, 400, 600):
        plan = ContextBudget(budget_tokens=budget, strategy="head_tail", keep_recent=2).plan(msgs)
        _assert_no_orphan_tool(plan, msgs)


@pytest.mark.parametrize("strategy", ["drop_oldest", "head_tail"])
@pytest.mark.parametrize("budget", [20, 40, 60, 80, 120, 160, 200, 260, 320, 400, 600, 800, 1200, 2000])
@pytest.mark.parametrize("keep_recent", [1, 2, 3])
def test_no_orphan_tool_drop_and_head_tail_sweep(strategy, budget, keep_recent):
    for msgs in (_paired_msgs(), _three_pair_msgs(), _mid_tool_msgs()):
        plan = ContextBudget(
            budget_tokens=budget, strategy=strategy, keep_recent=keep_recent,
        ).plan(msgs)
        _assert_no_orphan_tool(plan, msgs)

