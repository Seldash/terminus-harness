"""External plugin runtime adapters (D1-D5 contract; core-external, stdlib only).

Selectors: provider/channel use ``ext:<name>``; context is a plain plugin name;
exporters take names. Every adapter fails closed (ContractError or recorded error):
- ExtProvider: async/sync complete -> dict; timeout (asyncio.wait_for); validates
  content/tool_call/finish_reason/usage; accumulates ``usage_total``; cost unknown.
- ExtContext: runs after the built-in ContextBudget trim, before the raw provider;
  requires a synchronous pure ``transform(messages, policy)``; validates the returned
  messages (roles, str content, no orphan ``role=tool``); records ``last_error``.
- ExtChannel: root-confined ``write_artifact`` (pre+post check, rejects traversal and
  symlink escapes) and ``send``.
- ExporterRunner: best-effort, deep-copied snapshot, timeout per exporter, errors
  collected into ``run_json["plugins"]["exporter_errors"]``.
"""
from __future__ import annotations

import asyncio
import copy
import inspect
import threading
from pathlib import Path

VALID_ROLES = ("system", "user", "assistant", "tool")
USAGE_KEYS = ("prompt_tokens", "completion_tokens", "total_tokens")


class ContractError(ValueError):
    """Plugin violated the external contract (caller fails closed)."""


def select_plugin(spec: str, plugins: dict, kind: str):
    if not isinstance(spec, str) or not spec.startswith("ext:"):
        raise ContractError(f"selector must be 'ext:<name>', got {spec!r}")
    name = spec[4:].strip()
    if not name:
        raise ContractError("selector 'ext:' is missing a plugin name")
    plugin = plugins.get(name) if isinstance(plugins, dict) else None
    if plugin is None:
        raise ContractError(f"unknown {kind} plugin: {name!r}")
    if getattr(plugin, "kind", None) != kind:
        raise ContractError(f"plugin {name!r} is not kind={kind!r}")
    return plugin


def _usage(raw) -> dict | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ContractError("provider usage must be a dict or None")
    out = {}
    for k in USAGE_KEYS:
        v = raw.get(k, 0)
        if isinstance(v, bool) or not isinstance(v, int) or v < 0:
            raise ContractError(f"provider usage.{k} must be a non-negative int")
        out[k] = v
    return out


class ExtProvider:
    """Adapter for an external provider plugin (kind='provider')."""

    def __init__(self, plugin, *, timeout: float = 60.0):
        if not callable(getattr(plugin, "complete", None)):
            raise ContractError("provider plugin must expose complete(messages, tools)")
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout <= 0:
            raise ContractError("provider timeout must be a positive number")
        self.plugin = plugin
        self.timeout = float(timeout)
        self.calls = 0
        self.usage_total = {k: 0 for k in USAGE_KEYS}
        self.cost_usd = 0.0
        self.cost_known = False

    async def complete(self, messages: list, tools: list) -> dict:
        self.calls += 1
        try:
            res = self.plugin.complete(messages, tools)
            if inspect.isawaitable(res):
                res = await asyncio.wait_for(res, timeout=self.timeout)
        except asyncio.TimeoutError as exc:
            raise ContractError(f"provider timeout after {self.timeout}s") from exc
        except ContractError:
            raise
        except Exception as exc:  # noqa: BLE001 - fail-closed boundary
            raise ContractError(f"provider error: {type(exc).__name__}: {exc}") from exc
        if not isinstance(res, dict):
            raise ContractError("provider must return a dict")
        if not isinstance(res.get("content", ""), str):
            raise ContractError("provider content must be a str")
        tc = res.get("tool_call")
        if tc is not None and not isinstance(tc, dict):
            raise ContractError("provider tool_call must be a dict or None")
        fr = res.get("finish_reason")
        if fr is not None and not isinstance(fr, str):
            raise ContractError("provider finish_reason must be a str or None")
        usage = _usage(res.get("usage"))
        if usage is not None:
            for k in USAGE_KEYS:
                self.usage_total[k] += usage[k]
        return res


def validate_messages(messages, who: str = "context plugin") -> list:
    if not isinstance(messages, list) or not messages:
        raise ContractError(f"{who}: must return a non-empty list of messages")
    prev = None
    for i, m in enumerate(messages):
        if not isinstance(m, dict):
            raise ContractError(f"{who}: message {i} is not a dict")
        role = m.get("role")
        if role not in VALID_ROLES:
            raise ContractError(f"{who}: message {i} has invalid role {role!r}")
        if not isinstance(m.get("content"), str):
            raise ContractError(f"{who}: message {i} content must be a str")
        if role == "tool" and prev != "assistant":
            raise ContractError(f"{who}: orphan role=tool message at index {i}")
        if m.get("tool_call") is not None and not isinstance(m.get("tool_call"), dict):
            raise ContractError(f"{who}: message {i} tool_call must be a dict")
        prev = role
    return messages


class ExtContext:
    """External context transform stacked after the built-in trim."""

    def __init__(self, raw, plugin, policy: dict):
        if not callable(getattr(plugin, "transform", None)):
            raise ContractError("context plugin must expose transform(messages, policy)")
        self.raw = raw
        self.plugin = plugin
        self.policy = policy
        self.calls = 0
        self.last_error = ""

    @property
    def usage_total(self):
        return getattr(self.raw, "usage_total", None)

    @property
    def cost_usd(self) -> float:
        try:
            return float(getattr(self.raw, "cost_usd", 0.0) or 0.0)
        except (TypeError, ValueError):
            return 0.0

    @property
    def cost_known(self) -> bool:
        return bool(getattr(self.raw, "cost_known", False))

    async def complete(self, messages: list, tools: list) -> dict:
        self.calls += 1
        self.last_error = ""
        try:
            out = self.plugin.transform(list(messages), self.policy)
            if inspect.isawaitable(out):
                raise ContractError("context transform must be synchronous")
            validate_messages(out)
        except ContractError as exc:
            self.last_error = str(exc)
            raise
        except Exception as exc:  # noqa: BLE001 - fail-closed boundary
            self.last_error = f"context transform error: {type(exc).__name__}: {exc}"
            raise ContractError(self.last_error) from exc
        return await self.raw.complete(out, tools)


class ExtChannel:
    """External channel adapter confined to ``root``."""

    def __init__(self, plugin, root):
        if not callable(getattr(plugin, "send", None)) or not callable(getattr(plugin, "write_artifact", None)):
            raise ContractError("channel plugin must expose send(msg) and write_artifact(name, blob)")
        self.plugin = plugin
        self.root = Path(root).resolve()
        self.sent: list[str] = []

    def _confine(self, name) -> Path:
        if not isinstance(name, str) or not name.strip():
            raise ContractError("artifact name must be a non-empty string")
        rel = Path(name)
        if rel.is_absolute() or ".." in rel.parts:
            raise ContractError(f"artifact name escapes root: {name!r}")
        target = (self.root / rel).resolve()
        try:
            target.relative_to(self.root)
        except ValueError as exc:
            raise ContractError(f"artifact path escapes root: {name!r}") from exc
        return target

    def send(self, msg: str) -> None:
        res = self.plugin.send(str(msg))
        if inspect.isawaitable(res):
            raise ContractError("channel send must be synchronous")
        self.sent.append(str(msg))

    def write_artifact(self, name: str, blob: dict) -> Path:
        self._confine(name)
        res = self.plugin.write_artifact(name, blob)
        if inspect.isawaitable(res):
            raise ContractError("channel write_artifact must be synchronous")
        if not isinstance(res, (str, Path)):
            raise ContractError("channel write_artifact must return a path (str/Path)")
        target = Path(res).resolve()
        try:
            target.relative_to(self.root)
        except ValueError as exc:
            raise ContractError(f"channel returned a path outside root: {res!r}") from exc
        return target


class ExporterRunner:
    """Best-effort exporter runner (D5); never raises on plugin failure."""

    def __init__(self, plugins: dict, *, timeout: float = 5.0):
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout <= 0:
            raise ContractError("exporter timeout must be a positive number")
        self.plugins = dict(plugins)
        self.timeout = float(timeout)

    def _call_one(self, plugin, payload: dict, trace_path: str) -> str:
        err: list[BaseException] = []

        def work():
            try:
                plugin.export(payload, trace_path)
            except BaseException as exc:  # noqa: BLE001 - recorded, not raised
                err.append(exc)

        t = threading.Thread(target=work, daemon=True)
        t.start()
        t.join(self.timeout)
        if t.is_alive():
            return f"timeout after {self.timeout}s"
        if err:
            return f"{type(err[0]).__name__}: {err[0]}"
        return ""

    def run(self, run_json: dict, trace_path: str) -> dict:
        out = copy.deepcopy(run_json)
        field = out.get("plugins")
        if not isinstance(field, dict):
            field = {}
            out["plugins"] = field
        errors: list[str] = []
        for name in sorted(self.plugins):
            plugin = self.plugins[name]
            if not callable(getattr(plugin, "export", None)):
                errors.append(f"{name}: export not callable")
                continue
            problem = self._call_one(plugin, copy.deepcopy(run_json), str(trace_path))
            if problem:
                errors.append(f"{name}: {problem}")
        field["exporter_errors"] = errors
        return out


__all__ = [
    "ContractError", "ExtChannel", "ExtContext", "ExtProvider", "ExporterRunner",
    "select_plugin", "validate_messages",
]
