"""B-14 上下文连续性（CT-1..CT-6）：窗口规格 / 水位线 / 交接文档 / 自动交接。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from terminus import continuity as cont
from terminus import run as run_mod
from terminus.session import Session, Turn
from terminus.trace import Trace

ROOT = Path(__file__).resolve().parents[1]


# ---------- CT-1: window spec is config-driven (never hard-coded) ----------

def test_window_from_policy_and_ratio_changes_thresholds():
    p1 = {"context": {"window_tokens": 1000}}
    s1 = cont.resolve_window(p1, env={})
    assert s1 is not None and s1.soft_tokens == 600 and s1.hard_tokens == 800 and s1.source == "policy"
    p2 = {"context": {"window_tokens": 2000}}
    s2 = cont.resolve_window(p2, env={})
    assert s2 is not None and s2.hard_tokens == 1600
    p3 = {"context": {"window_tokens": 1000, "soft_ratio": 0.5, "hard_ratio": 0.75, "output_reserve": 100}}
    s3 = cont.resolve_window(p3, env={})
    assert s3 is not None and s3.soft_tokens == 500 and s3.hard_tokens == 650


def test_window_disabled_without_config_never_guesses(monkeypatch):
    monkeypatch.delenv("TERMINUS_CONTEXT_WINDOW", raising=False)
    assert cont.resolve_window({"context": {"max_tokens": 6000}}, env={}) is None
    assert cont.resolve_window(None, env={}) is None
    assert cont.urgency(10**9, None) == "disabled"


def test_window_env_and_model_table(tmp_path):
    s = cont.resolve_window({"context": {}}, env={"TERMINUS_CONTEXT_WINDOW": "800"})
    assert s is not None and s.window_tokens == 800 and s.source == "env"
    table = tmp_path / "mw.json"
    table.write_text(json.dumps({"models": {"m1": {"window_tokens": 1000, "verified_at": "2026-12-26"}}}), encoding="utf-8")
    s = cont.resolve_window({"context": {}}, model="m1", env={}, table_path=table)
    assert s is not None and s.window_tokens == 1000 and s.source.startswith("model_table:")


def test_window_invalid_config_raises():
    with pytest.raises(cont.ContinuityConfigError):
        cont.resolve_window({"context": {"window_tokens": 0}}, env={})
    with pytest.raises(cont.ContinuityConfigError):
        cont.resolve_window({"context": {"window_tokens": 100, "soft_ratio": 0.9, "hard_ratio": 0.8}}, env={})


# ---------- CT-2: watermark uses true usage first, estimate only as fallback ----------

def test_pressure_meter_prefers_usage_over_estimate():
    spec = cont.resolve_window({"context": {"window_tokens": 1000}}, env={})
    m = cont.PressureMeter(spec)
    assert m.observe(estimate=10, usage={"prompt_tokens": 650}) == "soft"
    assert m.peak_source == "usage" and m.last_prompt_tokens == 650
    assert m.observe(estimate=999, usage=None) == "hard"      # fallback estimate used when no usage
    assert m.peak_prompt_tokens == 999 and m.peak_source == "est"
    st = m.status()
    assert st["level"] == "hard" and st["window_tokens"] == 1000


# ---------- CT-3: deterministic handoff doc ----------

def _demo_session():
    trace = Trace()
    sess = Session("s-demo")
    for role, content, name in (
        ("user", "finish the demo task", ""),
        ("assistant", "[call write_file]", ""),
        ("tool", "logs/m1/note.txt", "write_file"),
        ("tool", "error: nope", "read_file"),
        ("assistant", "done", ""),
    ):
        sess.append(Turn(role=role, content=content, ts="2026-12-26T00:00:00+00:00", name=name))
        attrs = {"role": role, "content": content, "ts": "2026-12-26T00:00:00+00:00"}
        if name:
            attrs["name"] = name
        trace.record({"kind": "model", "name": "turn", "attrs": attrs})
    return sess, trace


def test_handoff_doc_deterministic_and_has_required_fields():
    sess, trace = _demo_session()
    spec = cont.resolve_window({"context": {"window_tokens": 1000}}, env={})
    meter = cont.PressureMeter(spec)
    meter.observe(estimate=900, usage=None)
    before = sess.snapshot()
    d1 = cont.build_handoff_doc(sess, trace, instructions="be careful", meter=meter, parent_session_id=None)
    d2 = cont.build_handoff_doc(sess, trace, instructions="be careful", meter=meter, parent_session_id=None)
    assert cont.doc_sha256(d1) == cont.doc_sha256(d2)
    for key in ("goal", "constraints", "done", "artifacts", "open", "next_steps", "links", "stats", "reason"):
        assert key in d1, key
    assert d1["goal"] == "finish the demo task"
    assert "logs/m1/note.txt" in d1["artifacts"]
    assert any("error: nope" in o["detail"] for o in d1["open"])
    # invariant: building a doc must not mutate the session; replay still passes
    assert sess.snapshot() == before
    assert sess.replay(trace)
    md = cont.render_markdown(d1)
    assert "交接文档" in md and cont.doc_sha256(d1) in md


# ---------- CT-4/CT-5/CT-6: run.py auto-continue on hard watermark (mock, offline) ----------

def _write_policy(path: Path, window_tokens: int):
    pol = json.loads((ROOT / "terminus" / "policy.json").read_text(encoding="utf-8"))
    pol["context"] = dict(pol.get("context") or {})
    pol["context"]["window_tokens"] = window_tokens
    path.write_text(json.dumps(pol), encoding="utf-8")


def test_auto_continue_creates_next_session_and_handoff_event(tmp_path, monkeypatch):
    state = tmp_path / "state"
    work = tmp_path / "work"
    work.mkdir()
    policy = tmp_path / "policy.json"
    _write_policy(policy, 40)  # tiny window: hard=32 tokens -> triggers on 2nd call
    task = work / "t.json"
    task.write_text(
        json.dumps(
            {
                "name": "hb",
                "session_id": "th",
                "input": "write one note under logs/",
                "steps": [
                    {"content": "w", "tool_call": {"name": "write_file", "args": {"path": "logs/m1/n.txt", "content": "x"}}},
                    {"content": "done", "tool_call": None},
                ],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.chdir(work)
    monkeypatch.setenv("TERMINUS_HOME", str(state))
    monkeypatch.setenv("POLICY", str(policy))
    monkeypatch.delenv("TERMINUS_CONTEXT_WINDOW", raising=False)
    rc = run_mod.main(["--task", str(task), "--auto-continue", "1"])
    assert rc == 0
    rj = json.loads((state / "logs" / "m1" / "run.json").read_text(encoding="utf-8"))
    assert rj["continuity"]["segments"] == 2
    assert [s["session_id"] for s in rj["segments"]] == ["th", "th.h1"]
    # handoff files exist under TERMINUS_HOME/handoffs
    doc_json = state / "handoffs" / "th.json"
    doc_md = state / "handoffs" / "th.md"
    assert doc_json.is_file() and doc_md.is_file()
    doc = json.loads(doc_json.read_text(encoding="utf-8"))
    assert doc["session_id"] == "th" and doc["reason"] == "context_hard_limit" and doc["next_session_id"] == "th.h1"
    # trace has handoff event (existing kind) and the new segment saw the handoff doc text
    evs = [json.loads(l) for l in Path(rj["segments"][0]["trace"]).read_text(encoding="utf-8").splitlines() if l.strip()]
    hops = [e for e in evs if e.get("kind") == "handoff"]
    assert len(hops) == 1 and hops[0]["attrs"]["to_session"] == "th.h1"
    evs2 = [json.loads(l) for l in Path(rj["segments"][1]["trace"]).read_text(encoding="utf-8").splitlines() if l.strip()]
    users = [e for e in evs2 if e.get("kind") == "model" and e.get("attrs", {}).get("role") == "user"]
    assert users and "【交接文档】" in users[0]["attrs"]["content"]


def test_no_auto_continue_by_default_keeps_single_segment(tmp_path, monkeypatch):
    state = tmp_path / "state"
    work = tmp_path / "work"
    work.mkdir()
    task = work / "t.json"
    task.write_text(
        json.dumps(
            {
                "name": "plain",
                "input": "write one note under logs/",
                "steps": [
                    {"content": "w", "tool_call": {"name": "write_file", "args": {"path": "logs/m1/n.txt", "content": "x"}}},
                    {"content": "done", "tool_call": None},
                ],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.chdir(work)
    monkeypatch.setenv("TERMINUS_HOME", str(state))
    monkeypatch.setenv("POLICY", str(tmp_path / "policy.json"))
    _write_policy(tmp_path / "policy.json", 40)
    rc = run_mod.main(["--task", str(task)])  # no --auto-continue
    assert rc == 0
    rj = json.loads((state / "logs" / "m1" / "run.json").read_text(encoding="utf-8"))
    assert rj["continuity"]["segments"] == 1
    assert not (state / "handoffs").exists()
    assert "segments" not in rj


def test_core_loc_unchanged():
    core = ["agent.py", "guardrail.py", "session.py", "tool.py", "trace.py", "handoff.py"]
    loc = sum(len((ROOT / "terminus" / f).read_text(encoding="utf-8").splitlines()) for f in core)
    assert loc == 1012, loc


# ---------- per-model overrides (window + watermark ratios) ----------

def test_per_model_overrides_and_precedence(tmp_path):
    table = tmp_path / "mw.json"
    table.write_text(
        json.dumps(
            {
                "models": {
                    "m-big": {"window_tokens": 1000, "soft_ratio": 0.5, "hard_ratio": 0.7,
                              "output_reserve": 50, "verified_at": "2026-12-26"},
                    "m-small": {"window_tokens": 200},
                }
            }
        ),
        encoding="utf-8",
    )
    s_big = cont.resolve_window({"context": {}}, model="m-big", env={}, table_path=table)
    assert s_big is not None and s_big.window_tokens == 1000
    assert s_big.soft_tokens == 500 and s_big.hard_tokens == 650  # 1000*0.7 - 50
    s_small = cont.resolve_window({"context": {}}, model="m-small", env={}, table_path=table)
    assert s_small is not None and s_small.soft_tokens == 120 and s_small.hard_tokens == 160  # defaults 0.6/0.8
    # explicit policy.context keys win over the per-model entry
    s_pol = cont.resolve_window(
        {"context": {"soft_ratio": 0.4, "hard_ratio": 0.6}}, model="m-big", env={}, table_path=table
    )
    assert s_pol is not None and s_pol.soft_tokens == 400 and s_pol.hard_tokens == 550  # reserve 50 from entry


# ---------- continuity optimisations: step-level wrap-up / doc-only / no-progress / keep ----------

class _FakeProvider:
    def __init__(self):
        self.calls = []

    async def complete(self, messages, tools):
        self.calls.append((list(messages), list(tools)))
        return {"content": "x", "tool_call": {"name": "write_file", "args": {}}, "usage": {"prompt_tokens": 50}}


def test_observed_provider_wraps_up_once_at_hard_watermark():
    import asyncio

    spec = cont.resolve_window({"context": {"window_tokens": 50}}, env={})  # hard = 40
    meter = cont.PressureMeter(spec)
    fake = _FakeProvider()
    obs = cont.ObservedProvider(fake, meter)
    r1 = asyncio.run(obs.complete([{"role": "user", "content": "hi"}], [{"name": "t"}]))
    assert r1["tool_call"] is not None and obs.wrap_up_calls == 0
    assert meter.peak_level == "hard"
    r2 = asyncio.run(obs.complete([{"role": "user", "content": "hi"}], [{"name": "t"}]))
    assert obs.wrap_up_calls == 1
    msgs, tools = fake.calls[-1]
    assert tools == [] and msgs[-1]["content"] == cont.WRAP_UP_NOTE
    assert r2["tool_call"] is None
    assert len(fake.calls) == 2


def test_resume_doc_only_and_write_handoff_keep(tmp_path):
    assert "【原任务】" in cont.resume_input("DOC", "TASK")
    assert "【原任务】" not in cont.resume_input("DOC", "TASK", doc_only=True)
    base = {
        "session_id": "s", "reason": "context_hard_limit", "goal": "g", "constraints": [],
        "done": [], "artifacts": [], "open": [], "next_steps": [], "links": {}, "stats": {},
    }
    hdir = tmp_path / "h"
    for i in range(4):
        cont.write_handoff(dict(base, session_id=f"s{i}"), hdir, keep=2)
    assert sorted(p.stem for p in hdir.glob("*.md")) == ["s2", "s3"]
    assert sorted(p.stem for p in hdir.glob("*.json")) == ["s2", "s3"]


def test_no_progress_stops_auto_continue(tmp_path, monkeypatch):
    state = tmp_path / "state"
    work = tmp_path / "work"
    work.mkdir()
    policy = tmp_path / "policy.json"
    _write_policy(policy, 40)
    task = work / "t.json"
    task.write_text(
        json.dumps(
            {
                "name": "np",
                "session_id": "np",
                "input": "x" * 200,
                "steps": [
                    {"content": "bad", "tool_call": {"name": "write_file", "args": {"path": "outside/x.txt", "content": "x"}}},
                    {"content": "done", "tool_call": None},
                ],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.chdir(work)
    monkeypatch.setenv("TERMINUS_HOME", str(state))
    monkeypatch.setenv("POLICY", str(policy))
    monkeypatch.delenv("TERMINUS_CONTEXT_WINDOW", raising=False)
    rc = run_mod.main(["--task", str(task), "--auto-continue", "1"])
    assert rc == 1
    rj = json.loads((state / "logs" / "m1" / "run.json").read_text(encoding="utf-8"))
    assert rj["continuity"]["segments"] == 1
    assert rj["continuity"]["handoffs"][0]["reason"] == "no_progress"
    assert rj["continuity"]["handoffs"][0]["to"] is None
