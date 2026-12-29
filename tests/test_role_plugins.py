"""Tests for --role policy allowlist and opt-in plugin wiring in run.py (B-40/B-41)."""
from __future__ import annotations

import json
from pathlib import Path

from terminus import run as run_mod

REPO = Path(__file__).resolve().parents[1]


def _task(work: Path) -> Path:
    work.mkdir(parents=True, exist_ok=True)
    t = work / "t.json"
    t.write_text(json.dumps({
        "name": "role-test", "input": "audit sandbox git hygiene and write a note",
        "steps": [
            {"content": "write", "tool_call": {"name": "write_file", "args": {"path": "logs/m1/n.txt", "content": "x"}}},
            {"content": "done", "tool_call": None},
        ],
    }), encoding="utf-8")
    return t


def _run(monkeypatch, tmp_path, *extra: str) -> int:
    state = tmp_path / "state"
    work = tmp_path / "work"
    task = _task(work)
    monkeypatch.chdir(work)
    monkeypatch.setenv("TERMINUS_HOME", str(state))
    monkeypatch.delenv("POLICY", raising=False)
    rc = run_mod.main(["--task", str(task), *extra])
    return rc


def _skill(base: Path, name: str, desc: str) -> None:
    d = base / name
    d.mkdir(parents=True, exist_ok=True)
    (d / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: {desc}\nowner_role: default\ntrust: community\n---\n\nBody for {name}.\n",
        encoding="utf-8")


def test_unknown_role_is_policy_error_with_no_artifacts(monkeypatch, tmp_path):
    rc = _run(monkeypatch, tmp_path, "--role", "ghost")
    assert rc == 3
    assert not (tmp_path / "state" / "logs").exists()


def test_default_role_runs_and_is_recorded(monkeypatch, tmp_path):
    rc = _run(monkeypatch, tmp_path)
    assert rc == 0
    rj = json.loads((tmp_path / "state" / "logs" / "m1" / "run.json").read_text(encoding="utf-8"))
    assert rj["role"] == "default" and rj["plugins"] == {}


def test_policy_roles_whitelist_from_policy_file(monkeypatch, tmp_path):
    p = json.loads((REPO / "terminus" / "policy.json").read_text(encoding="utf-8"))
    p["identity"]["roles"] = ["trantor"]
    pol = tmp_path / "policy.json"
    pol.write_text(json.dumps(p), encoding="utf-8")
    work = tmp_path / "work"
    task = _task(work)
    state = tmp_path / "state"
    monkeypatch.chdir(work)
    monkeypatch.setenv("TERMINUS_HOME", str(state))
    monkeypatch.setenv("POLICY", str(pol))
    assert run_mod.main(["--task", str(task)]) == 3  # default not allowed
    assert run_mod.main(["--task", str(task), "--role", "trantor"]) == 0
    assert json.loads((state / "logs" / "m1" / "run.json").read_text(encoding="utf-8"))["role"] == "trantor"


def test_with_plugins_injects_skill_memory_and_external(monkeypatch, tmp_path):
    state = tmp_path / "state"
    _skill(state / "plugins" / "skills", "sandbox-audit", "Audit sandbox git hygiene things. Use when testing.")
    (state / "plugins" / "memory").mkdir(parents=True)
    (state / "plugins" / "memory" / "MEMORY.md").write_text("private note", encoding="utf-8")
    (state / "plugins" / "memory" / "USER.md").write_text("user", encoding="utf-8")
    lm = state / "library" / "memory"
    lm.mkdir(parents=True)
    (lm / "shared.jsonl").write_text(json.dumps(
        {"id": "m-all", "text": "shared fact", "scope": "all", "owner_role": "default"}) + "\n", encoding="utf-8")
    ext = state / "plugins_ext" / "demo"
    ext.mkdir(parents=True)
    (ext / "manifest.json").write_text(json.dumps(
        {"name": "demo-ext", "kind": "exporter", "version": "1.0.0", "api_version": "1", "entry": "plugin.py"}), encoding="utf-8")
    (ext / "plugin.py").write_text("class P:\n    kind='exporter'\nPLUGIN=P()\n", encoding="utf-8")

    rc = _run(monkeypatch, tmp_path, "--with-plugins")
    assert rc == 0
    rj = json.loads((state / "logs" / "m1" / "run.json").read_text(encoding="utf-8"))
    info = rj["plugins"]
    assert info["role"] == "default"
    assert "sandbox-audit" in info["skills_matched"] and info["skills_index"] >= 1
    assert info["memory_ok"] is True and info["memory_chars"] > 0
    assert [p["name"] for p in info["external"]["plugins"]] == ["demo-ext"]
    assert info["external"]["errors"] == []
    assert (state / "plugins" / "skills" / "skill_index.json").is_file()
