"""External plugin loader, import guard and minimal host (core-external, fail-closed).

Full notes: docs/modules/extplugins.md
"""
from __future__ import annotations
import ast, importlib.util, json, math, os, re
from datetime import datetime, timezone
from pathlib import Path
from typing import Mapping

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,47}$")
SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+$")
KINDS = ("skill", "memory", "provider", "channel", "context", "tool", "exporter")
SUPPORTED_API = ("1",)
CORE = ("agent", "guardrail", "session", "tool", "trace", "handoff")
FORBIDDEN_MODULES = tuple(f"terminus.{m}" for m in CORE)


def _manifest(raw: object, pdir: Path) -> tuple[dict | None, list[str]]:
    if not isinstance(raw, dict):
        return None, ["manifest not an object"]
    errs = [f"bad field {f}" for f in ("name", "kind", "version", "api_version", "entry")
            if not isinstance(raw.get(f), str) or not raw[f].strip()]
    if errs:
        return None, errs
    if not NAME_RE.match(raw["name"]): errs.append("invalid name")
    if raw["kind"] not in KINDS: errs.append("unknown kind")
    if not SEMVER_RE.match(raw["version"]): errs.append("invalid version")
    if raw["api_version"] not in SUPPORTED_API: errs.append("unsupported api_version")
    e = raw["entry"]
    if Path(e).is_absolute() or ".." in Path(e).parts or not e.endswith(".py"): errs.append("invalid entry")
    elif not (pdir / e).is_file(): errs.append("entry not found")
    ts = raw.get("timeout_s")
    if ts is not None and (isinstance(ts, bool) or not isinstance(ts, (int, float))
                           or not math.isfinite(ts) or ts <= 0):
        errs.append("invalid timeout_s")
    return (None, errs) if errs else (raw, [])


def _forbidden(module: str) -> bool:
    return any(module == f or module.startswith(f + ".") for f in FORBIDDEN_MODULES)


def _check_source(path: Path, root: Path) -> list[dict]:
    rel = path.relative_to(root).as_posix()
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except (OSError, SyntaxError, UnicodeDecodeError, RecursionError, MemoryError) as exc:
        return [{"file": rel, "line": 0, "code": "PARSE_ERROR", "detail": str(exc)}]
    out: list[dict] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if _forbidden(alias.name):
                    out.append({"file": rel, "line": node.lineno, "code": "CORE_IMPORT", "detail": alias.name})
        elif isinstance(node, ast.ImportFrom):
            names = [a.name for a in node.names]
            hits = [n for n in names if n in CORE] if node.module in (None, "terminus") else []
            if node.level:
                if (node.module and node.module.split(".")[0] in CORE) or (node.module is None and hits):
                    out.append({"file": rel, "line": node.lineno, "code": "CORE_IMPORT",
                                "detail": "." * node.level + (node.module or ",".join(hits))})
            elif node.module == "terminus" and (hits or "*" in names):
                out.append({"file": rel, "line": node.lineno, "code": "CORE_IMPORT",
                            "detail": "from terminus import " + ",".join(names)})
            elif node.module and _forbidden(node.module):
                out.append({"file": rel, "line": node.lineno, "code": "CORE_IMPORT", "detail": node.module})
    return out


def guard_plugin_dir(plugin_dir: Path) -> list[dict]:
    """Scan *.py for forbidden core-6 imports; reject any symlink (containment)."""
    root = Path(plugin_dir)
    out: list[dict] = []
    for p in sorted(root.rglob("*")):
        if p.is_symlink():
            out.append({"file": p.relative_to(root).as_posix(), "line": 0, "code": "SYMLINK",
                        "detail": "symlinks are not allowed inside a plugin dir"})
        elif p.suffix == ".py" and "__pycache__" not in p.parts:
            out.extend(_check_source(p, root))
    return out


def _load_entry(pdir: Path, m: dict) -> tuple[object | None, str]:
    target = (pdir / m["entry"]).resolve()
    try:
        target.relative_to(pdir.resolve())
    except ValueError:
        return None, "entry escapes plugin dir"
    try:
        spec = importlib.util.spec_from_file_location("terminus_ext_" + m["name"].replace("-", "_"), target)
        if spec is None or spec.loader is None: return None, "bad import spec"
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    except Exception as exc:  # noqa: BLE001 - fail-closed per plugin
        return None, f"import error: {type(exc).__name__}: {exc}"
    p = getattr(mod, "PLUGIN", None)
    if p is None: return None, "no PLUGIN object"
    if getattr(p, "kind", None) != m["kind"]: return None, "PLUGIN.kind mismatch"
    return p, ""


def load_plugins(plugins_dir: Path, skip: set[str] | None = None) -> dict:
    """Scan plugins_dir -> {"plugins": {name: meta}, "errors": [...]} (guarded, fail-closed)."""
    root, reg, errs = Path(plugins_dir), {}, []
    if not root.is_dir():
        return {"plugins": reg, "errors": [f"plugins dir not found: {root}"]}
    seen: set[str] = set()
    for d in sorted((x for x in root.iterdir() if x.is_dir() and not x.name.startswith(".")), key=lambda p: p.name):
        if skip and d.name in skip:
            continue
        if d.is_symlink():
            errs.append(f"{d.name}: SYMLINK plugin dir is not allowed"); continue
        try:
            raw = json.loads((d / "manifest.json").read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            errs.append(f"{d.name}: manifest: {exc}"); continue
        m, me = _manifest(raw, d)
        if m is None:
            errs.extend(f"{d.name}: {e}" for e in me); continue
        if m["name"] in seen:
            errs.append(f"{d.name}: duplicate plugin {m['name']!r}"); continue
        seen.add(m["name"])
        try:
            bad = guard_plugin_dir(d)
        except Exception as exc:  # noqa: BLE001 - never let a guard crash the host
            errs.append(f"{d.name}: guard error: {type(exc).__name__}: {exc}"); continue
        if bad:
            errs.extend(f"{d.name}: {b['code']} {b['file']}:{b['line']} {b['detail']}" for b in bad)
            continue
        p, le = _load_entry(d, m)
        if le:
            errs.append(f"{d.name}: {le}"); continue
        reg[m["name"]] = {"name": m["name"], "kind": m["kind"], "version": m["version"],
                          "api_version": m["api_version"], "dir": d.name, "instance": p}
        if m.get("timeout_s") is not None:
            reg[m["name"]]["timeout_s"] = m["timeout_s"]
    return {"plugins": reg, "errors": errs}


def resolve_plugins_dir(root: Path | None = None, env: Mapping[str, str] | None = None) -> Path:
    """TERMINUS_PLUGINS_PATH > <root|TERMINUS_HOME|cwd>/plugins_ext."""
    e = os.environ if env is None else env
    explicit = e.get("TERMINUS_PLUGINS_PATH")
    if explicit:
        return Path(explicit)
    base = Path(root) if root is not None else Path(e.get("TERMINUS_HOME", "."))
    return base / "plugins_ext"


def _ver_tuple(v: str) -> tuple[int, int, int]:
    try:
        a, b, c = v.split(".")
        return int(a), int(b), int(c)
    except (ValueError, AttributeError):
        return (0, 0, 0)


class PluginHost:
    """Guarded registry with version governance (no rollback) and optional audit log."""

    def __init__(self, plugins_dir: Path | None = None, state_path: Path | None = None,
                 audit_path: Path | None = None):
        self.dir = Path(plugins_dir) if plugins_dir is not None else resolve_plugins_dir()
        res = load_plugins(self.dir)
        self.plugins: dict[str, dict] = res["plugins"]
        self.errors: list[str] = res["errors"]
        self.state_path = Path(state_path) if state_path is not None else self.dir / ".state.json"
        self.audit_path = Path(audit_path) if audit_path is not None else None
        self._govern()

    def _govern(self) -> None:
        state: dict = {}
        try:
            raw = json.loads(self.state_path.read_text(encoding="utf-8"))
            state = raw if isinstance(raw, dict) else {}
        except (OSError, ValueError):
            state = {}
        changed = False
        for name in list(self.plugins):
            ver = str(self.plugins[name]["version"])
            prev = state.get(name)
            if isinstance(prev, str) and _ver_tuple(ver) < _ver_tuple(prev):
                self.errors.append(f"{name}: VERSION_ROLLBACK {ver} < {prev}")
                self.plugins.pop(name)
                continue
            if prev != ver:
                state[name] = ver
                changed = True
        if changed and self.dir.is_dir():
            try:
                self.state_path.write_text(json.dumps(state, sort_keys=True) + "\n", encoding="utf-8")
            except OSError as exc:
                self.errors.append(f"state write error: {exc}")
        if self.audit_path is not None:
            ts = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
            lines = [json.dumps({"ts": ts, "event": "load", "name": m["name"], "kind": m["kind"],
                                 "version": m["version"], "dir": m["dir"]}, sort_keys=True) for m in self.plugins.values()]
            lines += [json.dumps({"ts": ts, "event": "reject", "error": e}, sort_keys=True) for e in self.errors]
            try:
                self.audit_path.parent.mkdir(parents=True, exist_ok=True)
                with self.audit_path.open("a", encoding="utf-8") as fh:
                    fh.write("".join(x + "\n" for x in lines))
            except OSError as exc:
                self.errors.append(f"audit write error: {exc}")

    def by_kind(self, kind: str) -> list[dict]:
        return [m for m in self.plugins.values() if m["kind"] == kind]

    def get(self, name: str) -> dict | None:
        return self.plugins.get(name)

    def summary(self) -> dict:
        return {"dir": str(self.dir),
                "plugins": [{k: v for k, v in m.items() if k != "instance"} for m in self.plugins.values()],
                "errors": list(self.errors)}


__all__ = [
    "CORE", "FORBIDDEN_MODULES", "KINDS", "PluginHost", "SUPPORTED_API",
    "guard_plugin_dir", "load_plugins", "resolve_plugins_dir",
]
