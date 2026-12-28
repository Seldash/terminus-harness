"""Session: ordered turns, pure-JSON snapshot/restore, and trace replay check.

Replay convention: a trace event *witnesses* a turn when its ``attrs`` carries
both ``role`` and ``content`` (any event kind). Optional ``attrs["ts"]`` and
``attrs["name"]`` are compared too; without ``attrs["ts"]`` the event ``ts`` is
used as the turn timestamp. Witnesses must match ``Session.turns`` one-to-one
in order on role/content/name, and on ts when attrs provides it; otherwise
``ReplayMismatch`` is raised.

Note: ``Trace.span(kind, name, **attrs)`` takes the event name positionally, so
a witness carrying ``attrs["name"]`` must set it via ``span.set(name=...)`` or
``Trace.record({...})``.
"""

from __future__ import annotations

import json
from dataclasses import dataclass

from .trace import now_iso


class ReplayMismatch(Exception):
    """Session turns disagree with the events recorded in the trace."""


@dataclass
class Turn:
    role: str
    content: str
    ts: str
    name: str = ""

    def to_dict(self) -> dict:
        blob = {"role": self.role, "content": self.content, "ts": self.ts}
        if self.name:
            blob["name"] = self.name
        return blob

    @classmethod
    def from_dict(cls, blob: dict) -> "Turn":
        if not isinstance(blob, dict) or "role" not in blob or "content" not in blob:
            raise ValueError(f"bad turn payload: {blob!r}")
        return cls(
            role=str(blob["role"]),
            content=str(blob["content"]),
            ts=str(blob.get("ts") or ""),
            name=str(blob.get("name", "")),
        )


class Session:
    def __init__(self, id: str, turns: list[Turn] | None = None):
        if not id:
            raise ValueError("session id must be non-empty")
        self.id = str(id)
        self.turns: list[Turn] = []
        for turn in turns or []:
            self.append(turn)

    def append(self, turn: Turn) -> None:
        if not isinstance(turn, Turn):
            raise TypeError(f"append() expects Turn, got {type(turn).__name__}")
        if not turn.role:
            raise ValueError("turn.role must be non-empty")
        if not turn.ts:
            turn.ts = now_iso()
        self.turns.append(turn)

    def snapshot(self) -> dict:
        """Pure-JSON view of the session (round-trips through json.dumps)."""
        blob = {"id": self.id, "turns": [t.to_dict() for t in self.turns]}
        json.dumps(blob, sort_keys=True)  # pure JSON guard
        return blob

    @classmethod
    def restore(cls, blob: dict) -> "Session":
        if not isinstance(blob, dict) or "id" not in blob or "turns" not in blob:
            raise ValueError("session blob needs 'id' and 'turns'")
        if not isinstance(blob["turns"], list):
            raise ValueError("session 'turns' must be a list")
        return cls(str(blob["id"]), [Turn.from_dict(t) for t in blob["turns"]])

    def replay(self, trace) -> list[Turn]:
        """Rebuild turns from trace witnesses and verify they equal self.turns."""
        events = list(trace.events) if hasattr(trace, "events") else list(trace)
        witnessed: list[tuple[dict, Turn]] = []
        for ev in events:
            attrs = ev.get("attrs") if hasattr(ev, "get") else None
            if not isinstance(attrs, dict) or "role" not in attrs or "content" not in attrs:
                continue
            witnessed.append(
                (
                    ev,
                    Turn(
                        role=str(attrs["role"]),
                        content=str(attrs["content"]),
                        ts=str(attrs.get("ts") or ev.get("ts") or ""),
                        name=str(attrs.get("name", "")),
                    ),
                )
            )
        if len(witnessed) != len(self.turns):
            raise ReplayMismatch(
                f"turn count mismatch: session has {len(self.turns)}, trace witnessed {len(witnessed)}"
            )
        out: list[Turn] = []
        for idx, ((ev, got), want) in enumerate(zip(witnessed, self.turns)):
            for key in ("role", "content", "name"):
                if getattr(got, key) != getattr(want, key):
                    raise ReplayMismatch(
                        f"turn[{idx}].{key} mismatch: session={getattr(want, key)!r} trace={getattr(got, key)!r}"
                    )
            attrs = ev.get("attrs") or {}
            if "ts" in attrs and got.ts != want.ts:
                raise ReplayMismatch(f"turn[{idx}].ts mismatch: session={want.ts!r} trace={got.ts!r}")
            out.append(got)
        return out
