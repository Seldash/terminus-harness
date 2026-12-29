# `terminus/plugin_sandbox.py` — original module docstring

```
Run external tool plugins inside bwrap (per-call child process, fail-closed).

Isolation model (S1-S6 of the plugin-sandbox wiring design): each tool call gets a
fresh bwrap sandbox with --unshare-net/--unshare-pid/--die-with-parent/--new-session,
a read-only host root, the state root bound read-write at the same path (cwd), the
plugin dir bound read-only at its own path, a cleared environment (only PATH, HOME and
TERMINUS_SANDBOX=1) and a 15s timeout / 64KB output cap. A missing or unusable
bwrap is reported as an error: this module never falls back to in-process calls.
```
