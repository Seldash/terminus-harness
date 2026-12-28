"""Run-level budget gate (总纲 D6 / L4 成本预算回路).

阈值只放在 policy.json 的 "budget" 段（单一参数面）：
    {"max_steps": 8, "max_tool_calls": 50, "max_cost_usd": 0.5}

位置约定：本模块在六个 core 原语之外（core 冻结），由 CLI（terminus/run.py）
装配层调用：运行前 precheck（拒绝计划超限的任务，零副作用）、运行后 postcheck
（按实际工具调用数与费用复核）。超限由 run.py 以退出码 4 返回。

判据（不得事后改）：
  * 阈值非法（非数字 / 负数 / 未知键）-> ValueError（装配层转成 policy error，exit 3）
  * precheck / postcheck 超限 -> BudgetExceeded（带 code="budget_exceeded"）
  * 无 budget 段 -> 不做预算限制（向后兼容既有任务）
"""

from __future__ import annotations

_BUDGET_KEYS = ("max_steps", "max_tool_calls", "max_cost_usd")


class BudgetExceeded(Exception):
    """Raised when a task or a run exceeds policy.json:budget."""

    def __init__(self, reason: str, code: str = "budget_exceeded"):
        super().__init__(reason)
        self.code = code
        self.reason = reason


def load_budget(policy: dict) -> dict:
    """Validate and return the budget section (empty dict when absent)."""
    raw = policy.get("budget")
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError("policy.budget must be an object")
    unknown = sorted(set(raw) - set(_BUDGET_KEYS))
    if unknown:
        raise ValueError(f"unknown budget keys: {unknown}; allowed: {list(_BUDGET_KEYS)}")
    out: dict = {}
    for key, value in raw.items():
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"budget.{key} must be a number, got {type(value).__name__}")
        if value < 0:
            raise ValueError(f"budget.{key} must be >= 0, got {value}")
        out[key] = value
    return out


def count_planned_tool_calls(task: dict) -> int:
    steps = task.get("steps") or []
    return sum(1 for s in steps if isinstance(s, dict) and s.get("tool_call"))


def precheck(task: dict, budget: dict) -> None:
    """Refuse a task whose scripted plan already exceeds the budget (no side effects)."""
    if not budget:
        return
    planned_calls = count_planned_tool_calls(task)
    max_calls = budget.get("max_tool_calls")
    if max_calls is not None and planned_calls > int(max_calls):
        raise BudgetExceeded(
            f"planned tool calls {planned_calls} > budget.max_tool_calls {int(max_calls)}"
        )
    planned_steps = len(task.get("steps") or [])
    max_steps = budget.get("max_steps")
    if max_steps is not None and planned_steps > int(max_steps):
        raise BudgetExceeded(
            f"planned steps {planned_steps} > budget.max_steps {int(max_steps)}"
        )


def postcheck(tool_calls_used: int, cost_usd: float, budget: dict) -> None:
    """Verify actual usage against the budget after a run."""
    if not budget:
        return
    max_calls = budget.get("max_tool_calls")
    if max_calls is not None and tool_calls_used > int(max_calls):
        raise BudgetExceeded(
            f"tool calls used {tool_calls_used} > budget.max_tool_calls {int(max_calls)}"
        )
    max_cost = budget.get("max_cost_usd")
    if max_cost is not None and float(cost_usd) > float(max_cost):
        raise BudgetExceeded(
            f"cost used {float(cost_usd):.4f} USD > budget.max_cost_usd {float(max_cost):.4f}"
        )
