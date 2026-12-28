"""状态目录 / TERMINUS_HOME 的测试（默认 cwd 语义保持不变）。"""
from __future__ import annotations

import json

from terminus import run as run_mod
from terminus.paths import state_root


def test_state_root_defaults_to_cwd(monkeypatch, tmp_path):
    monkeypatch.delenv("TERMINUS_HOME", raising=False)
    monkeypatch.chdir(tmp_path)
    assert state_root() == tmp_path.resolve() or state_root() == tmp_path


def test_state_root_honors_env(monkeypatch, tmp_path):
    monkeypatch.setenv("TERMINUS_HOME", str(tmp_path / "state"))
    assert str(state_root()) == str(tmp_path / "state")


def test_run_writes_logs_under_terminus_home(tmp_path, monkeypatch):
    state = tmp_path / "state"
    work = tmp_path / "work"
    work.mkdir()
    task = work / "t.json"
    task.write_text(json.dumps({
        "name": "th",
        "input": "write one note under logs/",
        "steps": [
            {"content": "w", "tool_call": {"name": "write_file", "args": {"path": "logs/m1/n.txt", "content": "x"}}},
            {"content": "done", "tool_call": None},
        ],
    }), encoding="utf-8")
    monkeypatch.chdir(work)
    monkeypatch.setenv("TERMINUS_HOME", str(state))
    monkeypatch.delenv("POLICY", raising=False)
    rc = run_mod.main(["--task", str(task)])
    assert rc == 0
    assert (state / "logs" / "m1" / "run.json").exists()
    assert (state / "logs" / "m1" / "n.txt").exists()
    assert (state / "traces").is_dir()
    assert not (work / "logs").exists() and not (work / "traces").exists()
