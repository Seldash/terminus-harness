"""CLI integration tests for external provider/channel/context/exporter (D1-D5)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from terminus import run as run_mod


def _plugin(state: Path, name: str, kind: str, code: str, **extra) -> Path:
    d = state / "plugins_ext" / name
    d.mkdir(parents=True)
    man = {"name": name, "kind": kind, "version": "1.0.0", "api_version": "1", "entry": "plugin.py"}
    man.update(extra)
    (d / "manifest.json").write_text(json.dumps(man), encoding="utf-8")
    (d / "plugin.py").write_text(code, encoding="utf-8")
    return d


def _task(tmp_path: Path, name: str = "t", steps=None) -> Path:
    work = tmp_path / "work"
    work.mkdir(exist_ok=True)
    body = {"name": name, "input": "hi"}
    if steps is not None:
        body["steps"] = steps
    p = work / f"{name}.json"
    p.write_text(json.dumps(body), encoding="utf-8")
    return p


def _run(monkeypatch, tmp_path: Path, state: Path, args: list[str]) -> int:
    monkeypatch.chdir(tmp_path / "work")
    monkeypatch.setenv("TERMINUS_HOME", str(state))
    monkeypatch.delenv("POLICY", raising=False)
    return run_mod.main(args)


def _run_json(state: Path) -> dict:
    return json.loads((state / "logs" / "m1" / "run.json").read_text(encoding="utf-8"))


MOCK_STEPS = [
    {"content": "working", "tool_call": {"name": "deliver", "args": {"target": "logs/note.txt", "message": "hello"}}},
    {"content": "done", "tool_call": None},
]


def test_ext_provider_cli_ok_and_usage(monkeypatch, tmp_path):
    state = tmp_path / "state"
    _plugin(state, "p1", "provider", (
        "class P:\n"
        "    kind = 'provider'\n"
        "    async def complete(self, messages, tools):\n"
        "        return {'content': 'ext-final', 'tool_call': None,\n"
        "                'usage': {'prompt_tokens': 7, 'completion_tokens': 3, 'total_tokens': 10}}\n"
        "PLUGIN = P()\n"))
    rc = _run(monkeypatch, tmp_path, state, ["--task", str(_task(tmp_path)), "--provider", "ext:p1", "--with-plugins"])
    assert rc == 0
    rj = _run_json(state)
    assert rj["provider"] == "ext:p1" and rj["exit"] == 0
    assert rj["usage"] == {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10}
    assert [p["name"] for p in rj["plugins"]["external"]["plugins"]] == ["p1"]


def test_ext_channel_cli_writes_artifact(monkeypatch, tmp_path):
    state = tmp_path / "state"
    _plugin(state, "ch1", "channel", (
        "import json, os\nfrom pathlib import Path\n"
        "LOGS = Path(os.environ['TERMINUS_HOME']) / 'logs'\n"
        "class C:\n"
        "    kind = 'channel'\n"
        "    def send(self, msg):\n"
        "        with (LOGS / 'sent.txt').open('a', encoding='utf-8') as f: f.write(msg + '\\n')\n"
        "    def write_artifact(self, name, blob):\n"
        "        p = LOGS / name; p.parent.mkdir(parents=True, exist_ok=True)\n"
        "        p.write_text(json.dumps(blob), encoding='utf-8'); return p\n"
        "PLUGIN = C()\n"))
    rc = _run(monkeypatch, tmp_path, state, ["--task", str(_task(tmp_path, steps=MOCK_STEPS)),
                                             "--channel", "ext:ch1", "--with-plugins"])
    assert rc == 0
    assert json.loads((state / "logs" / "note.txt").read_text(encoding="utf-8"))["message"] == "hello"
    assert "hello" in (state / "logs" / "sent.txt").read_text(encoding="utf-8")
    assert _run_json(state)["channel"] == "ext:ch1"


def test_ext_context_cli_ok_and_violation_exit3(monkeypatch, tmp_path, capsys):
    state = tmp_path / "state"
    _plugin(state, "c1", "context", (
        "import os\nfrom pathlib import Path\n"
        "class X:\n"
        "    kind = 'context'\n"
        "    def transform(self, messages, policy):\n"
        "        (Path(os.environ['TERMINUS_HOME']) / 'ctx-called.txt').write_text(str(len(messages)))\n"
        "        return messages\n"
        "PLUGIN = X()\n"))
    rc = _run(monkeypatch, tmp_path, state, ["--task", str(_task(tmp_path, name="ctx", steps=MOCK_STEPS)),
                                             "--context-plugin", "c1", "--with-plugins"])
    assert rc == 0 and (state / "ctx-called.txt").is_file()

    _plugin(state, "c2", "context", "class X:\n    kind='context'\n"
                                   "    def transform(self, m, p): return []\nPLUGIN = X()\n")
    rc2 = _run(monkeypatch, tmp_path, state, ["--task", str(_task(tmp_path, name="ctx2", steps=MOCK_STEPS)),
                                              "--context-plugin", "c2", "--with-plugins"])
    assert rc2 == 3
    assert "policy error" in capsys.readouterr().err
    assert _run_json(state)["exit"] == 3


def test_ext_exporter_cli_ok_and_error_recorded(monkeypatch, tmp_path):
    state = tmp_path / "state"
    _plugin(state, "e1", "exporter", (
        "import json, os\nfrom pathlib import Path\n"
        "class E:\n"
        "    kind = 'exporter'\n"
        "    def export(self, run_json, trace_path):\n"
        "        (Path(os.environ['TERMINUS_HOME']) / 'exported.json').write_text(\n"
        "            json.dumps({'exit': run_json['exit'], 'trace': trace_path}))\n"
        "PLUGIN = E()\n"))
    _plugin(state, "e2", "exporter", "class E:\n    kind='exporter'\n"
                                    "    def export(self, r, t): raise RuntimeError('boom')\nPLUGIN = E()\n")
    rc = _run(monkeypatch, tmp_path, state, ["--task", str(_task(tmp_path, name="exp", steps=MOCK_STEPS)),
                                             "--with-exporters", "e1,e2", "--with-plugins"])
    assert rc == 0
    rj = _run_json(state)
    assert json.loads((state / "exported.json").read_text(encoding="utf-8"))["exit"] == 0
    errs = rj["plugins"]["exporter_errors"]
    assert len(errs) == 1 and "e2: RuntimeError: boom" in errs[0]


def test_ext_selector_errors_exit2(monkeypatch, tmp_path, capsys):
    state = tmp_path / "state"
    _plugin(state, "p1", "provider", "class P:\n    kind='provider'\n    async def complete(self, m, t):\n"
                                    "        return {'content':'x','tool_call':None}\nPLUGIN=P()\n")
    _plugin(state, "c1", "context", "class X:\n    kind='context'\n    def transform(self, m, p): return m\nPLUGIN=X()\n")
    task = str(_task(tmp_path, name="err", steps=MOCK_STEPS))
    cases = [
        (["--provider", "ext:missing", "--with-plugins"], "unknown provider"),
        (["--provider", "ext:p1"], "unknown provider"),
        (["--channel", "ext:missing", "--with-plugins"], "unknown channel"),
        (["--context-plugin", "nope", "--with-plugins"], "unknown context"),
        (["--with-exporters", "nope", "--with-plugins"], "unknown exporter"),
        (["--context-plugin", "c1"], "require --with-plugins"),
    ]
    for extra, msg in cases:
        rc = _run(monkeypatch, tmp_path, state, ["--task", task, *extra])
        assert rc == 2, (extra, rc)
        assert msg in capsys.readouterr().err
