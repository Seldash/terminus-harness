# `terminus/budget.py` — original module docstring

```
Run-level budget gate (总纲 D6 / L4 成本预算回路).

阈值只放在 policy.json 的 "budget" 段（单一参数面）：
    {"max_steps": 24, "max_tool_calls": 50, "max_cost_usd": 0.5, "max_total_tokens": 150000}

可选 ``max_total_tokens``（或环境变量 ``TERMINUS_MAX_TOTAL_TOKENS``，两者取更小值）：
provider 包装层在累计 ``usage.total_tokens`` 达到上限后，在下一次模型调用前抛
``BudgetExceeded`` 硬停（B-57）。最后一次已发出的调用仍可能让总量小幅超出上限。

位置约定：本模块在六个 core 原语之外（core 冻结），由 CLI（terminus/run.py）
装配层调用：运行前 precheck（拒绝计划超限的任务，零副作用）、运行后 postcheck
（按实际工具调用数与费用复核）。超限由 run.py 以退出码 4 返回。

判据（不得事后改）：
  * 阈值非法（非数字 / 负数 / 未知键）-> ValueError（装配层转成 policy error，exit 3）
  * precheck / postcheck 超限 -> BudgetExceeded（带 code="budget_exceeded"）
  * 无 budget 段 -> 不做预算限制（向后兼容既有任务）
```
