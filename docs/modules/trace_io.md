# `terminus/trace_io.py` — original module docstring

```
Trace IO（core 外）：补 C3-P0 缺字段的事件与 stamp。

- ``TracingProvider``：包装 provider。每次 ``complete()`` 后追加
  ``kind="model", name="model.usage"`` 事件（call_seq / provider / model /
  finish_reason / usage_present / reasoning_chars + 3 个 token 键）。
- ``TracingTool``：包装工具。每次 ``call()`` 后追加 ``kind="tool", name="tool.io"``
  事件（call_seq / args_sha256 / args_len / output_sha256 / output_len / ok /
  error_code；``args_excerpt`` 仅当 ``record_args_excerpt`` 打开，先 redact_text 截 200 字）。
- ``stamp_trace(path, session_id)``：flush 之后、apply_trace_policy 之前，给每行
  事件的 ``attrs`` 补 ``seq``（1-based）与 ``session_id``；键序保持 sort_keys。

Red line: these events must NOT carry ``role`` / ``content`` / ``ts`` in attrs —
``Session.replay`` treats any event whose attrs have role+content as a turn witness.
```
