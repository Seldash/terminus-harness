"""Tests for role-scoped skill roots in SkillPlugin (terminus.library / B-40 minimal subset)."""
from __future__ import annotations

import json
from pathlib import Path

from terminus.plugins.skill import PluginCtx, SkillPlugin
from terminus.trace import Trace


def _skill(base: Path, dirname: str, name: str, *, scope: str | None = None,
           owner: str | None = None, trust: str | None = None, body: str = "Skill body.\n") -> Path:
    d = base / dirname
    d.mkdir(parents=True, exist_ok=True)
    fm = [f"name: {name}", f"description: demo {name}. Use when testing."]
    if scope is not None:
        fm.append(f"scope: {scope}")
    if owner is not None:
        fm.append(f"owner_role: {owner}")
    if trust is not None:
        fm.append(f"trust: {trust}")
    (d / "SKILL.md").write_text("---\n" + "\n".join(fm) + "\n---\n\n" + body, encoding="utf-8")
    return d


def _load(root: Path, role: str = "default"):
    plugin = SkillPlugin()
    trace = Trace()
    ctx = PluginCtx(root=root, trace=trace, role=role)
    plugin.load(ctx)
    return plugin, ctx, trace


def _names(plugin: SkillPlugin) -> set[str]:
    return {e["name"] for e in plugin.index()}


def test_shared_scope_visibility_by_role(tmp_path):
    lib = tmp_path / "library" / "skills"
    _skill(lib, "s-all", "s-all", scope="all")
    _skill(lib, "s-roles", "s-roles", scope="roles:trantor,auditor")
    _skill(lib, "s-priv", "s-priv", scope="private:trantor", owner="trantor")
    assert _names(_load(tmp_path, "trantor")[0]) == {"s-all", "s-roles", "s-priv"}
    assert _names(_load(tmp_path, "auditor")[0]) == {"s-all", "s-roles"}
    assert _names(_load(tmp_path, "default")[0]) == {"s-all"}


def test_legacy_plugins_skills_still_visible_without_scope(tmp_path):
    _skill(tmp_path / "plugins" / "skills", "legacy", "legacy-skill")
    plugin, _ctx, _tr = _load(tmp_path, "default")
    assert _names(plugin) == {"legacy-skill"}
    assert plugin.health() == {"ok": True, "count": 1, "errors": []}
    entry = plugin.index()[0]
    assert set(entry) == {"name", "description", "path"}


def test_role_overlay_private_and_not_visible_to_other_role(tmp_path):
    _skill(tmp_path / "roles" / "trantor" / "skills", "only-t", "only-trantor", owner="trantor")
    assert "only-trantor" in _names(_load(tmp_path, "trantor")[0])
    assert "only-trantor" not in _names(_load(tmp_path, "auditor")[0])


def test_private_root_cannot_declare_shared_scope(tmp_path):
    _skill(tmp_path / "plugins" / "skills", "sneaky", "sneaky", scope="all")
    _skill(tmp_path / "roles" / "trantor" / "skills", "sneaky2", "sneaky2", scope="roles:trantor", owner="trantor")
    plugin, _ctx, _tr = _load(tmp_path, "trantor")
    assert _names(plugin) == set()
    assert sum("shared scope not allowed" in e for e in plugin.health()["errors"]) == 2


def test_conflict_same_name_different_sha_is_skipped(tmp_path):
    _skill(tmp_path / "plugins" / "skills", "dup", "dup", body="legacy\n")
    _skill(tmp_path / "library" / "skills", "dup", "dup", scope="all", body="shared\n")
    plugin, _ctx, _tr = _load(tmp_path, "default")
    assert "dup" not in _names(plugin)
    assert any("SCOPE_CONFLICT" in e for e in plugin.health()["errors"])
    # other roles see only library item (no conflict) -> visible
    assert "dup" in _names(_load(tmp_path, "auditor")[0])


def test_same_name_same_sha_is_deduped(tmp_path):
    lib = tmp_path / "library" / "skills"
    a = _skill(lib, "a", "same", scope="all")
    b = tmp_path / "library" / "skills" / "b"
    b.mkdir(parents=True)
    (b / "SKILL.md").write_text((a / "SKILL.md").read_text(encoding="utf-8"), encoding="utf-8")
    plugin, _ctx, _tr = _load(tmp_path, "default")
    assert _names(plugin) == {"same"}
    assert plugin.health()["errors"] == []
    assert plugin.index()[0]["path"].endswith("library/skills/a/SKILL.md")


def test_invalid_scope_trust_and_role_fail_closed(tmp_path):
    lib = tmp_path / "library" / "skills"
    _skill(lib, "bad-group", "bad-group", scope="group:dev")
    _skill(lib, "bad-trust", "bad-trust", scope="all", trust="official")
    _skill(lib, "good", "good", scope="all")
    plugin, _ctx, _tr = _load(tmp_path, "default")
    assert _names(plugin) == {"good"}
    errs = plugin.health()["errors"]
    assert any("group scope" in e for e in errs) and any("unknown trust" in e for e in errs)

    bad = SkillPlugin()
    bad.load(PluginCtx(root=tmp_path, role="Bad_Role"))
    assert bad.index() == []
    assert any("invalid role" in e for e in bad.health()["errors"])


def test_read_body_from_shared_library_and_index_file(tmp_path):
    legacy = tmp_path / "plugins" / "skills"
    legacy.mkdir(parents=True)
    _skill(tmp_path / "library" / "skills", "shared", "shared-skill", scope="all", body="# Shared\n\nDo it.\n")
    plugin, ctx, trace = _load(tmp_path, "default")
    body = plugin.read_body("shared-skill", ctx)
    assert "Do it." in body and "scope: all" not in body
    events = trace.find(kind="skill.load")
    assert len(events) == 1 and events[0]["attrs"]["name"] == "shared-skill"
    on_disk = json.loads((legacy / "skill_index.json").read_text(encoding="utf-8"))
    assert on_disk == plugin.index()
