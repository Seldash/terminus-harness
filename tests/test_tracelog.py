"""Tests for trace redaction and rotation (P1)."""
from __future__ import annotations

import json
from pathlib import Path

from terminus.tracelog import apply_trace_policy, redact_file, redact_obj, redact_text, rotate_trace


def test_redact_text_masks_secret_patterns():
    s = "key=sk-abcdef1234567890 token Bearer abc.def.ghi app=cli_a1b2c3d4e5 AWS=AKIAABCDEFGHIJKLMNOP"
    out = redact_text(s)
    assert "sk-abcdef" not in out and "sk-[REDACTED]" in out
    assert "Bearer abc" not in out and "Bearer [REDACTED]" in out
    assert "cli_a1b2c3d4e5" not in out
    assert "AKIAABCDEFGHIJKLMNOP" not in out


def test_redact_obj_only_strings():
    o = {"a": ["sk-abcdef1234567890", 1], "b": {"c": "normal text"}}
    out = redact_obj(o)
    assert out["a"][1] == 1 and out["a"][0] == "sk-[REDACTED]"
    assert out["b"]["c"] == "normal text"


def test_redact_file_rewrites_and_counts(tmp_path):
    p = tmp_path / "t.jsonl"
    lines = [
        {"kind": "model", "attrs": {"content": "hello"}},
        {"kind": "model", "attrs": {"content": "leak sk-abcdef1234567890"}},
    ]
    p.write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")
    changed = redact_file(p)
    assert changed == 1
    txt = p.read_text(encoding="utf-8")
    assert "sk-abcdef" not in txt and "sk-[REDACTED]" in txt
    assert "hello" in txt


def test_rotate_trace_keeps_n(tmp_path):
    p = tmp_path / "t.jsonl"
    p.write_text("x" * 100, encoding="utf-8")
    assert rotate_trace(p, None, 3) is False
    assert rotate_trace(p, 10, 3) is True
    assert not p.exists() and (tmp_path / "t.jsonl.1").exists()
    for i in range(3):
        Path(str(tmp_path / "t.jsonl")).write_text(str(i), encoding="utf-8")
        rotate_trace(tmp_path / "t.jsonl", 0, 3)
    assert (tmp_path / "t.jsonl.3").exists() and not (tmp_path / "t.jsonl.4").exists()


def test_apply_trace_policy_redacts_then_rotates(tmp_path):
    p = tmp_path / "t.jsonl"
    p.write_text('{"attrs": {"content": "sk-abcdef1234567890"}}\n', encoding="utf-8")
    changed = apply_trace_policy(p, {"redact": True, "max_bytes": 1, "keep": 2})
    assert changed == 1
    assert (tmp_path / "t.jsonl.1").exists()
    assert "sk-abcdef" not in (tmp_path / "t.jsonl.1").read_text(encoding="utf-8")
