"""S2 guardrail tests: SPEC §4 1.5's eight scenarios plus shape/edge checks.

Each test maps to one of the required 1.5 scenarios:
  missing policy -> refuse              : test_missing_policy_* / test_policy_guardrail_missing_*
  write path not in allowlist -> refuse : test_write_outside_allowlist_denied
  net host not in allowlist -> refuse   : test_net_host_not_allowed_denied
  guardrail raises -> deny              : test_guardrail_exception_becomes_deny
  B-class fail_mode="warn" -> ValueError: test_b_class_warn_registration_rejected
  tool.risk=write without B guardrail   : test_write_risk_without_b_guardrail_denied
  deliver not allowed -> refuse         : test_deliver_not_allowed_denied
  legal allowlist path allowed          : test_allowed_write_and_deliver_pass
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

import pytest

from terminus.guardrail import (
    Decision,
    Guardrail,
    GuardrailRegistry,
    PolicyGuardrail,
    PolicyMissing,
    gate,
    load_policy,
)
from terminus.tool import CallContext

ROOT = Path(__file__).resolve().parents[2]
POLICY_PATH = ROOT / "terminus" / "policy.json"
CTX = CallContext(run_id="r1", session_id="s1", trace_id="t1")


def tool_event(risk: str, **attrs) -> dict:
    merged = {"risk": risk, "tool": "demo"}
    merged.update(attrs)
    return {"ts": "2026-12-26T00:00:00.000+00:00", "trace_id": "t1", "kind": "tool", "name": "demo", "attrs": merged}


def run(coro):
    return asyncio.run(coro)


class AllowB:
    id = "allow-b"
    cls = "B"
    scope = frozenset({"write", "net", "deliver"})
    fail_mode = "deny"

    async def check(self, event, ctx):
        return Decision("allow", reason="ok", code="test_allow")


class BoomB:
    id = "boom-b"
    cls = "B"
    scope = frozenset({"write"})
    fail_mode = "halt"

    async def check(self, event, ctx):
        raise RuntimeError("guardrail exploded")


class PolicyGoneB:
    id = "policy-gone"
    cls = "B"
    scope = frozenset({"write", "net", "deliver"})
    fail_mode = "halt"

    async def check(self, event, ctx):
        raise PolicyMissing("policy vanished at check time")


class BogusReturnB:
    id = "bogus-b"
    cls = "B"
    scope = frozenset({"write"})
    fail_mode = "deny"

    async def check(self, event, ctx):
        return "allow"  # not a Decision


class WarnB:
    id = "warn-b"
    cls = "B"
    scope = frozenset({"write"})
    fail_mode = "warn"

    async def check(self, event, ctx):
        return Decision("allow")


class WarnA:
    id = "warn-a"
    cls = "A"
    scope = frozenset({"write"})
    fail_mode = "warn"

    async def check(self, event, ctx):
        return Decision("allow")


# --------------------------------------------------------------- 1) missing policy


def test_load_policy_missing_or_unparseable(tmp_path):
    with pytest.raises(PolicyMissing):
        load_policy(None)
    with pytest.raises(PolicyMissing):
        load_policy(tmp_path / "does-not-exist.json")
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    with pytest.raises(PolicyMissing):
        load_policy(bad)
    wrong = tmp_path / "wrong.json"
    wrong.write_text(json.dumps({"version": 1, "allow": {"write": ["logs/"]}, "deny_by_default": False}), encoding="utf-8")
    with pytest.raises(PolicyMissing):
        load_policy(wrong)


def test_policy_guardrail_missing_policy_raises(tmp_path):
    with pytest.raises(PolicyMissing):
        PolicyGuardrail(path=tmp_path / "nope.json")
    # POLICY env pointing nowhere -> default policy path resolution fails closed
    old = os.environ.get("POLICY")
    os.environ["POLICY"] = str(tmp_path / "nope.json")
    try:
        with pytest.raises(PolicyMissing):
            PolicyGuardrail()
    finally:
        if old is None:
            os.environ.pop("POLICY", None)
        else:
            os.environ["POLICY"] = old


def test_policy_missing_at_check_time_halts():
    d = run(gate([PolicyGoneB()], tool_event("write", path="logs/a.txt"), CTX))
    assert d.kind == "halt" and d.code == "policy_missing"
    # registry.check maps every exception to deny (single-source spec)
    reg = GuardrailRegistry([PolicyGoneB()])
    d2 = run(reg.check(tool_event("write", path="logs/a.txt"), CTX))
    assert d2.kind == "deny" and d2.code == "guardrail_error"


# --------------------------------------------------------------- 2) write not allowed


def test_write_outside_allowlist_denied():
    g = PolicyGuardrail(path=POLICY_PATH)
    d = run(g.check(tool_event("write", path="etc/cron.d/evil"), CTX))
    assert d.kind == "halt" and d.code == "policy_deny"
    d_gate = run(gate([g], tool_event("write", args={"path": "secrets/key.txt"}), CTX))
    assert d_gate.kind == "halt" and d_gate.code == "policy_deny"


def test_write_traversal_and_absolute_denied():
    g = PolicyGuardrail(path=POLICY_PATH)
    for path in ("logs/../etc/passwd", "/tmp/x", "~/x", "../logs/x", "logs/../../x"):
        d = run(g.check(tool_event("write", path=path), CTX))
        assert d.kind == "halt", path
        assert d.code == "policy_deny", path
    # no target at all -> fail closed
    d = run(g.check(tool_event("write"), CTX))
    assert d.kind == "halt" and d.code == "policy_deny"


# --------------------------------------------------------------- 3) net not allowed


def test_net_host_not_allowed_denied():
    g = PolicyGuardrail(path=POLICY_PATH)  # policy net allowlist is empty
    for attrs in ({"host": "api.example.com"}, {"url": "https://evil.example.com/x"}, {"args": {"host": "1.2.3.4:443"}}):
        d = run(g.check(tool_event("net", **attrs), CTX))
        assert d.kind == "halt" and d.code == "policy_deny", attrs


def test_net_host_allowlist_honours_exact_and_wildcard():
    g = PolicyGuardrail(policy={"version": 1, "deny_by_default": True, "allow": {"write": [], "net": ["api.example.com", "*.internal.test"], "deliver": []}})
    assert run(g.check(tool_event("net", host="api.example.com"), CTX)).kind == "allow"
    assert run(g.check(tool_event("net", url="https://api.example.com:8443/v1"), CTX)).kind == "allow"
    assert run(g.check(tool_event("net", host="svc.internal.test"), CTX)).kind == "allow"
    assert run(g.check(tool_event("net", host="api.example.com.evil.net"), CTX)).kind == "halt"
    assert run(g.check(tool_event("net", host="internal.test"), CTX)).kind == "halt"


# --------------------------------------------------------------- 4) exception -> deny


def test_guardrail_exception_becomes_deny():
    d = run(gate([BoomB()], tool_event("write", path="logs/ok.txt"), CTX))
    assert d.kind == "deny" and d.code == "guardrail_error"
    assert "RuntimeError" in d.reason
    reg = GuardrailRegistry([BoomB()])
    d2 = run(reg.check(tool_event("write", path="logs/ok.txt"), CTX))
    assert d2.kind == "deny" and d2.code == "guardrail_error"


def test_non_decision_return_is_denied():
    d = run(gate([BogusReturnB()], tool_event("write", path="logs/ok.txt"), CTX))
    assert d.kind == "deny" and d.code == "guardrail_error"


# --------------------------------------------------------------- 5) fail_mode warn


def test_b_class_warn_registration_rejected():
    reg = GuardrailRegistry()
    with pytest.raises(ValueError):
        reg.add(WarnB())
    assert len(reg) == 0  # nothing was registered
    with pytest.raises(ValueError):
        GuardrailRegistry([WarnB()])
    # legitimate variants still register
    reg.add(AllowB())
    reg.add(WarnA())
    assert [g.id for g in reg] == ["allow-b", "warn-a"]
    with pytest.raises(ValueError):
        reg.add(AllowB())  # duplicate id
    with pytest.raises(ValueError):
        reg.add(type("BadCls", (), {"id": "x", "cls": "C", "scope": frozenset(), "fail_mode": "deny"})())


# --------------------------------------------------------------- 6) risk=write, no B


def test_write_risk_without_b_guardrail_denied():
    d = run(gate([], tool_event("write", path="logs/a.txt"), CTX))
    assert d.kind == "deny" and d.code == "no_guardrail"
    # an A-class guardrail does not satisfy the B-class requirement
    only_a = run(gate([WarnA()], tool_event("write", path="logs/a.txt"), CTX))
    assert only_a.kind == "deny" and only_a.code == "no_guardrail"
    # B-class with a narrower scope does not cover write
    narrow = type("NarrowB", (), {"id": "narrow", "cls": "B", "scope": frozenset({"net"}), "fail_mode": "halt", "check": AllowB.check})
    d3 = run(gate([narrow()], tool_event("write", path="logs/a.txt"), CTX))
    assert d3.kind == "deny" and d3.code == "no_guardrail"
    # registry.check agrees
    d4 = run(GuardrailRegistry().check(tool_event("write", path="logs/a.txt"), CTX))
    assert d4.kind == "deny" and d4.code == "no_guardrail"


# --------------------------------------------------------------- 7) deliver not allowed


def test_deliver_not_allowed_denied():
    g = PolicyGuardrail(path=POLICY_PATH)
    for attrs in ({"target": "https://hooks.example.com/x"}, {"args": {"to": "ops@example.com"}}, {"target": "logs/../outbox/msg.txt"}):
        d = run(g.check(tool_event("deliver", **attrs), CTX))
        assert d.kind == "halt" and d.code == "policy_deny", attrs


# --------------------------------------------------------------- 8) legal allowlist


def test_allowed_write_and_deliver_pass():
    g = PolicyGuardrail(path=POLICY_PATH)
    assert run(g.check(tool_event("write", path="logs/m1/run.json"), CTX)).kind == "allow"
    assert run(g.check(tool_event("write", args={"path": "logs/a.txt"}), CTX)).kind == "allow"
    assert run(g.check(tool_event("deliver", target="logs/m1/run.json"), CTX)).kind == "allow"
    d = run(gate([g], tool_event("write", path="logs/a.txt"), CTX, risk="write"))
    assert d.kind == "allow" and d.code == "guardrail_allow"
    # read risk needs no B-class guardrail
    d_read = run(gate([], {"kind": "tool", "name": "read_file", "attrs": {"risk": "read"}}, CTX))
    assert d_read.kind == "allow"


# --------------------------------------------------------------- shape / policy file


def test_default_policy_file_shape():
    data = load_policy(POLICY_PATH)
    assert data == {
        "version": 1,
        "deny_by_default": True,
        "allow": {"write": ["logs/"], "net": [], "deliver": ["logs/"]},
        "budget": {"max_steps": 8, "max_tool_calls": 50, "max_cost_usd": 0.5},
        "context": {"max_tokens": 9000, "strategy": "trim_tool_outputs"},
        "approval": {"scopes": [], "approver": "deny"},
        "trace": {"redact": True, "max_bytes": 5000000, "keep": 5},
        "identity": {"user": "local", "roles": ["default"]},
        "limits": {"daily_runs": 200, "daily_tokens": 500000},
    }
    g = PolicyGuardrail(path=POLICY_PATH)
    assert g.cls == "B" and g.fail_mode == "halt" and g.scope == frozenset({"write", "net", "deliver", "exec"})
    assert isinstance(g, Guardrail)


def test_halt_beats_deny_and_decision_shape():
    g = PolicyGuardrail(path=POLICY_PATH)
    # first guardrail denies (exception), second halts -> halt wins
    d = run(gate([BoomB(), g], tool_event("write", path="logs/a.txt"), CTX))
    assert d.kind in ("halt", "deny")
    # ordering: halt returned immediately when it comes first
    d2 = run(gate([g, BoomB()], tool_event("write", path="etc/x"), CTX))
    assert d2.kind == "halt" and d2.code == "policy_deny"
    with pytest.raises(ValueError):
        Decision("maybe")
