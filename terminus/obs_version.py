"""obs/v2 run.json version/budget blocks + guardrail rule_id (core-external).

Schema obs/v2 P1: computed once at run start, frozen for the run.
Full notes: docs/modules/obs_version.md
"""
from __future__ import annotations

import hashlib
from pathlib import Path

from . import __version__
from .library import skill_roots, tree_sha

_RULE_BY_CODE = {
    "policy_allow": "policy.allow", "policy_deny": "policy.allow", "policy_missing": "policy.load",
    "credential_in_args": "credential.gate", "no_credential": "credential.gate",
    "approved": "approval.scope", "approval_denied": "approval.scope", "approval_error": "approval.scope",
    "no_guardrail": "guardrail.required", "guardrail_allow": "guardrail.class",
    "guardrail_error": "guardrail.error", "unknown_risk": "guardrail.unknown_risk",
    "not_applicable": "guardrail.none",
}


def rule_id(attrs: dict) -> str:
    """Map a guardrail decision code to a stable rule id (no core change)."""
    return _RULE_BY_CODE.get(str(attrs.get("code") or ""), "guardrail.other")


def _sha_file(path) -> "str | None":
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except (OSError, TypeError):
        return None


def skills_block(root, role: "str | None", enabled: bool) -> dict:
    """Hash every existing skill root; null + reason when plugins are off."""
    if not enabled:
        return {"skills_sha256": None, "reason": "plugins disabled"}
    parts = [f"{src}\0{tree_sha(d)}" for src, d in skill_roots(Path(root), role or "default") if d.is_dir()]
    sha = hashlib.sha256("\n".join(sorted(parts)).encode("utf-8")).hexdigest() if parts else None
    return {"skills_sha256": sha, "reason": "" if parts else "no skill roots"}


def version_block(policy_path, provider: str, model: str, skills: dict) -> dict:
    """Obs/v2 version block (frozen for the run; written to run.json["version"])."""
    return {"schema": "obs/v2", "runtime": __version__, "policy_sha256": _sha_file(policy_path),
            "skills_sha256": skills.get("skills_sha256"), "skills_reason": skills.get("reason", ""),
            "model": {"provider": provider, "model": model}}


def budget_block(cap, provider) -> dict:
    """Budget observability: effective max_total_tokens + whether a hard stop fired."""
    obj, hit, seen = provider, False, 0
    while obj is not None and seen < 8:
        hit = hit or bool(getattr(obj, "hard_stops", 0))
        obj = getattr(obj, "inner", None)
        seen += 1
    return {"max_total_tokens": cap, "hit": hit}
