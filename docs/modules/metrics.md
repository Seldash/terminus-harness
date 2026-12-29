# `terminus/metrics.py` — original module docstring

```
Observability metrics for Terminus traces (stdlib only, read-only).

Aggregates one or more trace JSONL files (event shape: ts / trace_id / kind /
name / attrs) into a deterministic JSON document (``metrics/v1``): event
counts, model usage and token sums, tool I/O outcomes, guardrail decisions,
latency percentiles, per-trace and per-session spans, and a ``missing_fields``
coverage report.

Derived from ``research/metrics_proto.py`` (schema v1 prototype, 2026-12-28).
Read-only: never rewrites trace files. Missing fields are never invented —
sums become ``null`` when no event carries the field, and absent expected
fields are listed in ``missing_fields`` with present/total coverage.

CLI::

    python -m terminus.metrics traces/<id>.jsonl [--out metrics.json] [--compact]
```
