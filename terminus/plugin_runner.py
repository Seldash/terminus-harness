"""In-sandbox runner for external tool plugins (stdlib only; invoked by plugin_sandbox).

Reads ONE JSON request from stdin: {"plugin_dir": str, "args": dict}; loads
<plugin_dir>/manifest.json -> entry, gets PLUGIN, calls PLUGIN.call(args, None)
(async or sync), and writes ONE JSON line to stdout: {"ok", "output", "error"}.
Plugin prints to stdout during the call are captured and discarded; exceptions
become ok=false (fail-closed protocol).
"""
from __future__ import annotations

import asyncio
import importlib.util
import inspect
import io
import json
import sys
from contextlib import redirect_stdout
from pathlib import Path


def _coerce(res: object) -> dict:
    if isinstance(res, dict):
        return {"ok": bool(res.get("ok")), "output": str(res.get("output", "")), "error": str(res.get("error", ""))}
    return {"ok": bool(getattr(res, "ok", False)), "output": str(getattr(res, "output", "")),
            "error": str(getattr(res, "error", ""))}


def main() -> int:
    try:
        req = json.loads(sys.stdin.read() or "{}")
        pdir = Path(req["plugin_dir"])
        args = req.get("args") if isinstance(req.get("args"), dict) else {}
        manifest = json.loads((pdir / "manifest.json").read_text(encoding="utf-8"))
        entry = pdir / str(manifest["entry"])
        spec = importlib.util.spec_from_file_location("terminus_sandbox_plugin", entry)
        if spec is None or spec.loader is None:
            raise RuntimeError("cannot create import spec")
        mod = importlib.util.module_from_spec(spec)
        buf = io.StringIO()
        with redirect_stdout(buf):
            spec.loader.exec_module(mod)
            plugin = getattr(mod, "PLUGIN", None)
            if plugin is None:
                raise RuntimeError("no PLUGIN object")
            res = plugin.call(args, None)
            if inspect.isawaitable(res):
                res = asyncio.run(res)
        out = _coerce(res)
    except Exception as exc:  # noqa: BLE001 - fail-closed protocol
        out = {"ok": False, "output": "", "error": f"{type(exc).__name__}: {exc}"}
    sys.stdout.write(json.dumps(out, ensure_ascii=False) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
