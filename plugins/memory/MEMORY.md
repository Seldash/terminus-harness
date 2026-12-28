# MEMORY

- 沙箱占位：正式条目以本文件为准，由 terminus.memory.write 写入。
- 写入整批原子：全部 op 应用后超 2200 字符则整批拒绝，文件不动。
- 写前快照落在 plugins/memory/.history/。
- 预算满时在同一批里 remove/patch 腾位，不静默截断。
- 本文件与 USER.md 各自独立 2200 字符预算。
