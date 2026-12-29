"""Role-scoped shared skill library helpers (core-external, read-only).

Scope string forms in SKILL.md frontmatter (flat key/value):
  absent / ""        -> private:<owner_role>   (owner_role defaults to "default" for library/)
  all                -> visible to every role
  roles:a,b          -> visible to the listed roles only
  private:<role>     -> visible to that role only; must equal owner_role
  group:*            -> unsupported in this MVP (fail-closed)

Roots scanned for a role, in order:
  plugins/skills      legacy/local root, private to the running role
  roles/<role>/skills role overlay, must stay private
  library/skills      shared root, filtered by scope visibility

Policy: a visible skill name coming from >1 source with different tree sha256
is a SCOPE_CONFLICT (not loaded); identical sha is de-duplicated by caller.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path

ROLE_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
MEMORY_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,47}$")
SHARED_CAP = 800
TRUST_LAYERS = ("builtin", "verified", "community", "agent-authored", "scratch")
_SKILL_IGNORE = {"skill_index.json"}


class ScopeError(ValueError):
    """Invalid or unsupported scope string."""


@dataclass(frozen=True)
class Scope:
    kind: str                    # "all" | "roles" | "private"
    roles: tuple[str, ...]

    def visible_to(self, role: str) -> bool:
        return self.kind == "all" or role in self.roles


def valid_role(role: object) -> bool:
    return isinstance(role, str) and bool(ROLE_RE.match(role))


def parse_scope(raw: str | None, *, owner_role: str = "default") -> Scope:
    """Parse a scope string; fail-closed on unknown forms."""
    if not valid_role(owner_role):
        raise ScopeError(f"invalid owner_role: {owner_role!r}")
    text = (raw or "").strip()
    if not text or text == "private":
        return Scope("private", (owner_role,))
    if text == "all":
        return Scope("all", ())
    if text == "group" or text.startswith("group:"):
        raise ScopeError("group scope is not supported in this MVP")
    if text.startswith("roles:"):
        roles: list[str] = []
        for item in (t.strip() for t in text[len("roles:"):].split(",")):
            if not item or not valid_role(item):
                raise ScopeError(f"invalid roles scope: {text!r}")
            if item not in roles:
                roles.append(item)
        return Scope("roles", tuple(roles))
    if text.startswith("private:"):
        target = text[len("private:"):].strip()
        if not valid_role(target) or target != owner_role:
            raise ScopeError(f"private scope must match owner_role {owner_role!r}")
        return Scope("private", (owner_role,))
    raise ScopeError(f"unknown scope: {text!r}")


def tree_sha(directory: Path) -> str:
    """Directory-tree hash: sorted 'rel\\0<file sha>' lines joined by newline."""
    files = []
    for p in sorted(directory.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(directory).as_posix()
        if rel.startswith(".state/") or rel.endswith(".tmp") or p.name in _SKILL_IGNORE:
            continue
        files.append(rel)
    lines = [f"{rel}\0{hashlib.sha256((directory / rel).read_bytes()).hexdigest()}" for rel in sorted(files)]
    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()



def load_shared_memory(root: Path, role: str) -> tuple[list[dict], list[str]]:
    """Read library/memory/shared.jsonl; return (records visible to role, errors)."""
    path = Path(root) / "library" / "memory" / "shared.jsonl"
    records: list[dict] = []
    errors: list[str] = []
    if not path.is_file():
        return records, errors
    import json
    for lineno, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not raw.strip():
            continue
        try:
            obj = json.loads(raw)
        except ValueError:
            errors.append(f"shared.jsonl:{lineno}: invalid JSON")
            continue
        if not isinstance(obj, dict) or not isinstance(obj.get("id"), str) or not MEMORY_ID_RE.match(obj["id"]):
            errors.append(f"shared.jsonl:{lineno}: invalid record/id")
            continue
        if not isinstance(obj.get("text"), str) or not obj["text"].strip():
            errors.append(f"shared.jsonl:{lineno}: empty text")
            continue
        owner = str(obj.get("owner_role") or "default")
        try:
            scope = parse_scope(obj.get("scope"), owner_role=owner)
        except ScopeError as exc:
            errors.append(f"shared.jsonl:{lineno}: {exc}")
            continue
        if scope.visible_to(role):
            records.append({"id": obj["id"], "text": obj["text"], "scope": obj.get("scope") or "private", "owner_role": owner})
    return records, errors


def shared_block(records: list[dict]) -> str:
    """Render visible shared records as read-only bullet lines."""
    return "\n".join(f"- {r['text'].strip()}" for r in records)

def publish_shared_record(root: Path, record: dict, *, max_chars: int = SHARED_CAP) -> tuple[dict | None, str]:
    """Human/admin publish path: validate + append one record to shared.jsonl.

    Returns (record, error); refuses duplicate ids (same or different content)
    and publishes that would exceed SHARED_CAP rendered chars (fail-closed).
    """
    import json
    if not isinstance(record, dict):
        return None, "record must be a dict"
    rid, text = record.get("id"), record.get("text")
    if not isinstance(rid, str) or not MEMORY_ID_RE.match(rid):
        return None, f"invalid id: {rid!r}"
    if not isinstance(text, str) or not text.strip():
        return None, "empty text"
    owner = str(record.get("owner_role") or "default")
    scope_raw = record.get("scope") or "private"
    try:
        parse_scope(scope_raw, owner_role=owner)
    except ScopeError as exc:
        return None, str(exc)
    rec = {"id": rid, "text": text, "scope": scope_raw, "owner_role": owner}
    path = Path(root) / "library" / "memory" / "shared.jsonl"
    existing: list[dict] = []
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                try:
                    obj = json.loads(line)
                except ValueError:
                    return None, "existing shared.jsonl has invalid JSON; refusing to append"
                if isinstance(obj, dict):
                    existing.append(obj)
    if any(r.get("id") == rid for r in existing):
        return None, f"duplicate id: {rid}"
    block = shared_block(existing + [rec])
    if len(block) > max_chars:
        return None, f"shared cap exceeded: {len(block)} > {max_chars}"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    return rec, ""


def skill_roots(root: Path, role: str) -> list[tuple[str, Path]]:
    """Return (source, dir) roots for a role; "library" is the shared root."""
    root = Path(root)
    return [
        ("plugins", root / "plugins" / "skills"),
        (f"role:{role}", root / "roles" / role / "skills"),
        ("library", root / "library" / "skills"),
    ]


__all__ = [
    "ROLE_RE", "Scope", "ScopeError", "TRUST_LAYERS",
    "MEMORY_ID_RE", "SHARED_CAP", "load_shared_memory", "parse_scope", "publish_shared_record",
    "shared_block", "skill_roots", "tree_sha", "valid_role",
]
