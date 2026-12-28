"""S7 tests: tasks/suite_v1.json + terminus/bench.py (M2-SPEC §2.4, §3 S7)."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from terminus import bench
from terminus.bench import METER_KEYS

ROOT = Path(__file__).resolve().parents[1]
SUITE = ROOT / "tasks" / "suite_v1.json"


def _suite_tasks():
    return bench.load_suite(SUITE)


# 1. suite shape + machine-judgeable checks


def test_suite_v1_structure_and_checks(tmp_path):
    tasks = _suite_tasks()
    assert len(tasks) == 10
    layers = [t["layer"] for t in tasks]
    assert layers.count("L1") == 3 and layers.count("L2") == 4 and layers.count("L3") == 3
    assert len({t["id"] for t in tasks}) == 10
    skills = [t["skill"] for t in tasks if t["layer"] == "L2"]
    assert sorted(skills) == ["memory-drill", "sandbox-audit", "skill-authoring-guide", "trace-inspect"]
    for s in skills:
        assert (ROOT / "plugins" / "skills" / s / "SKILL.md").is_file(), s
    for t in tasks:
        ctype = t["check"]["type"]
        if t["layer"] in ("L1", "L2"):
            assert ctype in ("contains", "regex"), t["id"]
            # the check predicate rejects a wrong answer (not trivially true)
            assert not bench.grade_check(t["check"], tmp_path, "definitely-wrong"), t["id"]
        else:
            assert ctype == "file", t["id"]
            assert t["check"]["path"].startswith(f"runs/{t['id']}/"), t["id"]
            # no artifact in an empty workspace -> fails closed
            assert not bench.grade_check(t["check"], tmp_path, ""), t["id"]


def test_grade_check_contains_regex_file(tmp_path):
    assert bench.grade_check({"type": "contains", "text": "skill.load"}, tmp_path, "value: skill.load")
    assert not bench.grade_check({"type": "contains", "text": "skill.load"}, tmp_path, "skill_load")
    assert bench.grade_check({"type": "regex", "pattern": "^2200$"}, tmp_path, " 2200 \n")
    assert not bench.grade_check({"type": "regex", "pattern": "^2200$"}, tmp_path, "22000")
    p = tmp_path / "runs" / "t" / "out.txt"
    p.parent.mkdir(parents=True)
    p.write_text("lines=3\n", encoding="utf-8")
    check = {"type": "file", "path": "runs/t/out.txt", "contains": "lines=3"}
    assert bench.grade_check(check, tmp_path, "")
    assert not bench.grade_check({"type": "file", "path": "runs/t/missing.txt", "contains": "x"}, tmp_path, "")


# 2. dry-run: both arms, 10 commands each, no real subprocess, no out file


def test_dry_run_prints_10_per_arm_without_executing(tmp_path, monkeypatch, capsys):
    def boom(*args, **kwargs):  # any real execution must fail this test
        raise AssertionError(f"subprocess.run must not be called in --dry-run: {args!r}")

    monkeypatch.setattr(bench.subprocess, "run", boom)
    out = tmp_path / "m2-compare.json"
    rc = bench.main(
        [
            "--suite", str(SUITE),
            "--arms", "terminus,mainline",
            "--n", "10",
            "--repeat", "1",
            "--dry-run",
            "--hermes-bin", "/usr/bin/hermes",
            "--out", str(out),
        ]
    )
    assert rc == 0
    lines = [ln for ln in capsys.readouterr().out.splitlines() if ln.strip()]
    assert len(lines) == 20
    term = [ln for ln in lines if ln.startswith("terminus: ")]
    main = [ln for ln in lines if ln.startswith("mainline: ")]
    assert len(term) == 10 and len(main) == 10
    assert not out.exists()


# 3. mainline runner builds the exact command with --usage-file


def test_mainline_command_and_usage_file_shape(tmp_path):
    usage = bench.usage_file_path(tmp_path, "l1-reverse-01", 2)
    assert usage.suffix == ".json" and usage.parent.name == "l1-reverse-01"
    assert "runs" in usage.parts
    cmd = bench.build_mainline_cmd("/usr/bin/hermes", "default", "hi there", usage)
    assert cmd == ["/usr/bin/hermes", "-p", "default", "-z", "hi there", "--usage-file", str(usage)]


def test_dry_run_mainline_lines_carry_profile_prompt_and_usage_file(capsys):
    rc = bench.main([
        "--suite", str(SUITE),
        "--arms", "mainline",
        "--dry-run",
        "--mainline-profile", "default",
        "--hermes-bin", "/usr/bin/hermes",
    ])
    assert rc == 0
    lines = [ln for ln in capsys.readouterr().out.splitlines() if ln.startswith("mainline: ")]
    assert len(lines) == 10
    for ln in lines:
        assert "-p default -z " in ln
        assert "--usage-file " in ln and ln.rstrip().endswith("usage-r1.json")


# 4. full non-dry-run report shape + meter six keys (both arms, subprocess stubbed)


def test_report_shape_and_meter_with_stubbed_mainline(tmp_path, monkeypatch):
    shutil.copytree(ROOT / "plugins", tmp_path / "plugins")
    monkeypatch.chdir(tmp_path)
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        usage_path = Path(cmd[cmd.index("--usage-file") + 1])
        usage_path.parent.mkdir(parents=True, exist_ok=True)
        usage_path.write_text(json.dumps({"input_tokens": 100, "output_tokens": 50}), encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(bench.subprocess, "run", fake_run)
    out = tmp_path / "reports" / "m2-compare.json"
    rc = bench.main([
        "--suite", str(SUITE),
        "--arms", "terminus,mainline",
        "--n", "10",
        "--repeat", "1",
        "--hermes-bin", "/usr/bin/hermes",
        "--out", str(out),
    ])
    assert rc == 0
    assert len(calls) == 10  # mainline arm ran 10 tasks, one subprocess each
    assert all("-p default -z " in " ".join(c) for c in calls)
    assert out.is_file()
    report = json.loads(out.read_text(encoding="utf-8"))
    assert set(report) >= {"meter", "arms", "summary"}
    for arm in ("terminus", "mainline"):
        entries = report["arms"][arm]
        assert len(entries) == 10
        for e in entries:
            assert set(e) == {"task_id", "repeat", "passed", "tokens", "human_interventions"}
            assert e["passed"] in (0, 1)
        s = report["summary"][arm]
        assert {"success_rate", "tokens_median", "human_interventions", "ci95", "n", "repeat", "dispersion"} <= set(s)
        assert 0.0 <= s["success_rate"] <= 1.0
    assert report["summary"]["mainline"]["tokens_median"] == 150
    assert report["summary"]["mainline"]["success_rate"] == pytest.approx(0.3)  # only the 3 L3 files exist
    meter = report["meter"]
    for key in METER_KEYS:
        assert key in meter, key
    for key in ("source", "model", "counted_at", "script_sha256"):
        assert isinstance(meter[key], str) and meter[key].strip(), key
    assert meter["prompt_tokens"] == 1000 and meter["completion_tokens"] == 500
    assert meter["source"] == "usage-file+mock"
    assert len(meter["script_sha256"]) == 64
    assert meter["suite_sha256"] == bench.sha256_file(SUITE)


def test_meter_mock_tokens_are_null_not_zero(tmp_path):
    meter = bench.build_meter(SUITE, "mock")
    for key in METER_KEYS:
        assert key in meter
    assert meter["source"] == "mock" and meter["model"] == "mock"
    assert meter["prompt_tokens"] is None and meter["completion_tokens"] is None
    assert "null" in meter.get("note", "")


# 5. summary tokens_median with 3 known values


def test_summary_tokens_median_and_success_rate():
    entries = [
        {"task_id": "a", "repeat": 1, "passed": 1, "tokens": 100, "human_interventions": 0},
        {"task_id": "b", "repeat": 1, "passed": 1, "tokens": 300, "human_interventions": 1},
        {"task_id": "c", "repeat": 1, "passed": 0, "tokens": 200, "human_interventions": 0},
    ]
    s = bench.summarize(entries)
    assert s["tokens_median"] == 200
    assert s["success_rate"] == pytest.approx(0.6667)
    assert s["human_interventions"] == 1
    # null tokens are skipped (mock runs), never coerced to 0
    mixed = [dict(e, tokens=None) for e in entries[:2]] + entries[2:]
    s2 = bench.summarize(mixed)
    assert s2["tokens_median"] == 200
    assert bench.summarize([dict(entries[0], tokens=None)])["tokens_median"] is None


# 6. empty / broken suite -> non-zero exit code


@pytest.mark.parametrize(
    "payload",
    [
        {"tasks": []},
        {"tasks": "not-a-list"},
        {"tasks": [{"id": "only", "layer": "L1", "prompt": "p", "check": {"type": "contains", "text": "x"}}]},
        {"tasks": [{"id": "x", "layer": "L9", "prompt": "p", "check": {"type": "contains", "text": "x"}}]},
        {"tasks": [{"id": "x", "layer": "L3", "prompt": "p", "check": {"type": "contains", "text": "x"}}]},
    ],
)
def test_bad_suite_exits_nonzero(tmp_path, capsys, payload):
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps(payload), encoding="utf-8")
    rc = bench.main(["--suite", str(bad), "--arms", "terminus", "--dry-run"])
    assert rc != 0
    assert "suite error" in capsys.readouterr().err


def test_missing_suite_module_exit_code_nonzero(tmp_path):
    proc = subprocess.run(
        [sys.executable, "-m", "terminus.bench", "--suite", str(tmp_path / "nope.json"), "--arms", "terminus", "--dry-run"],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode != 0


# 7. terminus arm L2 loads its skill exactly once (trace evidence)


def test_terminus_l2_skill_load_once_and_l3_tool_calls(tmp_path, monkeypatch):
    shutil.copytree(ROOT / "plugins", tmp_path / "plugins")
    monkeypatch.chdir(tmp_path)
    tasks = {t["id"]: t for t in _suite_tasks()}

    entry, _usage = bench.run_terminus_task(tasks["l2-memory-drill-01"], tmp_path, 1)
    assert entry["passed"] == 1 and entry["tokens"] is None
    diag = json.loads((tmp_path / "runs" / "l2-memory-drill-01" / "result-r1.json").read_text(encoding="utf-8"))
    assert diag["skill_loads"] == 1
    trace_lines = (tmp_path / "runs" / "l2-memory-drill-01" / "trace-r1.jsonl").read_text(encoding="utf-8").splitlines()
    events = [json.loads(ln) for ln in trace_lines]
    loads = [e for e in events if e["kind"] == "skill.load"]
    assert len(loads) == 1 and loads[0]["attrs"]["name"] == "memory-drill" and loads[0]["attrs"]["chars"] > 0

    entry3, _ = bench.run_terminus_task(tasks["l3-write-readback-01"], tmp_path, 1)
    assert entry3["passed"] == 1
    events3 = [json.loads(ln) for ln in (tmp_path / "runs" / "l3-write-readback-01" / "trace-r1.jsonl").read_text(encoding="utf-8").splitlines()]
    assert len([e for e in events3 if e["kind"] == "tool"]) >= 2  # >=2 tool calls
    assert (tmp_path / "runs" / "l3-write-readback-01" / "lines.txt").read_text(encoding="utf-8").strip() == "2"
