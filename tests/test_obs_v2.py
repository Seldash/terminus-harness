"""B-58 / obs/v2 P1：run.json version 块、budget 可观测、guardrail rule_id。"""
from __future__ import annotations

import hashlib
import json

from terminus import run as run_mod
from terminus.obs_version import budget_block, rule_id, skills_block, version_block
from terminus.trace_io import stamp_trace


def _run_mock(tmp_path, monkeypatch, env=None):
    state, work = tmp_path / "state", tmp_path / "work"
    work.mkdir(exist_ok=True)
    task = work / "t.json"
    task.write_text(json.dumps({
        "name": "obs", "session_id": "obs1", "input": "one note",
        "steps": [{"content": "w", "tool_call": {"name": "write_file", "args": {"path": "logs/m1/n.txt", "content": "x"}}},
                  {"content": "done", "tool_call": None}],
    }), encoding="utf-8")
    monkeypatch.chdir(work)
    monkeypatch.setenv("TERMINUS_HOME", str(state))
    monkeypatch.delenv("POLICY", raising=False)
    for k, v in (env or {}).items():
        monkeypatch.setenv(k, v)
    assert run_mod.main(["--task", str(task)]) == 0
    return json.loads((state / "logs" / "m1" / "run.json").read_text(encoding="utf-8"))


def test_version_block_shape_and_policy_sha(tmp_path, monkeypatch):
    monkeypatch.delenv("TERMINUS_MAX_TOTAL_TOKENS", raising=False)
    rj = _run_mock(tmp_path, monkeypatch)
    v = rj["version"]
    from terminus import __version__
    assert v["schema"] == "obs/v2" and v["runtime"] == __version__
    policy = run_mod.default_policy_path()
    assert v["policy_sha256"] == hashlib.sha256(open(policy, "rb").read()).hexdigest()
    assert v["skills_sha256"] is None and v["skills_reason"] == "plugins disabled"
    assert v["model"] == {"provider": "mock", "model": "mock"}
    # frozen for the run: same inputs -> byte-identical block across runs
    rj2 = _run_mock(tmp_path, monkeypatch)
    assert rj2["version"] == v


def test_budget_block_cap_and_hit():
    class Inner:
        def __init__(self, hard=0):
            self.hard_stops, self.inner = hard, None

    class Outer:
        inner = Inner(2)

    assert budget_block(100, Inner(0)) == {"max_total_tokens": 100, "hit": False}
    assert budget_block(100, Inner(1))["hit"] is True
    assert budget_block(100, Outer())["hit"] is True  # walks .inner chain
    assert budget_block(None, Inner(0)) == {"max_total_tokens": None, "hit": False}


def test_run_json_budget_flags_and_backcompat(tmp_path, monkeypatch):
    rj = _run_mock(tmp_path, monkeypatch, {"TERMINUS_MAX_TOTAL_TOKENS": "100000"})
    b = rj["budget"]
    assert b["max_total_tokens"] == 100000 and b["hit"] is False
    assert {"tool_calls_used", "cost_usd", "exceeded"} <= set(b)  # old keys unchanged


def test_guardrail_rule_id_stamped_and_other_events_untouched(tmp_path):
    p = tmp_path / "t.jsonl"
    rows = [
        {"ts": "t", "kind": "guardrail", "name": "gate", "attrs": {"decision": "deny", "code": "policy_deny"}},
        {"ts": "t", "kind": "guardrail", "name": "gate", "attrs": {"decision": "deny", "code": "credential_in_args"}},
        {"ts": "t", "kind": "tool", "name": "write_file", "attrs": {"ok": True}},
    ]
    p.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    assert stamp_trace(p, "sess-x") == 3
    got = [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines()]
    assert got[0]["attrs"]["rule_id"] == "policy.allow"
    assert got[1]["attrs"]["rule_id"] == "credential.gate"
    assert "rule_id" not in got[2]["attrs"]
    assert [g["attrs"]["seq"] for g in got] == [1, 2, 3]
    assert all(g["attrs"]["session_id"] == "sess-x" for g in got)
    assert rule_id({"code": "something_new"}) == "guardrail.other"


def test_skills_block_hashes_roots(tmp_path):
    assert skills_block(tmp_path, "default", False) == {"skills_sha256": None, "reason": "plugins disabled"}
    assert skills_block(tmp_path, "default", True) == {"skills_sha256": None, "reason": "no skill roots"}
    d = tmp_path / "plugins" / "skills" / "demo"
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text("---\nname: demo\ndescription: d\n---\nbody\n", encoding="utf-8")
    out = skills_block(tmp_path, "default", True)
    assert out["skills_sha256"] and out["reason"] == ""


def test_version_block_carries_no_bodies():
    v = version_block("/nonexistent/policy.json", "deepseek", "deepseek-flash", {"skills_sha256": None, "reason": "x"})
    assert v["policy_sha256"] is None  # missing file -> null, never invented
    assert set(v) == {"schema", "runtime", "policy_sha256", "skills_sha256", "skills_reason", "model"}
    assert not any(k in json.dumps(v) for k in ("content", "args_excerpt", "sk-"))
