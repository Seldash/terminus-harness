"""D9 上下文预算接入层（core 外）：ContextBudgetProvider / wrap_provider。

complete 先按 ContextBudget 裁剪再交内层；代理 usage_total / cost_usd / cost_known；
policy 无 context 或 max_tokens<=0 -> 原样返回；policy.context.calibration（B-24，默认关）用
usage.prompt_tokens / after_est 的 EMA 因子换算近似真实 token（est*factor<=max_tokens）。
"""

from __future__ import annotations

from .plugins.context import DEFAULT_TOOL_EXCERPT_TOKENS, STRATEGIES, ContextBudget

DEFAULT_CALIBRATION = {"alpha": 0.5, "cold_start": 1.8, "min_factor": 1.0, "max_factor": 2.1,
                       "freeze_after_first": True}


class UsageCalibrator:
    """Calibrate factor from real usage.prompt_tokens / after_est (B-24/B-24b, opt-in)."""

    def __init__(self, alpha=0.5, cold_start=1.8, min_factor=1.0, max_factor=2.1, freeze_after_first=True):
        if any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in (alpha, cold_start, min_factor, max_factor)):
            raise ValueError("policy.context.calibration values must be numbers")
        if not isinstance(freeze_after_first, bool):
            raise ValueError("policy.context.calibration.freeze_after_first must be a boolean")
        self.alpha, self.cold_start, self.min_factor, self.max_factor = map(float, (alpha, cold_start, min_factor, max_factor))
        if not 0 < self.alpha <= 1 or self.min_factor <= 0 or not self.min_factor <= self.cold_start <= self.max_factor:
            raise ValueError("policy.context.calibration values out of range")
        self.freeze_after_first = freeze_after_first
        self.factor, self.samples, self.last_ratio = self.cold_start, 0, None
        self.frozen, self.trimmed_skipped = False, 0

    def effective_budget(self, max_tokens: int) -> int:
        return max(1, int(max_tokens / self.factor)) if max_tokens > 0 else 0

    def observe(self, est_tokens, prompt_tokens):
        """One untrimmed sample: clamp -> frozen factor (B-24b) or EMA; returns raw ratio."""
        try: est, real = int(est_tokens or 0), int(prompt_tokens or 0)
        except (TypeError, ValueError): return None
        if est <= 0 or real <= 0: return None
        self.last_ratio = real / est
        self.samples += 1
        if self.frozen:
            return self.last_ratio
        clamped = min(max(self.last_ratio, self.min_factor), self.max_factor)
        if self.freeze_after_first:
            self.factor, self.frozen = round(clamped, 6), True
        else:
            ema = (1.0 - self.alpha) * self.factor + self.alpha * clamped
            self.factor = round(min(max(ema, self.min_factor), self.max_factor), 6)
        return self.last_ratio

    def status(self) -> dict:
        last = None if self.last_ratio is None else round(self.last_ratio, 4)
        return {"enabled": True, "factor": self.factor, "samples": self.samples, "alpha": self.alpha, "cold_start": self.cold_start,
                "min_factor": self.min_factor, "max_factor": self.max_factor, "last_ratio": last,
                "freeze_after_first": self.freeze_after_first, "frozen": self.frozen,
                "trimmed_skipped": self.trimmed_skipped}


def _parse_calibration(raw):
    """None/False -> off; True -> defaults; dict -> overrides (enabled + DEFAULT 键)."""
    if raw is None or raw is False: return None
    if raw is True: return UsageCalibrator()
    if not isinstance(raw, dict) or set(raw) - set(DEFAULT_CALIBRATION) - {"enabled"}:
        raise ValueError("policy.context.calibration must be a bool or object with known keys")
    enabled = raw.get("enabled", True)
    if not isinstance(enabled, bool): raise ValueError("policy.context.calibration.enabled must be a boolean")
    return None if not enabled else UsageCalibrator(**{k: raw[k] for k in DEFAULT_CALIBRATION if k in raw})


class ContextBudgetProvider:
    """Wraps a provider and trims messages with a ContextBudget before each call."""

    def __init__(self, inner, budget: ContextBudget, calibrator: UsageCalibrator | None = None):
        if not isinstance(budget, ContextBudget):
            raise TypeError("budget must be a ContextBudget instance")
        if calibrator is not None and not isinstance(calibrator, UsageCalibrator):
            raise TypeError("calibrator must be a UsageCalibrator instance")
        self.inner, self.budget, self.calibrator = inner, budget, calibrator
        self.calls = 0
        self.last_before_tokens = 0
        self.last_after_tokens = 0
        self.last_effective_budget = int(budget.budget_tokens)
        self.total_before_tokens = 0
        self.total_after_tokens = 0
        self.trimmed_calls = 0
        self.tool_drop_calls = 0
        self.dropped_tool_messages = 0

    @property
    def calibration(self) -> dict | None:
        return None if self.calibrator is None else self.calibrator.status()

    def __getattr__(self, name: str):
        """Proxy unknown attrs (usage_total / cost_usd / cost_known) to inner."""
        if name == "inner":
            raise AttributeError(name)
        return getattr(self.inner, name)

    async def complete(self, messages: list, tools: list) -> dict:
        if self.calibrator is None:
            plan = self.budget.plan(messages)
            fitted = plan.messages
            self.last_effective_budget = self.budget.budget_tokens
        else:
            eff = self.calibrator.effective_budget(self.budget.budget_tokens)
            plan = self.budget.plan(messages, budget_tokens=eff)
            fitted, self.last_effective_budget = plan.messages, eff
        before = int(getattr(plan, "before_tokens", 0) or 0)
        after = int(getattr(plan, "after_tokens", 0) or 0)
        self.calls += 1
        self.last_before_tokens, self.last_after_tokens = before, after
        self.total_before_tokens += before
        self.total_after_tokens += after
        if after < before:
            self.trimmed_calls += 1
        dropped_tools = len(getattr(plan, "dropped_tool_indices", []) or [])
        if dropped_tools:
            self.tool_drop_calls += 1
            self.dropped_tool_messages += dropped_tools
        reply = await self.inner.complete(fitted, tools)
        if self.calibrator is not None and isinstance(reply, dict) and isinstance(reply.get("usage"), dict):
            if after < before:
                self.calibrator.trimmed_skipped += 1
            else:
                self.calibrator.observe(after, reply["usage"].get("prompt_tokens"))
        return reply


def wrap_provider(provider, policy: "dict | None"):
    """按 policy['context'] 决定是否包装；配置非法抛 ValueError。"""
    if not isinstance(policy, dict):
        return provider
    cfg = policy.get("context")
    if cfg is None:
        return provider
    if not isinstance(cfg, dict):
        raise ValueError("policy.context must be an object")
    max_tokens = cfg.get("max_tokens")
    if max_tokens is None:
        return provider
    if isinstance(max_tokens, bool) or not isinstance(max_tokens, int) or max_tokens < 0:
        raise ValueError("policy.context.max_tokens must be a non-negative integer")
    if max_tokens == 0:
        return provider
    strategy = str(cfg.get("strategy") or "trim_tool_outputs")
    if strategy not in STRATEGIES:
        raise ValueError(f"policy.context.strategy must be one of {STRATEGIES}")
    keep_recent_tools = cfg.get("keep_recent_tools", 1)
    if isinstance(keep_recent_tools, bool) or not isinstance(keep_recent_tools, int) or keep_recent_tools < 0:
        raise ValueError("policy.context.keep_recent_tools must be a non-negative integer")
    tool_excerpt_tokens = cfg.get("tool_excerpt_tokens", DEFAULT_TOOL_EXCERPT_TOKENS)
    if isinstance(tool_excerpt_tokens, bool) or not isinstance(tool_excerpt_tokens, int) or tool_excerpt_tokens < 0:
        raise ValueError("policy.context.tool_excerpt_tokens must be a non-negative integer")
    calibrator = _parse_calibration(cfg.get("calibration"))
    budget = ContextBudget(budget_tokens=max_tokens, strategy=strategy, keep_recent_tools=keep_recent_tools,
                           tool_excerpt_tokens=tool_excerpt_tokens)
    return ContextBudgetProvider(provider, budget, calibrator)
