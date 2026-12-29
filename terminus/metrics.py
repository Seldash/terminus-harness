"""Observability metrics for Terminus traces (stdlib only, read-only).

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
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, TypeGuard

SCHEMA_VERSION = "metrics/v1"
KINDS = ("model", "tool", "guardrail", "handoff", "skill.load")
TOKEN_KEYS = ("prompt_tokens", "completion_tokens", "total_tokens")
MODEL_FIELDS = (
    "call_seq", "provider", "model", "finish_reason", "usage_present",
    "prompt_tokens", "completion_tokens", "total_tokens",
)
TOOL_FIELDS = (
    "call_seq", "tool", "args_sha256", "args_len", "output_sha256",
    "output_len", "ok", "error_code",
)
GUARDRAIL_FIELDS = ("decision",)
COMMON_FIELDS = ("seq", "session_id")
FIELD_NOTES = {
    "seq": "added by trace_io.stamp_trace; absent on raw/unstamped traces",
    "session_id": "added by trace_io.stamp_trace; absent on raw/unstamped traces",
    "prompt_tokens": "provider omitted usage -> null sum (usage_present=false)",
    "completion_tokens": "provider omitted usage -> null sum (usage_present=false)",
    "total_tokens": "provider omitted usage -> null sum (usage_present=false)",
    "decision": "guardrail event without decision -> counted as (missing)",
    "error_code": "tool event without error_code key -> counted as null error",
}


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def is_number(v: Any) -> TypeGuard[float]:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def parse_ts(value: Any) -> datetime | None:
    """Tolerant ISO8601 parser (trailing Z; naive treated as UTC)."""
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def percentile(sorted_vals: list[float], pct: float) -> float | None:
    """Nearest-rank percentile."""
    if not sorted_vals:
        return None
    if len(sorted_vals) == 1:
        return round(sorted_vals[0], 3)
    rank = max(1, int(-(-pct * len(sorted_vals) // 100)))
    return round(sorted_vals[min(len(sorted_vals) - 1, rank - 1)], 3)


def latency_summary(values: list[Any]) -> dict:
    vals = sorted(float(v) for v in values if is_number(v))
    if not vals:
        return {"samples": 0, "min": None, "mean": None, "p50": None, "p95": None, "max": None}
    return {
        "samples": len(vals),
        "min": round(vals[0], 3),
        "mean": round(sum(vals) / len(vals), 3),
        "p50": percentile(vals, 50),
        "p95": percentile(vals, 95),
        "max": round(vals[-1], 3),
    }


def token_totals(attrs_list: list[dict]) -> tuple[dict, dict]:
    sums: dict = {}
    present: dict = {}
    for key in TOKEN_KEYS:
        vals = [float(a[key]) for a in attrs_list if is_number(a.get(key))]
        present[key] = len(vals)
        sums[key] = round(sum(vals), 3) if vals else None
    return sums, present


def top_counter(counter: Counter, limit: int = 5) -> list[dict]:
    items = sorted(counter.items(), key=lambda kv: (-kv[1], str(kv[0])))[:limit]
    return [{"value": k, "count": v} for k, v in items]


class Coverage:
    """Expected-field presence per event scope for ``missing_fields``."""

    def __init__(self) -> None:
        self._rows: dict[tuple[str, str], list[int]] = {}

    def total(self, scope: str, field: str, n: int = 1) -> None:
        self._rows.setdefault((scope, field), [0, 0])[1] += n

    def hit(self, scope: str, field: str, n: int = 1) -> None:
        self._rows.setdefault((scope, field), [0, 0])[0] += n

    def missing(self) -> list[dict]:
        out = []
        for (scope, field), (present, total) in sorted(self._rows.items()):
            if present < total:
                out.append({
                    "scope": scope, "field": field, "present": present, "total": total,
                    "note": FIELD_NOTES.get(field, "optional/absent -> null or 0"),
                })
        return out


def _span(tss: list[datetime]) -> tuple[str | None, str | None, float | None]:
    if not tss:
        return None, None, None
    tss = sorted(tss)
    span = round((tss[-1] - tss[0]).total_seconds() * 1000, 3) if len(tss) >= 2 else 0.0
    return (
        tss[0].isoformat(timespec="milliseconds"),
        tss[-1].isoformat(timespec="milliseconds"),
        span,
    )


def aggregate(paths: list[Path]) -> dict:
    by_kind: Counter = Counter()
    by_kind_name: Counter = Counter()
    model_attrs: list[dict] = []
    tool_attrs: list[dict] = []
    guardrail_evs: list[tuple[str, dict]] = []
    handoff_names: Counter = Counter()
    skill_names: Counter = Counter()
    trace_rows: dict[str, dict] = {}
    session_rows: dict[str, dict] = {}
    lat_all: list[float] = []
    lat_kind: dict[str, list[float]] = {k: [] for k in KINDS}
    cov = Coverage()
    lines_total = blank = invalid = envelope_missing = 0
    events = 0

    for path in paths:
        for raw in path.read_text(encoding="utf-8").splitlines():
            lines_total += 1
            if not raw.strip():
                blank += 1
                continue
            try:
                obj = json.loads(raw)
            except ValueError:
                invalid += 1
                continue
            if not isinstance(obj, dict):
                invalid += 1
                continue
            kind, name, ts = obj.get("kind"), obj.get("name"), obj.get("ts")
            trace_id, attrs = obj.get("trace_id"), obj.get("attrs")
            attrs = attrs if isinstance(attrs, dict) else {}
            if not (isinstance(kind, str) and isinstance(name, str) and isinstance(trace_id, str)):
                envelope_missing += 1
            events += 1
            by_kind[str(kind)] += 1
            by_kind_name[(str(kind), str(name))] += 1
            for field in COMMON_FIELDS:
                cov.total("event", field)
                if attrs.get(field) is not None:
                    cov.hit("event", field)
            dur = attrs.get("duration_ms")
            if is_number(dur):
                lat_all.append(float(dur))
                if kind in lat_kind:
                    lat_kind[kind].append(float(dur))
            tr = trace_rows.setdefault(str(trace_id), {"events": 0, "by_kind": Counter(), "ts": []})
            tr["events"] += 1
            tr["by_kind"][str(kind)] += 1
            dt = parse_ts(ts)
            if dt is not None:
                tr["ts"].append(dt)
            sid = attrs.get("session_id")
            if isinstance(sid, str) and sid:
                sr = session_rows.setdefault(sid, {"events": 0, "traces": set(), "ts": []})
                sr["events"] += 1
                sr["traces"].add(str(trace_id))
                if dt is not None:
                    sr["ts"].append(dt)
            if kind == "model" and name == "model.usage":
                model_attrs.append(attrs)
                for field in MODEL_FIELDS:
                    cov.total("model.usage", field)
                    if field in attrs:
                        cov.hit("model.usage", field)
            elif kind == "tool" and name == "tool.io":
                tool_attrs.append(attrs)
                for field in TOOL_FIELDS:
                    cov.total("tool.io", field)
                    if field in attrs:
                        cov.hit("tool.io", field)
            elif kind == "guardrail":
                guardrail_evs.append((str(name), attrs))
                for field in GUARDRAIL_FIELDS:
                    cov.total("guardrail", field)
                    if field in attrs:
                        cov.hit("guardrail", field)
            elif kind == "handoff":
                handoff_names[str(name)] += 1
            elif kind == "skill.load":
                skill_names[str(name)] += 1

    ordered = list(KINDS) + sorted(k for k in by_kind if k not in KINDS)
    kind_counts = {k: int(by_kind.get(k, 0)) for k in ordered if by_kind.get(k, 0) or k in KINDS}
    kind_name_list = [
        {"kind": k, "name": n, "count": c}
        for (k, n), c in sorted(by_kind_name.items(), key=lambda kv: (-kv[1], kv[0][0], kv[0][1]))
    ]

    # ---- model.usage
    tokens, token_present = token_totals(model_attrs)
    usage_true = sum(1 for a in model_attrs if a.get("usage_present") is True)
    finish: Counter = Counter()
    models: dict[str, dict] = {}
    for a in model_attrs:
        key = str(a.get("model")) if a.get("model") not in (None, "") else "(missing)"
        grp = models.setdefault(key, {"model": key, "calls": 0, "usage_present": 0, "_attrs": []})
        grp["calls"] += 1
        grp["usage_present"] += 1 if a.get("usage_present") is True else 0
        grp["_attrs"].append(a)
        fr = a.get("finish_reason")
        finish["(null)" if fr is None else str(fr)] += 1
    by_model = []
    for key in sorted(models):
        g = models[key]
        g["tokens"], g["token_present"] = token_totals(g.pop("_attrs"))
        by_model.append(g)
    model_usage = {
        "events": len(model_attrs), "calls": len(model_attrs),
        "usage_present_true": usage_true, "usage_present_false": len(model_attrs) - usage_true,
        "tokens": tokens, "token_present": token_present, "by_model": by_model,
        "finish_reason": dict(sorted(finish.items())),
    }

    # ---- tool.io
    ok_true = ok_false = ok_missing = err_missing = 0
    err_counter: Counter = Counter()
    tools: dict[str, dict] = {}
    for a in tool_attrs:
        name = str(a.get("tool")) if a.get("tool") not in (None, "") else "(missing)"
        grp = tools.setdefault(name, {
            "tool": name, "calls": 0, "ok_true": 0, "ok_false": 0, "ok_missing": 0,
            "errors": 0, "error_codes": Counter(), "_dur": [],
        })
        grp["calls"] += 1
        ok = a.get("ok")
        if ok is True:
            ok_true += 1
            grp["ok_true"] += 1
        elif ok is False:
            ok_false += 1
            grp["ok_false"] += 1
        else:
            ok_missing += 1
            grp["ok_missing"] += 1
        ec = a.get("error_code")
        if ec in (None, ""):
            err_missing += 1
        else:
            err_counter[str(ec)] += 1
            grp["errors"] += 1
            grp["error_codes"][str(ec)] += 1
        if is_number(a.get("duration_ms")):
            grp["_dur"].append(float(a["duration_ms"]))
    by_tool = []
    for name in sorted(tools):
        g = tools[name]
        g["latency_ms"] = latency_summary(g.pop("_dur"))
        g["error_codes"] = top_counter(g["error_codes"], 5)
        by_tool.append(g)
    tool_io = {
        "events": len(tool_attrs), "ok_true": ok_true, "ok_false": ok_false, "ok_missing": ok_missing,
        "ok_rate": round(ok_true / (ok_true + ok_false), 4) if (ok_true + ok_false) else None,
        "error_code_present": sum(err_counter.values()), "error_code_null": err_missing,
        "error_code_top": top_counter(err_counter, 5), "by_tool": by_tool,
    }

    # ---- guardrail / handoff / skill.load
    by_decision: Counter = Counter()
    by_gname: Counter = Counter()
    by_gtool: Counter = Counter()
    for name, attrs in guardrail_evs:
        d = attrs.get("decision")
        by_decision["(missing)" if d in (None, "") else str(d)] += 1
        by_gname[name] += 1
        if attrs.get("tool") not in (None, ""):
            by_gtool[str(attrs["tool"])] += 1
    guardrail = {
        "events": len(guardrail_evs), "by_name": dict(sorted(by_gname.items())),
        "by_decision": dict(sorted(by_decision.items())),
        "deny": int(by_decision.get("deny", 0)), "allow": int(by_decision.get("allow", 0)),
        "deny_rate": round(by_decision.get("deny", 0) / len(guardrail_evs), 4) if guardrail_evs else None,
        "by_tool": dict(sorted(by_gtool.items())),
    }
    handoff = {"events": sum(handoff_names.values()), "by_name": dict(sorted(handoff_names.items()))}
    skill_load = {"events": sum(skill_names.values()), "by_name": dict(sorted(skill_names.items()))}

    # ---- traces / sessions
    traces_out = []
    for tid in sorted(trace_rows):
        tr = trace_rows[tid]
        first, last, span = _span(tr.pop("ts"))
        traces_out.append({
            "trace_id": tid, "events": tr["events"], "first_ts": first, "last_ts": last,
            "span_ms": span, "by_kind": dict(sorted(tr["by_kind"].items())),
        })
    sessions_out = []
    for sid in sorted(session_rows):
        sr = session_rows[sid]
        first, last, span = _span(sr.pop("ts"))
        sessions_out.append({
            "session_id": sid, "events": sr["events"], "traces": sorted(sr["traces"]),
            "first_ts": first, "last_ts": last, "span_ms": span,
        })

    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": now_iso(),
        "source": {
            "paths": [str(p) for p in paths], "lines_total": lines_total, "events": events,
            "blank_lines": blank, "invalid_json_lines": invalid, "missing_envelope": envelope_missing,
        },
        "event_counts": {"total": events, "by_kind": kind_counts, "by_kind_name": kind_name_list},
        "model_usage": model_usage,
        "tool_io": tool_io,
        "guardrail": guardrail,
        "handoff": handoff,
        "skill_load": skill_load,
        "latency_ms": {"all": latency_summary(lat_all), "by_kind": {k: latency_summary(v) for k, v in sorted(lat_kind.items())}},
        "traces": traces_out,
        "sessions": sessions_out,
        "missing_fields": cov.missing(),
    }


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="python -m terminus.metrics",
        description="Aggregate Terminus trace JSONL into observability metrics JSON (stdlib, read-only).",
    )
    ap.add_argument("trace", nargs="*", help="trace JSONL path(s); multiple paths are aggregated")
    ap.add_argument("--trace", dest="trace_opt", action="append", default=[], metavar="PATH")
    ap.add_argument("--out", metavar="PATH", help="write JSON here instead of stdout")
    ap.add_argument("--compact", action="store_true", help="compact JSON (no indentation)")
    ap.add_argument("--version", action="version", version=SCHEMA_VERSION)
    return ap


def main(argv: list[str] | None = None) -> int:
    ap = build_parser()
    ns = ap.parse_args(argv)
    raw_paths = list(ns.trace) + list(ns.trace_opt)
    if not raw_paths:
        ap.error("at least one trace JSONL path is required (positional or --trace)")
    paths = []
    for p in raw_paths:
        path = Path(p)
        if not path.is_file():
            print(f"error: no such trace file: {p}", file=sys.stderr)
            return 2
        paths.append(path)
    try:
        result = aggregate(paths)
    except OSError as exc:
        print(f"error: cannot read trace: {exc}", file=sys.stderr)
        return 2
    text = json.dumps(result, ensure_ascii=False, sort_keys=True, indent=None if ns.compact else 2)
    if ns.out:
        out = Path(ns.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text + "\n", encoding="utf-8")
        print(f"wrote {out} ({len(text)} chars)")
    else:
        print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
