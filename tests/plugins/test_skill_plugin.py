"""S5 tests: SkillPlugin + skill_validate (M2-SPEC §2.1, plan v1.1 §3.1)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from terminus.plugins.skill import PluginCtx, SkillPlugin
from terminus.skill_validate import validate_skill
from terminus.trace import KINDS, Trace

ROOT = Path(__file__).resolve().parents[2]
SKILLS_DIR = ROOT / "plugins" / "skills"
EXAMPLES = ["sandbox-audit", "trace-inspect", "memory-drill", "skill-authoring-guide"]


def _write_skill(tmp_path: Path, dirname: str, text: str) -> Path:
    d = tmp_path / dirname
    d.mkdir(parents=True, exist_ok=True)
    p = d / "SKILL.md"
    p.write_text(text, encoding="utf-8")
    return p


def _skill(name: str, desc: str = "Does useful sandbox things. Use when testing.") -> str:
    return f"---\nname: {name}\ndescription: {desc}\n---\n\n# Body\n\nContent.\n"


def test_positive_examples_pass_validate():
    validated = 0
    for name in EXAMPLES:
        d = SKILLS_DIR / name
        assert (d / "SKILL.md").is_file(), f"missing example: {d}"
        assert validate_skill(d) == [], f"example rejected: {name}"
        validated += 1
    assert validated >= 3
    assert (SKILLS_DIR / "skill-authoring-guide" / "references" / "x.md").is_file()


def test_reject_bad_name_uppercase(tmp_path):
    p = _write_skill(tmp_path, "bad-name", _skill("Bad_Name"))
    reasons = validate_skill(p)
    assert reasons and any("name" in r for r in reasons)


def test_reject_name_too_long(tmp_path):
    long_name = "a" * 65
    p = _write_skill(tmp_path, "long", _skill(long_name))
    reasons = validate_skill(p)
    assert reasons and any("too long" in r for r in reasons)


@pytest.mark.parametrize("bad", ["claude-helper", "my-anthropic-skill"])
def test_reject_reserved_word(tmp_path, bad):
    p = _write_skill(tmp_path, "reserved", _skill(bad))
    reasons = validate_skill(p)
    assert reasons and any("reserved" in r for r in reasons)


def test_reject_missing_description(tmp_path):
    p = _write_skill(tmp_path, "nodesc", "---\nname: no-description\n---\n\n# Body\n")
    reasons = validate_skill(p)
    assert reasons and any("description is required" in r for r in reasons)


def test_reject_duplicate_frontmatter_key(tmp_path):
    text = "---\nname: dup-key\ndescription: First description here.\ndescription: Second description here.\n---\n\n# Body\n"
    p = _write_skill(tmp_path, "dup", text)
    reasons = validate_skill(p)
    assert reasons and any("duplicate frontmatter key: description" in r for r in reasons)


def test_reject_xml_and_oversize(tmp_path):
    p = _write_skill(tmp_path, "xml", _skill("xml-bad", "Bad <tag> in description. Use when testing."))
    reasons = validate_skill(p)
    assert reasons and any("XML" in r for r in reasons)

    p2 = _write_skill(tmp_path, "big", _skill("big-skill", "A valid description. Use when testing.") + "x" * 100_000)
    reasons2 = validate_skill(p2)
    assert reasons2 and any("exceeds" in r for r in reasons2)


def test_skill_load_kind_registered():
    assert "skill.load" in KINDS


def test_index_contains_no_body():
    plugin = SkillPlugin()
    ctx = PluginCtx(root=ROOT, trace=Trace())
    plugin.load(ctx)
    idx = plugin.index()
    names = {e["name"] for e in idx}
    assert {"sandbox-audit", "trace-inspect", "memory-drill", "skill-authoring-guide"} <= names
    for entry in idx:
        assert set(entry) == {"name", "description", "path"}

    on_disk = json.loads((SKILLS_DIR / "skill_index.json").read_text(encoding="utf-8"))
    assert on_disk == idx
    raw = json.dumps(on_disk, ensure_ascii=False)
    # body-only strings must never appear in the L1 index
    assert "## Procedure" not in raw
    assert "Memory Drill" not in raw
    assert "Sandbox Audit" not in raw
    assert plugin.health() == {"ok": True, "count": len(idx), "errors": []}


def test_read_body_twice_records_single_skill_load():
    plugin = SkillPlugin()
    trace = Trace()
    ctx = PluginCtx(root=ROOT, trace=trace)
    plugin.load(ctx)
    body1 = plugin.read_body("trace-inspect", ctx)
    body2 = plugin.read_body("trace-inspect", ctx)
    assert body1 == body2
    assert "## Procedure" in body1
    assert "name: trace-inspect" not in body1  # frontmatter stripped from L2 body
    events = trace.find(kind="skill.load")
    assert len(events) == 1, "repeated read_body on same plugin instance records once"
    assert events[0]["attrs"] == {"name": "trace-inspect", "chars": len(body1)}


def test_match_by_description():
    plugin = SkillPlugin()
    plugin.load(PluginCtx(root=ROOT))
    assert plugin.match("inspect jsonl trace events") == ["trace-inspect"]
    assert "sandbox-audit" in plugin.match("audit sandbox git hygiene")
    assert plugin.match("completely unrelated zebra") == []


def test_teardown_clears_state():
    plugin = SkillPlugin()
    plugin.load(PluginCtx(root=ROOT))
    assert plugin.index()
    plugin.teardown()
    assert plugin.index() == []
    assert plugin.health() == {"ok": True, "count": 0, "errors": []}
