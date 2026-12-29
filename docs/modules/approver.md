# `terminus/approver.py` — original module docstring

```
ApproverPort（P1 权限最小完备）：人工审批通道 + B 类审批护栏。

- ``Approver``：``approve(request: dict) -> bool``；request 含 risk/tool/target/args/step。
- ``CliApprover``：交互 y/N（默认拒绝，EOF/Ctrl-C => False）；approver_id = "human:cli"。
- ``DenyApprover`` / ``CallbackApprover``：非交互 / 测试用。
- ``ApprovalGuardrail``：B 类 guardrail（cls="B", fail_mode="halt"），仅对
  ``policy["approval"]["scopes"]`` 里的风险域要求批准；批准 -> allow(code=approved)，
  拒绝/异常 -> halt(code=approval_denied / approval_error)。
- ``build_approval_guardrail(policy, approver=None)``：读 policy；scopes 空 -> None（不启用）。

凭据/记录：审批只产出 ``approver_id``（不写 key）；审批事件落在 trace 的 guardrail span 里。
```
