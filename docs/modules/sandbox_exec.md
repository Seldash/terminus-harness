# `terminus/sandbox_exec.py` — original module docstring

```
OS 隔离执行后端：bwrap 沙箱 + ``exec`` 工具（fail-closed，绝不降级裸跑）。

层次：
  * ``build_bwrap_argv`` -- 纯函数：workdir + argv -> bwrap 命令（只读根、无网络、
    独立 PID、绑定 workdir、新会话、随父退出）。
  * ``BwrapSandbox``    -- 进程边界：``shutil.which`` 找不到 bwrap / 启动失败 / 超时
    -> ``ok=False``，**不会**回退到裸 subprocess 执行；stdout/stderr 截到 max_output。
  * ``ExecTool``        -- BaseTool 子类（risk="exec"），只把 ``target`` 字符串按
    ``shlex.split`` 切词后交给沙箱，**不经 shell**。workdir 取 ``$TERMINUS_HOME``
    或当前目录（与 ``terminus.paths.state_root`` 同口径）。

本机若 user namespace 受限（bwrap 报 ``setting up uid map: Permission denied``），
沙箱起不来就是 ``ok=False``（fail-closed），而不是退回宿主直接执行。
```
