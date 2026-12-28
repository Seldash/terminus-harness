"""Tests for daily quota (B-04, P1)."""
from __future__ import annotations

import pytest

from terminus.quota import QuotaExceeded, load_state, precheck_quota, record_run, validate_limits


def test_validate_limits_accepts_and_rejects():
    assert validate_limits({}) == {}
    assert validate_limits({"limits": {"daily_runs": 10, "daily_tokens": None}}) == {"daily_runs": 10, "daily_tokens": None}
    with pytest.raises(ValueError):
        validate_limits({"limits": "bad"})
    with pytest.raises(ValueError):
        validate_limits({"limits": {"other": 1}})
    with pytest.raises(ValueError):
        validate_limits({"limits": {"daily_runs": -1}})
    with pytest.raises(ValueError):
        validate_limits({"limits": {"daily_runs": True}})


def test_precheck_and_record_runs(tmp_path):
    q = tmp_path / "state" / "quota.json"
    limits = {"daily_runs": 2, "daily_tokens": None}
    precheck_quota(q, limits, day="2026-12-26")
    record_run(q, 100, day="2026-12-26")
    precheck_quota(q, limits, day="2026-12-26")
    record_run(q, 50, day="2026-12-26")
    with pytest.raises(QuotaExceeded):
        precheck_quota(q, limits, day="2026-12-26")
    assert load_state(q, day="2026-12-26") == {"date": "2026-12-26", "runs": 2, "tokens": 150}


def test_new_day_resets(tmp_path):
    q = tmp_path / "quota.json"
    record_run(q, 999, day="2026-12-25")
    assert load_state(q, day="2026-12-26") == {"date": "2026-12-26", "runs": 0, "tokens": 0}
    precheck_quota(q, {"daily_runs": 1, "daily_tokens": 1000}, day="2026-12-26")


def test_tokens_limit(tmp_path):
    q = tmp_path / "quota.json"
    record_run(q, 5000, day="2026-12-26")
    with pytest.raises(QuotaExceeded):
        precheck_quota(q, {"daily_runs": None, "daily_tokens": 5000}, day="2026-12-26")
