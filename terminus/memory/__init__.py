"""Terminus memory plugin (M2): MemoryPlugin + write CLI, data in <root>/plugins/memory/."""

from .plugin import MemOp, MemoryPlugin, TARGETS, TARGET_FILES, WriteResult

__all__ = ["MemOp", "MemoryPlugin", "TARGETS", "TARGET_FILES", "WriteResult"]
