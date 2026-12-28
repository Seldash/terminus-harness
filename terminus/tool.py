"""Tool surface: ToolResult / CallContext / Tool protocol, fail-closed by design.

Fail-closed rule: a tool that raises (or returns a non-ToolResult) must surface
as ToolResult(ok=False, error=...), never as an exception escaping the run loop.
Use ``call_tool`` or subclass ``BaseTool`` to get that automatically.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable

RISKS = ("read", "write", "net", "deliver", "exec")


@dataclass
class ToolResult:
    ok: bool
    output: str
    error: str = ""


@dataclass
class CallContext:
    run_id: str
    session_id: str
    trace_id: str


@runtime_checkable
class Tool(Protocol):
    name: str
    schema: dict
    read_only: bool
    risk: str  # read|write|net|deliver

    async def call(self, args: dict, ctx: CallContext) -> ToolResult: ...


def _fail(exc: BaseException) -> ToolResult:
    return ToolResult(ok=False, output="", error=f"{type(exc).__name__}: {exc}")


def _coerce(result: object) -> ToolResult:
    if isinstance(result, ToolResult):
        return result
    return ToolResult(ok=False, output="", error=f"invalid tool result type: {type(result).__name__}")


async def call_tool(tool, args: dict, ctx: CallContext) -> ToolResult:
    """Fail-closed invocation: any exception (or bad return) -> ToolResult(ok=False)."""
    try:
        result = await tool.call(args, ctx)
    except Exception as exc:  # noqa: BLE001 - fail-closed boundary
        return _fail(exc)
    return _coerce(result)


class BaseTool:
    """Optional ABC: subclass and define names/attrs + ``async def call``.

    ``__init_subclass__`` wraps the subclass ``call`` so exceptions become
    ``ToolResult(ok=False)`` even when callers do ``await tool.call(...)``.
    """

    name: str = ""
    schema: dict = {}
    read_only: bool = True
    risk: str = "read"

    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__(**kwargs)
        risk = cls.__dict__.get("risk")
        if risk is not None and risk not in RISKS:
            raise ValueError(f"invalid tool risk {risk!r}; must be one of {RISKS}")
        fn = cls.__dict__.get("call")
        if fn is None or getattr(fn, "__fail_closed__", False):
            return

        async def call(self, args: dict, ctx: CallContext) -> ToolResult:
            try:
                result = await fn(self, args, ctx)
            except Exception as exc:  # noqa: BLE001 - fail-closed boundary
                return _fail(exc)
            return _coerce(result)

        setattr(call, "__fail_closed__", True)
        setattr(call, "__wrapped__", fn)
        call.__name__ = getattr(fn, "__name__", "call")
        call.__doc__ = getattr(fn, "__doc__", None)
        cls.call = call

    async def call(self, args: dict, ctx: CallContext) -> ToolResult:  # pragma: no cover
        return ToolResult(ok=False, output="", error="not implemented")
