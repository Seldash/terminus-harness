"""B-20 / G3: 写前凭据门测试（占位豁免 + 真形态 deny + gate 集成）。"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from terminus.credentials import CredentialGuardrail, find_credentials
from terminus.guardrail import PolicyGuardrail, gate
from terminus.tool import CallContext
from terminus import tracelog

ROOT = Path(__file__).resolve().parents[2]
POLICY_PATH = ROOT / "terminus" / "policy.json"
CTX = CallContext(run_id="r1", session_id="s1", trace_id="t1")


def tool_event(risk: str, **attrs) -> dict:
    merged = {"risk": risk, "tool": "demo"}
    merged.update(attrs)
    return {"ts": "2026-12-27T00:00:00.000+00:00", "trace_id": "t1", "kind": "tool", "name": "demo", "attrs": merged}


def run(coro):
    return asyncio.run(coro)


def test_placeholder_examples_not_flagged():
    """文档示例/占位不触发：TEST/example/REDACTED/<...>/低熵占位。"""
    docs = [
        "example: sk-TEST-0000-placeholder",
        "aws key like AKIAIOSFODNN7EXAMPLE",
        "trace shows sk-[REDACTED] after redact",
        "template: ghp_<your_token_here>",
        "cli_0000000000",
    ]
    for s in docs:
        assert find_credentials(s) == [], s


@pytest.mark.parametrize("payload,label", [
    ("key sk-a1b2c3d4e5f6g7h8i9j0k1l2", "sk-"),
    ("ghp_AbCdEfGhIjKlMnOpQrSt", "ghp_"),
    ("AKIAJ2K3L4M5N6P7Q8R9", "AKIA"),
    ("Authorization: Bearer 9f8e7d6c5b4a3210", "Bearer"),
    ("cli_ab12cd34ef56gh78", "cli_"),
])
def test_real_shapes_flagged(payload, label):
    labels = find_credentials(payload)
    assert label in labels, (payload, labels)


def test_guardrail_denies_real_credential_write():
    g = CredentialGuardrail()
    ev = tool_event("write", args={"path": "logs/leak.txt", "content": "token=sk-a1b2c3d4e5f6g7h8i9j0k1l2"})
    d = run(g.check(ev, CTX))
    assert d.kind == "deny" and d.code == "credential_in_args"
    assert "sk-a1b2c3d4" not in d.reason  # 不回显原文


def test_guardrail_allows_clean_write_and_skips_read():
    g = CredentialGuardrail()
    ok = tool_event("write", args={"path": "logs/ok.txt", "content": "hello world"})
    assert run(g.check(ok, CTX)).kind == "allow"
    rd = tool_event("read", args={"path": "logs/ok.txt"})
    d = run(g.check(rd, CTX))
    assert d.kind == "allow" and d.code == "not_applicable"


def test_gate_with_policy_denies_credential_but_allows_clean():
    guards = [PolicyGuardrail(path=POLICY_PATH), CredentialGuardrail()]
    dirty = tool_event("write", args={"path": "logs/a.txt", "content": "ghp_AbCdEfGhIjKlMnOpQrSt"})
    assert run(gate(guards, dirty, CTX, risk="write")).kind == "deny"
    clean = tool_event("write", args={"path": "logs/a.txt", "content": "normal text"})
    assert run(gate(guards, clean, CTX, risk="write")).kind == "allow"


def test_pattern_table_is_single_source_with_tracelog():
    from terminus.credentials import PATTERNS as CP
    assert CP is tracelog.PATTERNS
