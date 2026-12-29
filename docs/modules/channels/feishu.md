# `terminus/channels/feishu.py` — original module docstring

```
飞书通道（Terminus 自己的独立交互通道，初期以飞书为主）。

隔离纪律：
  * 凭据只读 ``TERMINUS_FEISHU_APP_ID`` / ``TERMINUS_FEISHU_APP_SECRET`` /
    ``TERMINUS_FEISHU_CHAT_ID``；**绝不读取 hermes 的 ``FEISHU_*``**（无 fallback）；
  * token 仅内存缓存（过期 ~7200s，预留 60s 余量），不落盘、不写 trace；
  * 通道是适配器层（core 外），不进五原语。

范围（C1 骨架）：仅 outbound（``send`` / ``write_artifact``）；inbound 事件与
chat↔Session 映射在 C2/C3。默认不联网——单测里 ``_post_json`` 被替换。
```
