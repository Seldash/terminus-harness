"""Tests for terminus.audit_export (Gate B PR-B3)."""
from __future__ import annotations

import json
import os
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from terminus import audit_export as ae

def _build(report: Path, out: Path, key: bytes | None = None) -> dict:
    return ae.build(report, out, hmac_key=key)


def _fake_report(tmp_path: Path) -> Path:
    """Self-contained synthetic report (no dependency on internal reports/)."""
    return _write(
        tmp_path / "report.json",
        json.dumps({"complete": True, "arms": {"a": 1}, "verdict": "fixture"}) + "\n",
    )


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_build_and_verify_report(tmp_path):
    report = _fake_report(tmp_path)
    report_bytes_before = report.read_bytes()
    out = tmp_path / "pack"
    res = _build(report, out)
    assert res["ok"] is True
    assert res["files"] >= 1
    assert res["signed"] is False

    ok, probs = ae.verify(out)
    assert ok, probs
    assert probs == []

    man = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert man["schema"] == "terminus-audit-pack/1"
    assert man["source"]["sha256"] == ae.sha256_bytes(report_bytes_before)
    assert man["retention"]["class"] == "R2_acceptance_pack"
    assert man["retention"]["policy"]["R0_raw_trace"]["days"] == 90
    assert man["retention"]["policy"]["R1_daily_ledger"]["days"] == 400
    assert man["retention"]["policy"]["R2_acceptance_pack"]["days"] is None
    assert "hmac_sha256" not in man["seal"]
    assert man["seal"]["chain_head"] == man["chain"][-1]["hash"]
    assert man["chain"][-1]["action"] == "manifest_sealed"

    copied = out / "files" / report.name
    assert copied.read_bytes() == report_bytes_before
    # input report was not touched
    assert report.read_bytes() == report_bytes_before


def test_tamper_copied_evidence_file_fails_verify(tmp_path):
    report = _fake_report(tmp_path)
    out = tmp_path / "pack"
    _build(report, out)
    target = out / "files" / report.name
    original = target.read_bytes()
    target.write_bytes(original + b"\n# tampered\n")
    ok, probs = ae.verify(out)
    assert not ok
    assert any("sha mismatch" in p for p in probs)
    target.write_bytes(original)
    ok2, probs2 = ae.verify(out)
    assert ok2, probs2


def test_build_copies_existing_pack_refs_as_evidence(tmp_path):
    evidence = _write(tmp_path / "sub" / "acceptance_pack.json", '{"verdict": "pass"}\n')
    report = _write(
        tmp_path / "report.json",
        json.dumps(
            {
                "complete": True,
                "arms": {"a": 1},
                "pack_path": str(evidence),
                "nested": [{"acceptance_pack": "sub/acceptance_pack.json"}],
                "work_root": str(tmp_path),
            }
        ),
    )
    out = tmp_path / "pack"
    res = _build(report, out)
    assert res["ok"] is True
    assert res["files"] == 2  # report + one deduped evidence copy
    man = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    roles = {f["path"]: f["role"] for f in man["files"]}
    ev_path = [p for p, r in roles.items() if r == "evidence"]
    assert ev_path == ["files/sub__acceptance_pack.json"]
    ok, probs = ae.verify(out)
    assert ok, probs

    ev = out / ev_path[0]
    ev.write_text('{"verdict": "fail"}\n', encoding="utf-8")
    ok2, probs2 = ae.verify(out)
    assert not ok2
    assert any("sub__acceptance_pack.json" in p for p in probs2)


def test_tamper_manifest_summary_fails_verify(tmp_path):
    out = tmp_path / "pack"
    _build(_fake_report(tmp_path), out)
    man_path = out / "manifest.json"
    man = json.loads(man_path.read_text(encoding="utf-8"))
    man["summary"] = {"tampered": True}
    man_path.write_text(json.dumps(man, sort_keys=True, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    ok, probs = ae.verify(out)
    assert not ok
    assert any("seal payload mismatch" in p for p in probs)


def test_tamper_manifest_chain_and_seal_fails_verify(tmp_path):
    out = tmp_path / "pack"
    _build(_fake_report(tmp_path), out)
    man_path = out / "manifest.json"
    man = json.loads(man_path.read_text(encoding="utf-8"))
    man["chain"][0]["action"] = "rewritten"
    man["seal"]["chain_head"] = "0" * 64
    man_path.write_text(json.dumps(man, sort_keys=True, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    ok, probs = ae.verify(out)
    assert not ok
    assert any("chain hash mismatch" in p for p in probs)
    assert any("seal.chain_head" in p for p in probs) or any("seal payload mismatch" in p for p in probs)


def test_hmac_sign_and_verify(tmp_path):
    key = b"unit-test-key-0123456789"
    report = _fake_report(tmp_path)
    out = tmp_path / "pack"
    res = _build(report, out, key=key)
    assert res["signed"] is True
    assert len(res["seal"]["hmac_sha256"]) == 64
    man = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    expected = ae.seal_hmac(key, man["seal"]["payload_sha256"], man["seal"]["chain_head"])
    assert man["seal"]["hmac_sha256"] == expected

    ok, probs = ae.verify(out, hmac_key=key)
    assert ok, probs
    assert probs == []

    bad_ok, bad_probs = ae.verify(out, hmac_key=b"wrong-key")
    assert not bad_ok
    assert any("hmac mismatch" in p for p in bad_probs)

    # signed pack verified without a key: integrity checks pass, authenticity unchecked
    nokey_ok, nokey_probs = ae.verify(out)
    assert nokey_ok, nokey_probs

    # unsigned pack + key supplied: treated as unsigned, no problems recorded
    unsigned = tmp_path / "unsigned"
    _build(report, unsigned)
    uok, uprobs = ae.verify(unsigned, hmac_key=key)
    assert uok
    assert uprobs == []


def test_prune_dry_run_and_apply(tmp_path):
    now = datetime(2026, 12, 28, 12, 0, tzinfo=timezone.utc)

    def aged(rel: str, days: int) -> Path:
        p = _write(tmp_path / rel, f"data for {rel}\n")
        ts = (now - timedelta(days=days)).timestamp()
        os.utime(p, (ts, ts))
        return p

    raw_old = aged("raw/2026/old.jsonl", 100)
    raw_new = aged("raw/new.jsonl", 10)
    ledger_old = aged("ledger/daily/old.json", 410)
    ledger_new = aged("ledger/daily/new.json", 100)
    pack_old = aged("packs/p1/manifest.json", 2000)
    other_old = aged("notes/keep.txt", 5000)

    dry = ae.prune(tmp_path, now=now)
    assert dry["ok"] is True
    assert dry["apply"] is False
    assert sorted(dry["would_delete"]) == sorted(
        ["raw/2026/old.jsonl", "ledger/daily/old.json"]
    )
    assert dry["deleted"] == []
    assert packs_files_count(tmp_path) == 1
    for p in (raw_old, raw_new, ledger_old, ledger_new, pack_old, other_old):
        assert p.exists()

    applied = ae.prune(tmp_path, now=now, apply=True)
    assert sorted(applied["deleted"]) == sorted(dry["would_delete"])
    assert applied["freed_bytes"] == sum(
        (len(f"data for {rel}\n") for rel in dry["would_delete"])
    )
    assert not raw_old.exists()
    assert not ledger_old.exists()
    assert raw_new.exists()
    assert ledger_new.exists()
    assert pack_old.exists()
    assert other_old.exists()

    again = ae.prune(tmp_path, now=now, apply=True)
    assert again["would_delete"] == []
    assert again["deleted"] == []


def packs_files_count(root: Path) -> int:
    return sum(1 for p in (root / "packs").rglob("*") if p.is_file())


def test_cli_build_verify_prune_with_hmac_env(tmp_path, monkeypatch, capsys):
    secret = "cli-secret-key-do-not-print"
    monkeypatch.setenv(ae.HMAC_ENV, secret)
    out = tmp_path / "cli_pack"
    report = _fake_report(tmp_path)
    assert ae.main(["build", "--report", str(report), "--out", str(out)]) == 0
    printed = capsys.readouterr().out
    assert secret not in printed
    assert json.loads(printed)["signed"] is True

    assert ae.main(["verify", "--pack", str(out)]) == 0
    vout = json.loads(capsys.readouterr().out)
    assert vout == {"ok": True, "problems": []}

    monkeypatch.setenv(ae.HMAC_ENV, "another-key")
    assert ae.main(["verify", "--pack", str(out)]) == 1
    vbad = json.loads(capsys.readouterr().out)
    assert vbad["ok"] is False
    assert any("hmac mismatch" in p for p in vbad["problems"])

    monkeypatch.delenv(ae.HMAC_ENV, raising=False)
    root = tmp_path / "prunable"
    old = _write(root / "raw" / "old.jsonl", "{}\n")
    ts = (datetime(2026, 12, 28, tzinfo=timezone.utc) - timedelta(days=120)).timestamp()
    os.utime(old, (ts, ts))
    assert ae.main(["prune", "--root", str(root), "--now", "2026-12-28T00:00:00Z"]) == 0
    dry = json.loads(capsys.readouterr().out)
    assert dry["would_delete"] == ["raw/old.jsonl"]
    assert old.exists()
    assert ae.main(["prune", "--root", str(root), "--now", "2026-12-28T00:00:00Z", "--apply"]) == 0
    ap = json.loads(capsys.readouterr().out)
    assert ap["deleted"] == ["raw/old.jsonl"]
    assert not old.exists()


def test_cli_build_missing_report_is_error_not_traceback(tmp_path, capsys):
    rc = ae.main(["build", "--report", str(tmp_path / "nope.json"), "--out", str(tmp_path / "p")])
    assert rc == 1
    err = capsys.readouterr().err
    assert json.loads(err)["ok"] is False
