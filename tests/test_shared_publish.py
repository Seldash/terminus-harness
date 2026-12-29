"""Tests for the human/admin shared-memory publish path (B-40)."""
from __future__ import annotations

import json
from pathlib import Path

from terminus.library import (
    SHARED_CAP, load_shared_memory, publish_shared_record, shared_block,
)
from terminus.memory.plugin import MemoryPlugin
from terminus.plugins.skill import PluginCtx


def _rec(**kw):
    d = {"id": "m-all", "text": "shared fact", "scope": "all", "owner_role": "default"}
    d.update(kw)
    return d


def test_publish_valid_record_and_visibility(tmp_path):
    rec, err = publish_shared_record(tmp_path, _rec())
    assert err == "" and rec is not None and rec["id"] == "m-all"
    p = tmp_path / "library" / "memory" / "shared.jsonl"
    assert json.loads(p.read_text(encoding="utf-8").splitlines()[0])["text"] == "shared fact"
    recs, errs = load_shared_memory(tmp_path, "trantor")
    assert errs == [] and [r["id"] for r in recs] == ["m-all"]

    (tmp_path / "plugins" / "memory").mkdir(parents=True)
    (tmp_path / "plugins" / "memory" / "MEMORY.md").write_text("priv", encoding="utf-8")
    (tmp_path / "plugins" / "memory" / "USER.md").write_text("", encoding="utf-8")
    mp = MemoryPlugin()
    mp.load(PluginCtx(root=tmp_path, role="default"))
    v = mp.view("MEMORY")
    assert v["ok"] and "shared fact" in v["view"] and v["shared_records"] == 1


def test_publish_rejects_duplicates_and_invalid(tmp_path):
    assert publish_shared_record(tmp_path, _rec())[1] == ""
    assert "duplicate" in publish_shared_record(tmp_path, _rec())[1]
    assert "duplicate" in publish_shared_record(tmp_path, _rec(text="other"))[1]
    assert "invalid id" in publish_shared_record(tmp_path, _rec(id="Bad ID"))[1]
    assert "empty text" in publish_shared_record(tmp_path, _rec(text="   "))[1]
    assert "group scope" in publish_shared_record(tmp_path, _rec(scope="group:dev"))[1]
    assert "record must be a dict" in publish_shared_record(tmp_path, "nope")[1]  # type: ignore[arg-type]
    # rejected attempts must not append
    lines = (tmp_path / "library" / "memory" / "shared.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1


def test_publish_rejects_when_shared_cap_exceeded(tmp_path):
    big = "x" * 790
    assert publish_shared_record(tmp_path, _rec(id="m-big", text=big))[1] == ""
    rec2, err2 = publish_shared_record(tmp_path, _rec(id="m-two", text="y" * 40))
    assert rec2 is None and "shared cap exceeded" in err2
    assert len(shared_block([{"text": big}, {"text": "y" * 40}])) > SHARED_CAP
