# Security Policy

Terminus Harness is a research-grade prototype. Security issues are taken seriously;
please report privately if the hosting platform offers private vulnerability reporting,
otherwise open a minimal issue asking for a private channel (do not include exploit
details or secrets in a public issue).

## Design commitments

- **Fail-closed**: missing/invalid policy, guardrail errors, unknown tools, approval
  failures and budget overruns halt execution instead of silently proceeding.
- **Secrets**: credentials come only from environment variables or a 0600 secrets file
  (prefix `TERMINUS_`). They are never written to traces, logs or reports.
- **Filesystem**: tools resolve paths inside the state root; writes are restricted by
  the policy `write` allowlist.
- **Approvals**: risky actions can require an approval (`approval.scopes`); decisions are
  recorded under `logs/approvals/` (OTP plaintext is not persisted).
- **Audit export**: `python -m terminus.audit_export` produces a manifest with file
  sha256s, a hash chain and an optional HMAC-SHA256 seal; `verify` detects tampering.
- **Sandboxed exec (optional)**: the `exec` tool is only exposed when `allow.exec` is
  configured and commands run under `bwrap` (no network, read-only root, writable
  workdir only). If `bwrap` is unavailable the tool fails closed; it never falls back to
  un-sandboxed execution.

## Known limitations

- The tool-level `net` gate does not cover outbound HTTP from the model provider.
- `exec` sandboxing requires `bwrap`; on hosts that restrict unprivileged user
  namespaces, `bwrap` may need privileges.
- No multi-tenant identity or rate limiting; single-user scope only.
- No telemetry is collected.
