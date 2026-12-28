"""Trace: append-only event log, one JSON object per line, stable key order.

Event shape (fixed, SPEC §3):
    {"ts": ISO8601, "trace_id": str, "kind": str, "name": str, "attrs": {...}}
``kind`` is lowercase and limited to KINDS.
"""

from __future__ import annotations

import json
import time
import uuid
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path

KINDS = ("model", "tool", "guardrail", "handoff", "skill.load")
EVENT_KEYS = ("ts", "trace_id", "kind", "name", "attrs")
_MISSING = object()


def now_iso() -> str:
    """UTC ISO8601 timestamp with millisecond precision."""
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class Event:
    """Trace event: dict-like plus attribute access; rejects unknown kinds."""

    __slots__ = ("ts", "trace_id", "kind", "name", "attrs")

    def __init__(self, ts: str, trace_id: str, kind: str, name: str, attrs: dict | None = None):
        if kind not in KINDS:
            raise ValueError(f"invalid event kind {kind!r}; must be one of {KINDS}")
        self.ts = str(ts)
        self.trace_id = str(trace_id)
        self.kind = kind
        self.name = str(name)
        self.attrs = deepcopy(dict(attrs or {}))
        json.dumps(self.attrs, sort_keys=True)  # fail fast on non-JSON attrs

    @classmethod
    def from_dict(cls, data: "dict | Event") -> "Event":
        if isinstance(data, Event):
            return data
        if not isinstance(data, dict):
            raise TypeError(f"event must be a dict, got {type(data).__name__}")
        unknown = sorted(set(data) - set(EVENT_KEYS))
        if unknown:
            raise ValueError(f"unknown event keys: {unknown}")
        if "kind" not in data or "name" not in data:
            raise ValueError("event needs at least 'kind' and 'name'")
        return cls(
            ts=data.get("ts") or now_iso(),
            trace_id=data.get("trace_id") or "",
            kind=data["kind"],
            name=data["name"],
            attrs=data.get("attrs") or {},
        )

    def to_dict(self) -> dict:
        return {"ts": self.ts, "trace_id": self.trace_id, "kind": self.kind, "name": self.name, "attrs": deepcopy(self.attrs)}

    # dict-like surface
    def __getitem__(self, key):
        if key not in EVENT_KEYS:
            raise KeyError(key)
        return getattr(self, key)

    def get(self, key, default=None):
        return getattr(self, key, default) if key in EVENT_KEYS else default

    def __contains__(self, key) -> bool:
        return key in EVENT_KEYS

    def __iter__(self):
        return iter(EVENT_KEYS)

    def __len__(self) -> int:
        return len(EVENT_KEYS)

    def keys(self):
        return list(EVENT_KEYS)

    def items(self):
        return [(k, getattr(self, k)) for k in EVENT_KEYS]

    def __eq__(self, other) -> bool:
        if isinstance(other, Event):
            return self.to_dict() == other.to_dict()
        if isinstance(other, dict):
            return self.to_dict() == other
        return NotImplemented

    def __repr__(self) -> str:
        return f"Event(kind={self.kind!r}, name={self.name!r}, ts={self.ts!r})"


class _Span:
    """Context manager that records one event when it exits."""

    def __init__(self, trace: "Trace", kind: str, name: str, attrs: dict):
        if kind not in KINDS:
            raise ValueError(f"invalid span kind {kind!r}; must be one of {KINDS}")
        self.trace = trace
        self.kind = kind
        self.name = name
        self.attrs = dict(attrs)
        self.ts = None
        self._t0 = None

    def set(self, **attrs) -> "_Span":
        self.attrs.update(attrs)
        return self

    def __enter__(self) -> "_Span":
        self.ts = now_iso()
        self._t0 = time.monotonic()
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        attrs = dict(self.attrs)
        if self._t0 is not None:
            attrs.setdefault("duration_ms", round((time.monotonic() - self._t0) * 1000, 3))
        if exc_type is None:
            attrs.setdefault("status", "ok")
        else:
            attrs["status"] = "error"
            attrs.setdefault("error", f"{exc_type.__name__}: {exc}")
        self.trace.record({"ts": self.ts or now_iso(), "kind": self.kind, "name": self.name, "attrs": attrs})
        return False  # never swallow: caller/tool wrapper decides fail-closed handling


class Trace:
    def __init__(self, trace_id: str | None = None, events: list | None = None):
        self.trace_id = str(trace_id) if trace_id else uuid.uuid4().hex[:16]
        self._events: list[dict] = []
        for ev in events or []:
            self.record(ev)

    @property
    def events(self) -> list[dict]:
        return deepcopy(self._events)

    def __len__(self) -> int:
        return len(self._events)

    def __iter__(self):
        return iter([Event.from_dict(e) for e in self.events])

    def span(self, kind: str, name: str, **attrs) -> _Span:
        """Span context manager. ``attrs`` keys must not be named kind/name
        (use ``span.set(...)`` for an attr called ``name``)."""
        return _Span(self, kind, name, attrs)

    def record(self, event: dict | Event) -> None:
        """Append one event (only appends; validates shape and kind)."""
        ev = Event.from_dict(event)
        if not ev.trace_id:
            ev = Event(ev.ts, self.trace_id, ev.kind, ev.name, ev.attrs)
        elif ev.trace_id != self.trace_id:
            raise ValueError(f"event trace_id {ev.trace_id!r} != trace {self.trace_id!r}")
        self._events.append(ev.to_dict())

    def flush(self, path: str | Path) -> None:
        """Write all events as JSONL (one sorted-key JSON object per line)."""
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("w", encoding="utf-8") as fh:
            for ev in self._events:
                fh.write(json.dumps(ev, sort_keys=True, ensure_ascii=False) + "\n")

    @classmethod
    def load(cls, path: str | Path, trace_id: str | None = None) -> "Trace":
        """Read a JSONL trace back (blank lines ignored)."""
        p = Path(path)
        events = [json.loads(line) for line in p.read_text(encoding="utf-8").splitlines() if line.strip()]
        tid = trace_id or (events[0].get("trace_id") if events else None)
        return cls(trace_id=tid, events=events)

    def find(self, **query) -> list[dict]:
        """Filter events: top-level keys (ts/trace_id/kind/name/attrs) or attrs keys.

        Values compare by equality, or by callable predicate when callable.
        """
        out = []
        for ev in self._events:
            hit = True
            for key, want in query.items():
                if key in EVENT_KEYS:
                    actual = ev.get(key)
                else:
                    actual = ev["attrs"].get(key, _MISSING)
                if callable(want):
                    hit = bool(want(actual))
                else:
                    hit = actual == want
                if not hit:
                    break
            if hit:
                out.append(deepcopy(ev))
        return out
