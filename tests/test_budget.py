"""Budget gate tests (总纲 D6 / L4)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from terminus import run as run_mod
from terminus.budget import (
    BudgetExceeded,
    count_planned_tool_calls,
    load_budget,
    postcheck,
    precheck,
)

ROOT = Path(__file__).resolve().parents[1]
POLICY = ROOT / "terminus" / "policy.json"


def test_load_budget_empty_and_partial():
    assert load_budget({}) == {}
    assert load_budget({"budget": {"max_tool_calls": 2}}) == {"max_tool_calls": 2}


@pytest.mark.parametrize(
    "bad",
    [
        {"budget": []},
        {"budget": {"max_tool_calls": -1}},
        {"budget": {"unknown_key": 1}},
        {"budget": {"max_steps": "8"}},
        {"budget": {"max_steps": True}},
    ],
)
def test_load_budget_rejects_invalid(bad):
    with pytest.raises(ValueError):
        load_budget(bad)


def test_precheck_rejects_planned_over_budget():
    task = {
        "steps": [
            {"content": "a", "tool_call": {"name": "x"}},
            {"content": "b", "tool_call": {"name": "y"}},
            {"content": "c", "tool_call": None},
        ]
    }
    assert count_planned_tool_calls(task) == 2
    precheck(task, {"max_tool_calls": 2})
    with pytest.raises(BudgetExceeded) as ei:
        precheck(task, {"max_tool_calls": 1})
    assert ei.value.code == "budget_exceeded"


def test_postcheck_calls_and_cost():
    postcheck(5, 0.4, {"max_tool_calls": 5, "max_cost_usd": 0.5})
    with pytest.raises(BudgetExceeded):
        postcheck(6, 0.0, {"max_tool_calls": 5})
    with pytest.raises(BudgetExceeded):
        postcheck(1, 0.6, {"max_cost_usd": 0.5})


def test_default_policy_budget_allows_smoke_task():
    policy = json.loads(POLICY.read_text(encoding="utf-8"))
    budget = load_budget(policy)
    assert budget["max_steps"] >= 4 and budget["max_tool_calls"] >= 3
    task = json.loads((ROOT / "tasks" / "t1_smoke.json").read_text(encoding="utf-8"))
    precheck(task, budget)


def test_run_refuses_task_over_budget_without_side_effects(tmp_path, monkeypatch):
    pol = tmp_path / "policy.json"
    pol.write_text(
        json.dumps(
            {
                "version": 1,
                "deny_by_default": True,
                "allow": {"write": ["logs/"], "net": [], "deliver": ["logs/"]},
                "budget": {"max_tool_calls": 1},
            }
        ),
        encoding="utf-8",
    )
    task = tmp_path / "task.json"
    task.write_text(
        json.dumps(
            {
                "name": "over-budget",
                "steps": [
                    {"content": "a", "tool_call": {"name": "read_file", "args": {"path": "task.json"}}},
                    {"content": "b", "tool_call": {"name": "read_file", "args": {"path": "task.json"}}},
                ],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("POLICY", str(pol))
    rc = run_mod.main(["--task", str(task)])
    assert rc == 4
    assert not (tmp_path / "logs").exists() and not (tmp_path / "traces").exists()


def test_run_refuses_invalid_budget_as_policy_error(tmp_path, monkeypatch):
    pol = tmp_path / "policy.json"
    pol.write_text(
        json.dumps(
            {
                "version": 1,
                "deny_by_default": True,
                "allow": {"write": ["logs/"], "net": [], "deliver": ["logs/"]},
                "budget": {"max_steps": -1},
            }
        ),
        encoding="utf-8",
    )
    task = tmp_path / "task.json"
    task.write_text(json.dumps({"name": "t", "steps": [{"content": "x", "tool_call": None}]}), encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("POLICY", str(pol))
    assert run_mod.main(["--task", str(task)]) == 3
