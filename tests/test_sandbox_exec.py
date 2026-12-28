"""Tests for terminus.sandbox_exec (bwrap 隔离执行后端 + exec 工具, fail-closed)."""

from __future__ import annotations

import asyncio
import shutil
import subprocess
from pathlib import Path

import pytest

from terminus.guardrail import PolicyGuardrail
from terminus.sandbox_exec import (
    BwrapSandbox,
    ExecTool,
    build_bwrap_argv,
)
from terminus.tool import CallContext, ToolResult

CTX = CallContext(run_id="r1", session_id="s1", trace_id="t1")


def _run(coro):
    return asyncio.run(coro)


def _event(risk: str, target: str):
    return {
        "ts": "2026-12-28T00:00:00.000+00:00",
        "trace_id": "t1",
        "kind": "tool",
        "name": "exec",
        "attrs": {"risk": risk, "tool": "exec", "step": 1, "args": {"target": target}},
    }


# --------------------------------------------------------------------------- argv


def test_build_bwrap_argv_has_isolation_flags(tmp_path):
    argv = build_bwrap_argv(tmp_path, ["echo", "ok"])
    wd = str(Path(tmp_path).resolve())
    assert argv[0] == "bwrap"
    for flag in ("--unshare-net", "--unshare-pid", "--die-with-parent", "--new-session"):
        assert flag in argv
    # read-only root, /dev, /proc, tmpfs /tmp, only workdir bind-mounted rw
    i = argv.index("--ro-bind")
    assert argv[i + 1:i + 3] == ["/", "/"]
    i = argv.index("--bind")
    assert argv[i + 1:i + 3] == [wd, wd]
    i = argv.index("--chdir")
    assert argv[i + 1] == wd
    assert argv[argv.index("--dev") + 1] == "/dev"
    assert argv[argv.index("--proc") + 1] == "/proc"
    assert argv[argv.index("--tmpfs") + 1] == "/tmp"
    sep = argv.index("--")
    assert argv[sep + 1:] == ["echo", "ok"]
    assert argv[-1] == "ok"


@pytest.mark.parametrize("bad", [[], "echo ok", ["echo", 1]])
def test_build_bwrap_argv_rejects_bad_argv(tmp_path, bad):
    with pytest.raises(ValueError):
        build_bwrap_argv(tmp_path, bad)


# --------------------------------------------------------------------------- fail-closed


def test_missing_bwrap_is_fail_closed_and_never_runs_bare(tmp_path, monkeypatch):
    calls = []

    def boom(*a, **kw):
        calls.append(a)
        raise AssertionError("must not exec without bwrap")

    monkeypatch.setattr(shutil, "which", lambda name: None)
    monkeypatch.setattr(subprocess, "run", boom)
    monkeypatch.setattr(subprocess, "Popen", boom)

    sandbox = BwrapSandbox()
    res = sandbox.run(["echo", "ok"], workdir=tmp_path)

    assert res == {
        "ok": False,
        "exit_code": None,
        "stdout": "",
        "stderr": "",
        "sandboxed": False,
        "error": res["error"],
    }
    assert "bwrap" in res["error"]
    assert calls == []


def test_bwrap_setup_failure_is_reported_not_retried(tmp_path, monkeypatch):
    calls = []

    def fake_run(cmd, **kw):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 1, b"", b"bwrap: setting up uid map: Permission denied\n")

    monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/bwrap")
    monkeypatch.setattr(subprocess, "run", fake_run)

    res = BwrapSandbox().run(["echo", "ok"], workdir=tmp_path)

    assert res["ok"] is False
    assert res["exit_code"] == 1
    assert res["sandboxed"] is False
    assert "bwrap setup failed" in res["error"]
    assert len(calls) == 1  # exactly one attempt, no bare fallback


def test_output_is_truncated_to_max_output(tmp_path, monkeypatch):
    def fake_run(cmd, **kw):
        return subprocess.CompletedProcess(cmd, 0, b"a" * 100, b"b" * 100)

    monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/bwrap")
    monkeypatch.setattr(subprocess, "run", fake_run)

    res = BwrapSandbox(max_output=10).run(["echo", "ok"], workdir=tmp_path)
    assert res["ok"] is True
    assert res["sandboxed"] is True
    assert res["stdout"] == "a" * 10
    assert res["stderr"] == "b" * 10


def test_timeout_is_fail_closed(tmp_path, monkeypatch):
    def fake_run(cmd, **kw):
        raise subprocess.TimeoutExpired(cmd, kw.get("timeout") or 1, output=b"partial", stderr=b"")

    monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/bwrap")
    monkeypatch.setattr(subprocess, "run", fake_run)

    res = BwrapSandbox(timeout=5).run(["sleep", "99"], workdir=tmp_path)
    assert res["ok"] is False
    assert res["exit_code"] is None
    assert res["stdout"] == "partial"
    assert "timeout" in res["error"]


# --------------------------------------------------------------------------- guardrail


def test_policy_guardrail_exec_allowlist():
    policy = {"deny_by_default": True, "allow": {"exec": ["echo ok"]}}
    g = PolicyGuardrail(policy)

    allow = _run(g.check(_event("exec", "echo ok"), CTX))
    assert allow.kind == "allow"

    halt = _run(g.check(_event("exec", "rm -rf x"), CTX))
    assert halt.kind == "halt"

    # a shell-chaining string is not the allowlisted command
    chained = _run(g.check(_event("exec", "echo ok && id"), CTX))
    assert chained.kind == "halt"


def test_policy_guardrail_exec_without_allow_entry_halts():
    g = PolicyGuardrail({"deny_by_default": True, "allow": {"write": ["logs/"]}})
    d = _run(g.check(_event("exec", "echo ok"), CTX))
    assert d.kind == "halt"


def test_default_policy_does_not_expose_exec():
    from terminus.guardrail import load_policy
    from pathlib import Path as _P

    policy = load_policy(_P(__file__).resolve().parents[1] / "terminus" / "policy.json")
    assert not policy.get("allow", {}).get("exec")


# --------------------------------------------------------------------------- ExecTool


class _StubSandbox:
    def __init__(self, result=None):
        self.calls = []
        self.result = result or {
            "ok": True,
            "exit_code": 0,
            "stdout": "ok\n",
            "stderr": "",
            "sandboxed": True,
            "error": "",
        }

    def run(self, argv, workdir=None, timeout=None, max_output=None):
        self.calls.append({"argv": argv, "workdir": workdir, "timeout": timeout, "max_output": max_output})
        return self.result


def test_exec_tool_metadata():
    tool = ExecTool()
    assert tool.name == "exec"
    assert tool.risk == "exec"
    assert tool.read_only is False
    assert tool.schema == {"args": {"target": "str"}}


@pytest.mark.parametrize("target", ["", "   ", None, 5, "echo 'unterminated"])
def test_exec_tool_rejects_empty_or_unparseable_target(target):
    stub = _StubSandbox()
    tool = ExecTool(sandbox=stub)
    res = _run(tool.call({"target": target}, CTX))
    assert isinstance(res, ToolResult)
    assert res.ok is False
    assert res.error
    assert res.output == ""
    assert stub.calls == []  # rejected before touching the sandbox


def test_exec_tool_missing_target_key_is_fail_closed():
    tool = ExecTool(sandbox=_StubSandbox())
    res = _run(tool.call({}, CTX))
    assert res.ok is False


def test_exec_tool_shlex_splits_and_uses_terminus_home(tmp_path, monkeypatch):
    monkeypatch.setenv("TERMINUS_HOME", str(tmp_path))
    stub = _StubSandbox()
    tool = ExecTool(sandbox=stub)
    res = _run(tool.call({"target": 'echo "two words"'}, CTX))

    assert res.ok is True
    assert res.output == "ok\n"
    assert len(stub.calls) == 1
    assert stub.calls[0]["argv"] == ["echo", "two words"]  # shlex.split, no shell
    assert stub.calls[0]["workdir"] == tmp_path.resolve()


def test_exec_tool_nonzero_exit_maps_error_from_stderr(tmp_path, monkeypatch):
    monkeypatch.setenv("TERMINUS_HOME", str(tmp_path))
    stub = _StubSandbox(
        {
            "ok": False,
            "exit_code": 2,
            "stdout": "partial",
            "stderr": "boom\n",
            "sandboxed": True,
            "error": "exit code 2",
        }
    )
    res = _run(ExecTool(sandbox=stub).call({"target": "echo ok"}, CTX))
    assert res.ok is False
    assert res.output == "partial"
    assert res.error == "boom\n"


def test_exec_tool_uses_sandbox_error_when_stderr_empty(tmp_path, monkeypatch):
    monkeypatch.setenv("TERMINUS_HOME", str(tmp_path))
    stub = _StubSandbox(
        {"ok": False, "exit_code": None, "stdout": "", "stderr": "", "sandboxed": False, "error": "bwrap not found in PATH"}
    )
    res = _run(ExecTool(sandbox=stub).call({"target": "echo ok"}, CTX))
    assert res.ok is False
    assert res.error == "bwrap not found in PATH"


# --------------------------------------------------------------------------- real bwrap smoke


def _bwrap_probe() -> tuple[bool, str]:
    exe = shutil.which("bwrap")
    if not exe:
        return False, "bwrap not found in PATH"
    try:
        p = subprocess.run(
            [exe, "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc", "--", "/bin/true"],
            capture_output=True,
            timeout=15,
            check=False,
        )
    except Exception as exc:  # noqa: BLE001
        return False, f"bwrap probe error: {type(exc).__name__}: {exc}"
    if p.returncode != 0:
        err = p.stderr.decode("utf-8", errors="replace").strip()
        return False, f"bwrap unusable on this host (rc={p.returncode}): {err}"
    return True, ""


BWRAP_OK, BWRAP_REASON = _bwrap_probe()


@pytest.mark.skipif(not BWRAP_OK, reason=BWRAP_REASON or "bwrap unavailable")
def test_bwrap_smoke_echo_and_readonly_root(tmp_path):
    sandbox = BwrapSandbox()
    res = sandbox.run(["echo", "ok"], workdir=tmp_path)
    assert res["ok"] is True, res
    assert res["sandboxed"] is True
    assert res["stdout"].strip() == "ok"

    outside = Path.home() / "terminus-sandbox-should-not-exist.txt"
    try:
        bad = sandbox.run(["touch", str(outside)], workdir=tmp_path)
        assert bad["ok"] is False
        assert not outside.exists()
    finally:
        if outside.exists():
            outside.unlink()
