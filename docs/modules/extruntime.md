# `terminus/extruntime.py` — original module docstring

```
External plugin runtime adapters (D1-D5 contract; core-external, stdlib only).

Selectors: provider/channel use ``ext:<name>``; context is a plain plugin name;
exporters take names. Every adapter fails closed (ContractError or recorded error):
- ExtProvider: async/sync complete -> dict; timeout (asyncio.wait_for); validates
  content/tool_call/finish_reason/usage; accumulates ``usage_total``; cost unknown.
- ExtContext: runs after the built-in ContextBudget trim, before the raw provider;
  requires a synchronous pure ``transform(messages, policy)``; validates the returned
  messages (roles, str content, no orphan ``role=tool``); records ``last_error``.
- ExtChannel: root-confined ``write_artifact`` (pre+post check, rejects traversal and
  symlink escapes) and ``send``.
- ExporterRunner: best-effort, deep-copied snapshot, timeout per exporter, errors
  collected into ``run_json["plugins"]["exporter_errors"]``.
```
