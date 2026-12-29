# `terminus/compaction.py` — original module docstring

```
L2 deterministic context compaction (core-external, proposal §3.2).

Replaces *older* ``role=tool`` messages with a deterministic summary + pointer
(``[compacted tool output] name=… chars=… preview=…``) **in the messages sent to
the model only** — Session/Trace are not touched, so ``Session.replay(trace)``
stays valid. No LLM call; same input → same output.

Opt-in: ``run --compact-tools N`` wraps the provider with ``CompactionProvider``
(keep the most recent N tool results verbatim; 0/absent = off).
```
