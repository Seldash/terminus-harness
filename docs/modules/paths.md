# `terminus/paths.py` — original module docstring

```
状态目录解析（隔离产品状态；默认保持沙箱行为）。

规则：
  * ``TERMINUS_HOME`` 设了 -> 用它作为状态根（logs/、traces/、sessions/ 都其下）；
  * 未设 -> ``Path.cwd()``（**保持现有沙箱判据与测试的 cwd 语义**）；
  * 产品部署建议：``TERMINUS_HOME=~/.local/state/terminus``（或以 XDG_STATE_HOME 为基）。

这样产品模式与「沙箱判据模式」都不破坏：默认行为不变。
```
