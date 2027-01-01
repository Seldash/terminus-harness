# obs_version（可观测性 schema v2 的 run.json 版本/预算块）

`terminus/obs_version.py`（core 外，只读汇总，B-58 落地的 obs/v2 P1-a/P1-b）。

## 字段

`run.json["version"]`（每次 run 开始时算一次，run 内冻结）：

| 键 | 含义 |
|---|---|
| `schema` | 固定 `obs/v2` |
| `runtime` | `terminus.__version__`（当前 `0.1.4`） |
| `policy_sha256` | 实际加载的 policy 文件字节 sha256（缺文件 → `null`，不编造） |
| `skills_sha256` | `--with-plugins` 时对 `skill_roots(root, role)` 现有根做 `source\0tree_sha` 排序串联哈希；未开插件 → `null` + `skills_reason="plugins disabled"`；无根 → `null` + `no skill roots` |
| `skills_reason` | 上者的原因串（正常为空串） |
| `model` | `{"provider": ..., "model": ...}`（`_provider_model` 的解析结果） |

`run.json["budget"]` 追加两个键（旧键 `tool_calls_used/cost_usd/exceeded` 不变）：

| 键 | 含义 |
|---|---|
| `max_total_tokens` | 生效 cap = `token_cap(policy)`（policy.budget.max_total_tokens 与 env `TERMINUS_MAX_TOTAL_TOKENS` 取小）；未设 → `null` |
| `hit` | TokenBudgetProvider 是否触发过硬停（沿 `provider.inner` 链最多 8 层找 `hard_stops`） |

守护事件（`kind=guardrail`）在 `trace_io.stamp_trace` 后处理时补 `attrs.rule_id`（映射表 `_RULE_BY_CODE`：`policy_*→policy.allow`、`credential_*→credential.gate`、`approval_*→approval.scope`、`no_guardrail→guardrail.required`、`guardrail_error→guardrail.error`、未知 → `guardrail.other`），不改 core `agent.py` 的 span 形状；`decision/code/reason` 由 core 原样保留。

## 约束

- 不新增 `trace.KINDS` / `EVENT_KEYS`，不改 core 6（1,012 行冻结）。
- 不落正文/凭据：version 块只有哈希、版本号与模型名。
- 不对旧 run.json / 旧 trace 回填。
- context_provider 的 `_token_cap` 已改公开名 `token_cap`（run.py 复用同一实现，避免两处口径漂移）。

## 测试

`tests/test_obs_v2.py`（6 例）：version 块形状 + policy sha + 冻结、budget 块 cap/hit（含 `.inner` 链）、run.json 旧键兼容、guardrail rule_id 与 seq/session_id 不被破坏、skills 根哈希三种状态、缺 policy 文件记 `null` 且不落正文。

## P2（未做）

criteria registry 哈希（判据文件清单 sha）、service events（deploy/start/stop）——需另拍行数。
