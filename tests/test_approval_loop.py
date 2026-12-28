"""Gate B ① 审批闭环测试：OTP 正确/错误/超时、记录落盘、不存明文、fail-closed、feishu_otp 配置门。"""
from __future__ import annotations

import asyncio
import json
import re

import pytest

from terminus.approval_loop import ApprovalStore, OtpApprover, RecordingApprover
from terminus.approver import ApprovalGuardrail, CliApprover, build_approval_guardrail
from terminus.guardrail import Decision

REQ = {"risk": "write", "tool": "write_file", "target": "logs/x.txt", "args": {}, "step": 1}


class Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


def test_otp_approved_and_no_plaintext_code(tmp_path):
    store = ApprovalStore(tmp_path)
    seen = {}

    def notify(text):
        seen["code"] = re.search(r"验证码 (\d{6})", text).group(1)
        seen["text"] = text

    appr = OtpApprover(store, notify_fn=notify, prompt_fn=lambda _: seen["code"], code_factory=lambda: "123456")
    assert appr.approve(REQ) is True
    recs = store.list()
    assert len(recs) == 1
    rec = recs[0]
    for k in ("id", "request", "status", "approver_id", "created_at", "decided_at", "expires_at"):
        assert k in rec
    assert rec["status"] == "approved" and rec["approver_id"] == "human:otp"
    raw = store.path(rec["id"]).read_text(encoding="utf-8")
    assert "123456" not in raw, "明文 OTP 不得落盘"
    assert rec["code_sha256"]


def test_otp_wrong_three_times_denied(tmp_path):
    store = ApprovalStore(tmp_path)
    appr = OtpApprover(store, notify_fn=lambda _: None, prompt_fn=lambda _: "000000", code_factory=lambda: "123456")
    assert appr.approve(REQ) is False
    rec = store.list()[0]
    assert rec["status"] == "denied" and rec["attempts"] == 3


def test_otp_expired(tmp_path):
    store = ApprovalStore(tmp_path)
    clock = Clock()

    def prompt(_):
        clock.t += 301
        return "123456"

    appr = OtpApprover(store, notify_fn=lambda _: None, prompt_fn=prompt, clock=clock, ttl=300, code_factory=lambda: "123456")
    assert appr.approve(REQ) is False
    rec = store.list()[0]
    assert rec["status"] == "expired"


def test_notify_failure_denies(tmp_path):
    store = ApprovalStore(tmp_path)

    def boom(_):
        raise RuntimeError("feishu down")

    appr = OtpApprover(store, notify_fn=boom, prompt_fn=lambda _: "123456", code_factory=lambda: "123456")
    assert appr.approve(REQ) is False
    rec = store.list()[0]
    assert rec["status"] == "denied" and "notify_error" in rec["detail"]


def test_recording_cli_approver(tmp_path):
    store = ApprovalStore(tmp_path)
    ok = RecordingApprover(CliApprover(prompt_fn=lambda _: "y"), store)
    no = RecordingApprover(CliApprover(prompt_fn=lambda _: "n"), store)
    assert ok.approve(REQ) is True
    assert no.approve(REQ) is False
    recs = store.list()
    assert sorted(r["status"] for r in recs) == ["approved", "denied"]
    assert all(r["approver_id"] == "human:cli" for r in recs)


def test_build_feishu_otp_fail_closed_without_env(tmp_path, monkeypatch):
    monkeypatch.delenv("TERMINUS_FEISHU_APP_ID", raising=False)
    monkeypatch.delenv("TERMINUS_FEISHU_APP_SECRET", raising=False)
    monkeypatch.delenv("TERMINUS_FEISHU_CHAT_ID", raising=False)
    with pytest.raises(ValueError):
        build_approval_guardrail({"approval": {"scopes": ["write"], "approver": "feishu_otp"}})


def test_exec_scope_approval_guardrail():
    class Yes:
        id = "human:tester"

        def approve(self, req):
            return True

    g = ApprovalGuardrail(["exec"], Yes())
    d = asyncio.run(g.check({"kind": "tool", "name": "exec", "attrs": {"risk": "exec", "args": {"target": "echo ok"}}}, None))
    assert isinstance(d, Decision) and d.kind == "allow" and d.code == "approved"
