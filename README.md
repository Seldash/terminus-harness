# Terminus Harness

A thin, pluggable, evidence-oriented agent harness (stdlib only; Python ≥ 3.11).

Terminus wraps a model loop with **governed execution**: one policy file, fail-closed
guardrails, budgets/quotas, trace records, an approval closed loop, and an auditable
export format. It is a research-grade prototype — see **Status** below.

## 0.1.0 evidence snapshot

- **Tests**: `401 passed, 1 skipped` (Python 3.12 locally; CI runs 3.11 and 3.12 on GitHub
  Actions). The one skip is the real-`bwrap` sandbox smoke when the host cannot run `bwrap`.
- **Sandboxed exec (real `bwrap` smoke, Ubuntu 24.04 as root)**: `echo ok` works; writing
  outside the workdir fails (read-only root); writing inside the workdir works; network is
  unreachable (`Errno 101`).
- **Audit export**: `build` → `verify` ok; a tampered evidence file or manifest is
  detected; HMAC-SHA256 signing verifies with the right key and fails with a wrong key.

## Highlights

- **Single policy** (`terminus/policy.json`, or `POLICY=/path/to/policy.json`):
  deny-by-default allowlists for `write` / `net` / `deliver` / `exec`, budgets, context
  trimming, approval scopes, trace retention.
- **Fail-closed guardrails**: anything not explicitly allowed halts; denials/halts are
  recorded as trace events.
- **Budgets & quotas**: max steps, max tool calls, max cost, daily run/token limits.
- **Trace**: append-only JSONL with redaction and rotation (`traces/`, `logs/m1/run.json`).
- **Approval closed loop**: `approval.scopes` + `approver` (`cli` | `deny` | `feishu_otp`);
  decisions are persisted under `logs/approvals/apr-*.json` (OTP plaintext is never stored).
- **Audit export**: `python -m terminus.audit_export build|verify|prune` — manifest,
  file sha256s, hash chain, optional HMAC-SHA256 seal, retention policy (R0 90d / R1 400d /
  R2 permanent).
- **Sandboxed exec (optional)**: `exec` tool (risk `exec`) runs commands under `bwrap`
  with `--unshare-net`, `--unshare-pid`, read-only root and a single writable workdir.
  Only exposed when `allow.exec` is non-empty; fails closed if `bwrap` is unavailable.
  On hosts that restrict unprivileged user namespaces, `bwrap` may need privileges.

## Quick start

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e .
python -m terminus.run --task tasks/t1_smoke.json --provider mock --channel file
# expect: run: exit=0 turns=8
```

Real provider (OpenAI-compatible, e.g. DeepSeek): set `TERMINUS_PROVIDER_API_KEY`
(and optionally `TERMINUS_PROVIDER_MODEL`), then:

```bash
python -m terminus.run --task tasks/t1_real_smoke.json --provider deepseek --channel file
```

`POLICY=/path/to/policy.json` selects a policy file; state is written under the
current directory (`TERMINUS_HOME` overrides it).

Audit export:

```bash
python -m terminus.audit_export build --report <report.json> --out <pack_dir>
python -m terminus.audit_export verify --pack <pack_dir>
# optional: TERMINUS_AUDIT_HMAC_KEY=<secret> python -m terminus.audit_export build ...
```

## Tests

```bash
PYTHONPATH=. python -m pytest tests -q
```

(`tasks/` contains small deterministic fixtures; `terminus/bench.py` is a dev-only
evaluation helper.)

## Status & limitations

- **Research prototype, not production hardened.** No multi-tenant identity, no network
  tool, single-user model. Provider HTTP traffic is outbound and not covered by the
  tool-level `net` gate.
- `approver="feishu_otp"` needs `TERMINUS_FEISHU_APP_ID` / `_APP_SECRET` / `_CHAT_ID`
  (outbound message only); without them it fails closed.
- `prune` uses file mtimes and never deletes `packs/`; there is no locking against
  concurrent writers.

## License

Apache License 2.0 — see `LICENSE`. Security notes: `SECURITY.md`.
