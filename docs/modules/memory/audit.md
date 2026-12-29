# `terminus/memory/audit.py` — original module docstring

```
Append-only memory audit log with hash chain (core-external, stdlib only).

Each line is a JSON event:
  {event_id, ts, event, ..., prev_event_hash, event_hash}
event_hash = sha256(canonical_json(event minus event_hash)); the first event's
prev_event_hash is 64 zeros. Only metadata is recorded (never memory text).
```
