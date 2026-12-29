# `terminus/continuity.py` — original module docstring

```
Context continuity (core-external): window watermarks + deterministic handoff docs.

Implements proposal ``proposals/terminus-context-continuity-v1.md`` (B-14):

  * window spec is config-driven (policy.context.window_tokens > env
    TERMINUS_CONTEXT_WINDOW > terminus/model_windows.json[model]); **no hard-coded
    window** and no guessing: without a configured window the auto thresholds are
    disabled (``resolve_window`` returns None);
  * watermarks are measured from true ``usage.prompt_tokens`` when the provider
    returns it, else from the local estimate (marked ``est``);
  * at the hard watermark a **deterministic** handoff document (md + json, sha256
    over canonical JSON) is written from Session + Trace; a new session can
    continue from it (``resume_input``).

Core 6 are untouched; everything here is stdlib-only.
```
