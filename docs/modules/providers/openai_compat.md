# `terminus/providers/openai_compat.py` — original module docstring

```
OpenAI-compatible chat provider adapter (core-external, stdlib only).

职责：把端点星内部 provider 接口（``complete(messages, tools) -> dict``）
适配到 OpenAI 兼容的 ``/chat/completions`` 端点（DeepSeek 等）。

凭据纪律（总纲 A3 / G-B1 同源）：
  * API key 只从环境变量读取（``TERMINUS_PROVIDER_API_KEY``，或 provider 对应
    的环境变量如 ``DEEPSEEK_API_KEY``），**不落盘、不进 trace、不进异常信息**；
  * 本模块的 ``__repr__`` 与错误文案都不输出 key；
  * base_url / model 可用 ``TERMINUS_PROVIDER_BASE_URL`` / ``TERMINUS_PROVIDER_MODEL`` 覆盖。

价格：可选 ``TERMINUS_PRICE_IN_PER_M`` / ``TERMINUS_PRICE_OUT_PER_M``（USD / 1M tokens）。
未设时 ``cost_usd`` 为 0.0 且 ``cost_known=False``（不编造价格）。
```
