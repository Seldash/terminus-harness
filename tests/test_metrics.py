"""Tests for terminus.metrics (observability metrics aggregation, B-33 productisation)."""
from __future__ import annotations

import json

import pytest

from terminus import metrics as m


def _ev(kind, ev_name, **attrs):
    return {"ts": "2026-12-28T10:00:00.000Z", "trace_id": "t1", "kind": kind, "name": ev_name, "attrs": attrs}


def _write(path, events):
    path.write_text("\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")
    return path


def test_event_counts_and_kind_order(tmp_path):
    p = _write(tmp_path / "t.jsonl", [
        _ev("model", "turn"),
        _ev("model", "turn"),
        _ev("tool", "tool.io", tool="read_file", ok=True),
        _ev("guardrail", "policy", decision="allow"),
        _ev("skill.load", "skill.load", name="x"),
        _ev("custom", "ping"),
    ])
    doc = m.aggregate([p])
    assert doc["schema_version"] == "metrics/v1"
    assert doc["source"]["events"] == 6
    assert doc["source"]["lines_total"] == 6
    assert doc["source"]["blank_lines"] == 0
    by_kind = doc["event_counts"]["by_kind"]
    assert list(by_kind) == ["model", "tool", "guardrail", "handoff", "skill.load", "custom"]
    assert by_kind["model"] == 2 and by_kind["custom"] == 1 and by_kind["handoff"] == 0
    assert doc["skill_load"] == {"events": 1, "by_name": {"skill.load": 1}}


def test_model_usage_tokens_and_missing_usage_is_null(tmp_path):
    p = _write(tmp_path / "t.jsonl", [
        _ev("model", "model.usage", provider="p", model="m1", usage_present=True,
            prompt_tokens=10, completion_tokens=5, total_tokens=15, finish_reason="stop"),
        _ev("model", "model.usage", provider="p", model="m1", usage_present=False, call_seq=2),
        _ev("model", "turn"),
    ])
    doc = m.aggregate([p])
    mu = doc["model_usage"]
    assert mu["events"] == 2 and mu["calls"] == 2
    assert mu["usage_present_true"] == 1 and mu["usage_present_false"] == 1
    assert mu["tokens"] == {"prompt_tokens": 10.0, "completion_tokens": 5.0, "total_tokens": 15.0}
    assert mu["token_present"]["total_tokens"] == 1
    assert mu["finish_reason"] == {"(null)": 1, "stop": 1}
    assert mu["by_model"][0]["model"] == "m1" and mu["by_model"][0]["calls"] == 2


def test_tokens_null_when_no_usage_values(tmp_path):
    p = _write(tmp_path / "t.jsonl", [_ev("model", "model.usage", model="m1", usage_present=False)])
    doc = m.aggregate([p])
    assert doc["model_usage"]["tokens"] == {"prompt_tokens": None, "completion_tokens": None, "total_tokens": None}
    assert doc["model_usage"]["token_present"] == {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}


def test_tool_io_ok_rate_error_codes_latency(tmp_path):
    p = _write(tmp_path / "t.jsonl", [
        _ev("tool", "tool.io", tool="read_file", ok=True, duration_ms=10, error_code=None),
        _ev("tool", "tool.io", tool="read_file", ok=False, duration_ms=30, error_code="denied"),
        _ev("tool", "tool.io", tool="read_file", ok=False, duration_ms=20, error_code="denied"),
        _ev("tool", "tool.io", tool="write_file"),
    ])
    ti = m.aggregate([p])["tool_io"]
    assert ti["events"] == 4
    assert (ti["ok_true"], ti["ok_false"], ti["ok_missing"]) == (1, 2, 1)
    assert ti["ok_rate"] == round(1 / 3, 4)
    assert ti["error_code_present"] == 2 and ti["error_code_null"] == 2
    assert ti["error_code_top"] == [{"value": "denied", "count": 2}]
    rf = ti["by_tool"][0]
    assert rf["tool"] == "read_file" and rf["calls"] == 3
    assert rf["latency_ms"]["samples"] == 3 and rf["latency_ms"]["p50"] == 20.0
    assert rf["error_codes"] == [{"value": "denied", "count": 2}]
    wf = ti["by_tool"][1]
    assert wf["tool"] == "write_file" and wf["ok_missing"] == 1


def test_guardrail_decisions_and_deny_rate(tmp_path):
    p = _write(tmp_path / "t.jsonl", [
        _ev("guardrail", "policy", decision="deny", tool="write_file"),
        _ev("guardrail", "policy", decision="allow"),
        _ev("guardrail", "policy"),
    ])
    g = m.aggregate([p])["guardrail"]
    assert g["events"] == 3
    assert g["by_decision"] == {"(missing)": 1, "allow": 1, "deny": 1}
    assert g["deny"] == 1 and g["allow"] == 1
    assert g["deny_rate"] == round(1 / 3, 4)
    assert g["by_tool"] == {"write_file": 1}


def test_trace_and_session_spans(tmp_path):
    evs = [
        {"ts": "2026-12-28T10:00:00.000Z", "trace_id": "t1", "kind": "model", "name": "turn", "attrs": {"session_id": "s1"}},
        {"ts": "2026-12-28T10:00:02.000Z", "trace_id": "t1", "kind": "tool", "name": "tool.io", "attrs": {"session_id": "s1"}},
        {"ts": "2026-12-28T10:00:01.000Z", "trace_id": "t2", "kind": "model", "name": "turn", "attrs": {"session_id": "s1"}},
    ]
    doc = m.aggregate([_write(tmp_path / "t.jsonl", evs)])
    assert [t["trace_id"] for t in doc["traces"]] == ["t1", "t2"]
    assert doc["traces"][0]["events"] == 2 and doc["traces"][0]["span_ms"] == 2000.0
    assert doc["traces"][0]["by_kind"] == {"model": 1, "tool": 1}
    s = doc["sessions"][0]
    assert s["session_id"] == "s1" and s["events"] == 3 and s["traces"] == ["t1", "t2"]


def test_invalid_blank_and_missing_envelope_lines(tmp_path):
    path = tmp_path / "bad.jsonl"
    path.write_text(
        "\n".join([
            "",
            "   ",
            "not json",
            "[1, 2]",
            json.dumps({"kind": "model", "attrs": {}}),
            json.dumps({"kind": "model", "name": "turn", "trace_id": "t1", "attrs": {}}),
        ]) + "\n",
        encoding="utf-8",
    )
    src = m.aggregate([path])["source"]
    assert src["lines_total"] == 6
    assert src["blank_lines"] == 2 and src["invalid_json_lines"] == 2
    assert src["missing_envelope"] == 1 and src["events"] == 2


def test_missing_fields_coverage_lists_absent_stamp_fields(tmp_path):
    p = _write(tmp_path / "t.jsonl", [_ev("model", "model.usage", model="m1")])
    rows = {(r["scope"], r["field"]): r for r in m.aggregate([p])["missing_fields"]}
    assert ("event", "seq") in rows and rows[("event", "seq")]["present"] == 0
    assert ("event", "session_id") in rows and rows[("event", "session_id")]["total"] == 1
    assert rows[("event", "seq")]["note"]
    assert ("guardrail", "decision") not in rows  # no guardrail events -> not listed


def test_empty_trace_is_stable(tmp_path):
    p = tmp_path / "empty.jsonl"
    p.write_text("", encoding="utf-8")
    doc = m.aggregate([p])
    assert doc["source"]["events"] == 0 and doc["source"]["lines_total"] == 0
    assert doc["latency_ms"]["all"]["samples"] == 0
    assert doc["model_usage"]["tokens"]["total_tokens"] is None
    assert doc["traces"] == [] and doc["sessions"] == []


def test_aggregate_is_deterministic_except_generated_at(tmp_path):
    p = _write(tmp_path / "t.jsonl", [_ev("model", "turn"), _ev("guardrail", "policy", decision="allow")])
    a, b = m.aggregate([p]), m.aggregate([p])
    a.pop("generated_at")
    b.pop("generated_at")
    assert json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


def test_cli_missing_file_rc2_and_out_file(tmp_path, capsys):
    assert m.main([str(tmp_path / "nope.jsonl")]) == 2
    assert "no such trace file" in capsys.readouterr().err

    p = _write(tmp_path / "t.jsonl", [_ev("model", "turn")])
    out = tmp_path / "sub" / "m.json"
    assert m.main([str(p), "--out", str(out), "--compact"]) == 0
    assert "wrote" in capsys.readouterr().out
    doc = json.loads(out.read_text(encoding="utf-8"))
    assert doc["event_counts"]["total"] == 1


def test_cli_requires_a_path(monkeypatch):
    with pytest.raises(SystemExit) as exc:
        m.main([])
    assert exc.value.code == 2
