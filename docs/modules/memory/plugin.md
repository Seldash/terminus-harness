# `terminus/memory/plugin.py` — original module docstring

```
MemoryPlugin (kind="memory"): two plain-text blocks under a hard char budget.

MEMORY.md (self notes) and USER.md (user profile) each get the same 2200-char
budget, checked independently. Writes are explicit ops (add / patch / remove)
applied to a copy; if the resulting text exceeds the budget the whole batch is
rejected (ok=False), the file on disk is untouched (same sha256), and the
result echoes the current entries. On success a pre-write snapshot lands in
plugins/memory/.history/<utc>.md, then the target file is replaced atomically
(same-directory temp file + os.replace).
```
