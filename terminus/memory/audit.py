"""Append-only memory audit log with hash chain (core-external, stdlib only).

Each line is a JSON event:
  {event_id, ts, event, ..., prev_event_hash, event_hash}
event_hash = sha256(canonical_json(event minus event_hash)); the first event's
prev_event_hash is 64 zeros. Only metadata is recorded (never memory text).
"""
from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timezone
from pathlib import Path

GENESIS = "0" * 64


def audit_path(root: Path) -> Path:
    return Path(root) / "logs" / "memory-audit.jsonl"


def _canon(obj: dict) -> str:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _hash(obj: dict) -> str:
    return hashlib.sha256(_canon(obj).encode("utf-8")).hexdigest()


def _last_hash(path: Path) -> str:
    if not path.is_file():
        return GENESIS
    last = GENESIS
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if isinstance(obj, dict) and isinstance(obj.get("event_hash"), str):
            last = obj["event_hash"]
    return last


def append_event(root: Path, event: dict) -> dict:
    """Append one event to <root>/logs/memory-audit.jsonl and return it."""
    path = audit_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    ev = {"event_id": uuid.uuid4().hex,
          "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
          **event, "prev_event_hash": _last_hash(path)}
    ev["event_hash"] = _hash({k: v for k, v in ev.items() if k != "event_hash"})
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(ev, sort_keys=True, ensure_ascii=False) + "\n")
    return ev


def verify_chain(path: Path) -> list[str]:
    """Return human-readable problems ([] = chain valid)."""
    errors: list[str] = []
    if not Path(path).is_file():
        return errors
    prev = GENESIS
    for lineno, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            ev = json.loads(line)
        except ValueError:
            errors.append(f"line {lineno}: invalid json")
            continue
        body = {k: v for k, v in ev.items() if k != "event_hash"} if isinstance(ev, dict) else {}
        if ev.get("prev_event_hash") != prev:
            errors.append(f"line {lineno}: prev_event_hash mismatch")
        if _hash(body) != ev.get("event_hash"):
            errors.append(f"line {lineno}: event_hash mismatch")
        prev = str(ev.get("event_hash") or "")
    return errors


__all__ = ["GENESIS", "append_event", "audit_path", "verify_chain"]
