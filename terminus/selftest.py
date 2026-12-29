"""Self tests: python -m terminus.selftest core|session|plugins."""

from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path

CORE = {
    "tool": ("Tool", "ToolResult", "CallContext"),
    "guardrail": ("Guardrail", "Decision", "load_policy", "PolicyGuardrail", "gate"),
    "session": ("Session", "Turn"),
    "trace": ("Trace", "Event"),
    "handoff": ("Handoff",),
    "agent": ("Agent", "RunResult"),
}


def check_core() -> int:
    ok = 0
    for mod_name, symbols in CORE.items():
        try:
            mod = importlib.import_module(f"terminus.{mod_name}")
        except Exception as exc:  # noqa: BLE001 - report every module
            print(f"{mod_name}: import failed: {type(exc).__name__}: {exc}")
            continue
        missing = [s for s in symbols if not hasattr(mod, s)]
        if missing:
            print(f"{mod_name}: missing {missing}")
            continue
        print(f"{mod_name}: ok ({', '.join(symbols)})")
        ok += 1
    print(f"core: {ok}/{len(CORE)} ok")
    return 0 if ok == len(CORE) else 1


def check_session() -> int:
    from .session import Session, Turn
    from .trace import Trace, now_iso

    session = Session("s1")
    trace = Trace("s1-selftest")
    for role, content in (("user", "ping"), ("assistant", "pong")):
        turn = Turn(role=role, content=content, ts=now_iso())
        session.append(turn)
        trace.record(
            {"kind": "model", "name": "turn", "attrs": {"role": turn.role, "content": turn.content, "ts": turn.ts}}
        )
    blob = session.snapshot()
    restored = Session.restore(json.loads(json.dumps(blob)))
    replayed = restored.replay(trace)
    if restored.snapshot() != blob:
        raise SystemExit("snapshot/restore round-trip mismatch")
    if [t.to_dict() for t in replayed] != blob["turns"]:
        raise SystemExit("replay mismatch")
    out = Path("sessions") / "s1.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(blob, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")
    print(f"session: ok turns={len(blob['turns'])} -> {out.as_posix()}")
    return 0


def check_plugins() -> int:
    """Load both plugins (M2) and report health; prints 'skill: ok' / 'memory: ok'."""
    from .memory.plugin import MemoryPlugin
    from .plugins.skill import PluginCtx, SkillPlugin

    root = Path.cwd()
    if not (root / "plugins").is_dir():
        root = Path(__file__).resolve().parents[1]
    ctx = PluginCtx(root=root)
    plugins = [("skill", SkillPlugin()), ("memory", MemoryPlugin())]
    ok = 0
    for name, plugin in plugins:
        try:
            plugin.load(ctx)
        except Exception as exc:  # noqa: BLE001 - report every plugin
            print(f"{name}: load failed: {type(exc).__name__}: {exc}")
            continue
        health = plugin.health()
        if not health.get("ok"):
            errors = health.get("errors") or ["unknown"]
            print(f"{name}: health failed: {'; '.join(str(e) for e in errors)}")
            continue
        print(f"{name}: ok")
        ok += 1
    print(f"plugins: {ok}/{len(plugins)} ok")
    from .extplugins import PluginHost, resolve_plugins_dir
    edir = resolve_plugins_dir(root)
    if edir.is_dir():
        host = PluginHost(edir)
        if host.errors:
            print(f"external: {'; '.join(host.errors)}")
            return 1
        print(f"external: {len(host.plugins)} ok")
    return 0 if ok == len(plugins) else 1


def main(argv=None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 1 or args[0] not in ("core", "session", "plugins"):
        print("usage: python -m terminus.selftest core|session|plugins", file=sys.stderr)
        return 2
    if args[0] == "core":
        return check_core()
    if args[0] == "session":
        return check_session()
    return check_plugins()


if __name__ == "__main__":
    sys.exit(main())
