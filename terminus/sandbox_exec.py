"""OS 隔离执行后端：bwrap 沙箱 + ``exec`` 工具（fail-closed，绝不降级裸跑）。

层次：
  * ``build_bwrap_argv`` -- 纯函数：workdir + argv -> bwrap 命令（只读根、无网络、
    独立 PID、绑定 workdir、新会话、随父退出）。
  * ``BwrapSandbox``    -- 进程边界：``shutil.which`` 找不到 bwrap / 启动失败 / 超时
    -> ``ok=False``，**不会**回退到裸 subprocess 执行；stdout/stderr 截到 max_output。
  * ``ExecTool``        -- BaseTool 子类（risk="exec"），只把 ``target`` 字符串按
    ``shlex.split`` 切词后交给沙箱，**不经 shell**。workdir 取 ``$TERMINUS_HOME``
    或当前目录（与 ``terminus.paths.state_root`` 同口径）。

本机若 user namespace 受限（bwrap 报 ``setting up uid map: Permission denied``），
沙箱起不来就是 ``ok=False``（fail-closed），而不是退回宿主直接执行。
"""

from __future__ import annotations

import asyncio
import os
import shlex
import shutil
import subprocess
from pathlib import Path

from .tool import BaseTool, ToolResult

DEFAULT_BWRAP = "bwrap"
DEFAULT_TIMEOUT = 30
DEFAULT_MAX_OUTPUT = 65536


def _truncate(text: str, limit: int) -> str:
    if limit is None or limit < 0:
        return text
    return text[:limit]


def _decode(data) -> str:
    if data is None:
        return ""
    if isinstance(data, bytes):
        return data.decode("utf-8", errors="replace")
    return str(data)


def build_bwrap_argv(workdir, argv, bwrap: str = DEFAULT_BWRAP) -> list[str]:
    """Build the bwrap command line for ``argv`` inside ``workdir``.

    Raises ValueError for a non-string / empty argv or a non-string bwrap executable.
    """
    if isinstance(argv, (str, bytes)) or not argv:
        raise ValueError("argv must be a non-empty sequence of strings")
    if not all(isinstance(a, str) for a in argv):
        raise ValueError("argv entries must all be strings")
    if not isinstance(bwrap, str) or not bwrap.strip():
        raise ValueError("bwrap executable must be a non-empty string")
    wd = str(Path(workdir).resolve())
    return [
        bwrap,
        "--unshare-net",       # 无网络命名空间
        "--unshare-pid",       # 独立 PID 命名空间
        "--die-with-parent",   # 父进程退出则沙箱进程死
        "--new-session",       # 新会话（脱离控制终端）
        "--ro-bind", "/", "/",  # 只读根
        "--dev", "/dev",
        "--proc", "/proc",
        "--tmpfs", "/tmp",
        "--bind", wd, wd,      # 仅 workdir 可写
        "--chdir", wd,
        "--",
        *argv,
    ]


class BwrapSandbox:
    """Run a command under bwrap; fail-closed (never falls back to bare exec)."""

    def __init__(self, bwrap: str = DEFAULT_BWRAP, timeout: float = DEFAULT_TIMEOUT, max_output: int = DEFAULT_MAX_OUTPUT):
        self.bwrap = bwrap
        self.timeout = timeout
        self.max_output = max_output

    @staticmethod
    def _fail(error: str, *, sandboxed: bool = False, exit_code=None) -> dict:
        return {
            "ok": False,
            "exit_code": exit_code,
            "stdout": "",
            "stderr": "",
            "sandboxed": sandboxed,
            "error": error,
        }

    def run(self, argv, workdir=None, timeout: float | None = None, max_output: int | None = None) -> dict:
        timeout = self.timeout if timeout is None else timeout
        max_output = self.max_output if max_output is None else max_output
        wd = Path(workdir if workdir is not None else os.getcwd()).resolve()

        # 1) locate bwrap -- missing or lookup error => fail-closed, DO NOT run bare.
        try:
            exe = shutil.which(self.bwrap)
        except Exception as exc:  # noqa: BLE001 - fail-closed boundary
            return self._fail(f"bwrap lookup failed: {type(exc).__name__}: {exc}")
        if not exe:
            return self._fail(f"bwrap not found in PATH: {self.bwrap!r}; refusing to run without sandbox")

        if not wd.is_dir():
            return self._fail(f"workdir is not a directory: {wd}")

        try:
            cmd = build_bwrap_argv(wd, argv, bwrap=exe)
        except Exception as exc:  # noqa: BLE001
            return self._fail(f"invalid argv: {type(exc).__name__}: {exc}")

        # 2) spawn under bwrap only; any launch failure is a failed result, not a retry.
        try:
            proc = subprocess.run(
                cmd,
                cwd=str(wd),
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            out = _truncate(_decode(exc.stdout), max_output)
            err = _truncate(_decode(exc.stderr), max_output)
            return {
                "ok": False,
                "exit_code": None,
                "stdout": out,
                "stderr": err,
                "sandboxed": True,
                "error": f"timeout after {timeout}s",
            }
        except Exception as exc:  # noqa: BLE001 - fail-closed boundary
            return self._fail(f"bwrap launch failed: {type(exc).__name__}: {exc}")

        stdout = _truncate(_decode(proc.stdout), max_output)
        stderr = _truncate(_decode(proc.stderr), max_output)
        ok = proc.returncode == 0
        error = ""
        sandboxed = True
        if not ok:
            error = f"exit code {proc.returncode}"
            # bwrap itself failing to set up the namespace (e.g. uid map denied) means the
            # command never ran inside the sandbox -- report it as such (still fail-closed).
            if proc.returncode != 0 and not stdout and stderr.startswith("bwrap:"):
                sandboxed = False
                error = f"bwrap setup failed: {stderr.strip()}"
        return {
            "ok": ok,
            "exit_code": proc.returncode,
            "stdout": stdout,
            "stderr": stderr,
            "sandboxed": sandboxed,
            "error": error,
        }


class ExecTool(BaseTool):
    """``exec`` tool: run a command line inside bwrap, no shell, policy-gated (risk="exec")."""

    name = "exec"
    schema = {"args": {"target": "str"}}
    read_only = False
    risk = "exec"

    def __init__(self, sandbox=None):
        # duck-typed: anything with ``run(argv, workdir=None, timeout=None, max_output=None)``
        self.sandbox = sandbox if sandbox is not None else BwrapSandbox()

    async def call(self, args: dict, ctx) -> ToolResult:
        raw = args.get("target") if isinstance(args, dict) else None
        if not isinstance(raw, str) or not raw.strip():
            return ToolResult(ok=False, output="", error="exec target must be a non-empty string")
        try:
            argv = shlex.split(raw)
        except ValueError as exc:
            return ToolResult(ok=False, output="", error=f"exec target is not a valid command line: {exc}")
        if not argv:
            return ToolResult(ok=False, output="", error="exec target parsed to an empty argv")

        workdir = Path(os.environ.get("TERMINUS_HOME") or os.getcwd()).resolve()
        result = await asyncio.to_thread(self.sandbox.run, argv, workdir)
        return ToolResult(
            ok=bool(result.get("exit_code") == 0 and result.get("ok")),
            output=result.get("stdout", "") or "",
            error=(result.get("stderr") or result.get("error") or ""),
        )
