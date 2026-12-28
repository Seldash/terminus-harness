---
name: trace-inspect
description: Inspect Terminus JSONL traces for event kinds, skill load counts, and guardrail decisions. Use when debugging trace output or proving on-demand skill loading.
---

# Trace Inspect

Inspect append-only JSONL traces written by `terminus.trace.Trace`.

## When to use

- After a run to confirm event order and shapes.
- When proving that a skill body was loaded only once (`kind="skill.load"`).
- When a guardrail deny or halt needs a root-cause explanation.

## Event shape

Every line is a JSON object with fixed keys:

- `ts`: UTC ISO8601 timestamp with milliseconds.
- `trace_id`: trace identifier.
- `kind`: one of `model`, `tool`, `guardrail`, `handoff`, `skill.load`.
- `name`: event name.
- `attrs`: event payload.

## Procedure

1. Count events by kind:
   - `grep -c '"kind": "skill.load"' traces/*.jsonl`
2. Check skill load attributes:
   - attrs must contain `name` and `chars`.
3. Check guardrail decisions:
   - `decision` is `allow`, `deny`, or `halt`.
4. Verify no body text appears in the L1 index:
   - inspect `plugins/skills/skill_index.json`.

## Output

Quote exact counts and line snippets from the trace file.
Never edit a trace file in place; it is append-only.
