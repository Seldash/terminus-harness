"""Tests for ApproverPort / ApprovalGuardrail (P1)."""
from __future__ import annotations

import asyncio

import pytest

from terminus.approver import (
    ApprovalGuardrail,
    CallbackApprover,
    CliApprover,
    DenyApprover,
    build_approval_guardrail,
)
from terminus.guardrail import Decision
from terminus.tool import CallContext

CTX = CallContext(run_id="r1", session_id="s1", trace_id="t1")


def _event(risk="deliver", **attrs):
    merged = {"risk": risk, "tool": "deliver", "step": 1}
    merged.update(attrs)
    return {"ts": "2026-12-26T00:00:00.000+00:00", "trace_id": "t1", "kind": "tool", "name": "deliver", "attrs": merged}


def test_build_returns_none_when_no_scopes():
    assert build_approval_guardrail({}) is None
    assert build_approval_guardrail({"approval": {"scopes": []}}) is None


@pytest.mark.parametrize("bad", [
    {"approval": "x"},
    {"approval": {"scopes": ["nope"]}},
    {"approval": {"scopes": ["deliver"], "approver": "weird"}},
])
def test_build_rejects_bad_config(bad):
    with pytest.raises(ValueError):
        build_approval_guardrail(bad)


def test_approved_allows_with_code():
    g = ApprovalGuardrail(["deliver"], CallbackApprover(lambda req: True, "human:tester"))
    d = asyncio.run(g.check(_event(target="logs/x.json"), CTX))
    assert isinstance(d, Decision) and d.kind == "allow" and d.code == "approved"
    assert "human:tester" in d.reason


def test_denied_halts():
    g = build_approval_guardrail({"approval": {"scopes": ["deliver"], "approver": "deny"}})
    d = asyncio.run(g.check(_event(target="logs/x.json"), CTX))
    assert d.kind == "halt" and d.code == "approval_denied"


def test_other_scope_not_applicable():
    g = ApprovalGuardrail(["deliver"], DenyApprover())
    d = asyncio.run(g.check(_event(risk="write", target="logs/x"), CTX))
    assert d.kind == "allow" and d.code == "not_applicable"


def test_approver_exception_fails_closed():
    def boom(req):
        raise RuntimeError("boom")
    g = ApprovalGuardrail(["deliver"], CallbackApprover(boom))
    d = asyncio.run(g.check(_event(target="logs/x"), CTX))
    assert d.kind == "halt" and d.code == "approval_error"


def test_cli_approver_parses_yes_no():
    assert CliApprover(lambda _: "y").approve({}) is True
    assert CliApprover(lambda _: "no").approve({}) is False
    assert CliApprover(lambda _: "").approve({}) is False
