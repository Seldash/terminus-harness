"""Context continuity (core-external): window watermarks + deterministic handoff docs.

Implements proposal ``proposals/terminus-context-continuity-v1.md`` (B-14):

  * window spec is config-driven (policy.context.window_tokens > env
    TERMINUS_CONTEXT_WINDOW > terminus/model_windows.json[model]); **no hard-coded
    window** and no guessing: without a configured window the auto thresholds are
    disabled (``resolve_window`` returns None);
  * watermarks are measured from true ``usage.prompt_tokens`` when the provider
    returns it, else from the local estimate (marked ``est``);
  * at the hard watermark a **deterministic** handoff document (md + json, sha256
    over canonical JSON) is written from Session + Trace; a new session can
    continue from it (``resume_input``).

Core 6 are untouched; everything here is stdlib-only.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

from .model_profiles import load_model_profile
from .plugins.context import message_tokens

DEFAULTS = {"soft_ratio": 0.60, "hard_ratio": 0.80, "output_reserve": 0}
LEVELS = ("disabled", "ok", "soft", "hard")


class ContinuityConfigError(ValueError):
    """Invalid continuity configuration (treated like a policy error -> exit 3)."""


def _pos_int(value, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ContinuityConfigError(f"{name} must be a positive integer, got {value!r}")
    return value


def _ratio(value, name: str) -> float:
    try:
        v = float(value)
    except (TypeError, ValueError):
        raise ContinuityConfigError(f"{name} must be a number in (0, 1), got {value!r}") from None
    if not (0.0 < v < 1.0):
        raise ContinuityConfigError(f"{name} must be in (0, 1), got {value!r}")
    return v


@dataclass(frozen=True)
class WindowSpec:
    window_tokens: int
    soft_tokens: int
    hard_tokens: int
    source: str
    soft_ratio: float
    hard_ratio: float


def resolve_window(
    policy: dict | None = None,
    model: str | None = None,
    *,
    env: dict | None = None,
    table_path: str | Path | None = None,
) -> WindowSpec | None:
    """Resolve the context-window spec; None = auto thresholds disabled (never guess)."""
    cfg = (policy or {}).get("context") if isinstance(policy, dict) else None
    cfg = cfg if isinstance(cfg, dict) else {}
    environ = os.environ if env is None else env

    entry = load_model_profile(model, path=table_path) if model else {}

    raw = cfg.get("window_tokens")
    source = "policy"
    if raw is None:
        env_raw = environ.get("TERMINUS_CONTEXT_WINDOW")
        if env_raw is not None and str(env_raw).strip():
            try:
                raw = int(str(env_raw).strip())
            except ValueError:
                raise ContinuityConfigError(
                    f"TERMINUS_CONTEXT_WINDOW must be an integer, got {env_raw!r}"
                ) from None
            source = "env"
    if raw is None and entry.get("window_tokens") is not None:
        raw = entry.get("window_tokens")
        source = f"model_table:{entry.get('verified_at', '')}"
    if raw is None:
        return None

    def _pick(key: str, default):
        # per-model override: explicit policy.context[key] wins, then the model
        # table entry (terminus/model_windows.json[model][key]), then the default.
        if cfg.get(key) is not None:
            return cfg.get(key)
        if entry.get(key) is not None:
            return entry.get(key)
        return default

    window = _pos_int(raw, "context.window_tokens")
    soft_ratio = _ratio(_pick("soft_ratio", DEFAULTS["soft_ratio"]), "context.soft_ratio")
    hard_ratio = _ratio(_pick("hard_ratio", DEFAULTS["hard_ratio"]), "context.hard_ratio")
    if not (soft_ratio < hard_ratio):
        raise ContinuityConfigError(f"soft_ratio ({soft_ratio}) must be < hard_ratio ({hard_ratio})")
    reserve = _pick("output_reserve", DEFAULTS["output_reserve"])
    if isinstance(reserve, bool) or not isinstance(reserve, int) or reserve < 0:
        raise ContinuityConfigError("context.output_reserve must be a non-negative integer")
    soft = int(window * soft_ratio)
    hard = max(1, int(window * hard_ratio) - reserve)
    if hard <= soft:
        raise ContinuityConfigError("derived hard_tokens must exceed soft_tokens; check ratios/reserve")
    return WindowSpec(window, soft, hard, source, soft_ratio, hard_ratio)


def urgency(prompt_tokens: int, spec: WindowSpec | None) -> str:
    """Level for one observed prompt-token reading."""
    if spec is None:
        return "disabled"
    t = int(prompt_tokens or 0)
    if t >= spec.hard_tokens:
        return "hard"
    if t >= spec.soft_tokens:
        return "soft"
    return "ok"


def estimate_messages_tokens(messages: list) -> int:
    return sum(message_tokens(m) for m in messages if isinstance(m, dict))


class PressureMeter:
    """Tracks prompt-token pressure across provider calls (true usage > estimate)."""

    def __init__(self, spec: WindowSpec | None = None):
        self.spec = spec
        self.calls = 0
        self.last_prompt_tokens = 0
        self.last_source = ""
        self.peak_prompt_tokens = 0
        self.peak_source = ""
        self.peak_level = "disabled" if spec is None else "ok"

    def observe(self, *, estimate: int | None = None, usage: dict | None = None) -> str:
        true_t = 0
        if isinstance(usage, dict):
            try:
                true_t = int(usage.get("prompt_tokens") or 0)
            except (TypeError, ValueError):
                true_t = 0
        if true_t > 0:
            tokens, source = true_t, "usage"
        else:
            tokens, source = int(estimate or 0), "est"
        self.calls += 1
        self.last_prompt_tokens = tokens
        self.last_source = source
        if tokens > self.peak_prompt_tokens:
            self.peak_prompt_tokens = tokens
            self.peak_source = source
        level = urgency(tokens, self.spec)
        if LEVELS.index(level) > LEVELS.index(self.peak_level):
            self.peak_level = level
        return level

    def status(self) -> dict:
        spec = self.spec
        return {
            "enabled": spec is not None,
            "level": self.peak_level,
            "calls": self.calls,
            "peak_prompt_tokens": self.peak_prompt_tokens,
            "peak_source": self.peak_source,
            "last_prompt_tokens": self.last_prompt_tokens,
            "window_tokens": spec.window_tokens if spec else None,
            "soft_tokens": spec.soft_tokens if spec else None,
            "hard_tokens": spec.hard_tokens if spec else None,
            "window_source": spec.source if spec else None,
        }


WRAP_UP_NOTE = (
    "【上下文硬上限】本段即将结束：请不要再调用任何工具，直接给出一句话的当前进展与下一步，"
    "系统会写交接文档并自动续段。"
)


class ObservedProvider:
    """Provider wrapper that proxies usage/cost and feeds a PressureMeter per call.

    Step-level wrap-up: once the last observed prompt_tokens hit the hard watermark,
    the *next* call is issued with ``tools=[]`` plus WRAP_UP_NOTE, and any tool_call
    in that reply is dropped — so the agent ends the segment cleanly even though
    core 6 has no per-step hook (core stays frozen).
    """

    def __init__(self, inner, meter: PressureMeter, *, wrap_up: bool = True):
        self.inner = inner
        self.meter = meter
        self.wrap_up = wrap_up
        self.wrap_up_calls = 0

    @property
    def usage_total(self):
        return getattr(self.inner, "usage_total", None)

    @property
    def cost_usd(self) -> float:
        try:
            return float(getattr(self.inner, "cost_usd", 0.0) or 0.0)
        except (TypeError, ValueError):
            return 0.0

    @property
    def cost_known(self) -> bool:
        return bool(getattr(self.inner, "cost_known", False))

    async def complete(self, messages: list, tools: list) -> dict:
        force_wrap = bool(
            self.wrap_up and self.meter.peak_level == "hard" and self.wrap_up_calls == 0 and tools
        )
        if force_wrap:
            self.wrap_up_calls += 1
            messages = list(messages) + [{"role": "user", "content": WRAP_UP_NOTE}]
            tools = []
        estimate = estimate_messages_tokens(messages)
        reply = await self.inner.complete(messages, tools)
        if force_wrap and isinstance(reply, dict) and reply.get("tool_call") is not None:
            reply = dict(reply)
            reply["tool_call"] = None
            if not reply.get("content"):
                reply["content"] = "[wrap-up: tool_call suppressed at hard context watermark]"
        usage = reply.get("usage") if isinstance(reply, dict) else None
        self.meter.observe(estimate=estimate, usage=usage if isinstance(usage, dict) else None)
        return reply


_PATH_RE = re.compile(r"\b((?:logs|runs|traces|sessions|handoffs)/[\w./-]+)")


def _excerpt(text: str, limit: int = 200) -> str:
    s = str(text or "").strip().replace("\r", "")
    return s if len(s) <= limit else s[:limit] + "…"


def build_handoff_doc(
    session,
    trace,
    *,
    reason: str = "context_hard_limit",
    instructions: str = "",
    meter: PressureMeter | None = None,
    parent_session_id: str | None = None,
) -> dict:
    """Deterministic handoff document from Session + Trace (no wall-clock fields)."""
    turns = list(getattr(session, "turns", []) or [])
    goal = ""
    for t in turns:
        if getattr(t, "role", "") == "user":
            goal = str(t.content)
            break
    done: list[dict] = []
    artifacts: list[str] = []
    open_items: list[dict] = []
    for t in turns:
        role = str(getattr(t, "role", ""))
        name = str(getattr(t, "name", "") or "")
        content = str(getattr(t, "content", "") or "")
        done.append({"role": role, "name": name, "excerpt": _excerpt(content)})
        if role == "tool" and (content.startswith("error:") or content.startswith("blocked:")):
            open_items.append({"tool": name, "detail": _excerpt(content, 160)})
        for hit in _PATH_RE.findall(content):
            if hit not in artifacts:
                artifacts.append(hit)
    events = list(trace.events) if hasattr(trace, "events") else list(trace or [])
    doc = {
        "version": 1,
        "session_id": str(getattr(session, "id", "")),
        "parent_session_id": parent_session_id,
        "trace_id": str(getattr(trace, "trace_id", "")),
        "reason": reason,
        "goal": goal,
        "constraints": [instructions] if instructions else [],
        "done": done,
        "artifacts": artifacts,
        "open": open_items,
        "next_steps": [
            "Continue the original task from where it left off.",
            "Re-read artifacts if needed; do not repeat completed steps unless verifying.",
        ],
        "links": {
            "session_id": str(getattr(session, "id", "")),
            "parent_session_id": parent_session_id,
            "trace_id": str(getattr(trace, "trace_id", "")),
            "trace_events": len(events),
        },
        "stats": {
            "turns": len(turns),
            "tool_turns": sum(1 for t in turns if getattr(t, "role", "") == "tool"),
            "pressure": meter.status() if meter is not None else None,
        },
    }
    return doc


def doc_sha256(doc: dict) -> str:
    canonical = json.dumps(doc, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def render_markdown(doc: dict) -> str:
    lines = [
        f"# 交接文档（{doc.get('reason', '')}）",
        "",
        f"- session: `{doc.get('session_id', '')}`",
        f"- parent_session: `{doc.get('parent_session_id') or '-'}`",
        f"- trace: `{doc.get('trace_id', '')}`",
        f"- json_sha256: `{doc_sha256(doc)}`",
        "",
        "## 目标（goal）",
        str(doc.get("goal", "")),
        "",
        "## 约束（constraints）",
    ]
    for c in doc.get("constraints") or []:
        lines.append(f"- {c}")
    lines += ["", "## 已完成（done）"]
    for i, item in enumerate(doc.get("done") or [], 1):
        nm = f" [{item['name']}]" if item.get("name") else ""
        lines.append(f"{i}. {item.get('role', '')}{nm}: {item.get('excerpt', '')}")
    lines += ["", "## 产物（artifacts）"]
    for a in doc.get("artifacts") or []:
        lines.append(f"- `{a}`")
    if not doc.get("artifacts"):
        lines.append("- （无）")
    lines += ["", "## 未完成 / 错误（open）"]
    for o in doc.get("open") or []:
        lines.append(f"- {o.get('tool', '')}: {o.get('detail', '')}")
    if not doc.get("open"):
        lines.append("- （无）")
    lines += ["", "## 下一步（next_steps）"]
    for s in doc.get("next_steps") or []:
        lines.append(f"- {s}")
    lines += ["", "## 统计（stats）", "```json", json.dumps(doc.get("stats"), ensure_ascii=False, sort_keys=True), "```", ""]
    return "\n".join(lines)


def write_handoff(doc: dict, out_dir: str | Path, keep: int | None = None) -> dict:
    """Write <session>.md + <session>.json under out_dir; returns paths + sha256.

    ``keep`` (optional): keep only the newest N <session> pairs, pruning older ones.
    """
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    sid = str(doc.get("session_id", "session")).replace("/", "_")
    md_path = out / f"{sid}.md"
    json_path = out / f"{sid}.json"
    md_text = render_markdown(doc)
    json_text = json.dumps(doc, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    md_path.write_text(md_text, encoding="utf-8")
    json_path.write_text(json_text, encoding="utf-8")
    if keep and int(keep) > 0:
        groups: dict[str, list[Path]] = {}
        for f in out.iterdir():
            if f.is_file() and f.suffix in (".md", ".json"):
                groups.setdefault(f.stem, []).append(f)
        ordered = sorted(groups.values(), key=lambda ps: max(q.stat().st_mtime for q in ps), reverse=True)
        for old in ordered[int(keep):]:
            for f in old:
                f.unlink(missing_ok=True)
    return {
        "md": md_path.as_posix(),
        "json": json_path.as_posix(),
        "sha256": doc_sha256(doc),
        "md_sha256": hashlib.sha256(md_text.encode("utf-8")).hexdigest(),
    }


def resume_input(doc_md: str, original_input: str, *, doc_only: bool = False) -> str:
    if doc_only:
        return f"【交接文档】\n{doc_md}"
    return f"【交接文档】\n{doc_md}\n【原任务】\n{original_input}"
