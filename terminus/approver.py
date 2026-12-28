"""ApproverPort（P1 权限最小完备）：人工审批通道 + B 类审批护栏。

- ``Approver``：``approve(request: dict) -> bool``；request 含 risk/tool/target/args/step。
- ``CliApprover``：交互 y/N（默认拒绝，EOF/Ctrl-C => False）；approver_id = "human:cli"。
- ``DenyApprover`` / ``CallbackApprover``：非交互 / 测试用。
- ``ApprovalGuardrail``：B 类 guardrail（cls="B", fail_mode="halt"），仅对
  ``policy["approval"]["scopes"]`` 里的风险域要求批准；批准 -> allow(code=approved)，
  拒绝/异常 -> halt(code=approval_denied / approval_error)。
- ``build_approval_guardrail(policy, approver=None)``：读 policy；scopes 空 -> None（不启用）。

凭据/记录：审批只产出 ``approver_id``（不写 key）；审批事件落在 trace 的 guardrail span 里。
"""

from __future__ import annotations

from .guardrail import Decision, event_risk, event_target

GUARDED_SCOPES = ("write", "net", "deliver", "exec")


class CliApprover:
    id = "human:cli"

    def __init__(self, prompt_fn=None):
        self._prompt = prompt_fn

    def approve(self, request: dict) -> bool:
        text = (
            f"[terminus] 是否批准 {request.get('risk')} 动作 "
            f"tool={request.get('tool')} target={request.get('target')}? [y/N] "
        )
        try:
            if self._prompt is not None:
                ans = self._prompt(text)
            else:
                ans = input(text)
        except (EOFError, KeyboardInterrupt):
            return False
        return str(ans).strip().lower() in ("y", "yes")


class DenyApprover:
    id = "human:deny"

    def approve(self, request: dict) -> bool:
        return False


class CallbackApprover:
    def __init__(self, fn, approver_id: str = "human:callback"):
        self._fn = fn
        self.id = approver_id

    def approve(self, request: dict) -> bool:
        return bool(self._fn(request))


class ApprovalGuardrail:
    """B 类：在 allowlist 放行的前提下，对指定风险域追加人工审批。"""

    cls = "B"
    fail_mode = "halt"

    def __init__(self, scopes, approver, id: str = "approval"):
        self.id = id
        self.scope = frozenset(str(s) for s in scopes)
        self.approver = approver

    async def check(self, event, ctx) -> Decision:
        risk = event_risk(event)
        if risk not in self.scope:
            return Decision("allow", reason=f"approval not required for {risk or 'unknown'}", code="not_applicable")
        attrs = {}
        if isinstance(event, dict):
            attrs = dict(event.get("attrs") or {})
        else:
            attrs = dict(getattr(event, "attrs", {}) or {})
        request = {
            "risk": risk,
            "tool": attrs.get("tool") or attrs.get("name") or "",
            "target": event_target(event, risk) or "",
            "args": attrs.get("args") or {},
            "step": attrs.get("step"),
        }
        try:
            ok = bool(self.approver.approve(request))
        except Exception as exc:  # noqa: BLE001 - fail-closed
            return Decision("halt", reason=f"approver error: {type(exc).__name__}", code="approval_error")
        aid = str(getattr(self.approver, "id", "human:unknown"))
        if ok:
            return Decision("allow", reason=f"approved by {aid}", code="approved")
        return Decision("halt", reason=f"approval denied by {aid}", code="approval_denied")


def build_approval_guardrail(policy, approver=None, store=None):
    """policy.approval = {"scopes": [...], "approver": "cli"|"deny"|"feishu_otp"}；scopes 空 -> None。

    cli/deny 包装 RecordingApprover 落审批记录（<TERMINUS_HOME>/logs/approvals/apr-*.json）；
    feishu_otp 需 TERMINUS_FEISHU_APP_ID/SECRET/CHAT_ID（缺失 -> ValueError，fail-closed）。
    """
    import os
    from pathlib import Path

    cfg = (policy or {}).get("approval")
    if cfg is None:
        return None
    if not isinstance(cfg, dict):
        raise ValueError("policy.approval must be an object")
    scopes = cfg.get("scopes") or []
    if not isinstance(scopes, list) or any(s not in GUARDED_SCOPES for s in scopes):
        raise ValueError(f"policy.approval.scopes must be a list from {GUARDED_SCOPES}")
    if not scopes:
        return None
    kind = str(cfg.get("approver") or "cli")
    if kind not in ("cli", "deny", "feishu_otp"):
        raise ValueError("policy.approval.approver must be 'cli', 'deny' or 'feishu_otp'")
    if approver is None:
        from .approval_loop import ApprovalStore, OtpApprover, RecordingApprover, default_feishu_notify

        a_store = store or ApprovalStore(Path(os.environ.get("TERMINUS_HOME", ".")) / "logs" / "approvals")
        if kind == "feishu_otp":
            approver = OtpApprover(a_store, notify_fn=default_feishu_notify(), prompt_fn=input)
        else:
            approver = RecordingApprover(CliApprover() if kind == "cli" else DenyApprover(), a_store)
    return ApprovalGuardrail(scopes, approver)
