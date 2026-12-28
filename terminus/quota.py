"""单用户日配额（P1 权限最小完备，core 外模块）。

policy["limits"] = {"daily_runs": 200, "daily_tokens": 500000}   # null / 缺省 = 不限
状态文件：``state_root()/state/quota.json``（按本地日期重置）：
    {"date": "YYYY-MM-DD", "runs": n, "tokens": t}

- ``validate_limits(policy)``：段合法（dict，键仅 daily_runs/daily_tokens，值为非负数或 null）
- ``precheck_quota(path, limits)``：再跑 1 次会超限 -> ``QuotaExceeded``（run.py 转 exit 4）
- ``record_run(path, tokens)``：runs += 1, tokens += total_tokens；返回新状态
"""

from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path

_LIMIT_KEYS = ("daily_runs", "daily_tokens")


class QuotaExceeded(Exception):
    def __init__(self, reason: str, code: str = "quota_exceeded"):
        super().__init__(reason)
        self.code = code
        self.reason = reason


def validate_limits(policy: dict) -> dict:
    raw = (policy or {}).get("limits")
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError("policy.limits must be an object")
    unknown = sorted(set(raw) - set(_LIMIT_KEYS))
    if unknown:
        raise ValueError(f"unknown limits keys: {unknown}; allowed: {list(_LIMIT_KEYS)}")
    out: dict = {}
    for k, v in raw.items():
        if v is None:
            out[k] = None
            continue
        if isinstance(v, bool) or not isinstance(v, (int, float)) or v < 0:
            raise ValueError(f"policy.limits.{k} must be a non-negative number or null")
        out[k] = int(v)
    return out


def today_str(now=None) -> str:
    return (now or datetime.now()).strftime("%Y-%m-%d")


def load_state(path, day: str | None = None) -> dict:
    p = Path(path)
    day = day or today_str()
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict) or data.get("date") != day:
        return {"date": day, "runs": 0, "tokens": 0}
    return {"date": day, "runs": int(data.get("runs") or 0), "tokens": int(data.get("tokens") or 0)}


def save_state(path, state: dict) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(state, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, p)


def precheck_quota(path, limits: dict, day: str | None = None) -> None:
    if not limits:
        return
    st = load_state(path, day)
    dr = limits.get("daily_runs")
    dt = limits.get("daily_tokens")
    if dr is not None and st["runs"] + 1 > int(dr):
        raise QuotaExceeded(f"daily_runs {dr} reached (runs={st['runs']}, date={st['date']})")
    if dt is not None and st["tokens"] >= int(dt):
        raise QuotaExceeded(f"daily_tokens {dt} reached (tokens={st['tokens']}, date={st['date']})")


def record_run(path, tokens: int = 0, day: str | None = None) -> dict:
    st = load_state(path, day)
    st["runs"] += 1
    st["tokens"] += int(tokens or 0)
    save_state(path, st)
    return st
