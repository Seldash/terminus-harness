"""Tests for shared memory records + budget composition in MemoryPlugin (B-40)."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from terminus.memory.plugin import MemOp, MemoryPlugin
from terminus.plugins.skill import PluginCtx


def _put(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _shared(root: Path, *records: dict) -> Path:
    p = root / "library" / "memory" / "shared.jsonl"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    return p


def _load(root: Path, role: str = "default") -> MemoryPlugin:
    plugin = MemoryPlugin()
    plugin.load(PluginCtx(root=root, role=role))
    return plugin


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def test_shared_records_visibility_by_role(tmp_path):
    _put(tmp_path / "plugins" / "memory" / "MEMORY.md", "local notes")
    _put(tmp_path / "plugins" / "memory" / "USER.md", "user block")
    _put(tmp_path / "roles" / "trantor" / "memory" / "MEMORY.md", "trantor notes")
    _put(tmp_path / "roles" / "trantor" / "memory" / "USER.md", "trantor user")
    _shared(tmp_path,
            {"id": "m-all", "text": "shared all", "scope": "all", "owner_role": "default"},
            {"id": "m-roles", "text": "for two", "scope": "roles:trantor,auditor", "owner_role": "default"},
            {"id": "m-priv", "text": "trantor only", "scope": "private:trantor", "owner_role": "trantor"})

    v_def = _load(tmp_path).view("MEMORY")
    assert "shared all" in v_def["view"] and "local notes" in v_def["view"]
    assert "for two" not in v_def["view"] and "trantor only" not in v_def["view"]
    assert v_def["shared_records"] == 1

    v_t = _load(tmp_path, "trantor").view("MEMORY")
    assert "shared all" in v_t["view"] and "for two" in v_t["view"] and "trantor only" in v_t["view"]
    assert "trantor notes" in v_t["view"] and "local notes" not in v_t["view"]
    assert v_t["shared_records"] == 3


def test_view_composes_shared_and_private_with_chars(tmp_path):
    _put(tmp_path / "plugins" / "memory" / "MEMORY.md", "private line\n")
    _put(tmp_path / "plugins" / "memory" / "USER.md", "")
    _shared(tmp_path, {"id": "m1", "text": "shared fact", "scope": "all", "owner_role": "default"})
    plugin = _load(tmp_path)
    v = plugin.view("MEMORY")
    assert v["ok"] is True
    assert v["shared_chars"] == len("- shared fact")
    assert v["view"] == "- shared fact\n\nprivate line"
    assert v["chars"] == len(v["view"]) and v["budget"] == 2200
    # USER block has no private text -> shared only
    assert plugin.view("USER")["view"] == "- shared fact"


def test_shared_cap_and_budget_exceeded_reported(tmp_path):
    _put(tmp_path / "plugins" / "memory" / "MEMORY.md", "x" * 2100)
    _put(tmp_path / "plugins" / "memory" / "USER.md", "")
    _shared(tmp_path, {"id": "m1", "text": "y" * 200, "scope": "all", "owner_role": "default"})
    v = _load(tmp_path).view("MEMORY")
    assert v["ok"] is False
    assert any("BUDGET_EXCEEDED" in e for e in v["errors"])

    big = _shared(tmp_path, {"id": "m1", "text": "z" * 900, "scope": "all", "owner_role": "default"})
    v2 = _load(tmp_path).view("USER")
    assert v2["ok"] is False and any("SHARED_CAP_EXCEEDED" in e for e in v2["errors"])
    assert big.is_file()


def test_write_accounts_for_shared_chars_and_rejects_atomically(tmp_path):
    mem = _put(tmp_path / "plugins" / "memory" / "MEMORY.md", "a" * 2100)
    _put(tmp_path / "plugins" / "memory" / "USER.md", "")
    _shared(tmp_path, {"id": "m1", "text": "b" * 150, "scope": "all", "owner_role": "default"})
    before = _sha(mem)
    plugin = _load(tmp_path)
    res = plugin.write("MEMORY", [MemOp("add", content="c" * 10)])
    assert res.ok is False and "over budget" in res.error
    assert _sha(mem) == before


def test_write_ok_with_shared_when_under_budget(tmp_path):
    mem = _put(tmp_path / "plugins" / "memory" / "MEMORY.md", "base\n")
    _put(tmp_path / "plugins" / "memory" / "USER.md", "")
    _shared(tmp_path, {"id": "m1", "text": "shared fact", "scope": "all", "owner_role": "default"})
    plugin = _load(tmp_path)
    res = plugin.write("MEMORY", [MemOp("add", content="new note")])
    assert res.ok is True
    expected = "- shared fact\n\n" + mem.read_text(encoding="utf-8").rstrip("\n")
    assert res.chars == len(expected) and mem.read_text(encoding="utf-8").strip().endswith("new note")


def test_invalid_shared_lines_surface_in_health_and_are_skipped(tmp_path):
    _put(tmp_path / "plugins" / "memory" / "MEMORY.md", "")
    _put(tmp_path / "plugins" / "memory" / "USER.md", "")
    p = tmp_path / "library" / "memory" / "shared.jsonl"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("not json\n" + json.dumps({"id": "Bad ID", "text": "x"}) + "\n"
                 + json.dumps({"id": "ok-1", "text": "fine", "scope": "all", "owner_role": "default"}) + "\n"
                 + json.dumps({"id": "bad-scope", "text": "x", "scope": "group:dev", "owner_role": "default"}) + "\n",
                 encoding="utf-8")
    plugin = _load(tmp_path)
    h = plugin.health()
    assert h["ok"] is False and any("invalid JSON" in e for e in h["errors"])
    assert any("group scope" in e for e in h["errors"])
    assert "fine" in plugin.view("MEMORY")["view"]


def test_view_is_read_only(tmp_path):
    mem = _put(tmp_path / "plugins" / "memory" / "MEMORY.md", "stable")
    _put(tmp_path / "plugins" / "memory" / "USER.md", "")
    _shared(tmp_path, {"id": "m1", "text": "shared", "scope": "all", "owner_role": "default"})
    before = _sha(mem)
    plugin = _load(tmp_path)
    plugin.view("MEMORY")
    plugin.view("USER")
    assert _sha(mem) == before
