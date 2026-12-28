"""Trace 脱敏与轮转（P1 安全/审计；core 外后处理，不改 trace.py）。

policy["trace"] = {"redact": true, "max_bytes": 5000000, "keep": 5}

- ``redact_text/redact_obj/redact_file``：把常见密钥形态替换为占位符
  （sk-…、ghp_…、AKIA…、Bearer …、cli_…），只动字符串值、不动结构。
- ``rotate_trace(path, max_bytes, keep)``：超过 max_bytes 时轮转 x.jsonl -> x.jsonl.1 …
  保留 keep 份（最老的丢弃）。
- ``apply_trace_policy(path, cfg)``：先脱敏、再轮转。
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

PATTERNS = [
    (re.compile(r"sk-[A-Za-z0-9_\-]{8,}"), "sk-[REDACTED]"),
    (re.compile(r"ghp_[A-Za-z0-9]{10,}"), "ghp_[REDACTED]"),
    (re.compile(r"AKIA[0-9A-Z]{16}"), "AKIA[REDACTED]"),
    (re.compile(r"(?i)bearer\s+[A-Za-z0-9._\-]{8,}"), "Bearer [REDACTED]"),
    (re.compile(r"cli_[a-z0-9]{10,}"), "cli_[REDACTED]"),
]


_PATTERNS = PATTERNS  # backward-compatible alias (single source for credentials.py)


def redact_text(s: str) -> str:
    out = str(s)
    for rx, rep in PATTERNS:
        out = rx.sub(rep, out)
    return out


def redact_obj(o):
    if isinstance(o, str):
        return redact_text(o)
    if isinstance(o, dict):
        return {k: redact_obj(v) for k, v in o.items()}
    if isinstance(o, list):
        return [redact_obj(v) for v in o]
    return o


def redact_file(path) -> int:
    """Rewrite JSONL in place with redacted values; returns count of lines changed."""
    p = Path(path)
    if not p.exists():
        return 0
    changed = 0
    out_lines = []
    for line in p.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            out_lines.append(redact_text(line))
            changed += 1
            continue
        new = redact_obj(obj)
        if new != obj:
            changed += 1
        out_lines.append(json.dumps(new, sort_keys=True, ensure_ascii=False))
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text("\n".join(out_lines) + "\n", encoding="utf-8")
    os.replace(tmp, p)
    return changed


def rotate_trace(path, max_bytes: int | None, keep: int = 5) -> bool:
    p = Path(path)
    if not p.exists() or max_bytes is None or p.stat().st_size <= int(max_bytes):
        return False
    keep = max(1, int(keep))
    for i in range(keep - 1, 0, -1):
        src = Path(f"{p}.{i}")
        dst = Path(f"{p}.{i + 1}")
        if src.exists():
            os.replace(src, dst)
    os.replace(p, Path(f"{p}.1"))
    return True


def apply_trace_policy(path, cfg: dict | None) -> int:
    """redact (if enabled) then rotate. Returns redacted line count."""
    cfg = cfg if isinstance(cfg, dict) else {}
    changed = 0
    if cfg.get("redact"):
        changed = redact_file(path)
    rotate_trace(path, cfg.get("max_bytes"), int(cfg.get("keep") or 5))
    return changed
