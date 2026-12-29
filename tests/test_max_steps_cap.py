"""B-56 regression: policy/agent max_steps above 8 is honoured (MAX_STEPS ceiling 24)."""
from __future__ import annotations

import asyncio

from terminus.agent import MAX_STEPS, Agent
from terminus.providers.mock import MockProvider
from terminus.session import Session
from terminus.tool import BaseTool, ToolResult
from terminus.trace import Trace


class EchoTool(BaseTool):
    name = "echo"
    schema = {"args": {"v": "str"}}
    read_only = True
    risk = "read"

    async def call(self, args: dict, ctx) -> ToolResult:
        return ToolResult(ok=True, output=str(args.get("v", "")))


def _steps(n: int):
    steps = [{"content": "t", "tool_call": {"name": "echo", "args": {"v": str(i)}}} for i in range(n)]
    steps.append({"content": "done", "tool_call": None})
    return steps


def test_max_steps_above_eight_is_honoured():
    assert MAX_STEPS >= 24
    agent = Agent(name="s", instructions="i", model=MockProvider(steps=_steps(11)),
                  tools=[EchoTool()], max_steps=12)
    result = asyncio.run(agent.run("go", Session("s"), Trace("t")))
    assert result.exit == 0 and result.turns >= 23


def test_default_ceiling_is_honoured_at_24():
    assert MAX_STEPS == 24
    agent = Agent(name="s", instructions="i", model=MockProvider(steps=_steps(30)),
                  tools=[EchoTool()], max_steps=100)
    result = asyncio.run(agent.run("go", Session("s"), Trace("t")))
    assert result.exit != 0  # hits the 24-step ceiling
