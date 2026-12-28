"""B-34 回归: 可恢复工具错误不使 run 失败；guardrail deny/halt 仍 fail-closed。"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

from terminus.agent import Agent
from terminus.guardrail import PolicyGuardrail
from terminus.providers.mock import MockProvider
from terminus.session import Session
from terminus.tool import BaseTool, ToolResult
from terminus.trace import Trace


class FlakyReadTool(BaseTool):
    name = "read_text"
    schema = {"args": {"path": "str"}}
    read_only = True
    risk = "read"

    async def call(self, args: dict, ctx) -> ToolResult:
        if str(args.get("path") or "") == "missing.txt":
            return ToolResult(ok=False, output="", error="not a readable file: 'missing.txt'")
        return ToolResult(ok=True, output=str(args.get("path") or ""))


def _policy(tmp_path: Path) -> Path:
    p = tmp_path / "policy.json"
    p.write_text(
        json.dumps(
            {
                "version": 1,
                "deny_by_default": True,
                "allow": {"write": ["logs/"], "net": [], "deliver": ["logs/"]},
                "budget": {"max_steps": 8, "max_tool_calls": 50, "max_cost_usd": 0.5},
            }
        ),
        encoding="utf-8",
    )
    return p


def _run(tmp_path: Path, steps, tools):
    agent = Agent(
        name="b34",
        instructions="You are a test agent.",
        model=MockProvider(steps=steps),
        tools=tools,
        guardrails=[PolicyGuardrail(path=_policy(tmp_path))],
        max_steps=8,
    )
    return asyncio.run(agent.run("do task", Session("b34"), Trace("b34-trace")))


def test_recoverable_tool_error_does_not_fail_run(tmp_path):
    steps = [
        {"content": "read", "tool_call": {"name": "read_text", "args": {"path": "missing.txt"}}},
        {"content": "done", "tool_call": None},
    ]
    result = _run(tmp_path, steps, [FlakyReadTool()])
    assert result.exit == 0, "可恢复工具错后模型仍给出最终答案，exit 应为 0"


def test_max_steps_without_final_answer_still_fails(tmp_path):
    steps = [
        {"content": "loop", "tool_call": {"name": "read_text", "args": {"path": "ok.txt"}}}
        for _ in range(8)
    ]
    result = _run(tmp_path, steps, [FlakyReadTool()])
    assert result.exit != 0, "无最终答案（max_steps）仍应 exit != 0"


def test_guardrail_deny_still_fails(tmp_path):
    # deny_by_default: write outside allowlist => deny, exit != 0
    class WriteEscape(BaseTool):
        name = "write_file"
        schema = {"args": {"path": "str", "content": "str"}}
        read_only = False
        risk = "write"

        async def call(self, args: dict, ctx) -> ToolResult:
            return ToolResult(ok=True, output="x")

    steps = [
        {"content": "write", "tool_call": {"name": "write_file", "args": {"path": "escape.txt", "content": "p"}}},
        {"content": "done", "tool_call": None},
    ]
    result = _run(tmp_path, steps, [WriteEscape()])
    assert result.exit != 0, "guardrail deny 仍必须 fail-closed（exit != 0）"
