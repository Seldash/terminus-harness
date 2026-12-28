"""MockProvider: deterministic, zero-network, zero-randomness scripted provider.

Each ``complete()`` call consumes the next step of the task script:
    {"content": str, "tool_call": {"name": str, "args": dict} | None}
Once the script is exhausted it answers with empty content and no tool_call.
"""

from __future__ import annotations

from copy import deepcopy


class MockProvider:
    def __init__(self, steps: list[dict] | None = None):
        self.steps = [deepcopy(dict(s)) for s in (steps or [])]
        self.calls = 0

    async def complete(self, messages: list[dict], tools: list) -> dict:
        idx = self.calls
        self.calls += 1
        if idx >= len(self.steps):
            return {"content": "", "tool_call": None}
        step = deepcopy(self.steps[idx])
        if not isinstance(step, dict):
            raise ValueError(f"mock step {idx}: expected object, got {type(step).__name__}")
        content = str(step.get("content") or "")
        tool_call = step.get("tool_call")
        if tool_call is not None:
            if not isinstance(tool_call, dict) or not isinstance(tool_call.get("name"), str):
                raise ValueError(f"mock step {idx}: tool_call must be {{'name': str, 'args': dict}}")
            args = tool_call.get("args") or {}
            if not isinstance(args, dict):
                raise ValueError(f"mock step {idx}: tool_call.args must be an object")
            tool_call = {"name": tool_call["name"], "args": deepcopy(args)}
        return {"content": content, "tool_call": tool_call}
