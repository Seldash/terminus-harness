"""Run external tool plugins inside bwrap (per-call child process, fail-closed).

Fresh bwrap child: unshared net/pid, read-only host root (host files remain readable),
state root writable, plugin dir read-only, cleared env, 15s/64KB. Full notes: docs/modules/plugin_sandbox.md
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

DEFAULT_BWRAP = "bwrap"
DEFAULT_TIMEOUT = 15.0
DEFAULT_MAX_OUTPUT = 65536
RUNNER = Path(__file__).resolve().parent / "plugin_runner.py"
_UNSAFE_DIRS = {"/", "/home", "/root", "/etc", "/usr", "/bin", "/sbin", "/lib", "/lib64",
                "/opt", "/srv", "/var", "/tmp", "/dev", "/proc", "/boot", "/run"}


def _validate_paths(pdir: str, root: str) -> str:
    """Reject broad/unsafe bind targets (fail-closed before spawning bwrap)."""
    if root in _UNSAFE_DIRS or pdir in _UNSAFE_DIRS or root == str(Path.home()):
        return f"refusing broad workdir/plugin_dir: {root!r}, {pdir!r}"
    if root == pdir or Path(root).is_relative_to(Path(pdir)):
        return f"plugin_dir must not contain workdir: {pdir!r} vs {root!r}"
    return ""


def sandbox_probe(bwrap: str | None = None) -> str:
    """Return "" when bwrap can create a sandbox here, else a short error string."""
    name = bwrap or DEFAULT_BWRAP
    exe = shutil.which(name)
    if not exe:
        return f"{name!r} not found in PATH"
    try:
        p = subprocess.run([exe, "--ro-bind", "/", "/", "--unshare-net", "--", "/bin/true"],
                           capture_output=True, text=True, timeout=10, check=False)
    except Exception as exc:  # noqa: BLE001 - fail-closed boundary
        return f"probe failed: {type(exc).__name__}: {exc}"
    if p.returncode != 0:
        lines = (p.stderr or "").strip().splitlines()
        return f"probe exit {p.returncode}: {lines[-1] if lines else 'no stderr'}"
    return ""


class PluginSandbox:
    """Execute one tool-plugin call in a fresh bwrap process."""

    def __init__(self, bwrap: str | None = None, timeout: float = DEFAULT_TIMEOUT,
                 max_output: int = DEFAULT_MAX_OUTPUT):
        self.bwrap = bwrap or DEFAULT_BWRAP
        self.timeout = timeout
        self.max_output = max_output

    def build_argv(self, plugin_dir: Path, workdir: Path, exe: str | None = None) -> list[str]:
        root = str(Path(workdir).resolve())
        pdir = str(Path(plugin_dir).resolve())
        err = _validate_paths(pdir, root)
        if err:
            raise ValueError(err)
        under_tmp = any(x == "/tmp" or x.startswith("/tmp/") for x in (root, pdir, str(RUNNER)))
        tmpfs = [] if under_tmp else ["--tmpfs", "/tmp"]
        return [
            exe or self.bwrap, "--unshare-net", "--unshare-pid", "--die-with-parent", "--new-session",
            "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc", *tmpfs,
            "--bind", root, root, "--ro-bind", pdir, pdir,
            "--clearenv", "--setenv", "PATH", os.environ.get("PATH", "/usr/bin:/bin"),
            "--setenv", "HOME", root, "--setenv", "TERMINUS_SANDBOX", "1", "--chdir", root,
            "--", sys.executable, str(RUNNER),
        ]

    def run(self, plugin_dir: Path, args: dict, workdir: Path) -> dict:
        exe = shutil.which(self.bwrap)
        if not exe:
            return {"ok": False, "output": "", "error": f"sandbox unavailable: {self.bwrap!r} not found in PATH"}
        try:
            argv = self.build_argv(plugin_dir, workdir, exe)
            payload = json.dumps({"plugin_dir": str(Path(plugin_dir).resolve()),
                                  "args": args if isinstance(args, dict) else {}})
            p = subprocess.run(argv, input=payload.encode("utf-8"), capture_output=True,
                               timeout=self.timeout, check=False)
        except subprocess.TimeoutExpired:
            return {"ok": False, "output": "", "error": f"sandbox timeout after {self.timeout}s"}
        except Exception as exc:  # noqa: BLE001 - fail-closed boundary
            return {"ok": False, "output": "", "error": f"sandbox error: {type(exc).__name__}: {exc}"}
        if p.returncode != 0:
            tail = p.stderr.decode("utf-8", errors="replace")[:200]
            return {"ok": False, "output": "", "error": f"sandbox exit {p.returncode}: {tail}"}
        if len(p.stdout) > self.max_output:
            return {"ok": False, "output": "", "error": f"sandbox output too large: >{self.max_output} bytes"}
        try:
            lines = p.stdout.decode("utf-8").strip().splitlines()
            obj = json.loads(lines[-1])
            if not isinstance(obj, dict):
                raise ValueError("runner output is not an object")
            return {"ok": bool(obj.get("ok")), "output": str(obj.get("output", "")), "error": str(obj.get("error", ""))}
        except Exception as exc:  # noqa: BLE001 - fail-closed boundary
            return {"ok": False, "output": "", "error": f"invalid sandbox runner output: {type(exc).__name__}: {exc}"}


__all__ = ["DEFAULT_BWRAP", "DEFAULT_MAX_OUTPUT", "DEFAULT_TIMEOUT", "PluginSandbox", "sandbox_probe"]
