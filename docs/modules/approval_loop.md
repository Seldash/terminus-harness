# `terminus/approval_loop.py` — original module docstring

```
Gate B ① 审批闭环：请求持久化 + TTL/尝试上限 + CLI/飞书 OTP 审批（stdlib only, fail-closed）。

- ApprovalStore：`<root>/<id>.json` 持久化（默认 `<TERMINUS_HOME>/logs/approvals`）。
- ApprovalRecord 字段：id / request / status(pending|approved|denied|expired) / approver_id /
  created_at / decided_at / expires_at / attempts / code_sha256(前 12 位，不存明文) / detail。
- OtpApprover：生成 6 位 OTP（secrets），通过 notify_fn 发出（如飞书文本），
  prompt_fn 读入用户输入；hmac.compare_digest 比对；最多 max_attempts 次；
  超时→expired；notify 失败→deny（不放开）；**明文 OTP 不落盘、不进 trace**。
- RecordingApprover：包装任意 approver（如 CliApprover），统一落审批记录。
- finalize(rec, store, status, approver_id, detail)：落 decided_at。
```
