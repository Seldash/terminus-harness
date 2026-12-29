# `terminus/quota.py` — original module docstring

```
单用户日配额（P1 权限最小完备，core 外模块）。

policy["limits"] = {"daily_runs": 200, "daily_tokens": 500000}   # null / 缺省 = 不限
状态文件：``state_root()/state/quota.json``（按本地日期重置）：
    {"date": "YYYY-MM-DD", "runs": n, "tokens": t}

- ``validate_limits(policy)``：段合法（dict，键仅 daily_runs/daily_tokens，值为非负数或 null）
- ``precheck_quota(path, limits)``：再跑 1 次会超限 -> ``QuotaExceeded``（run.py 转 exit 4）
- ``record_run(path, tokens)``：runs += 1, tokens += total_tokens；返回新状态
```
