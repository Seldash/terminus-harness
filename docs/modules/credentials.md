# `terminus/credentials.py` — original module docstring

```
B-20 / G3: 写前凭据门（B 类 guardrail，fail closed）。

- 正则表单一来源：直接复用 `tracelog.PATTERNS`（sk-/ghp_/AKIA/Bearer/cli_）。
- 占位豁免：文档示例（TEST/example/dummy/sample/placeholder/xxxx）、`[REDACTED]` 占位、
  `<...>` 模板、以及低熵占位串（尾段唯一字符数 ≤ 2，如 sk-00000000）不触发。
- deny 理由只给「形态标签」，不回显命中原文（避免把凭据写进 trace/日志）。
```
