"""Unit tests for terminus.plugin_sandbox + plugin_runner (OS isolation wiring, S1-S6)."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from terminus.plugin_sandbox import PluginSandbox, sandbox_probe

HERE = Path(__file__).resolve().parents[1]


def _plugin(tmp_path: Path, code: str, name: str = "demo") -> Path:
    d = tmp_path / name
    d.mkdir(parents=True, exist_ok=True)
    (d / "manifest.json").write_text(json.dumps(
        {"name": name, "kind": "tool", "version": "1.0.0", "api_version": "1", "entry": "plugin.py"}), encoding="utf-8")
    (d / "plugin.py").write_text(code, encoding="utf-8")
    return d


def _fake(tmp_path: Path, body: str, name: str = "fake_bwrap") -> str:
    p = tmp_path / f"{name}.sh"
    p.write_text("#!/bin/sh\n" + body + "\n", encoding="utf-8")
    p.chmod(0o755)
    return str(p)


def test_build_argv_has_isolation_binds_and_clearenv(tmp_path):
    plugin = _plugin(tmp_path, "X=1\n", "p")
    wd = tmp_path / "work"
    sb = PluginSandbox(bwrap="/usr/bin/bwrap")
    argv = sb.build_argv(plugin, wd, exe="/usr/bin/bwrap")
    assert argv[0] == "/usr/bin/bwrap"
    for flag in ("--unshare-net", "--unshare-pid", "--die-with-parent", "--new-session",
                 "--clearenv", "--chdir", str(wd.resolve())):
        assert flag in argv
    assert argv[argv.index("--ro-bind") + 1:argv.index("--ro-bind") + 3] == ["/", "/"]
    i = argv.index("--bind")
    assert argv[i + 1:i + 3] == [str(wd.resolve()), str(wd.resolve())]
    j = argv.index(str(plugin.resolve()))
    assert argv[j - 1:j + 2] == ["--ro-bind", str(plugin.resolve()), str(plugin.resolve())]
    assert "/plugin" not in argv
    si = argv.index("--setenv")
    assert argv[si + 1] == "PATH" and argv[argv.index("--clearenv") + 1] == "--setenv"
    assert "TERMINUS_SANDBOX" in argv and argv[argv.index("TERMINUS_SANDBOX") + 1] == "1"
    assert argv[-2:] == [sys.executable, str(HERE / "terminus" / "plugin_runner.py")]


def test_tmpfs_skipped_only_when_paths_under_tmp(tmp_path):
    sb = PluginSandbox()
    under = sb.build_argv(Path("/tmp/x/p"), Path("/tmp/x/w"))
    assert "--tmpfs" not in under
    outside = sb.build_argv(Path("/srv/plugins/p"), Path("/srv/work"))
    assert "--tmpfs" in outside and outside[outside.index("--tmpfs") + 1] == "/tmp"


def test_runner_protocol_sync_async_stdout_and_errors(tmp_path):
    runner = HERE / "terminus" / "plugin_runner.py"

    def call(pdir: Path, args=None) -> dict:
        p = subprocess.run([sys.executable, str(runner)],
                           input=json.dumps({"plugin_dir": str(pdir), "args": args or {}}),
                           capture_output=True, text=True, timeout=15, check=False)
        assert p.returncode == 0, p.stderr
        return json.loads(p.stdout.strip().splitlines()[-1])

    d1 = _plugin(tmp_path, "class T:\n    kind='tool'\n    def call(self,a,c):\n"
                           "        print('junk')\n        return {'ok':True,'output':'hi '+'x'}\nPLUGIN=T()\n", "s1")
    assert call(d1) == {"ok": True, "output": "hi x", "error": ""}
    d2 = _plugin(tmp_path, "import types\nclass T:\n    kind='tool'\n    async def call(self,a,c):\n"
                           "        return types.SimpleNamespace(ok=True, output='async', error='')\nPLUGIN=T()\n", "s2")
    assert call(d2)["output"] == "async"
    d3 = _plugin(tmp_path, "class T:\n    kind='tool'\n    def call(self,a,c): raise RuntimeError('kaboom')\nPLUGIN=T()\n", "s3")
    r = call(d3)
    assert r["ok"] is False and "RuntimeError: kaboom" in r["error"]


def test_unsafe_paths_rejected_before_spawn(tmp_path):
    plugin = _plugin(tmp_path, "X=1\n", "p")
    fake = _fake(tmp_path, "exit 0", "never_run")
    sb = PluginSandbox(bwrap=fake)
    with pytest.raises(ValueError, match="refusing broad"):
        sb.build_argv(plugin, Path("/"))
    with pytest.raises(ValueError, match="refusing broad"):
        sb.build_argv(Path("/home"), tmp_path / "work")
    with pytest.raises(ValueError, match="must not contain workdir"):
        sb.build_argv(tmp_path, tmp_path / "sub")
    r = sb.run(plugin, {}, Path("/"))
    assert r["ok"] is False and "refusing broad" in r["error"]


def test_runner_rejects_entry_escape_and_registers_module(tmp_path):
    runner = HERE / "terminus" / "plugin_runner.py"
    d = tmp_path / "esc"
    d.mkdir()
    (tmp_path / "evil.py").write_text("class X: pass\n", encoding="utf-8")
    (d / "manifest.json").write_text(json.dumps(
        {"name": "esc", "kind": "tool", "version": "1.0.0", "api_version": "1", "entry": "../evil.py"}), encoding="utf-8")
    p = subprocess.run([sys.executable, str(runner)],
                       input=json.dumps({"plugin_dir": str(d), "args": {}}),
                       capture_output=True, text=True, timeout=15, check=False)
    r = json.loads(p.stdout.strip().splitlines()[-1])
    assert r["ok"] is False and "escapes plugin dir" in r["error"]

    ok = _plugin(tmp_path, "import sys\nclass T:\n    kind='tool'\n    def call(self,a,c):\n"
                           "        return {'ok': True, 'output': str(__name__ in sys.modules) + '|你好'}\nPLUGIN=T()\n", "reg")
    p2 = subprocess.run([sys.executable, str(runner)], input=json.dumps({"plugin_dir": str(ok), "args": {}}),
                        capture_output=True, text=True, timeout=15, check=False)
    r2 = json.loads(p2.stdout.strip().splitlines()[-1])
    assert r2 == {"ok": True, "output": "True|你好", "error": ""}


def test_probe_and_run_fail_closed_paths(tmp_path):
    plugin = _plugin(tmp_path, "X=1\n", "p")
    wd = tmp_path / "work"
    assert "not found" in sandbox_probe(str(tmp_path / "nope"))
    ok_fake = _fake(tmp_path, "exit 0")
    assert sandbox_probe(ok_fake) == ""
    bad_fake = _fake(tmp_path, "echo 'bwrap: setting up uid map: Permission denied' >&2; exit 1", "bad_probe")
    err = sandbox_probe(bad_fake)
    assert "probe exit 1" in err and "uid map" in err

    sb = PluginSandbox(bwrap=str(tmp_path / "nope"))
    assert "not found" in sb.run(plugin, {}, wd)["error"]
    fail = _fake(tmp_path, "echo boom >&2; exit 3", "f3")
    r = sb.__class__(bwrap=fail).run(plugin, {}, wd)
    assert r["ok"] is False and "sandbox exit 3" in r["error"] and "boom" in r["error"]
    sleepy = _fake(tmp_path, "sleep 5", "f4")
    r2 = PluginSandbox(bwrap=sleepy, timeout=0.3).run(plugin, {}, wd)
    assert r2["ok"] is False and "timeout" in r2["error"]
    garbage = _fake(tmp_path, "echo not-json", "f5")
    r3 = PluginSandbox(bwrap=garbage).run(plugin, {}, wd)
    assert r3["ok"] is False and "invalid sandbox runner output" in r3["error"]
    big = _fake(tmp_path, "python3 -c \"print('x'*100)\"", "f6")
    r4 = PluginSandbox(bwrap=big, max_output=50).run(plugin, {}, wd)
    assert r4["ok"] is False and "output too large" in r4["error"]
    good = _fake(tmp_path, '''cat >/dev/null; echo '{"ok": true, "output": "fine", "error": ""}' ''', "f7")
    assert PluginSandbox(bwrap=good).run(plugin, {}, wd) == {"ok": True, "output": "fine", "error": ""}
