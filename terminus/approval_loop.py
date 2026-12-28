"""Gate B ① 审批闭环：请求持久化 + TTL/尝试上限 + CLI/飞书 OTP 审批（stdlib only, fail-closed）。

- ApprovalStore：`<root>/<id>.json` 持久化（默认 `<TERMINUS_HOME>/logs/approvals`）。
- ApprovalRecord 字段：id / request / status(pending|approved|denied|expired) / approver_id /
  created_at / decided_at / expires_at / attempts / code_sha256(前 12 位，不存明文) / detail。
- OtpApprover：生成 6 位 OTP（secrets），通过 notify_fn 发出（如飞书文本），
  prompt_fn 读入用户输入；hmac.compare_digest 比对；最多 max_attempts 次；
  超时→expired；notify 失败→deny（不放开）；**明文 OTP 不落盘、不进 trace**。
- RecordingApprover：包装任意 approver（如 CliApprover），统一落审批记录。
- finalize(rec, store, status, approver_id, detail)：落 decided_at。
"""
from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import time
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_TTL = 300
DEFAULT_MAX_ATTEMPTS = 3


def _iso(ts: float | None = None) -> str:
    return datetime.fromtimestamp(ts if ts is not None else time.time(), timezone.utc).isoformat()


class ApprovalStore:
    def __init__(self, root):
        self.root = Path(root)

    def path(self, rid: str) -> Path:
        return self.root / f"{rid}.json"

    def write(self, rec: dict) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        self.path(rec["id"]).write_text(json.dumps(rec, sort_keys=True, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    def read(self, rid: str) -> dict:
        return json.loads(self.path(rid).read_text(encoding="utf-8"))

    def list(self) -> list[dict]:
        if not self.root.is_dir():
            return []
        return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(self.root.glob("apr-*.json"))]


def create_record(store: ApprovalStore, request: dict, ttl: int = DEFAULT_TTL, clock=time.time) -> dict:
    now = clock()
    rid = "apr-" + secrets.token_hex(6)
    rec = {
        "id": rid,
        "request": request,
        "status": "pending",
        "approver_id": None,
        "created_at": _iso(now),
        "decided_at": None,
        "expires_at": _iso(now + ttl),
        "expires_epoch": now + ttl,
        "attempts": 0,
        "code_sha256": None,
        "detail": "",
    }
    store.write(rec)
    return rec


def finalize(store: ApprovalStore, rec: dict, status: str, approver_id: str, detail: str = "") -> None:
    rec["status"] = status
    rec["approver_id"] = approver_id
    rec["decided_at"] = _iso()
    rec["detail"] = detail
    store.write(rec)


def _code_digest(code: str) -> str:
    return hashlib.sha256(code.encode("utf-8")).hexdigest()[:12]


class OtpApprover:
    """飞书 OTP 审批：notify_fn(text) 发请求+验证码；prompt_fn(text)->str 读用户输入。"""

    id = "human:otp"

    def __init__(
        self,
        store: ApprovalStore,
        notify_fn,
        prompt_fn,
        ttl: int = DEFAULT_TTL,
        max_attempts: int = DEFAULT_MAX_ATTEMPTS,
        clock=time.time,
        code_factory=None,
    ):
        self.store = store
        self.notify_fn = notify_fn
        self.prompt_fn = prompt_fn
        self.ttl = int(ttl)
        self.max_attempts = max(1, int(max_attempts))
        self.clock = clock
        self.code_factory = code_factory or (lambda: f"{secrets.randbelow(1000000):06d}")

    def approve(self, request: dict) -> bool:
        rec = create_record(self.store, request, self.ttl, self.clock)
        code = str(self.code_factory())
        rec["code_sha256"] = _code_digest(code)
        self.store.write(rec)
        text = (
            f"[terminus] 审批请求 {rec['id']}：risk={request.get('risk')} tool={request.get('tool')} "
            f"target={request.get('target')}；验证码 {code}（{self.ttl}s 内有效）"
        )
        try:
            self.notify_fn(text)
        except Exception as exc:  # noqa: BLE001 - fail-closed
            finalize(self.store, rec, "denied", self.id, f"notify_error: {type(exc).__name__}")
            return False
        if self.clock() > rec["expires_epoch"]:
            finalize(self.store, rec, "expired", self.id, "expired before prompt")
            return False
        for attempt in range(1, self.max_attempts + 1):
            rec["attempts"] = attempt
            self.store.write(rec)
            try:
                answer = str(self.prompt_fn(f"[{rec['id']}] 请输入飞书验证码（{attempt}/{self.max_attempts}）：") or "").strip()
            except Exception:  # noqa: BLE001 - EOF/Ctrl-C etc.
                answer = ""
            if self.clock() > rec["expires_epoch"]:
                finalize(self.store, rec, "expired", self.id, "expired")
                return False
            if answer and hmac.compare_digest(_code_digest(answer), rec["code_sha256"] or ""):
                finalize(self.store, rec, "approved", self.id)
                return True
        finalize(self.store, rec, "denied", self.id, f"otp mismatch x{self.max_attempts}")
        return False


class RecordingApprover:
    """包装 approver（如 CliApprover）：持久化一条审批记录（含批准/拒绝）。"""

    def __init__(self, inner, store: ApprovalStore, ttl: int = DEFAULT_TTL):
        self.inner = inner
        self.store = store
        self.ttl = int(ttl)
        self.id = str(getattr(inner, "id", "human:unknown"))

    def approve(self, request: dict) -> bool:
        rec = create_record(self.store, request, self.ttl)
        try:
            ok = bool(self.inner.approve(request))
        except Exception:  # noqa: BLE001 - fail-closed
            finalize(self.store, rec, "denied", self.id, "approver_error")
            return False
        finalize(self.store, rec, "approved" if ok else "denied", self.id)
        return ok


def default_feishu_notify():
    """Need TERMINUS_FEISHU_*; raises ValueError if not configured (fail-closed)."""
    import os

    from .channels.feishu import ChannelConfigError, FeishuChannel

    try:
        channel = FeishuChannel(
            app_id=os.environ.get("TERMINUS_FEISHU_APP_ID", ""),
            app_secret=os.environ.get("TERMINUS_FEISHU_APP_SECRET", ""),
            chat_id=os.environ.get("TERMINUS_FEISHU_CHAT_ID", ""),
        )
        return channel.send
    except ChannelConfigError as exc:
        raise ValueError(f"policy.approval.approver=feishu_otp requires TERMINUS_FEISHU_* ({exc})") from exc
