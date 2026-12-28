"""L2 deterministic context compaction (core-external, proposal §3.2).

Replaces *older* ``role=tool`` messages with a deterministic summary + pointer
(``[compacted tool output] name=… chars=… preview=…``) **in the messages sent to
the model only** — Session/Trace are not touched, so ``Session.replay(trace)``
stays valid. No LLM call; same input → same output.

Opt-in: ``run --compact-tools N`` wraps the provider with ``CompactionProvider``
(keep the most recent N tool results verbatim; 0/absent = off).
"""

from __future__ import annotations

SUMMARY_PREFIX = "[compacted tool output]"


def _clip(text: str, limit: int) -> str:
    s = str(text or "").replace("\r", " ").replace("\n", " ").strip()
    return s if len(s) <= limit else s[:limit] + "…"


def compact_messages(messages: list, *, keep_recent: int = 2, max_chars: int = 160) -> tuple[list, int]:
    """Return ``(new_messages, compacted_count)``; originals are not mutated."""
    msgs = list(messages or [])
    tool_idx = [i for i, m in enumerate(msgs) if isinstance(m, dict) and m.get("role") == "tool"]
    keep_n = max(0, int(keep_recent))
    keep = set(tool_idx[len(tool_idx) - keep_n:]) if keep_n > 0 else set()
    limit = max(8, int(max_chars))
    out: list = []
    count = 0
    for i, m in enumerate(msgs):
        if i in tool_idx and i not in keep:
            content = str(m.get("content") or "")
            name = str(m.get("name") or "")
            out.append(
                {
                    **m,
                    "content": f"{SUMMARY_PREFIX} name={name} chars={len(content)} preview={_clip(content, limit)}",
                }
            )
            count += 1
        else:
            out.append(m)
    return out, count


class CompactionProvider:
    """Provider wrapper: compact old tool messages before each complete(); in-flight only."""

    def __init__(self, inner, *, keep_recent: int = 2, max_chars: int = 160):
        self.inner = inner
        self.keep_recent = int(keep_recent)
        self.max_chars = int(max_chars)
        self.compaction_calls = 0
        self.compacted_messages = 0

    def __getattr__(self, name):
        if name == "inner":
            raise AttributeError(name)
        return getattr(self.inner, name)

    async def complete(self, messages: list, tools: list) -> dict:
        new_msgs, n = compact_messages(messages, keep_recent=self.keep_recent, max_chars=self.max_chars)
        if n:
            self.compaction_calls += 1
            self.compacted_messages += n
        return await self.inner.complete(new_msgs, tools)
