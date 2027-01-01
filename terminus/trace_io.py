"""Trace IO（core 外）：补 C3-P0 缺字段的事件与 stamp。

Full notes: docs/modules/trace_io.md
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

from .obs_version import rule_id as _rule_id
from .tracelog import redact_text

EXCERPT_CHARS = 200


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _args_attrs(args: object, record_excerpt: bool) -> dict:
    raw = json.dumps(args, sort_keys=True, ensure_ascii=False, default=str)
    attrs = {"args_sha256": _sha256(raw), "args_len": len(raw)}
    if record_excerpt:
        attrs["args_excerpt"] = redact_text(raw)[:EXCERPT_CHARS]
    return attrs


class TracingProvider:
    """Append ``model.usage`` events; proxy every other attribute to the inner provider."""

    def __init__(self, inner, trace, provider_name: str = "", model_name: str = ""):
        self.inner, self.trace = inner, trace
        self.provider_name, self.model_name = str(provider_name), str(model_name)
        self.call_seq = 0

    def __getattr__(self, name: str):
        if name == "inner":
            raise AttributeError(name)
        return getattr(self.inner, name)

    async def complete(self, messages: list, tools: list) -> dict:
        self.call_seq += 1
        reply = await self.inner.complete(messages, tools)
        usage = reply.get("usage") if isinstance(reply, dict) else None
        attrs: dict = {
            "call_seq": self.call_seq,
            "provider": self.provider_name,
            "model": self.model_name,
            "finish_reason": (reply.get("finish_reason") if isinstance(reply, dict) else None) or None,
            "usage_present": isinstance(usage, dict),
        }
        reasoning = reply.get("reasoning_content") if isinstance(reply, dict) else None
        if reasoning:
            attrs["reasoning_chars"] = len(str(reasoning))
        if isinstance(usage, dict):
            for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
                if key in usage:
                    attrs[key] = int(usage.get(key) or 0)
        self.trace.record({"kind": "model", "name": "model.usage", "attrs": attrs})
        return reply


class TracingTool:
    """Proxy a tool and append a ``tool.io`` event with call_seq + arg/result digests."""

    def __init__(self, inner, trace, record_args_excerpt: bool = False):
        self.inner, self.trace = inner, trace
        self.record_args_excerpt = bool(record_args_excerpt)
        self.call_seq = 0

    @property
    def name(self):
        return self.inner.name

    @property
    def schema(self):
        return self.inner.schema

    @property
    def read_only(self):
        return self.inner.read_only

    @property
    def risk(self):
        return self.inner.risk

    async def call(self, args: dict, ctx):
        self.call_seq += 1
        attrs: dict = {"call_seq": self.call_seq, "tool": self.inner.name, "risk": self.inner.risk}
        try:
            attrs.update(_args_attrs(args, self.record_args_excerpt))
        except (TypeError, ValueError):
            pass
        result = await self.inner.call(args, ctx)
        output = str(getattr(result, "output", "") or "")
        error = str(getattr(result, "error", "") or "")
        attrs.update(
            {
                "ok": bool(getattr(result, "ok", False)),
                "output_sha256": _sha256(output),
                "output_len": len(output),
                "error_code": error[:80] or None,
            }
        )
        self.trace.record({"kind": "tool", "name": "tool.io", "attrs": attrs})
        return result


def stamp_trace(path, session_id: str) -> int:
    """Add ``attrs.seq`` (1-based) and ``attrs.session_id`` to every JSONL event line.

    Returns the number of events stamped. Unparsable lines are left untouched.
    """
    p = Path(path)
    if not p.exists():
        return 0
    out: list[str] = []
    n = 0
    for line in p.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            out.append(line)
            continue
        attrs = obj.get("attrs")
        if not isinstance(attrs, dict):
            attrs = {}
            obj["attrs"] = attrs
        attrs["seq"] = n + 1
        attrs.setdefault("session_id", session_id)
        if obj.get("kind") == "guardrail":
            attrs.setdefault("rule_id", _rule_id(attrs))
        out.append(json.dumps(obj, sort_keys=True, ensure_ascii=False))
        n += 1
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text("\n".join(out) + "\n", encoding="utf-8")
    os.replace(tmp, p)
    return n
