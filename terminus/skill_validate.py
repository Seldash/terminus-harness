"""SKILL.md validator (M2-SPEC §2.1, plan v1.1 §3.1 write-time checks).

validate_skill(path) -> list[str]  (empty list = accepted)
CLI: python -m terminus.skill_validate <path>...
Prints `OK <path>` or `REJECT <path> :: <reasons>`; any reject -> exit 1.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

NAME_RE = re.compile(r"^[a-z0-9-]+$")
NAME_MAX = 64
DESC_MAX = 1024
MAX_CHARS = 100_000
RESERVED = ("anthropic", "claude")
XML_CHARS = "<>&"


def parse_frontmatter(text: str):
    """Parse simple YAML frontmatter.

    Returns (meta: dict, duplicates: list[str], body: str, errors: list[str]).
    Duplicate top-level keys are reported (never silently overwritten).
    """
    meta: dict[str, str] = {}
    duplicates: list[str] = []
    errors: list[str] = []
    lines = text.split("\n")
    if not lines or lines[0].strip() != "---":
        return meta, duplicates, text, ["missing frontmatter (file must start with '---')"]
    end = None
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            end = i
            break
    if end is None:
        return meta, duplicates, text, ["unterminated frontmatter (missing closing '---')"]
    body = "\n".join(lines[end + 1 :]).lstrip("\n")
    last_key = None
    for lineno in range(1, end):
        raw = lines[lineno]
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        if raw[0] in " \t":
            # continuation of the previous top-level value
            if last_key is not None:
                meta[last_key] = (meta[last_key] + " " + raw.strip()).strip()
            else:
                errors.append(f"frontmatter line {lineno + 1}: indented line without a key")
            continue
        m = re.match(r"^([A-Za-z0-9_.-]+)\s*:\s*(.*)$", raw)
        if not m:
            errors.append(f"frontmatter line {lineno + 1}: cannot parse {raw!r}")
            continue
        key, val = m.group(1), m.group(2).strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in "'\"":
            val = val[1:-1]
        if key in meta:
            duplicates.append(key)
            continue
        meta[key] = val
        last_key = key
    return meta, duplicates, body, errors


def _xml_hits(value: str) -> list[str]:
    return sorted({ch for ch in value if ch in XML_CHARS})


def validate_skill(path: Path) -> list[str]:
    """Validate one SKILL.md (or a skill directory). Empty list = valid."""
    p = Path(path)
    if p.is_dir():
        p = p / "SKILL.md"
    if not p.is_file():
        return [f"SKILL.md not found: {p}"]
    try:
        text = p.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return [f"cannot read file: {type(exc).__name__}: {exc}"]

    reasons: list[str] = []
    if len(text) >= MAX_CHARS:
        reasons.append(f"file exceeds {MAX_CHARS} chars ({len(text)})")

    meta, duplicates, _body, parse_errors = parse_frontmatter(text)
    reasons.extend(f"frontmatter: {e}" for e in parse_errors)
    for key in duplicates:
        reasons.append(f"duplicate frontmatter key: {key}")

    raw_name = meta.get("name", "")
    name = raw_name.strip()
    if not name:
        reasons.append("name is required")
    else:
        if len(name) > NAME_MAX:
            reasons.append(f"name too long: {len(name)} chars (max {NAME_MAX})")
        if not NAME_RE.match(name):
            reasons.append(f"name must match ^[a-z0-9-]+$: {name!r}")
        if name.startswith("-") or name.endswith("-"):
            reasons.append(f"name must not start or end with '-': {name!r}")
        low = name.lower()
        for word in RESERVED:
            if word in low:
                reasons.append(f"name contains reserved word: {word!r}")
        for ch in _xml_hits(name):
            reasons.append(f"name contains forbidden XML character: {ch!r}")

    desc = meta.get("description", "").strip()
    if not desc:
        reasons.append("description is required")
    else:
        if len(desc) > DESC_MAX:
            reasons.append(f"description too long: {len(desc)} chars (max {DESC_MAX})")
        for ch in _xml_hits(desc):
            reasons.append(f"description contains forbidden XML character: {ch!r}")

    return reasons


def main(argv=None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        print("usage: python -m terminus.skill_validate <path>...", file=sys.stderr)
        return 2
    rejected = False
    for arg in args:
        p = Path(arg)
        if p.is_file() and p.name == "skill_index.json":
            continue  # generated L1 cache, not a skill
        reasons = validate_skill(p)
        if reasons:
            rejected = True
            print(f"REJECT {arg} :: {'; '.join(reasons)}")
        else:
            print(f"OK {arg}")
    return 1 if rejected else 0


if __name__ == "__main__":
    sys.exit(main())
