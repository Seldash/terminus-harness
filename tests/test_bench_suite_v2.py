"""B-09 tests: tasks/suite_v2.json — l2-sandbox-audit-03 whitespace normalisation.

suite_v1 must stay byte-identical (already pre-registered for M2/S8); suite
v2 differs only in that one check, which goes from literal ``contains`` to a
whitespace-tolerant regex.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from terminus import bench

ROOT = Path(__file__).resolve().parents[1]
SUITE_V1 = ROOT / "tasks" / "suite_v1.json"
SUITE_V2 = ROOT / "tasks" / "suite_v2.json"
V1_SHA256 = "caa4cec1b035c562aa2b8017218c68ab4cfce8537869da58fb45551f2c6b6023"


def _raw(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def test_suite_v1_not_modified():
    assert hashlib.sha256(SUITE_V1.read_bytes()).hexdigest() == V1_SHA256


def test_suite_v2_validates_and_has_same_layout():
    tasks = bench.load_suite(SUITE_V2)
    assert len(tasks) == 10
    layers = [t["layer"] for t in tasks]
    assert layers.count("L1") == 3 and layers.count("L2") == 4 and layers.count("L3") == 3
    assert len({t["id"] for t in tasks}) == 10


def test_v2_differs_from_v1_only_in_sandbox_audit_check():
    v1 = {t["id"]: t for t in _raw(SUITE_V1)["tasks"]}
    v2 = {t["id"]: t for t in _raw(SUITE_V2)["tasks"]}
    assert set(v1) == set(v2)
    for tid in v1:
        if tid != "l2-sandbox-audit-03":
            assert v1[tid] == v2[tid], tid
    old, new = v1["l2-sandbox-audit-03"], v2["l2-sandbox-audit-03"]
    assert old["prompt"] == new["prompt"]
    assert old["check"] == {"type": "contains", "text": "logs,sessions,traces"}
    assert new["check"]["type"] == "regex"


def test_sandbox_audit_regex_accepts_whitespace_variants(tmp_path):
    check = next(
        t["check"] for t in _raw(SUITE_V2)["tasks"] if t["id"] == "l2-sandbox-audit-03"
    )
    ok = [
        "logs,sessions,traces",
        "logs, sessions, traces",
        "logs , sessions , traces",
        "  logs,  sessions,traces\n",
        "logs,\tsessions,\ttraces",
    ]
    for ans in ok:
        assert bench.grade_check(check, tmp_path, ans) is True, repr(ans)


def test_sandbox_audit_regex_still_rejects_wrong_answers(tmp_path):
    check = next(
        t["check"] for t in _raw(SUITE_V2)["tasks"] if t["id"] == "l2-sandbox-audit-03"
    )
    bad = [
        "logs,traces",                      # missing one
        "sessions,logs,traces",             # wrong order
        "logs,sessions,traces,extra",       # extra item
        "logs sessions traces",             # no commas
        "the dirs are logs,sessions,traces",  # not just the answer
        "",
    ]
    for ans in bad:
        assert bench.grade_check(check, tmp_path, ans) is False, repr(ans)
