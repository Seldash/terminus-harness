"""S1 tests: session snapshot/restore/replay, trace shape, fail-closed tool call."""

from __future__ import annotations

import asyncio
import json

import pytest

from terminus.session import ReplayMismatch, Session, Turn
from terminus.tool import BaseTool, CallContext, Tool, ToolResult, call_tool
from terminus.trace import EVENT_KEYS, KINDS, Trace

CTX = CallContext(run_id="r1", session_id="s1", trace_id="t1")


def _sample_session() -> Session:
    s = Session("s1")
    s.append(Turn(role="user", content="列出目录", ts="2026-12-26T10:00:00.000+00:00"))
    s.append(Turn(role="assistant", content="好的", ts="2026-12-26T10:00:01.000+00:00", name="mock"))
    s.append(Turn(role="tool", content="README.md", ts="2026-12-26T10:00:02.000+00:00", name="ls"))
    return s


def _witness(trace: Trace, session: Session) -> None:
    for turn in session.turns:
        # span(kind, name, **attrs): an attrs key literally named "name" must go
        # through span.set(...) so it does not collide with the span's "name" arg.
        sp = trace.span("model", f"turn:{turn.role}", role=turn.role, content=turn.content, ts=turn.ts)
        if turn.name:
            sp.set(name=turn.name)
        with sp:
            trace.record({"kind": "guardrail", "name": "noop", "attrs": {"decision": "allow"}})


def test_snapshot_restore_replay_roundtrip(tmp_path):
    session = _sample_session()
    blob = session.snapshot()
    assert json.loads(json.dumps(blob, sort_keys=True)) == blob
    assert blob["id"] == "s1" and len(blob["turns"]) == 3
    assert blob["turns"][0] == {"role": "user", "content": "列出目录", "ts": "2026-12-26T10:00:00.000+00:00"}

    restored = Session.restore(json.loads(json.dumps(blob)))
    assert restored.id == session.id
    assert restored.turns == session.turns
    assert restored.snapshot() == blob

    trace = Trace(trace_id="t-s1")
    _witness(trace, session)
    assert len(trace) == 6  # 3 witness spans + 3 guardrail events
    tp = tmp_path / "traces" / "t-s1.jsonl"
    trace.flush(tp)

    raw_lines = tp.read_text(encoding="utf-8").splitlines()
    assert len(raw_lines) == 6
    for line in raw_lines:
        ev = json.loads(line)
        assert set(ev) == set(EVENT_KEYS)
        assert ev["kind"] in KINDS and ev["kind"] == ev["kind"].lower()
        assert ev["trace_id"] == "t-s1"
        assert line == json.dumps(ev, sort_keys=True, ensure_ascii=False)
        assert line.startswith('{"attrs": ')  # sort_keys order is stable

    loaded = Trace.load(tp)
    assert loaded.trace_id == "t-s1"
    assert loaded.events == trace.events
    replayed = restored.replay(loaded)
    assert replayed == session.turns
    assert trace.find(kind="guardrail") == trace.events[0::2]
    assert len(trace.find(role="user")) == 1
    assert trace.find(name="turn:tool")[0]["attrs"]["name"] == "ls"


def test_tampered_trace_raises_replay_mismatch(tmp_path):
    session = _sample_session()
    trace = Trace(trace_id="t-tamper")
    _witness(trace, session)
    events = trace.events

    # witness events sit at odd indices (guardrail recorded before each span exits)
    witness_ids = [i for i, ev in enumerate(events) if "role" in ev["attrs"]]
    assert witness_ids == [1, 3, 5]

    # 1) content altered on a witness
    bad_content = Trace(trace_id="t-tamper", events=json.loads(json.dumps(events)))
    bad_content._events[witness_ids[1]]["attrs"]["content"] = "被篡改的回复"
    with pytest.raises(ReplayMismatch, match="content"):
        session.replay(bad_content)

    # 2) ts altered on a witness
    bad_ts = Trace(trace_id="t-tamper", events=json.loads(json.dumps(events)))
    bad_ts._events[witness_ids[0]]["attrs"]["ts"] = "2026-12-26T09:59:59.000+00:00"
    with pytest.raises(ReplayMismatch, match="ts"):
        session.replay(bad_ts)

    # 3) witness removed -> count mismatch
    with pytest.raises(ReplayMismatch, match="turn count"):
        session.replay(Trace(trace_id="t-tamper", events=events[:-2]))

    # 4) tampered JSONL on disk reproduces the same failure after reload
    tp = tmp_path / "t-tamper.jsonl"
    trace.flush(tp)
    lines = tp.read_text(encoding="utf-8").splitlines()
    idx = witness_ids[0]
    ev = json.loads(lines[idx])
    ev["attrs"]["role"] = "assistant"
    lines[idx] = json.dumps(ev, sort_keys=True, ensure_ascii=False)
    tp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    with pytest.raises(ReplayMismatch, match="role"):
        session.replay(Trace.load(tp))


def test_empty_turns_roundtrip(tmp_path):
    empty = Session("s-empty")
    blob = empty.snapshot()
    assert blob == {"id": "s-empty", "turns": []}
    assert json.loads(json.dumps(blob)) == blob
    restored = Session.restore(blob)
    assert restored.id == "s-empty" and restored.turns == [] and restored.snapshot() == blob

    # an event without role/content is not a witness
    trace2 = Trace(trace_id="t-empty2")
    trace2.record({"kind": "model", "name": "boot", "attrs": {"note": "no turns"}})
    assert restored.replay(trace2) == []
    assert restored.replay(Trace(trace_id="t-empty3")) == []
    tp = tmp_path / "t-empty.jsonl"
    trace2.flush(tp)
    assert [json.loads(x) for x in tp.read_text(encoding="utf-8").splitlines()] == trace2.events


def test_trace_raw_dict_shape_and_validation():
    trace = Trace(trace_id="t-raw")
    trace.record({"kind": "tool", "name": "ls", "attrs": {"tool": "ls"}})
    assert len(trace) == 1
    ev = trace.events[0]
    assert set(ev) == set(EVENT_KEYS)
    assert ev["trace_id"] == "t-raw" and ev["ts"]
    assert ev["attrs"] == {"tool": "ls"}

    with pytest.raises(ValueError):
        trace.record({"kind": "TOOL", "name": "ls"})
    with pytest.raises(ValueError):
        trace.span("other", "x")
    with pytest.raises(ValueError):
        trace.record({"kind": "tool", "name": "ls", "extra": 1})
    with pytest.raises(ValueError):
        trace.record({"kind": "tool", "name": "ls", "trace_id": "foreign"})

    with pytest.raises(RuntimeError):
        with trace.span("handoff", "to-reviewer", target="s2"):
            raise RuntimeError("boom")
    last = trace.find(kind="handoff")[0]
    assert last["attrs"]["status"] == "error" and "boom" in last["attrs"]["error"]
    assert last["attrs"]["target"] == "s2" and "duration_ms" in last["attrs"]
    assert trace.find(kind="tool", name="ls") == [trace.events[0]]


class _BoomTool(BaseTool):
    name = "boom"
    schema = {"type": "object"}
    read_only = False
    risk = "write"

    async def call(self, args: dict, ctx: CallContext) -> ToolResult:
        raise RuntimeError("disk on fire")


class _BadReturnTool(BaseTool):
    name = "bad"
    schema = {}
    read_only = True
    risk = "read"

    async def call(self, args: dict, ctx: CallContext) -> ToolResult:
        return "not a ToolResult"  # type: ignore[return-value]


class _GoodTool(BaseTool):
    name = "echo"
    schema = {}
    read_only = True
    risk = "read"

    async def call(self, args: dict, ctx: CallContext) -> ToolResult:
        return ToolResult(ok=True, output=str(args.get("text", "")))


def test_tool_fail_closed_and_protocol():
    boom, bad, good = _BoomTool(), _BadReturnTool(), _GoodTool()
    assert isinstance(boom, Tool) and isinstance(good, Tool)

    r1 = asyncio.run(boom.call({}, CTX))
    assert r1.ok is False and "RuntimeError" in r1.error and "disk on fire" in r1.error
    r2 = asyncio.run(call_tool(bad, {}, CTX))
    assert r2.ok is False and "invalid tool result type" in r2.error
    r3 = asyncio.run(good.call({"text": "hi"}, CTX))
    assert r3 == ToolResult(ok=True, output="hi", error="")

    class _Plain:
        name, schema, read_only, risk = "plain", {}, True, "net"

        async def call(self, args, ctx):
            raise ValueError("nope")

    r4 = asyncio.run(call_tool(_Plain(), {}, CTX))
    assert r4.ok is False and "ValueError: nope" in r4.error

    with pytest.raises(ValueError):
        class _Risky(BaseTool):
            risk = "execute"
