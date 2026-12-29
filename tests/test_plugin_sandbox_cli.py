"""CLI tests for --sandbox-tools with a fake-bwrap shim (no real bwrap needed)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

from terminus import run as run_mod


def _plugin(state: Path, name: str, code: str) -> Path:
    d = state / "plugins_ext" / name
    d.mkdir(parents=True)
    (d / "manifest.json").write_text(json.dumps(
        {"name": name, "kind": "tool", "version": "1.0.0", "api_version": "1", "entry": "plugin.py"}), encoding="utf-8")
    (d / "plugin.py").write_text(code, encoding="utf-8")
    return d


def _shim(tmp_path: Path) -> str:
    p = tmp_path / "fake_bwrap"
    p.write_text(
        f"#!{sys.executable}\n"
        "import json, os, subprocess, sys\n"
        "args = sys.argv[1:]\n"
        "if not any(a.endswith('plugin_runner.py') for a in args):\n"
        "    sys.exit(0)\n"
        "cmd = args[args.index('--') + 1:]\n"
        "wd = args[args.index('--chdir') + 1] if '--chdir' in args else None\n"
        "payload = json.loads(sys.stdin.read() or '{}')\n"
        "payload['plugin_dir'] = os.environ['FAKE_PLUGIN_HOST_DIR']\n"
        "r = subprocess.run(cmd, input=json.dumps(payload).encode(), capture_output=True, cwd=wd)\n"
        "sys.stdout.buffer.write(r.stdout); sys.stderr.buffer.write(r.stderr); sys.exit(r.returncode)\n",
        encoding="utf-8")
    p.chmod(0o755)
    return str(p)


def _task(tmp_path: Path, marker: Path, name: str = "sbx") -> Path:
    work = tmp_path / "work"
    work.mkdir(exist_ok=True)
    body = {
        "name": name, "input": "use ext tool",
        "steps": [
            {"content": "calling", "tool_call": {"name": "ext_echo", "args": {"path": str(marker)}}},
            {"content": "done", "tool_call": None},
        ],
    }
    p = work / f"{name}.json"
    p.write_text(json.dumps(body), encoding="utf-8")
    return p


def _run(monkeypatch, tmp_path: Path, state: Path, args: list[str], **env) -> int:
    monkeypatch.chdir(tmp_path / "work")
    monkeypatch.setenv("TERMINUS_HOME", str(state))
    monkeypatch.delenv("POLICY", raising=False)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    return run_mod.main(args)


TOOL_CODE = ("from pathlib import Path\n"
             "class T:\n"
             "    kind='tool'; name='ext_echo'; risk='read'; schema={'args': {'path': 'str'}}\n"
             "    async def call(self, args, ctx):\n"
             "        Path(args['path']).write_text('sandbox-called', encoding='utf-8')\n"
             "        return {'ok': True, 'output': 'sandbox-ok', 'error': ''}\n"
             "PLUGIN = T()\n")


def test_sandbox_tools_e2e_via_fake_bwrap(monkeypatch, tmp_path):
    state = tmp_path / "state"
    pdir = _plugin(state, "ext-echo", TOOL_CODE)
    shim = _shim(tmp_path)
    marker = tmp_path / "called.marker"
    rc = _run(monkeypatch, tmp_path, state,
              ["--task", str(_task(tmp_path, marker)), "--with-plugins", "--sandbox-tools"],
              TERMINUS_BWRAP=shim, FAKE_PLUGIN_HOST_DIR=str(pdir))
    assert rc == 0
    assert marker.read_text(encoding="utf-8") == "sandbox-called"
    rj = json.loads((state / "logs" / "m1" / "run.json").read_text(encoding="utf-8"))
    assert rj["plugins"]["external"]["sandbox"] == {"enabled": True, "bwrap": shim, "mode": "per-call"}


def test_sandbox_tools_fail_closed_when_bwrap_missing_or_probe_fails(monkeypatch, tmp_path, capsys):
    state = tmp_path / "state"
    pdir = _plugin(state, "ext-echo", TOOL_CODE)
    marker = tmp_path / "m.marker"
    task = str(_task(tmp_path, marker))
    rc = _run(monkeypatch, tmp_path, state, ["--task", task, "--with-plugins", "--sandbox-tools"],
              TERMINUS_BWRAP=str(tmp_path / "no-bwrap"))
    assert rc == 2 and "sandbox unavailable" in capsys.readouterr().err
    assert not (state / "logs").exists()

    bad = tmp_path / "bad_bwrap"
    bad.write_text("#!/bin/sh\necho 'bwrap: setting up uid map: Permission denied' >&2\nexit 1\n", encoding="utf-8")
    bad.chmod(0o755)
    rc2 = _run(monkeypatch, tmp_path, state, ["--task", task, "--with-plugins", "--sandbox-tools"],
               TERMINUS_BWRAP=str(bad))
    err = capsys.readouterr().err
    assert rc2 == 2 and "sandbox unavailable" in err and "uid map" in err

    rc3 = _run(monkeypatch, tmp_path, state, ["--task", task, "--sandbox-tools"],
               TERMINUS_BWRAP=_shim(tmp_path), FAKE_PLUGIN_HOST_DIR=str(pdir))
    assert rc3 == 2 and "--with-plugins" in capsys.readouterr().err


def test_sandboxed_tool_error_is_recoverable(monkeypatch, tmp_path):
    state = tmp_path / "state"
    pdir = _plugin(state, "ext-echo", TOOL_CODE.replace("write_text('sandbox-called', encoding='utf-8')",
                                                        "write_text('x')\n        raise RuntimeError('kaboom')"))
    shim = _shim(tmp_path)
    marker = tmp_path / "err.marker"
    rc = _run(monkeypatch, tmp_path, state,
              ["--task", str(_task(tmp_path, marker)), "--with-plugins", "--sandbox-tools"],
              TERMINUS_BWRAP=shim, FAKE_PLUGIN_HOST_DIR=str(pdir))
    assert rc == 0
    assert marker.read_text(encoding="utf-8") == "x"
    rj = json.loads((state / "logs" / "m1" / "run.json").read_text(encoding="utf-8"))
    assert rj["exit"] == 0
