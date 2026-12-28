---
name: sandbox-audit
description: Audit the Terminus sandbox for stray files, forbidden path writes, and git hygiene. Use when checking sandbox compliance, fence violations, or preparing a delivery report.
---

# Sandbox Audit

Read-only audit of the repository root before handing work back.

## When to use

- Before writing a delivery report (`research/z_s*.txt`).
- When a run may have touched paths outside the sandbox fence.
- When checking whether generated artifacts belong in git.

## Procedure

1. Check working tree status:
   - `git -C . status --short`
   - Confirm no commit was created by the worker.
2. Check forbidden paths were not modified:
   - host config, shared data, production cron/config (outside the repository).
   - Compare against the repository policy file.
3. Check generated artifacts:
   - `traces/`, `sessions/`, `logs/` are gitignored.
   - `plugins/skills/skill_index.json` is a rebuildable L1 cache.
4. Check no secrets leaked into files:
   - Search for tokens, keys, OTP values in new files.
5. Record findings with exact paths and line counts.

## Output

A short table with item, command, reading, and pass/fail.
Never delete or rewrite files outside the sandbox.
