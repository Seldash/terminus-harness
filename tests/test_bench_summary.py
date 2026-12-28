"""Tests for bench summarize dispersion / CI fields (B-03)."""
from __future__ import annotations

from terminus.bench import summarize, wilson_ci95


def _e(task, rep, passed, tokens=100):
    return {"task_id": task, "repeat": rep, "passed": passed, "tokens": tokens, "human_interventions": 0}


def test_wilson_ci95_sane():
    lo, hi = wilson_ci95(10, 10)
    assert 0.70 < lo <= 10 / 10 <= hi == 1.0
    assert wilson_ci95(0, 0) is None
    lo2, hi2 = wilson_ci95(28, 30)
    assert lo2 < 28 / 30 < hi2 and 0.0 <= lo2 < hi2 <= 1.0


def test_summarize_repeat3_fields():
    entries = [
        _e("a", 1, 1), _e("a", 2, 1), _e("a", 3, 1),
        _e("b", 1, 1), _e("b", 2, 0), _e("b", 3, 0),
    ]
    s = summarize(entries)
    assert s["n"] == 6 and s["repeat"] == 3
    assert s["success_rate"] == round(4 / 6, 4)
    assert s["ci95"] and s["ci95"][0] < s["success_rate"] < s["ci95"][1]
    assert s["dispersion"]["range"] == 0.6667
    assert s["repeat_success_rates"] == {"1": 1.0, "2": 0.5, "3": 0.5}


def test_summarize_empty():
    s = summarize([])
    assert s["n"] == 0 and s["repeat"] == 0 and s["ci95"] is None
