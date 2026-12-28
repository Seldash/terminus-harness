---
name: memory-drill
description: Rehearse memory plugin budget rules, atomic batch rejection, and history snapshots. Use when testing memory limits before wiring the memory plugin.
---

# Memory Drill

Dry-run the memory plugin contracts on scratch data only.

## When to use

- Before implementing or changing `terminus/memory/plugin.py`.
- When validating that an oversized batch is rejected atomically.
- When checking snapshot files under `plugins/memory/.history/`.

## Rules to drill

1. Budget is 2200 characters per block (`MEMORY.md`, `USER.md`).
2. A batch is atomic: if the final total exceeds the budget, reject the whole
   batch and echo the current entries; never partially write.
3. Snapshot before writing: `plugins/memory/.history/<utc>.md`.
4. No silent truncation and no background compression.
5. Operations are explicit: `add`, `patch`, `remove`.

## Procedure

1. Copy the memory block to a temporary file inside the sandbox.
2. Apply one `add` operation and measure resulting character count.
3. Apply an oversized batch and confirm rejection plus unchanged hash.
4. Confirm a snapshot file exists for each accepted write.

## Output

Report character counts, sha256 before and after, and exit codes.
Never point the drill at host config or shared-data memory files.
