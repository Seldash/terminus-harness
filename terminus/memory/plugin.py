"""MemoryPlugin (kind="memory"): two plain-text blocks under a hard char budget.

MEMORY.md (self notes) and USER.md (user profile) each get the same 2200-char
budget, checked independently. Writes are explicit ops (add / patch / remove)
applied to a copy; if the resulting text exceeds the budget the whole batch is
rejected (ok=False), the file on disk is untouched (same sha256), and the
result echoes the current entries. On success a pre-write snapshot lands in
plugins/memory/.history/<utc>.md, then the target file is replaced atomically
(same-directory temp file + os.replace).
"""

from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from ..library import SHARED_CAP, load_shared_memory, shared_block
from ..plugins.skill import PluginCtx

TARGETS = ("MEMORY", "USER")
TARGET_FILES = {"MEMORY": "MEMORY.md", "USER": "USER.md"}
ACTIONS = ("add", "patch", "remove")


@dataclass
class MemOp:
    action: str  # "add" | "patch" | "remove"
    old_text: str | None = None
    content: str | None = None


@dataclass
class WriteResult:
    ok: bool
    chars: int
    limit: int
    current: str
    error: str = ""


def _apply_ops(text: str, ops: list[MemOp]) -> tuple[str, str]:
    """Apply ops in order to a copy of ``text``; return (draft, error)."""
    draft = text
    for op in ops:
        if op.action == "add":
            body = op.content or ""
            if not body:
                raise ValueError("add requires non-empty content")
            sep = "" if (not draft or draft.endswith("\n")) else "\n"
            tail = "" if body.endswith("\n") else "\n"
            draft = f"{draft}{sep}{body}{tail}"
        elif op.action == "patch":
            if not op.old_text or op.content is None:
                raise ValueError("patch requires old_text and content")
            if op.old_text not in draft:
                return text, f"patch target not found: {op.old_text!r}"
            draft = draft.replace(op.old_text, op.content, 1)
        elif op.action == "remove":
            if not op.old_text:
                raise ValueError("remove requires old_text")
            if op.old_text not in draft:
                return text, f"remove target not found: {op.old_text!r}"
            draft = draft.replace(op.old_text, "", 1)
        else:
            raise ValueError(f"invalid action: {op.action!r}")
    return draft, ""


class MemoryPlugin:
    kind = "memory"
    budget = 2200

    def __init__(self) -> None:
        self._root: Path | None = None
        self._texts: dict[str, str] = {}
        self._errors: list[str] = []
        self._role = "default"
        self._shared: list[dict] = []

    def _memory_dir(self) -> Path:
        if self._root is None:
            raise RuntimeError("load() must be called before using MemoryPlugin")
        if self._role == "default":
            return self._root / "plugins" / "memory"
        return self._root / "roles" / self._role / "memory"

    def _path(self, target: str) -> Path:
        return self._memory_dir() / TARGET_FILES[target]

    def _read_disk(self, target: str) -> str:
        p = self._path(target)
        return p.read_text(encoding="utf-8") if p.is_file() else ""

    def _norm_target(self, target: str) -> str:
        if target not in TARGETS:
            raise ValueError(f"invalid target {target!r}; expected one of {', '.join(TARGETS)}")
        return target

    def load(self, ctx: PluginCtx) -> None:
        """Read MEMORY.md + USER.md into two independent blocks."""
        self._root = Path(ctx.root)
        self._role = getattr(ctx, "role", "default") or "default"
        self._texts = {}
        self._errors = []
        self._shared, shared_errs = load_shared_memory(self._root, self._role)
        self._errors.extend(shared_errs)
        for t in TARGETS:
            p = self._path(t)
            if not p.is_file():
                self._texts[t] = ""
                self._errors.append(f"missing {p.as_posix()}")
                continue
            try:
                self._texts[t] = p.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as exc:
                self._texts[t] = ""
                self._errors.append(f"{TARGET_FILES[t]}: read error: {exc}")

    def view(self, target: str = "MEMORY") -> dict:
        """Read-only composed view: shared records + private block (budget fail-closed)."""
        t = self._norm_target(target)
        shared = shared_block(self._shared)
        private = self._texts.get(t, "")
        parts = [p for p in (shared, private.rstrip("\n")) if p]
        text = "\n\n".join(parts)
        errs = []
        if len(shared) > SHARED_CAP:
            errs.append(f"SHARED_CAP_EXCEEDED: {len(shared)} > {SHARED_CAP}")
        if len(text) > self.budget:
            errs.append(f"BUDGET_EXCEEDED: {len(text)} > {self.budget}")
        return {"ok": not errs, "block": t, "view": text, "chars": len(text), "budget": self.budget,
                "shared_chars": len(shared), "shared_cap": SHARED_CAP, "shared_records": len(self._shared),
                "private_chars": len(private), "errors": errs}

    def _audit(self, target: str, result: str, chars: int, error_code: str = "") -> None:
        if self._root is None:
            return
        try:
            from .audit import append_event
            append_event(self._root, {"event": "memory.write", "target": target, "role": self._role,
                                      "result": result, "chars": chars, "budget": self.budget,
                                      "error_code": error_code})
        except Exception as exc:  # noqa: BLE001 - audit must not crash memory ops silently unnoticed
            self._errors.append(f"audit error: {exc}")

    def write(self, target: str, ops: list[MemOp]) -> WriteResult:
        """Apply a whole batch atomically; reject the batch if over budget."""
        t = self._norm_target(target)
        if not isinstance(ops, (list, tuple)) or not ops:
            raise ValueError("ops must be a non-empty list of MemOp")
        for op in ops:
            if not isinstance(op, MemOp):
                raise ValueError(f"op must be MemOp, got {type(op).__name__}")
            if op.action not in ACTIONS:
                raise ValueError(f"invalid action: {op.action!r}")
            if op.action == "add" and not (op.content or ""):
                raise ValueError("add requires non-empty content")
            if op.action == "patch" and (not op.old_text or op.content is None):
                raise ValueError("patch requires old_text and content")
            if op.action == "remove" and not op.old_text:
                raise ValueError("remove requires old_text")

        current = self._read_disk(t)
        self._texts[t] = current
        draft, err = _apply_ops(current, ops)
        if err:
            self._audit(t, "rejected", len(current), "APPLY_FAILED")
            return WriteResult(False, len(current), self.budget, current, err)
        shared = shared_block(self._shared)
        chars = len(shared + "\n\n" + draft.rstrip("\n")) if shared else len(draft)
        if chars > self.budget:
            self._audit(t, "rejected", chars, "BUDGET_EXCEEDED")
            return WriteResult(
                False,
                chars,
                self.budget,
                current,
                f"over budget by {chars - self.budget} chars ({chars}/{self.budget}); batch rejected, nothing written",
            )
        self.snapshot(t)
        self._atomic_write(self._path(t), draft)
        self._texts[t] = draft
        self._audit(t, "ok", chars)
        return WriteResult(True, chars, self.budget, draft)

    def snapshot(self, target: str | None = None) -> Path:
        """Write the pre-write state to plugins/memory/.history/<utc>.md."""
        hist = self._memory_dir() / ".history"
        hist.mkdir(parents=True, exist_ok=True)
        base = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        path = hist / f"{base}.md"
        n = 1
        while path.exists():
            path = hist / f"{base}-{n}.md"
            n += 1
        if target is None:
            text = "".join(f"# {t}\n{self._texts.get(t, '')}" for t in TARGETS)
        else:
            t = self._norm_target(target)
            text = self._texts.get(t, "")
        path.write_text(text, encoding="utf-8")
        return path

    @staticmethod
    def _atomic_write(path: Path, text: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(text)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def health(self) -> dict:
        errors = list(self._errors)
        if self._root is not None:
            for t in TARGETS:
                p = self._path(t)
                if not p.is_file() and f"missing {p.as_posix()}" not in errors:
                    errors.append(f"missing {p.as_posix()}")
                elif len(self._texts.get(t, "")) > self.budget:
                    errors.append(f"{TARGET_FILES[t]} over budget: {len(self._texts[t])}/{self.budget}")
        return {"ok": not errors, "count": len(self._texts), "errors": errors}

    def teardown(self) -> None:
        self._root = None
        self._texts = {}
        self._errors = []
        self._shared = []
        self._role = "default"


__all__ = ["ACTIONS", "MemOp", "MemoryPlugin", "TARGETS", "TARGET_FILES", "WriteResult"]
