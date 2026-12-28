"""B-24 usage-calibration tests: UsageCalibrator + opt-in wiring (offline)."""
from __future__ import annotations

import asyncio

import pytest

from terminus.context_provider import (
    DEFAULT_CALIBRATION,
    ContextBudgetProvider,
    UsageCalibrator,
    wrap_provider,
)
from terminus.plugins.context import ContextBudget


class Echo:
    """Inner provider that echoes usage.prompt_tokens (or omits it)."""

    def __init__(self, prompt_tokens=None):
        self.seen = []
        self.usage = prompt_tokens
        self.usage_total = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        self.cost_known = False
        self.cost_usd = 0.0

    async def complete(self, messages, tools):
        self.seen.append(messages)
        reply = {"content": "ok", "tool_call": None}
        if self.usage is not None:
            reply["usage"] = {
                "prompt_tokens": self.usage,
                "completion_tokens": 5,
                "total_tokens": self.usage + 5,
            }
        return reply


def _big_messages():
    # before est ≈ 4+1 + 4+50 + 4+500 = 563 estimator tokens
    return [
        {"role": "system", "content": "s"},
        {"role": "user", "content": "u" * 200},
        {"role": "tool", "name": "t", "content": "X" * 2000},
    ]


# --- defaults / parsing -----------------------------------------------------


def test_calibration_is_off_by_default():
    inner = Echo()
    w = wrap_provider(inner, {"context": {"max_tokens": 100}})
    assert isinstance(w, ContextBudgetProvider)
    assert w.calibrator is None
    assert w.calibration is None
    assert w.last_effective_budget == 100


def test_wrap_provider_parses_calibration_true_and_dict():
    w = wrap_provider(Echo(), {"context": {"max_tokens": 100, "calibration": True}})
    assert isinstance(w.calibrator, UsageCalibrator)
    assert w.calibrator.factor == DEFAULT_CALIBRATION["cold_start"]
    assert w.calibration["enabled"] is True and w.calibration["samples"] == 0

    w2 = wrap_provider(
        Echo(),
        {"context": {"max_tokens": 100, "calibration": {"alpha": 0.25, "cold_start": 1.5}}},
    )
    assert w2.calibrator.alpha == 0.25 and w2.calibrator.factor == 1.5
    assert w2.calibrator.min_factor == DEFAULT_CALIBRATION["min_factor"]
    assert w2.calibrator.max_factor == DEFAULT_CALIBRATION["max_factor"]

    w3 = wrap_provider(Echo(), {"context": {"max_tokens": 100, "calibration": {"enabled": False}}})
    assert w3.calibrator is None and w3.calibration is None


def test_wrap_provider_rejects_bad_calibration():
    bad_values = [
        "yes",
        1,
        {"alpha": 0},
        {"alpha": 1.5},
        {"alpha": True},
        {"cold_start": 0.5},  # below min_factor
        {"cold_start": 3.0},  # above max_factor
        {"min_factor": 0},
        {"min_factor": 2.0, "max_factor": 1.0},
        {"unknown_key": 1},
        {"enabled": "no"},
        {"freeze_after_first": "yes"},
        {"freeze_after_first": 1},
    ]
    for bad in bad_values:
        with pytest.raises(ValueError):
            wrap_provider(Echo(), {"context": {"max_tokens": 100, "calibration": bad}})


def test_default_calibration_is_frozen_2_1():
    c = UsageCalibrator()
    assert DEFAULT_CALIBRATION["max_factor"] == 2.1 and c.max_factor == 2.1
    assert c.freeze_after_first is True and c.frozen is False and c.trimmed_skipped == 0


# --- calibrator math --------------------------------------------------------


def test_effective_budget_and_clamp():
    c = UsageCalibrator(alpha=0.5, cold_start=1.8, min_factor=1.0, max_factor=2.6, freeze_after_first=False)
    assert c.effective_budget(9000) == int(9000 / 1.8)
    assert c.effective_budget(0) == 0
    # ratio above max_factor is clamped, then EMA (0.5*1.8 + 0.5*2.6 = 2.2)
    assert c.observe(100, 300) == 3.0
    assert c.factor == 2.2 and c.samples == 1 and c.last_ratio == 3.0
    # ratio below min_factor is clamped to 1.0, then EMA (0.5*2.2 + 0.5*1.0 = 1.6)
    assert c.observe(100, 20) == 0.2
    assert c.factor == 1.6 and c.samples == 2
    # zero / invalid samples are ignored
    assert c.observe(0, 100) is None and c.observe(100, None) is None
    assert c.samples == 2 and c.factor == 1.6


def test_observe_reaches_alpha_one_in_one_step():
    c = UsageCalibrator(alpha=1.0, cold_start=1.8, freeze_after_first=False)
    c.observe(1000, 1320)  # CJK-like ratio
    assert c.factor == 1.32
    c.observe(1000, 9999)
    assert c.factor == 2.1  # B-24b default clamp


def test_freeze_after_first_sets_factor_from_first_sample():
    c = UsageCalibrator()
    assert c.frozen is False
    c.observe(1000, 1320)
    assert c.factor == 1.32 and c.frozen is True and c.samples == 1
    c.observe(1000, 9999)  # frozen: samples counted, factor unchanged
    assert c.factor == 1.32 and c.samples == 2 and c.frozen is True


# --- provider wiring -------------------------------------------------------


def test_cold_start_scales_budget_only_when_enabled():
    msgs = _big_messages()  # est = 564
    off = wrap_provider(Echo(), {"context": {"max_tokens": 600}})
    assert asyncio.run(off.complete(msgs, []))["content"] == "ok"
    assert off.trimmed_calls == 0 and off.last_after_tokens == 564

    on = wrap_provider(Echo(), {"context": {"max_tokens": 400, "calibration": True}})
    assert asyncio.run(on.complete(msgs, []))["content"] == "ok"
    # eff = int(400/1.8) = 222 < est 564 -> must trim on the very first call
    assert on.trimmed_calls == 1
    assert on.last_effective_budget == int(400 / 1.8)
    assert on.last_after_tokens * on.calibration["factor"] <= 400 + 1


def test_usage_callback_freezes_factor_after_first_sample():
    inner = Echo()
    w = wrap_provider(inner, {"context": {"max_tokens": 400, "calibration": True}})
    msgs = [{"role": "user", "content": "abc"}]  # est = 4 + 1 = 5
    inner.usage = 10  # ratio 2.0 -> factor 2.0 (frozen)
    asyncio.run(w.complete(msgs, []))
    assert w.calibrator.samples == 1 and w.calibrator.factor == 2.0 and w.calibrator.frozen is True
    assert w.calibration["last_ratio"] == 2.0
    assert w.last_effective_budget == int(400 / 1.8)  # eff set before observe

    inner.usage = 20  # ratio 4.0, but frozen -> factor unchanged (sample still counted)
    asyncio.run(w.complete(msgs, []))
    assert w.calibrator.samples == 2 and w.calibrator.factor == 2.0
    assert w.last_effective_budget == int(400 / 2.0)


def test_trimmed_calls_do_not_update_factor():
    inner = Echo()
    w = wrap_provider(inner, {"context": {"max_tokens": 400, "calibration": True}})
    inner.usage = 2000
    asyncio.run(w.complete(_big_messages(), []))  # est 564 > eff 222 -> trimmed
    assert w.trimmed_calls == 1
    assert w.calibrator.samples == 0 and w.calibrator.factor == 1.8 and w.calibrator.frozen is False
    assert w.calibration["trimmed_skipped"] == 1


def test_missing_usage_does_not_touch_factor():
    w = wrap_provider(Echo(prompt_tokens=None), {"context": {"max_tokens": 400, "calibration": True}})
    asyncio.run(w.complete([{"role": "user", "content": "abc"}], []))
    assert w.calibrator.samples == 0 and w.calibrator.factor == 1.8
    assert w.calibration["last_ratio"] is None


def test_buffer_holds_after_factor_moves():
    """est * factor stays inside max_tokens for a sequence of calls."""
    inner = Echo()
    w = wrap_provider(inner, {"context": {"max_tokens": 300, "calibration": True}})
    msgs = _big_messages()
    for prompt in (1200, 400, 900, 250, 1500):
        inner.usage = prompt
        asyncio.run(w.complete(msgs, []))
        assert w.last_after_tokens * w.calibrator.factor <= 300 + 1
        assert w.last_after_tokens <= w.last_effective_budget


def test_bad_calibrator_type_rejected():
    with pytest.raises(TypeError):
        ContextBudgetProvider(Echo(), ContextBudget(budget_tokens=10), calibrator={"alpha": 0.5})
