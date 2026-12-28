"""trace_io tests (C3-P0): model.usage / tool.io events + stamp_trace (offline)."""
from __future__ import annotations

import asyncio
import hashlib
import json

from terminus.session import Session, Turn
from terminus.tool import ToolResult
from terminus.trace import EVENT_KEYS, KINDS, Trace
from terminus.trace_io import TracingProvider, TracingTool, stamp_trace
from terminus.tracelog import redact_file


class _Prov:
    def __init__(self, reply):
        self.reply = reply
        self.seen = []

    async def complete(self, messages, tools):
        self.seen.append(messages)
        return dict(self.reply)


class _Tool:
    name = "read_text"
    schema = {"args": {"path": "str"}}
    read_only = True
    risk = "read"

    def __init__(self):
        self.seen = []

    async def call(self, args, ctx):
        self.seen.append(args)
        return ToolResult(ok=True, output="hello world")


def test_model_usage_event_without_usage():
    trace = Trace()
    prov = TracingProvider(_Prov({"content": "hi", "tool_call": None}), trace, "mock", "mock")
    reply = asyncio.run(prov.complete([{"role": "user", "content": "x"}], []))
    assert reply["content"] == "hi"
    evs = trace.find(kind="model", name="model.usage")
    assert len(evs) == 1
    a = evs[0]["attrs"]
    assert a["call_seq"] == 1 and a["usage_present"] is False
    assert "role" not in a and "content" not in a and "ts" not in a


def test_model_usage_event_with_usage_and_finish_reason():
    trace = Trace()
    reply = {
        "content": "hi",
        "tool_call": None,
        "finish_reason": "stop",
        "usage": {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10},
        "reasoning_content": "abc",
    }
    prov = TracingProvider(_Prov(reply), trace, "deepseek", "deepseek-chat")
    asyncio.run(prov.complete([{"role": "user", "content": "x"}], []))
    a = trace.find(name="model.usage")[0]["attrs"]
    assert a["prompt_tokens"] == 7 and a["completion_tokens"] == 3 and a["total_tokens"] == 10
    assert a["finish_reason"] == "stop" and a["reasoning_chars"] == 3
    assert a["provider"] == "deepseek" and a["model"] == "deepseek-chat"


def test_tool_io_digests_and_seq():
    trace = Trace()
    args = {"path": "a.txt", "max_chars": 10}
    tool = TracingTool(_Tool(), trace)
    res = asyncio.run(tool.call(args, None))
    assert res.ok is True
    a = trace.find(kind="tool", name="tool.io")[0]["attrs"]
    raw = json.dumps(args, sort_keys=True, ensure_ascii=False)
    assert a["args_sha256"] == hashlib.sha256(raw.encode()).hexdigest()
    assert a["args_len"] == len(raw)
    assert a["output_sha256"] == hashlib.sha256(b"hello world").hexdigest()
    assert a["output_len"] == 11 and a["ok"] is True and a["call_seq"] == 1
    assert a["tool"] == "read_text" and a["risk"] == "read"
    assert "args_excerpt" not in a


def test_tool_io_excerpt_is_redacted_only_when_enabled():
    trace = Trace()
    tool = TracingTool(_Tool(), trace, record_args_excerpt=True)
    asyncio.run(tool.call({"path": "sk-abcdefghijkl"}, None))
    a = trace.find(name="tool.io")[0]["attrs"]
    assert "sk-[REDACTED]" in a["args_excerpt"]
    assert "sk-abcdefghijkl" not in a["args_excerpt"]
    assert len(a["args_excerpt"]) <= 200


def test_stamp_trace_adds_seq_and_session_id(tmp_path):
    trace = Trace(trace_id="t1")
    trace.record({"kind": "model", "name": "turn", "attrs": {"role": "user", "content": "hi", "ts": "x"}})
    trace.record({"kind": "model", "name": "model.usage", "attrs": {"call_seq": 1}})
    p = tmp_path / "t.jsonl"
    trace.flush(p)
    assert stamp_trace(p, "s1") == 2
    evs = [json.loads(line) for line in p.read_text(encoding="utf-8").splitlines()]
    assert [e["attrs"]["seq"] for e in evs] == [1, 2]
    assert all(e["attrs"]["session_id"] == "s1" for e in evs)
    before = p.read_text(encoding="utf-8")
    stamp_trace(p, "s1")
    assert p.read_text(encoding="utf-8") == before  # deterministic / sort_keys stable
    assert all(list(e.keys()) == sorted(list(e.keys())) for e in evs)


def test_replay_unaffected_by_new_events():
    trace = Trace()
    session = Session(id="x")
    turn = Turn(role="user", content="hi", ts="2026-01-01T00:00:00.000+00:00")
    session.append(turn)
    trace.record({"kind": "model", "name": "turn", "attrs": {"role": "user", "content": "hi", "ts": turn.ts}})
    trace.record({"kind": "model", "name": "model.usage", "attrs": {"call_seq": 1, "prompt_tokens": 3}})
    trace.record({"kind": "tool", "name": "tool.io", "attrs": {"call_seq": 1, "ok": True}})
    out = session.replay(trace)
    assert len(out) == 1 and out[0].content == "hi"


def test_events_only_known_keys_and_kinds():
    trace = Trace()
    prov = TracingProvider(_Prov({"content": "hi", "tool_call": None}), trace, "mock", "mock")
    asyncio.run(prov.complete([{"role": "user", "content": "x"}], []))
    for ev in trace.events:
        assert set(ev) == set(EVENT_KEYS)
        assert ev["kind"] in KINDS


def test_redact_file_keeps_sort_keys(tmp_path):
    p = tmp_path / "t.jsonl"
    p.write_text('{"attrs": {"content": "sk-abcdefghijkl"}, "kind": "model", "name": "x"}\n', encoding="utf-8")
    assert redact_file(p) == 1
    line = p.read_text(encoding="utf-8").strip()
    obj = json.loads(line)
    assert list(obj.keys()) == sorted(list(obj.keys()))
    assert "sk-[REDACTED]" in line
