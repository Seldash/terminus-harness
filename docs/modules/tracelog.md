# `terminus/tracelog.py` — original module docstring

```
Trace 脱敏与轮转（P1 安全/审计；core 外后处理，不改 trace.py）。

policy["trace"] = {"redact": true, "max_bytes": 5000000, "keep": 5}

- ``redact_text/redact_obj/redact_file``：把常见密钥形态替换为占位符
  （sk-…、ghp_…、AKIA…、Bearer …、cli_…），只动字符串值、不动结构。
- ``rotate_trace(path, max_bytes, keep)``：超过 max_bytes 时轮转 x.jsonl -> x.jsonl.1 …
  保留 keep 份（最老的丢弃）。
- ``apply_trace_policy(path, cfg)``：先脱敏、再轮转。
```
