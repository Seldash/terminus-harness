"""ContextBudget (kind="context", D9 prototype): deterministic context trimming.

This is a prototype interface slot for 总纲 §5 D9 / T5: context is an explicit
budget, not an unbounded pile of tokens. It stays outside the frozen core; run.py
is intentionally not wired to it yet (the slot is left for a later integration).

API
    ContextBudget(budget_tokens=..., strategy=..., keep_recent=..., keep_recent_tools=...)
      .plan(messages, budget_tokens=None) -> BudgetResult
      .fit(messages, budget_tokens=None)  -> trimmed list[dict]
      .load(ctx) / .health() / .teardown()   (Plugin protocol, kind="context")
    fit_messages(messages, budget_tokens, ...) -> list[dict]   (pure convenience)
    compare_strategies(messages, budget_tokens) -> list[StrategyReport]

Strategies
    drop_oldest       keep system + last user (mandatory), then the newest suffix
                      of the remaining messages that fits; oldest dropped first.
    trim_tool_outputs keep the skeleton (roles/order intact); first replace the
                      content of older tool results with a short marker, keeping
                      the most recent keep_recent_tools results intact; if still
                      over budget, drop the oldest non-mandatory messages.  The
                      keep_recent_tools results are never dropped: when the
                      fallback would have to drop one, its content is replaced
                      by a bounded head+tail excerpt (tool_excerpt_tokens).
    head_tail         keep system + last user, the newest keep_recent messages,
                      and the first user message ("head"); drop the middle.

Mandatory rules (all strategies)
    * every system message is kept, in its original position;
    * the last user message is kept (if there is no user message, the last
      message is kept as the latest necessary message);
    * messages are never reordered, synthesized, or assigned a new role;
    * if the mandatory messages alone exceed the budget they are still returned
      in full and BudgetResult.fits is False (the budget is a soft limit only
      against dropping required context);
    * same input -> same output (no randomness, no clock, no hash ordering).

Token accounting (deliberately approximate, stdlib only)
    message_tokens(m) = MESSAGE_OVERHEAD (4) + ceil(len(utf8(content)) / 4)
                        + ceil(len(utf8(name)) / 4)
    ASCII text is ~4 bytes/token (reasonable); CJK text is 3 bytes/char, so this
    counts ~0.75 token per CJK char and therefore *underestimates* CJK-heavy
    text by roughly 1.5-2x versus common BPE tokenizers. It is a stable relative
    metric for comparing strategies, not a billing-grade count; tool_call /
    extra metadata is not counted. Replace with a real tokenizer at the
    integration point if exact accounting matters.
"""

from __future__ import annotations

import argparse
import json
from dataclasses import dataclass, field
from pathlib import Path

ALLOWED_ROLES = ("system", "user", "assistant", "tool")
STRATEGIES = ("drop_oldest", "trim_tool_outputs", "head_tail")
RECOMMENDED_STRATEGY = "trim_tool_outputs"
DEFAULT_BUDGET_TOKENS = 2048
DEFAULT_TOOL_EXCERPT_TOKENS = 800
MESSAGE_OVERHEAD = 4

DEFAULT_CONFIG = {
    "budget_tokens": DEFAULT_BUDGET_TOKENS,
    "strategy": RECOMMENDED_STRATEGY,
    "keep_recent": 2,
    "keep_recent_tools": 1,
    "tool_excerpt_tokens": DEFAULT_TOOL_EXCERPT_TOKENS,
}


# ---------------------------------------------------------------------------
# Token accounting
# ---------------------------------------------------------------------------


def estimate_tokens(text: object) -> int:
    """Approximate token count: ceil(utf-8 bytes / 4), 0 for empty text."""
    s = "" if text is None else str(text)
    if not s:
        return 0
    return max(1, (len(s.encode("utf-8")) + 3) // 4)


def message_tokens(message: dict) -> int:
    """Per-message cost: fixed overhead + content + optional tool/name label."""
    return (
        MESSAGE_OVERHEAD
        + estimate_tokens(message.get("content", ""))
        + estimate_tokens(message.get("name", ""))
    )


# ---------------------------------------------------------------------------
# Validation / index helpers
# ---------------------------------------------------------------------------


def _check_budget(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"budget_tokens must be a non-negative int, got {value!r}")
    if value < 0:
        raise ValueError(f"budget_tokens must be >= 0, got {value}")
    return value


def _check_count(name: str, value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be a non-negative int, got {value!r}")
    return value


def _check_strategy(strategy: object) -> str:
    if strategy not in STRATEGIES:
        raise ValueError(f"unknown strategy {strategy!r}; expected one of {STRATEGIES}")
    return str(strategy)


def _validated_copy(messages: object) -> list[dict]:
    """Validate shape and return shallow copies (the input is never mutated)."""
    if not isinstance(messages, (list, tuple)):
        raise ValueError(f"messages must be a list of dicts, got {type(messages).__name__}")
    out: list[dict] = []
    for idx, raw in enumerate(messages):
        if not isinstance(raw, dict):
            raise ValueError(f"messages[{idx}] must be a dict, got {type(raw).__name__}")
        role = raw.get("role")
        if role not in ALLOWED_ROLES:
            raise ValueError(
                f"messages[{idx}] has invalid role {role!r}; expected one of {ALLOWED_ROLES}"
            )
        content = raw.get("content")
        if content is not None and not isinstance(content, str):
            raise ValueError(
                f"messages[{idx}].content must be a string or None, got {type(content).__name__}"
            )
        out.append(dict(raw))
    return out


def _mandatory_indices(messages: list[dict]) -> set[int]:
    """System messages + last user message (or the last message if no user)."""
    mandatory = {i for i, m in enumerate(messages) if m.get("role") == "system"}
    last_user = None
    for i, m in enumerate(messages):
        if m.get("role") == "user":
            last_user = i
    if last_user is not None:
        mandatory.add(last_user)
    elif messages:
        mandatory.add(len(messages) - 1)
    return mandatory


def _orphan_tool_indices(ordered: list[int], messages: list[dict]) -> list[int]:
    """826479: indices of kept ``role=tool`` messages whose preceding kept message is not assistant."""
    bad: list[int] = []
    for pos, idx in enumerate(ordered):
        if messages[idx].get("role") == "tool":
            if pos == 0 or messages[ordered[pos - 1]].get("role") != "assistant":
                bad.append(idx)
    return bad


def key_message_indices(messages: list[dict]) -> list[int]:
    """Indices counted as 'key': system + every user + the latest message."""
    keys = {i for i, m in enumerate(messages) if m.get("role") in ("system", "user")}
    if messages:
        keys.add(len(messages) - 1)
    return sorted(keys)


def _trim_marker(old: str) -> str:
    return f"[tool output trimmed by context budget: {len(old)} chars]"


def _excerpt(text: str, max_tokens: int) -> str:
    """Deterministic head+tail excerpt bounded by an estimated-token cap.

    Returns ``text`` unchanged when it already fits (or max_tokens <= 0).
    The marker states the original length so a model can re-read in chunks.
    """
    if max_tokens <= 0:
        return text
    cap_bytes = max(64, int(max_tokens) * 4 - 16)
    raw = text.encode("utf-8")
    if len(raw) <= cap_bytes:
        return text
    marker = f"\n[tool output truncated by context budget: {len(text)} chars]\n"
    mbytes = len(marker.encode("utf-8"))
    half = max(24, (cap_bytes - mbytes) // 2)
    head = raw[:half].decode("utf-8", errors="ignore")
    tail = raw[-half:].decode("utf-8", errors="ignore")
    return head + marker + tail


# ---------------------------------------------------------------------------
# Result types
# ---------------------------------------------------------------------------


@dataclass
class BudgetResult:
    strategy: str
    budget_tokens: int
    before_tokens: int
    after_tokens: int
    messages: list[dict] = field(default_factory=list)
    kept_indices: list[int] = field(default_factory=list)
    dropped_indices: list[int] = field(default_factory=list)
    trimmed_indices: list[int] = field(default_factory=list)
    fits: bool = True
    dropped_tool_indices: list[int] = field(default_factory=list)

    @property
    def compression_ratio(self) -> float:
        """Fraction of tokens removed: (before - after) / before."""
        if self.before_tokens <= 0:
            return 0.0
        return (self.before_tokens - self.after_tokens) / self.before_tokens

    @property
    def retention_ratio(self) -> float:
        """Fraction of tokens kept: after / before."""
        if self.before_tokens <= 0:
            return 0.0
        return self.after_tokens / self.before_tokens


@dataclass
class StrategyReport:
    strategy: str
    before_tokens: int
    after_tokens: int
    compression_ratio: float
    retention_ratio: float
    kept_messages: int
    total_messages: int
    key_messages: int
    key_retained: int
    key_retention: float
    trimmed_messages: int
    dropped_messages: int
    dropped_roles: dict
    fits: bool


# ---------------------------------------------------------------------------
# Strategy implementations: return (kept_indices sorted, work copies, trimmed, dropped)
# ---------------------------------------------------------------------------


def _select_drop_oldest(messages: list[dict], mandatory: set[int], budget: int):
    costs = [message_tokens(m) for m in messages]
    selected = set(mandatory)
    used = sum(costs[i] for i in mandatory)
    if used <= budget:
        for i in range(len(messages) - 1, -1, -1):
            if i in mandatory:
                continue
            if used + costs[i] <= budget:
                selected.add(i)
                used += costs[i]
            else:
                break  # suffix rule: stop at the first message that does not fit
    work = [dict(m) for m in messages]
    ordered = sorted(selected)
    dropped = sorted(set(range(len(messages))) - selected)
    return work, ordered, [], dropped


def _select_trim_tool_outputs(
    messages: list[dict], mandatory: set[int], budget: int, keep_recent_tools: int,
    tool_excerpt_tokens: int = DEFAULT_TOOL_EXCERPT_TOKENS,
):
    work = [dict(m) for m in messages]
    costs = [message_tokens(m) for m in work]
    total = sum(costs)
    trimmed: list[int] = []

    tool_positions = [
        i for i, m in enumerate(work) if m.get("role") == "tool" and i not in mandatory
    ]
    protected = set(tool_positions[-keep_recent_tools:]) if keep_recent_tools > 0 else set()
    tool_idx = tool_positions[:-keep_recent_tools] if len(tool_positions) > keep_recent_tools else []

    if total > budget:
        for i in tool_idx:  # oldest first
            if total <= budget:
                break
            old = work[i].get("content")
            if not isinstance(old, str) or not old:
                continue
            old_cost = costs[i]
            marker = _trim_marker(old)
            work[i]["content"] = marker
            new_cost = message_tokens(work[i])
            if new_cost >= old_cost:  # marker would not save anything
                work[i]["content"] = old
                continue
            costs[i] = new_cost
            total += new_cost - old_cost
            trimmed.append(i)

    kept = set(range(len(work)))
    if total > budget:
        # 445649: an assistant turn and its immediately-following tool result(s) are one pair.
        # Dropping the assistant but keeping the tool yields an orphan `role=tool` message which
        # OpenAI-compatible providers reject ("Messages with role 'tool' must be a response to a
        # preceding message with 'tool_calls'"). Fallback therefore drops the whole pair.
        def _pair_group(idx: int) -> list[int]:
            if work[idx].get("role") == "assistant":
                grp, j = [idx], idx + 1
                while j < len(work) and work[j].get("role") == "tool":
                    grp.append(j)
                    j += 1
                return grp
            if work[idx].get("role") == "tool" and idx > 0 and work[idx - 1].get("role") == "assistant":
                grp, k = [idx - 1], idx
                while k < len(work) and work[k].get("role") == "tool":
                    grp.append(k)
                    k += 1
                return grp
            return [idx]

        for i in range(len(work)):  # fallback: drop oldest non-mandatory (assistant+tool pairs together)
            if total <= budget:
                break
            if i in mandatory or i not in kept:
                continue
            if i in protected and tool_excerpt_tokens > 0:
                # never drop the keep_recent_tools results: excerpt instead
                headroom = budget - (total - costs[i])
                cap = tool_excerpt_tokens if headroom <= 0 else min(tool_excerpt_tokens, headroom - 6)
                old = work[i].get("content")
                if cap >= 32 and isinstance(old, str) and old:
                    old_cost = costs[i]
                    new = _excerpt(old, cap)
                    while headroom > 0 and message_tokens({**work[i], "content": new}) > headroom and cap > 64:
                        cap = cap // 2
                        new = _excerpt(old, cap)
                    work[i]["content"] = new
                    new_cost = message_tokens(work[i])
                    if new_cost < old_cost:
                        costs[i] = new_cost
                        total += new_cost - old_cost
                        if i not in trimmed:
                            trimmed.append(i)
                        continue
                    work[i]["content"] = old
            grp = [g for g in _pair_group(i) if g in kept]
            if any(g in mandatory for g in grp):
                continue
            if tool_excerpt_tokens > 0 and any(g in protected and g > i for g in grp):
                continue  # keep a protected tool paired with its assistant; it gets excerpted on its own turn
            for g in grp:
                kept.discard(g)
                total -= costs[g]

    ordered = sorted(kept)
    dropped = sorted(set(range(len(messages))) - kept)
    return work, ordered, sorted(i for i in trimmed if i in kept), dropped


def _select_head_tail(
    messages: list[dict], mandatory: set[int], budget: int, keep_recent: int
):
    costs = [message_tokens(m) for m in messages]
    selected = set(mandatory)
    used = sum(costs[i] for i in mandatory)
    added_recent = 0
    for i in range(len(messages) - 1, -1, -1):
        if added_recent >= keep_recent:
            break
        if i in mandatory:
            continue
        if used + costs[i] <= budget:
            selected.add(i)
            used += costs[i]
            added_recent += 1
        else:
            break
    first_user = next((i for i, m in enumerate(messages) if m.get("role") == "user"), None)
    if first_user is not None and first_user not in selected and used + costs[first_user] <= budget:
        selected.add(first_user)
        used += costs[first_user]
    work = [dict(m) for m in messages]
    ordered = sorted(selected)
    dropped = sorted(set(range(len(messages))) - selected)
    return work, ordered, [], dropped


# ---------------------------------------------------------------------------
# Public component / plugin
# ---------------------------------------------------------------------------


class ContextBudget:
    """Deterministic context budget component (also implements the Plugin protocol)."""

    kind = "context"

    def __init__(
        self,
        budget_tokens: int = DEFAULT_BUDGET_TOKENS,
        strategy: str = RECOMMENDED_STRATEGY,
        keep_recent: int = 2,
        keep_recent_tools: int = 1,
        tool_excerpt_tokens: int = DEFAULT_TOOL_EXCERPT_TOKENS,
    ) -> None:
        self.budget_tokens = _check_budget(budget_tokens)
        self.strategy = _check_strategy(strategy)
        self.keep_recent = _check_count("keep_recent", keep_recent)
        self.keep_recent_tools = _check_count("keep_recent_tools", keep_recent_tools)
        self.tool_excerpt_tokens = _check_count("tool_excerpt_tokens", tool_excerpt_tokens)
        self._root: Path | None = None
        self._errors: list[str] = []

    # -- core API -----------------------------------------------------------

    def plan(self, messages: object, budget_tokens: int | None = None) -> BudgetResult:
        """Return the trimmed messages plus accounting metadata (input untouched)."""
        msgs = _validated_copy(messages)
        budget = self.budget_tokens if budget_tokens is None else _check_budget(budget_tokens)
        before = sum(message_tokens(m) for m in msgs)
        if not msgs:
            return BudgetResult(
                strategy=self.strategy,
                budget_tokens=budget,
                before_tokens=0,
                after_tokens=0,
                fits=True,
            )
        if before <= budget:
            return BudgetResult(
                strategy=self.strategy,
                budget_tokens=budget,
                before_tokens=before,
                after_tokens=before,
                messages=[dict(m) for m in msgs],
                kept_indices=list(range(len(msgs))),
                fits=True,
            )

        mandatory = _mandatory_indices(msgs)
        if self.strategy == "drop_oldest":
            work, ordered, trimmed, dropped = _select_drop_oldest(msgs, mandatory, budget)
        elif self.strategy == "trim_tool_outputs":
            work, ordered, trimmed, dropped = _select_trim_tool_outputs(
                msgs, mandatory, budget, self.keep_recent_tools, self.tool_excerpt_tokens
            )
        else:  # head_tail
            work, ordered, trimmed, dropped = _select_head_tail(
                msgs, mandatory, budget, self.keep_recent
            )

        # 826479: belt-and-braces across all strategies — never emit an orphan `role=tool`
        # message (kept tool without its preceding assistant). OpenAI-compatible providers
        # reject that with HTTP 400 "Messages with role 'tool' must be a response to a
        # preceding message with 'tool_calls'" (seen in B-24b with drop/trim boundary bugs).
        _orphans = [i for i in _orphan_tool_indices(ordered, msgs) if i not in mandatory]
        if _orphans:
            _bad = set(_orphans)
            ordered = [i for i in ordered if i not in _bad]
            trimmed = [i for i in trimmed if i not in _bad]
            dropped = sorted(set(dropped) | _bad)

        result_messages = [work[i] for i in ordered]
        after = sum(message_tokens(m) for m in result_messages)
        return BudgetResult(
            strategy=self.strategy,
            budget_tokens=budget,
            before_tokens=before,
            after_tokens=after,
            messages=result_messages,
            kept_indices=ordered,
            dropped_indices=dropped,
            trimmed_indices=trimmed,
            fits=after <= budget,
            dropped_tool_indices=[i for i in dropped if msgs[i].get("role") == "tool"],
        )

    def fit(self, messages: object, budget_tokens: int | None = None) -> list[dict]:
        """Return only the trimmed message list (OpenAI-style dicts)."""
        return self.plan(messages, budget_tokens).messages

    # -- Plugin protocol ----------------------------------------------------

    def load(self, ctx) -> None:
        """Load optional <root>/plugins/context/config.json over current settings."""
        self._root = Path(ctx.root)
        self._errors = []
        cfg_path = Path(ctx.root) / "plugins" / "context" / "config.json"
        if not cfg_path.is_file():
            return
        try:
            data = json.loads(cfg_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValueError) as exc:
            self._errors.append(f"config.json: {type(exc).__name__}: {exc}")
            return
        if not isinstance(data, dict):
            self._errors.append("config.json: top level must be a JSON object")
            return
        unknown = sorted(k for k in data if k not in DEFAULT_CONFIG)
        for key in unknown:
            self._errors.append(f"config.json: unknown key {key!r}")
        if "budget_tokens" in data:
            try:
                self.budget_tokens = _check_budget(data["budget_tokens"])
            except ValueError as exc:
                self._errors.append(f"config.json: {exc}")
        if "strategy" in data:
            try:
                self.strategy = _check_strategy(data["strategy"])
            except ValueError as exc:
                self._errors.append(f"config.json: {exc}")
        for key in ("keep_recent", "keep_recent_tools", "tool_excerpt_tokens"):
            if key in data:
                try:
                    setattr(self, key, _check_count(key, data[key]))
                except ValueError as exc:
                    self._errors.append(f"config.json: {exc}")

    def health(self) -> dict:
        return {
            "ok": not self._errors,
            "strategy": self.strategy,
            "budget_tokens": self.budget_tokens,
            "config_path": (
                (self._root / "plugins" / "context" / "config.json").as_posix()
                if self._root is not None
                else None
            ),
            "errors": list(self._errors),
        }

    def teardown(self) -> None:
        defaults = DEFAULT_CONFIG
        self.budget_tokens = defaults["budget_tokens"]
        self.strategy = defaults["strategy"]
        self.keep_recent = defaults["keep_recent"]
        self.keep_recent_tools = defaults["keep_recent_tools"]
        self.tool_excerpt_tokens = defaults["tool_excerpt_tokens"]
        self._root = None
        self._errors = []


# Alias for plugin registries that expect an explicit *Plugin name.
ContextPlugin = ContextBudget


def fit_messages(
    messages: object,
    budget_tokens: int,
    strategy: str = RECOMMENDED_STRATEGY,
    keep_recent: int = 2,
    keep_recent_tools: int = 1,
) -> list[dict]:
    """Pure one-shot helper for wiring into a future agent call site."""
    return ContextBudget(
        budget_tokens=budget_tokens,
        strategy=strategy,
        keep_recent=keep_recent,
        keep_recent_tools=keep_recent_tools,
    ).fit(messages)


# ---------------------------------------------------------------------------
# Strategy comparison + demo
# ---------------------------------------------------------------------------


def compare_strategies(
    messages: object,
    budget_tokens: int,
    strategies: tuple[str, ...] = STRATEGIES,
    keep_recent: int = 2,
    keep_recent_tools: int = 1,
) -> list[StrategyReport]:
    msgs = _validated_copy(messages)
    keys = set(key_message_indices(msgs))
    reports: list[StrategyReport] = []
    for strategy in strategies:
        res = ContextBudget(
            budget_tokens=budget_tokens,
            strategy=strategy,
            keep_recent=keep_recent,
            keep_recent_tools=keep_recent_tools,
        ).plan(msgs)
        dropped_roles: dict[str, int] = {}
        for i in res.dropped_indices:
            role = msgs[i]["role"]
            dropped_roles[role] = dropped_roles.get(role, 0) + 1
        key_retained = len(keys & set(res.kept_indices))
        reports.append(
            StrategyReport(
                strategy=strategy,
                before_tokens=res.before_tokens,
                after_tokens=res.after_tokens,
                compression_ratio=round(res.compression_ratio, 4),
                retention_ratio=round(res.retention_ratio, 4),
                kept_messages=len(res.kept_indices),
                total_messages=len(msgs),
                key_messages=len(keys),
                key_retained=key_retained,
                key_retention=round(key_retained / len(keys), 4) if keys else 1.0,
                trimmed_messages=len(res.trimmed_indices),
                dropped_messages=len(res.dropped_indices),
                dropped_roles=dict(sorted(dropped_roles.items())),
                fits=res.fits,
            )
        )
    return reports


def demo_messages() -> list[dict]:
    """Synthetic multi-turn tool conversation for reproducible comparisons."""
    messages: list[dict] = [
        {"role": "system", "content": "You are Terminus, a careful repository audit agent."},
        {"role": "user", "content": "Task T: audit the sandbox repo and report risky files."},
    ]
    for i in range(3):
        messages.append({"role": "assistant", "content": f"Step {i + 1}: reading module_{i}.py"})
        messages.append(
            {
                "role": "tool",
                "name": "read_file",
                "content": (
                    f"FILE-{i} module_{i}.py\n"
                    + ("def handler(x): return x * 2  # filler line for token budget\n" * 16)
                ),
            }
        )
    messages.append({"role": "user", "content": "Now focus on the context budget question."})
    for i in range(3, 5):
        messages.append({"role": "assistant", "content": f"Step {i + 1}: reading module_{i}.py"})
        messages.append(
            {
                "role": "tool",
                "name": "read_file",
                "content": (
                    f"FILE-{i} module_{i}.py\n"
                    + ("def handler(x): return x * 2  # filler line for token budget\n" * 16)
                ),
            }
        )
    messages.append({"role": "user", "content": "Give me the final summary now."})
    return messages


def _print_table(reports: list[StrategyReport], budget: int) -> None:
    print(f"budget_tokens={budget} strategy comparison (token estimate: utf-8 bytes / 4)")
    print(
        "| strategy | before | after | compression | key retention | kept/total | trimmed | dropped | dropped roles | fits |"
    )
    print("|---|---:|---:|---:|---:|---:|---:|---:|---|---|")
    for r in reports:
        roles = ", ".join(f"{k}={v}" for k, v in r.dropped_roles.items()) or "-"
        print(
            f"| {r.strategy} | {r.before_tokens} | {r.after_tokens} | "
            f"{r.compression_ratio:.1%} | {r.key_retention:.0%} ({r.key_retained}/{r.key_messages}) | "
            f"{r.kept_messages}/{r.total_messages} | {r.trimmed_messages} | "
            f"{r.dropped_messages} | {roles} | {r.fits} |"
        )


if __name__ == "__main__":  # pragma: no cover - manual comparison harness
    ap = argparse.ArgumentParser(description="Compare context budget strategies on a demo chat")
    ap.add_argument("--budget", type=int, default=600)
    ap.add_argument("--json", action="store_true")
    ns = ap.parse_args()
    _msgs = demo_messages()
    _reports = compare_strategies(_msgs, ns.budget)
    if ns.json:
        print(json.dumps([r.__dict__ for r in _reports], ensure_ascii=False, indent=2, sort_keys=True))
    else:
        _print_table(_reports, ns.budget)
        print(f"recommended strategy: {RECOMMENDED_STRATEGY}")
