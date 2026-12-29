# `terminus/extplugins.py` — original module docstring

```
External plugin loader, import guard and minimal host (core-external, fail-closed).

Manifest contract (api_version 1): <dir>/manifest.json with name, kind, version
(X.Y.Z), api_version ("1"), entry (relative *.py in the plugin dir); the entry
module exposes PLUGIN whose .kind equals manifest kind. Before importing an
entry, every *.py in the plugin dir is AST-scanned: importing Terminus core-6
internals (agent/guardrail/session/tool/trace/handoff, incl. relative imports)
rejects the plugin. Invalid/duplicate/import-error plugins are skipped with
errors. No sandbox: accepted entries run their top-level code on import.
```
