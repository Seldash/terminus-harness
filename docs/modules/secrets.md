# `terminus/secrets.py` — original module docstring

```
Terminus 自己的 secret 文件加载（G1 隔离：不读取 hermes 的任何凭据）。

约定：
  * 路径：``TERMINUS_SECRETS_FILE``，默认 ``~/.config/terminus/secrets.env``；
  * 仅接受 ``TERMINUS_`` 前缀的键（其余键忽略，避免把 hermes 的 env 文件误当自己的）；
  * POSIX 权限必须是 0600（组/其他不可读写），否则 ``SecretFileError``；
  * 已存在于进程环境里的键**不被覆盖**（``setdefault``），显式 env 优先；
  * 只写进本次进程的 ``os.environ``，不落盘、不写 trace。
```
