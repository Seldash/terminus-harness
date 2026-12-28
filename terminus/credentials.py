"""B-20 / G3: 写前凭据门（B 类 guardrail，fail closed）。

- 正则表单一来源：直接复用 `tracelog.PATTERNS`（sk-/ghp_/AKIA/Bearer/cli_）。
- 占位豁免：文档示例（TEST/example/dummy/sample/placeholder/xxxx）、`[REDACTED]` 占位、
  `<...>` 模板、以及低熵占位串（尾段唯一字符数 ≤ 2，如 sk-00000000）不触发。
- deny 理由只给「形态标签」，不回显命中原文（避免把凭据写进 trace/日志）。
"""

from __future__ import annotations

from .guardrail import Decision, _attrs, event_risk
from .tracelog import PATTERNS

PLACEHOLDER_WORDS = ("redacted", "example", "test", "dummy", "sample", "placeholder", "xxxx")


def _tail(matched: str) -> str:
    s = matched
    if s.lower().startswith("bearer"):
        s = s.split(None, 1)[1] if " " in s else s
    for sep in ("-", "_"):
        s = s.split(sep)[-1]
    return s.strip()


def _is_placeholder(matched: str) -> bool:
    low = matched.lower()
    if any(w in low for w in PLACEHOLDER_WORDS):
        return True
    if "<" in matched or "{" in matched or "[" in matched:
        return True
    tail = _tail(matched)
    if tail and len(set(tail)) <= 2:
        return True
    return False


def find_credentials(text: str) -> list[str]:
    """Return the pattern labels (e.g. 'sk-') of non-placeholder credential hits in text."""
    if not isinstance(text, str) or not text:
        return []
    labels: list[str] = []
    for rx, rep in PATTERNS:
        label = rep.split("[")[0].strip() or rep
        for m in rx.finditer(text):
            if not _is_placeholder(m.group(0)):
                labels.append(label)
                break
    return labels


def _iter_strings(obj):
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for v in obj.values():
            yield from _iter_strings(v)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            yield from _iter_strings(v)


class CredentialGuardrail:
    """B-class guardrail: deny write/deliver/net events whose payload holds a credential."""

    cls = "B"
    scope = frozenset({"write", "deliver", "net"})
    fail_mode = "deny"

    def __init__(self, id: str = "credentials"):
        self.id = id

    async def check(self, event, ctx) -> Decision:
        risk = event_risk(event)
        if risk not in self.scope:
            return Decision("allow", reason=f"not a guarded risk: {risk or 'unknown'}", code="not_applicable")
        a = _attrs(event)
        payload = {k: a.get(k) for k in ("args", "content", "message", "note") if a.get(k) is not None}
        labels: list[str] = []
        for s in _iter_strings(payload):
            for lab in find_credentials(s):
                if lab not in labels:
                    labels.append(lab)
            if labels:
                break
        if labels:
            return Decision(
                "deny",
                reason=f"credential-like value in {risk} args: {','.join(labels)}",
                code="credential_in_args",
            )
        return Decision("allow", reason="no credential-like value", code="no_credential")
