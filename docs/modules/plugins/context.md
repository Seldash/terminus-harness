# `terminus/plugins/context.py` — original module docstring

```
ContextBudget (kind="context", D9 prototype): deterministic context trimming.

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
```
