"""Tests for L2 deterministic compaction (core-external)."""

from __future__ import annotations

import asyncio

from terminus.compaction import SUMMARY_PREFIX, CompactionProvider, compact_messages


def test_compact_messages_replaces_old_tool_results_only():
    msgs = [
        {"role": "system", "content": "s"},
        {"role": "user", "content": "u"},
        {"role": "tool", "name": "read_text", "content": "A" * 500},
        {"role": "assistant", "content": "a"},
        {"role": "tool", "name": "write_file", "content": "B" * 500},
    ]
    out, n = compact_messages(msgs, keep_recent=1)
    assert n == 1
    assert out[2]["content"].startswith(SUMMARY_PREFIX)
    assert "read_text" in out[2]["content"] and "chars=500" in out[2]["content"]
    assert out[4]["content"] == "B" * 500  # most recent tool kept verbatim
    assert out[0] == msgs[0] and out[1] == msgs[1] and out[3] == msgs[3]
    assert msgs[2]["content"] == "A" * 500  # originals untouched
    out2, _ = compact_messages(msgs, keep_recent=1)
    assert out2 == out  # deterministic


def test_compaction_provider_counts_and_delegates():
    class Inner:
        usage_total = None

        def __init__(self):
            self.seen = None

        async def complete(self, messages, tools):
            self.seen = messages
            return {"content": "ok"}

    inner = Inner()
    prov = CompactionProvider(inner, keep_recent=0)
    asyncio.run(prov.complete([{"role": "tool", "name": "t", "content": "x" * 100}], []))
    assert prov.compacted_messages == 1 and prov.compaction_calls == 1
    assert inner.seen[0]["content"].startswith(SUMMARY_PREFIX)
    assert prov.usage_total is None  # attribute delegation
