"""Tests for terminus.hetero_review (independent heterogeneous review, B-54)."""
from __future__ import annotations

import asyncio
import hashlib
import json
import sys
from pathlib import Path

import pytest

from terminus import hetero_review as hr


GOOD = {
    "verdict": "fail",
    "summary": "one high finding",
    "findings": [{"severity": "high", "location": "x.py:10", "issue": "bug", "evidence": "line 10"}],
    "checked": ["x.py"],
}


class Fake:
    model = "fake-model"

    def __init__(self, content: str):
        self.content = content
        self.usage_total = {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18}
        self.seen = None

    async def complete(self, messages, tools):
        self.seen = messages
        return {"content": self.content, "tool_call": None}


def test_run_review_valid_and_fenced():
    for content in (json.dumps(GOOD), "```json\n" + json.dumps(GOOD) + "\n```"):
        p = Fake(content)
        rep = hr.run_review(p, "print('hi')\n", kind="code", title="t.py", provider_name="qwen")
        assert rep["schema"] == "hetero-review/v1"
        assert rep["provider"] == "qwen" and rep["model"] == "fake-model"
        assert rep["subject"]["sha256"] == hashlib.sha256(b"print('hi')\n").hexdigest()
        assert rep["subject"]["chars"] == 12
        assert rep["review"] == GOOD
        assert rep["usage"]["total_tokens"] == 18
        assert p.seen is not None and p.seen[0]["role"] == "system" and "qwen" not in json.dumps(p.seen)


def test_validate_review_fail_closed():
    bads = [
        "not json", "[]", {"verdict": "ok", "summary": "s", "findings": [], "checked": []},
        {"verdict": "pass", "summary": 1, "findings": [], "checked": []},
        {"verdict": "pass", "summary": "s", "findings": "x", "checked": []},
        {"verdict": "pass", "summary": "s", "findings": [{"severity": "urgent", "location": "", "issue": "", "evidence": ""}], "checked": []},
        {"verdict": "pass", "summary": "s", "findings": [{"severity": "low", "location": 1, "issue": "", "evidence": ""}], "checked": []},
        {"verdict": "pass", "summary": "s", "findings": [], "checked": [1]},
    ]
    for b in bads:
        with pytest.raises(hr.ReviewError):
            hr.validate_review(hr._extract_json(b) if isinstance(b, str) else b)


def test_run_review_provider_errors_fail_closed():
    class Boom:
        model = "m"

        async def complete(self, m, t):
            raise RuntimeError("network down")

    with pytest.raises(hr.ReviewError, match="provider error"):
        hr.run_review(Boom(), "x", provider_name="qwen")


def test_compare_reviews():
    a = {"verdict": "pass", "summary": "ok", "findings": [], "checked": ["a"]}
    b = {"verdict": "fail", "summary": "no", "checked": [], "findings": [
        {"severity": "high", "location": "l", "issue": "i", "evidence": "e"},
        {"severity": "low", "location": "l", "issue": "i", "evidence": "e"}]}
    out = hr.compare_reviews({"review": a}, b)
    assert out == {"primary_verdict": "pass", "secondary_verdict": "fail", "agree": False,
                   "primary_findings": 0, "secondary_findings": 2,
                   "primary_high": 0, "secondary_high": 1}
    assert hr.compare_reviews(a, dict(a))["agree"] is True


def test_cli_ok_with_primary(tmp_path, monkeypatch, capsys):
    subject = tmp_path / "s.py"
    subject.write_text("x = 1\n", encoding="utf-8")
    out = tmp_path / "review.json"
    primary = tmp_path / "primary.json"
    primary.write_text(json.dumps({"review": GOOD}), encoding="utf-8")
    monkeypatch.setattr(hr, "make_provider", lambda name: Fake(json.dumps(GOOD)))
    rc = hr.main(["--provider", "qwen", "--file", str(subject), "--out", str(out), "--primary", str(primary)])
    assert rc == 0
    rep = json.loads(out.read_text(encoding="utf-8"))
    assert rep["review"]["verdict"] == "fail"
    assert rep["comparison"]["agree"] is True
    assert "hetero_review: provider=qwen" in capsys.readouterr().out


def test_cli_fail_closed_paths(tmp_path, monkeypatch):
    subject = tmp_path / "s.py"
    subject.write_text("x = 1\n", encoding="utf-8")
    out = tmp_path / "out.json"
    # bad reviewer JSON -> exit 1, no report written
    orig = hr.make_provider
    monkeypatch.setattr(hr, "make_provider", lambda name: Fake("not json"))
    assert hr.main(["--provider", "qwen", "--file", str(subject), "--out", str(out)]) == 1
    assert not out.exists()
    # oversized subject -> exit 2, provider never called
    assert hr.main(["--file", str(subject), "--out", str(out), "--max-chars", "3"]) == 2
    assert not out.exists()
    # unknown provider -> exit 2 (real factory)
    monkeypatch.setattr(hr, "make_provider", orig)
    assert hr.main(["--provider", "nope", "--file", str(subject), "--out", str(out)]) == 2
    # missing subject -> exit 2
    assert hr.main(["--file", str(tmp_path / "nope"), "--out", str(out)]) == 2


def test_cli_rejects_non_utf8_subject_and_bad_primary(tmp_path):
    bad = tmp_path / "bad.bin"
    bad.write_bytes(b"\xff\xfe\x00")
    out = tmp_path / "o.json"
    assert hr.main(["--file", str(bad), "--out", str(out)]) == 2
    ok = tmp_path / "ok.py"
    ok.write_text("x=1\n", encoding="utf-8")
    prior = tmp_path / "prior.json"
    prior.write_text("{not json", encoding="utf-8")
    assert hr.main(["--file", str(ok), "--out", str(out), "--primary", str(prior)]) == 2
    assert not out.exists()
