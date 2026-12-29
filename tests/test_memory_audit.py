"""Tests for memory audit hash chain + MemoryPlugin write audit (B-40)."""
from __future__ import annotations

import json
from pathlib import Path

from terminus.memory.audit import GENESIS, append_event, audit_path, verify_chain
from terminus.memory.plugin import MemOp, MemoryPlugin
from terminus.plugins.skill import PluginCtx


def _load(root: Path, role: str = "default") -> MemoryPlugin:
    (root / "plugins" / "memory").mkdir(parents=True, exist_ok=True)
    for f in ("MEMORY.md", "USER.md"):
        p = root / "plugins" / "memory" / f
        if not p.exists():
            p.write_text("", encoding="utf-8")
    p = MemoryPlugin()
    p.load(PluginCtx(root=root, role=role))
    return p


def test_append_event_chains_and_verifies(tmp_path):
    e1 = append_event(tmp_path, {"event": "memory.write", "result": "ok"})
    e2 = append_event(tmp_path, {"event": "memory.write", "result": "rejected"})
    assert e1["prev_event_hash"] == GENESIS
    assert e2["prev_event_hash"] == e1["event_hash"] != e1["prev_event_hash"]
    assert verify_chain(audit_path(tmp_path)) == []


def test_plugin_write_ok_is_audited_without_text(tmp_path):
    plugin = _load(tmp_path)
    res = plugin.write("MEMORY", [MemOp("add", content="SUPER-SECRET-NOTE")])
    assert res.ok is True
    path = audit_path(tmp_path)
    assert path.is_file()
    text = path.read_text(encoding="utf-8")
    assert "SUPER-SECRET-NOTE" not in text  # metadata only, never memory text
    ev = json.loads(text.splitlines()[-1])
    assert ev["event"] == "memory.write" and ev["result"] == "ok" and ev["target"] == "MEMORY"
    assert ev["chars"] == res.chars and ev["budget"] == 2200 and ev["role"] == "default"
    assert verify_chain(path) == []


def test_rejected_write_is_audited_and_file_unchanged(tmp_path):
    plugin = _load(tmp_path)
    mem = tmp_path / "plugins" / "memory" / "MEMORY.md"
    mem.write_text("base\n", encoding="utf-8")
    before = mem.read_bytes()
    res = plugin.write("MEMORY", [MemOp("add", content="x" * 2300)])
    assert res.ok is False
    assert mem.read_bytes() == before
    ev = json.loads(audit_path(tmp_path).read_text(encoding="utf-8").splitlines()[-1])
    assert ev["result"] == "rejected" and ev["error_code"] == "BUDGET_EXCEEDED"
    assert verify_chain(audit_path(tmp_path)) == []


def test_tampered_audit_chain_is_detected(tmp_path):
    append_event(tmp_path, {"event": "memory.write", "result": "ok"})
    append_event(tmp_path, {"event": "memory.write", "result": "ok"})
    path = audit_path(tmp_path)
    lines = path.read_text(encoding="utf-8").splitlines()
    ev = json.loads(lines[0])
    ev["event_hash"] = "0" * 64  # tamper without re-hashing
    lines[0] = json.dumps(ev, sort_keys=True, ensure_ascii=False)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    problems = verify_chain(path)
    assert any("event_hash mismatch" in p for p in problems)
    assert any("prev_event_hash mismatch" in p for p in problems)
