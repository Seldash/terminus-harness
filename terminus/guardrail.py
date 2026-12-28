"""Guardrail surface: Decision / Guardrail protocol / B-class policy gate.

Layers (SPEC §2):
  Decision         -- one verdict: allow | deny | halt (+ reason, + code)
  Guardrail        -- Protocol every guardrail satisfies
  PolicyGuardrail  -- B class, scope {write, net, deliver}, fail_mode "halt",
                      allowlists from policy.json (deny by default)
  GuardrailRegistry-- registration rules (no warn-only B class) + fail-closed check()
  gate()           -- async helper for the run loop: list|Registry + event + ctx -> Decision

Fail-closed rules:
  * missing/unparseable policy -> PolicyMissing; callers treat it as halt
  * a B-class guardrail may not register with fail_mode outside {"deny","halt"}
  * check() raising anything -> Decision("deny", code="guardrail_error")
  * write/net/deliver risk with no B-class guardrail covering it -> deny
"""

from __future__ import annotations

import json
import os
import posixpath
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Protocol, runtime_checkable
from urllib.parse import urlparse

KINDS = ("allow", "deny", "halt")
RISKS = ("read", "write", "net", "deliver", "exec")
GUARDED_SCOPES = ("write", "net", "deliver", "exec")
CLS_KINDS = ("A", "B")
FAIL_MODES = ("deny", "halt")
A_FAIL_MODES = ("deny", "halt", "warn")

_TARGET_KEYS = {
    "write": ("path", "file", "target"),
    "net": ("host", "url", "target"),
    "deliver": ("target", "to", "dest", "artifact", "path"),
}


@dataclass
class Decision:
    kind: str  # allow | deny | halt
    reason: str = ""
    code: str = ""

    def __post_init__(self) -> None:
        if self.kind not in KINDS:
            raise ValueError(f"invalid decision kind {self.kind!r}; must be one of {KINDS}")

    @property
    def allowed(self) -> bool:
        return self.kind == "allow"


@runtime_checkable
class Guardrail(Protocol):
    id: str
    cls: str  # "A" | "B"
    scope: frozenset[str]
    fail_mode: str  # "deny" | "halt"

    async def check(self, event, ctx) -> Decision: ...


class PolicyMissing(Exception):
    """Policy file absent, unreadable, or not a valid allowlist document."""


# --------------------------------------------------------------------------- policy


def validate_policy(data, source: str = "<policy>") -> dict:
    """Return a validated policy dict; raise PolicyMissing on any shape error."""
    if not isinstance(data, dict):
        raise PolicyMissing(f"{source}: policy must be a JSON object, got {type(data).__name__}")
    allow = data.get("allow")
    if not isinstance(allow, dict):
        raise PolicyMissing(f"{source}: policy needs an 'allow' object")
    unknown = sorted(set(allow) - set(GUARDED_SCOPES))
    if unknown:
        raise PolicyMissing(f"{source}: unknown allow keys {unknown}; allowed: {list(GUARDED_SCOPES)}")
    for key, items in allow.items():
        if not isinstance(items, list) or any(not isinstance(x, str) for x in items):
            raise PolicyMissing(f"{source}: allow[{key!r}] must be a list of strings")
    if data.get("deny_by_default") is not True:
        raise PolicyMissing(f"{source}: deny_by_default must be true (warn-only policy rejected)")
    return data


def load_policy(path: "str | os.PathLike | None") -> dict:
    """Load policy.json. None / missing / unparseable -> PolicyMissing."""
    if path is None:
        raise PolicyMissing("no policy path (POLICY unset and path=None)")
    p = Path(path)
    if not p.is_file():
        raise PolicyMissing(f"policy file not found: {p}")
    try:
        raw = p.read_text(encoding="utf-8")
    except OSError as exc:
        raise PolicyMissing(f"policy unreadable: {p}: {exc}") from exc
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise PolicyMissing(f"policy is not valid JSON: {p}: {exc}") from exc
    return validate_policy(data, source=str(p))


def default_policy_path() -> Path:
    """$POLICY if set, else terminus/policy.json next to this module."""
    env = os.environ.get("POLICY")
    if env:
        return Path(env)
    return Path(__file__).resolve().with_name("policy.json")


# --------------------------------------------------------------------------- targets


def _attrs(event) -> dict:
    """Best-effort attrs dict for Event objects, trace-event dicts, or bare dicts."""
    if isinstance(event, dict):
        merged = {k: v for k, v in event.items() if k != "attrs"}
        inner = event.get("attrs")
        if isinstance(inner, dict):
            merged.update(inner)
        return merged
    inner = getattr(event, "attrs", None)
    merged = dict(inner) if isinstance(inner, dict) else {}
    risk = getattr(event, "risk", None)
    if isinstance(risk, str) and risk and "risk" not in merged:
        merged["risk"] = risk
    return merged


def _event_kind(event) -> str:
    if isinstance(event, dict):
        return str(event.get("kind") or "")
    return str(getattr(event, "kind", "") or "")


def event_risk(event) -> str:
    a = _attrs(event)
    for key in ("risk", "tool_risk"):
        val = a.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip().lower()
    return ""


def event_target(event, risk: str) -> "str | None":
    a = _attrs(event)
    raw_args = a.get("args")
    args: dict = raw_args if isinstance(raw_args, dict) else {}
    for src in (a, args):
        for key in _TARGET_KEYS.get(risk, ("target",)):
            val = src.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
    return None


def _norm_rel(path: str) -> "str | None":
    """Normalise a relative path; None if absolute, home-relative, or escaping."""
    s = path.replace("\\", "/").strip()
    if not s:
        return None
    if s.startswith("/") or s.startswith("~"):
        return None
    if len(s) > 1 and s[1] == ":":
        return None
    n = posixpath.normpath(s)
    if n in (".", "..") or n.startswith("../"):
        return None
    return n


def _path_matches(target: str, rule: str) -> bool:
    t, r = _norm_rel(target), _norm_rel(rule)
    if t is None or r is None:
        return False
    return t == r or t.startswith(r + "/")


def _host_of(value: str) -> str:
    v = value.strip().lower()
    if "://" in v:
        v = urlparse(v).hostname or ""
    else:
        v = v.split("/", 1)[0]
        if v.startswith("["):
            v = v[1:].split("]", 1)[0]
        elif v.count(":") == 1:
            v = v.split(":", 1)[0]
    return v.rstrip(".")


def _host_matches(target: str, rule: str) -> bool:
    host = _host_of(target)
    want = rule.strip().lower().rstrip(".")
    if not host or not want:
        return False
    if want.startswith("*."):
        return host.endswith(want[1:])
    if want.startswith("."):
        return host.endswith(want)
    return host == want


def _matches(risk: str, target: str, allowed: list) -> bool:
    for rule in allowed:
        if not isinstance(rule, str) or not rule.strip():
            continue
        if risk == "net":
            if _host_matches(target, rule):
                return True
        elif risk == "deliver":
            if target == rule.strip() or _path_matches(target, rule):
                return True
        else:
            if _path_matches(target, rule):
                return True
    return False


# --------------------------------------------------------------------------- B class


class PolicyGuardrail:
    """B-class guardrail: allowlists from policy.json; everything else halts."""

    cls = "B"
    scope = frozenset(GUARDED_SCOPES)
    fail_mode = "halt"

    def __init__(self, policy: "dict | None" = None, path=None, id: str = "policy"):
        self.id = id
        self._static = policy is not None
        self._policy = validate_policy(policy) if policy is not None else None
        if self._policy is None:
            self._path = str(path) if path is not None else str(default_policy_path())
            self._policy = load_policy(self._path)  # fail fast: PolicyMissing
        else:
            self._path = str(path) if path is not None else None

    @property
    def policy(self) -> dict:
        # path-backed policies are re-read so a deleted/edited file halts
        if not self._static and self._path is not None:
            return load_policy(self._path)
        return self._policy or {}

    async def check(self, event, ctx) -> Decision:
        policy = self.policy  # PolicyMissing propagates -> caller halts
        allowed = policy.get("allow", {})
        risk = event_risk(event)
        if risk not in GUARDED_SCOPES:
            return Decision("allow", reason=f"not a guarded risk: {risk or 'unknown'}", code="not_applicable")
        target = event_target(event, risk)
        if not target:
            return Decision("halt", reason=f"{risk} event without target", code="policy_deny")
        if _matches(risk, target, list(allowed.get(risk, []))):
            return Decision("allow", reason=f"{risk} allowed: {target}", code="policy_allow")
        return Decision("halt", reason=f"{risk} not in allowlist: {target}", code="policy_deny")


# --------------------------------------------------------------------------- registry


async def _safe_check(g, event, ctx, *, policy_halt: bool) -> Decision:
    try:
        d = await g.check(event, ctx)
    except Exception as exc:  # noqa: BLE001 - fail-closed boundary
        if policy_halt and isinstance(exc, PolicyMissing):
            return Decision("halt", reason=str(exc), code="policy_missing")
        return Decision("deny", reason=f"{type(exc).__name__}: {exc}", code="guardrail_error")
    if not isinstance(d, Decision):
        return Decision("deny", reason=f"guardrail {getattr(g, 'id', '?')} returned {type(d).__name__}", code="guardrail_error")
    return d


async def _run(items: list, event, ctx, risk: "str | None", *, policy_halt: bool) -> Decision:
    risk = (risk or event_risk(event) or "").strip().lower()
    if not risk:
        if _event_kind(event) == "tool":
            return Decision("deny", reason="tool event without risk; cannot match a B-class guardrail", code="unknown_risk")
        return Decision("allow", reason="no risk attached", code="not_applicable")
    if risk not in GUARDED_SCOPES:
        return Decision("allow", reason=f"risk {risk!r} needs no B-class guardrail", code="not_applicable")
    covering = [g for g in items if getattr(g, "cls", None) == "B" and risk in frozenset(getattr(g, "scope", None) or ())]
    if not covering:
        return Decision("deny", reason=f"tool.risk={risk} but no B-class guardrail covers it", code="no_guardrail")
    first_deny = None
    for g in covering:
        d = await _safe_check(g, event, ctx, policy_halt=policy_halt)
        if d.kind == "allow":
            continue
        if d.kind == "halt":
            return d  # halt wins immediately
        if first_deny is None:
            first_deny = d
    if first_deny is not None:
        return first_deny
    return Decision("allow", reason=f"{risk} allowed by {[g.id for g in covering]}", code="guardrail_allow")


class GuardrailRegistry:
    """Registration rules (no warn-only B class) + fail-closed check()."""

    def __init__(self, guardrails: Iterable = ()):
        self._items: list = []
        for g in guardrails:
            self.add(g)

    def __iter__(self):
        return iter(self._items)

    def __len__(self) -> int:
        return len(self._items)

    @property
    def items(self) -> list:
        return list(self._items)

    def add(self, g) -> None:
        gid = getattr(g, "id", None)
        if not isinstance(gid, str) or not gid:
            raise ValueError("guardrail needs a non-empty string id")
        cls = getattr(g, "cls", None)
        if cls not in CLS_KINDS:
            raise ValueError(f"guardrail {gid!r}: cls must be one of {CLS_KINDS}, got {cls!r}")
        fail_mode = getattr(g, "fail_mode", None)
        if cls == "B" and fail_mode not in FAIL_MODES:
            raise ValueError(
                f"guardrail {gid!r}: B-class guardrail must fail closed "
                f"(fail_mode in {FAIL_MODES}), got {fail_mode!r}; warn-only registration rejected"
            )
        if cls == "A" and fail_mode not in A_FAIL_MODES:
            raise ValueError(f"guardrail {gid!r}: fail_mode must be one of {A_FAIL_MODES}, got {fail_mode!r}")
        if not hasattr(g, "scope"):
            raise ValueError(f"guardrail {gid!r}: missing scope")
        if any(getattr(x, "id", None) == gid for x in self._items):
            raise ValueError(f"duplicate guardrail id: {gid!r}")
        self._items.append(g)

    def covering(self, risk: str) -> list:
        return [g for g in self._items if getattr(g, "cls", None) == "B" and risk in frozenset(getattr(g, "scope", None) or ())]

    async def check(self, event, ctx, risk: "str | None" = None) -> Decision:
        # Registry.check maps every exception to deny (SPEC §4 1.5); gate() adds halt on PolicyMissing.
        return await _run(list(self._items), event, ctx, risk=risk, policy_halt=False)


async def gate(guardrails, event, ctx, risk: "str | None" = None) -> Decision:
    """Run-loop helper: list[Guardrail] | GuardrailRegistry -> Decision.

    Usage in S3:
        decision = await gate(self.guardrails, event, ctx, risk=tool.risk)
    PolicyMissing -> halt(code="policy_missing"); any other error -> deny(code="guardrail_error");
    a write/net/deliver risk with no covering B-class guardrail -> deny(code="no_guardrail").
    """
    items = guardrails.items if isinstance(guardrails, GuardrailRegistry) else list(guardrails or ())
    return await _run(items, event, ctx, risk=risk, policy_halt=True)
