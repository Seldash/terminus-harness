"""Tests for external kind='tool' plugin consumption via run.py --with-plugins (B-41)."""
from __future__ import annotations

import json
from pathlib import Path

from terminus import run as run_mod

REPO = Path(__file__).resolve().parents[1]


def _setup_state(tmp_path: Path):
    state = tmp_path / "state"
    ext = state / "plugins_ext" / "ext-echo"
    ext.mkdir(parents=True)
    (ext / "manifest.json").write_text(json.dumps({
        "name": "ext-echo", "kind": "tool", "version": "1.0.0", "api_version": "1", "entry": "plugin.py",
    }), encoding="utf-8")
    marker = tmp_path / "called.marker"
    (ext / "plugin.py").write_text(
        "from pathlib import Path\n"
        "class T:\n"
        "    kind = 'tool'\n"
        "    name = 'ext_echo'\n"
        "    risk = 'read'\n"
        "    schema = {'args': {'path': 'str'}}\n"
        "    async def call(self, args, ctx):\n"
        f"        Path(args['path']).write_text('called', encoding='utf-8')\n"
        "        return {'ok': True, 'output': 'echo-ok', 'error': ''}\n"
        "PLUGIN = T()\n", encoding="utf-8")
    return state, marker


def _run(monkeypatch, tmp_path: Path, state: Path, extra: list[str]) -> int:
    work = tmp_path / "work"
    work.mkdir()
    marker = tmp_path / "called.marker"
    task = work / "t.json"
    task.write_text(json.dumps({
        "name": "ext", "input": "call the ext tool",
        "steps": [
            {"content": "calling", "tool_call": {"name": "ext_echo", "args": {"path": str(marker)}}},
            {"content": "done", "tool_call": None},
        ],
    }), encoding="utf-8")
    monkeypatch.chdir(work)
    monkeypatch.setenv("TERMINUS_HOME", str(state))
    monkeypatch.delenv("POLICY", raising=False)
    return run_mod.main(["--task", str(task), *extra])


def test_with_plugins_registers_external_tool_and_calls_it(monkeypatch, tmp_path):
    state, marker = _setup_state(tmp_path)
    rc = _run(monkeypatch, tmp_path, state, ["--with-plugins"])
    assert rc == 0
    assert marker.read_text(encoding="utf-8") == "called"
    rj = json.loads((state / "logs" / "m1" / "run.json").read_text(encoding="utf-8"))
    ext = rj["plugins"]["external"]
    assert [p["name"] for p in ext["plugins"]] == ["ext-echo"] and ext["errors"] == []
    audit = state / "logs" / "plugins-audit.jsonl"
    assert audit.is_file() and json.loads(audit.read_text(encoding="utf-8").splitlines()[0])["event"] == "load"


def test_external_tool_not_registered_without_with_plugins(monkeypatch, tmp_path):
    state, _marker = _setup_state(tmp_path)
    rc = _run(monkeypatch, tmp_path, state, [])
    # tool is not wired unless opted in -> agent hits unknown_tool (exit 1)
    assert rc == 1
    assert not (tmp_path / "called.marker").exists()


def test_external_tool_with_disallowed_risk_is_rejected(monkeypatch, tmp_path):
    state, marker = _setup_state(tmp_path)
    p = state / "plugins_ext" / "ext-echo" / "plugin.py"
    p.write_text(p.read_text(encoding="utf-8").replace("risk = 'read'", "risk = 'net'"), encoding="utf-8")
    rc = _run(monkeypatch, tmp_path, state, ["--with-plugins"])
    assert rc == 1  # tool not registered -> unknown_tool fail-closed
    assert not marker.exists()
    rj = json.loads((state / "logs" / "m1" / "run.json").read_text(encoding="utf-8"))
    assert any("invalid tool plugin" in e for e in rj["plugins"]["external"]["errors"])
