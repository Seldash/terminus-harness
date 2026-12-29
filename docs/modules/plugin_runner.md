# `terminus/plugin_runner.py` — original module docstring

```
In-sandbox runner for external tool plugins (stdlib only; invoked by plugin_sandbox).

Reads ONE JSON request from stdin: {"plugin_dir": str, "args": dict}; loads
<plugin_dir>/manifest.json -> entry, gets PLUGIN, calls PLUGIN.call(args, None)
(async or sync), and writes ONE JSON line to stdout: {"ok", "output", "error"}.
Plugin prints to stdout during the call are captured and discarded; exceptions
become ok=false (fail-closed protocol).
```
