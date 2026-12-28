"""SkillPlugin (kind="skill"): progressive disclosure L1 index -> L2 body.

L1: scan plugins/skills/*/SKILL.md frontmatter -> plugins/skills/skill_index.json
    (only name / description / path; never the body).
L2: read_body(name, ctx) reads SKILL.md body and records exactly one
    kind="skill.load" trace event on first load of that skill in this plugin
    instance (attrs: name, chars). Repeat calls return the cached body without
    recording another event.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

from ..skill_validate import parse_frontmatter, validate_skill

_TOKEN_RE = re.compile(r"[a-z0-9]+")
_STOP = {"the", "and", "for", "when", "use", "with", "from", "this", "that", "into", "are", "not", "its"}


def _tokens(text: str) -> set[str]:
    return {t for t in _TOKEN_RE.findall(str(text).lower()) if len(t) >= 3 and t not in _STOP}


@dataclass
class PluginCtx:
    """Read-only view handed to plugins: root path, session, trace."""

    root: Path
    session: object = None
    trace: object = None

    def __post_init__(self) -> None:
        self.root = Path(self.root)


class SkillPlugin:
    kind = "skill"

    def __init__(self) -> None:
        self._index: list[dict] = []
        self._loaded: dict[str, str] = {}
        self._errors: list[str] = []

    def _skills_dir(self, ctx: PluginCtx) -> Path:
        return Path(ctx.root) / "plugins" / "skills"

    def load(self, ctx: PluginCtx) -> None:
        """Scan L1 frontmatter, rebuild plugins/skills/skill_index.json."""
        self._index = []
        self._loaded = {}
        self._errors = []
        sdir = self._skills_dir(ctx)
        entries: list[dict] = []
        seen: set[str] = set()
        if sdir.is_dir():
            for d in sorted(sdir.iterdir(), key=lambda p: p.name):
                if not d.is_dir() or d.name.startswith("."):
                    continue
                skill_md = d / "SKILL.md"
                if not skill_md.is_file():
                    continue
                try:
                    reasons = validate_skill(skill_md)
                except Exception as exc:  # noqa: BLE001 - fail-closed per skill
                    reasons = [f"validate error: {type(exc).__name__}: {exc}"]
                if reasons:
                    self._errors.append(f"{d.name}: {'; '.join(reasons)}")
                    continue
                try:
                    meta, _dups, _body, _errors = parse_frontmatter(skill_md.read_text(encoding="utf-8"))
                except (OSError, UnicodeDecodeError) as exc:
                    self._errors.append(f"{d.name}: read error: {exc}")
                    continue
                name = meta.get("name", "").strip()
                if name in seen:
                    self._errors.append(f"{d.name}: duplicate skill name {name!r}")
                    continue
                seen.add(name)
                try:
                    rel = skill_md.resolve().relative_to(Path(ctx.root).resolve()).as_posix()
                except ValueError:
                    rel = str(skill_md)
                entries.append(
                    {
                        "name": name,
                        "description": meta.get("description", "").strip(),
                        "path": rel,
                    }
                )
        self._index = entries
        if sdir.is_dir():
            out = sdir / "skill_index.json"
            out.write_text(json.dumps(self._index, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    def index(self) -> list[dict]:
        """L1 entries only: [{"name", "description", "path"}]."""
        return [dict(e) for e in self._index]

    def match(self, text: str) -> list[str]:
        """Keyword match against description (+ name), returns skill names."""
        wanted = _tokens(text)
        if not wanted:
            return []
        hits: list[str] = []
        for e in self._index:
            have = _tokens(e["description"]) | _tokens(e["name"].replace("-", " "))
            if wanted & have:
                hits.append(e["name"])
        return hits

    def read_body(self, name: str, ctx: PluginCtx) -> str:
        """Read L2 body; records 1 kind="skill.load" event per skill per instance."""
        if name in self._loaded:
            return self._loaded[name]
        entry = next((e for e in self._index if e["name"] == name), None)
        if entry is None:
            raise KeyError(f"unknown skill: {name!r}")
        p = Path(entry["path"])
        if not p.is_absolute():
            p = Path(ctx.root) / p
        text = p.read_text(encoding="utf-8")
        _meta, _dups, raw_body, parse_errors = parse_frontmatter(text)
        body = raw_body if not parse_errors else text
        body = body or ""
        self._loaded[name] = body
        if ctx.trace is not None:
            ctx.trace.record(
                {
                    "kind": "skill.load",
                    "name": name,
                    "attrs": {"name": name, "chars": len(body)},
                }
            )
        return body

    def health(self) -> dict:
        return {"ok": not self._errors, "count": len(self._index), "errors": list(self._errors)}

    def teardown(self) -> None:
        self._index = []
        self._loaded = {}
        self._errors = []
