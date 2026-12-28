"""Handoff: named hand-off descriptor to another agent/target (core 6, SPEC §2)."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class Handoff:
    """Minimal handoff: ``name``, ``target`` (alias ``agent``), ``description``."""

    name: str
    target: str = ""
    description: str = ""
    agent: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("handoff name must be a non-empty string")
        target = str(self.target or self.agent or "").strip()
        if not target:
            raise ValueError("handoff needs a target (or agent)")
        self.target = target
        self.agent = str(self.agent or "").strip() or target
        self.description = str(self.description or "")

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "target": self.target,
            "agent": self.agent,
            "description": self.description,
        }
