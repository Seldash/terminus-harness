"""Agent + RunResult (core 1, SPEC §2).

The run loop does exactly four things per step:
  1. call the model
  2. if the reply carries a tool_call, pass it through gate() before any side effect
  3. record a trace span (model / tool / guardrail / handoff kinds)
  4. append a Turn
At most MAX_STEPS (24) steps; policy budget.max_steps sets a lower cap. A guardrail deny/halt (or fatal error: model/guardrail/unknown tool/
bad args/max_steps) makes exit != 0; recoverable ToolResult.ok=False alone does not.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .guardrail import gate
from .session import Session, Turn
from .tool import CallContext, call_tool
from .trace import now_iso

MAX_STEPS = 24


@dataclass
class RunResult:
    exit: int
    turns: int
    trace_path: str = ""


@dataclass
class Agent:
    name: str
    instructions: str
    model: object
    tools: list = field(default_factory=list)
    guardrails: list = field(default_factory=list)
    handoffs: list = field(default_factory=list)
    max_steps: int = MAX_STEPS

    def _tool(self, name: str):
        for t in self.tools:
            if getattr(t, "name", None) == name:
                return t
        return None

    @staticmethod
    def _turn(session: Session, trace, role: str, content: str, name: str = "") -> Turn:
        """Append a Turn and record its replay witness event (role + content in attrs)."""
        turn = Turn(role=role, content=content, ts=now_iso(), name=name)
        session.append(turn)
        attrs = {"role": turn.role, "content": turn.content, "ts": turn.ts}
        if turn.name:
            attrs["name"] = turn.name
        trace.record({"kind": "model", "name": "turn", "attrs": attrs})
        return turn

    @staticmethod
    def _fail(trace, name: str, step: int, code: str, reason: str) -> None:
        """Record a fail-closed guardrail event (never carries role+content)."""
        trace.record(
            {
                "kind": "guardrail",
                "name": name,
                "attrs": {
                    "step": step,
                    "code": code,
                    "reason": str(reason)[:500],
                    "decision": "error",
                },
            }
        )

    async def run(self, user_input: str, session: Session, trace) -> RunResult:
        exit_code = 0
        ctx = CallContext(run_id=f"run-{trace.trace_id}", session_id=session.id, trace_id=trace.trace_id)
        messages = [
            {"role": "system", "content": self.instructions},
            {"role": "user", "content": user_input},
        ]
        self._turn(session, trace, "user", user_input)
        for h in self.handoffs:
            trace.record(
                {
                    "kind": "handoff",
                    "name": str(getattr(h, "name", "handoff")),
                    "attrs": {
                        "target": str(getattr(h, "target", "")),
                        "description": str(getattr(h, "description", "")),
                    },
                }
            )

        try:
            limit = int(self.max_steps or MAX_STEPS)
        except (TypeError, ValueError):
            limit = MAX_STEPS
        limit = max(1, min(limit, MAX_STEPS))

        for step in range(1, limit + 1):
            # 1) model
            try:
                with trace.span("model", self.name, step=step, messages=len(messages)) as sp:
                    reply = await self.model.complete(messages, list(self.tools))
                    if not isinstance(reply, dict):
                        raise TypeError(f"provider returned {type(reply).__name__}, expected dict")
                    content = str(reply.get("content") or "")
                    tool_call = reply.get("tool_call")
                    sp.set(
                        content_len=len(content),
                        tool_call=(tool_call.get("name") if isinstance(tool_call, dict) else None),
                    )
            except Exception as exc:  # noqa: BLE001 - fail-closed boundary
                self._fail(trace, "model_error", step, "model_error", f"{type(exc).__name__}: {exc}")
                exit_code = 1
                break

            if tool_call is None:
                # final answer
                self._turn(session, trace, "assistant", content)
                messages.append({"role": "assistant", "content": content})
                break

            if not isinstance(tool_call, dict) or not isinstance(tool_call.get("name"), str) or not tool_call["name"]:
                self._fail(trace, "bad_tool_call", step, "bad_tool_call", f"invalid tool_call: {tool_call!r}")
                exit_code = 1
                break
            args = tool_call.get("args") or {}
            if not isinstance(args, dict):
                self._fail(trace, "bad_tool_args", step, "bad_tool_args", "tool_call.args must be an object")
                exit_code = 1
                break

            tool_name = tool_call["name"]
            assistant_text = content or f"[call {tool_name}]"
            self._turn(session, trace, "assistant", assistant_text)
            messages.append({"role": "assistant", "content": assistant_text})

            tool = self._tool(tool_name)
            if tool is None:
                self._fail(trace, "unknown_tool", step, "unknown_tool", f"no tool named {tool_name!r}")
                exit_code = 1
                break

            # 2) guardrail gate BEFORE any side effect
            event = {
                "kind": "tool",
                "name": tool.name,
                "attrs": {"risk": tool.risk, "tool": tool.name, "args": args, "step": step},
            }
            try:
                decision = await gate(self.guardrails, event, ctx, risk=tool.risk)
            except Exception as exc:  # noqa: BLE001 - gate maps its own errors; last-resort boundary
                self._fail(trace, "guardrail_error", step, "guardrail_error", f"{type(exc).__name__}: {exc}")
                exit_code = 1
                break

            # 3) guardrail span (kind=guardrail)
            with trace.span(
                "guardrail",
                "gate",
                step=step,
                tool=tool.name,
                risk=tool.risk,
                decision=decision.kind,
                code=decision.code,
                reason=decision.reason,
            ):
                pass

            if decision.kind != "allow":
                blocked = f"blocked: {decision.code}: {decision.reason}"
                self._turn(session, trace, "tool", blocked, name=tool.name)
                messages.append({"role": "tool", "name": tool.name, "content": blocked})
                exit_code = 1
                if decision.kind == "halt":
                    break  # halt terminates the request immediately
                continue  # deny: no side effect; model may recover

            # side effect, fail-closed via call_tool
            try:
                with trace.span("tool", tool.name, step=step, risk=tool.risk) as sp:
                    result = await call_tool(tool, args, ctx)
                    sp.set(ok=bool(result.ok), error=str(result.error)[:200], output_len=len(result.output or ""))
            except Exception as exc:  # noqa: BLE001 - belt and braces
                self._fail(trace, "tool_error", step, "tool_error", f"{type(exc).__name__}: {exc}")
                exit_code = 1
                break

            outcome = result.output if result.ok else f"error: {result.error}"
            # 4) turn
            self._turn(session, trace, "tool", outcome, name=tool.name)
            messages.append({"role": "tool", "name": tool.name, "content": outcome})
            # Recoverable ToolResult.ok=False is a trace-recorded observation, not a
            # terminal failure; guardrail deny/halt above still sets exit=1.
        else:
            # step budget exhausted without a final answer
            self._fail(trace, "max_steps", limit, "max_steps", f"no final answer within {limit} steps")
            exit_code = 1

        return RunResult(exit=exit_code, turns=len(session.turns))
