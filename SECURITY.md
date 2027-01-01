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
- **Version block**: `run.json["version"]` carries only hashes, version numbers and model
  names (`policy_sha256`, skill-roots hash, `runtime`, `model`) — never prompts, args or
  credentials; guardrail `rule_id` is a code→rule mapping added to trace attrs after flush.
- **Memory audit**: memory-plugin writes append a hash-chained JSONL event to
  `logs/memory-audit.jsonl` (metadata only — never memory text); `verify_chain` detects
  tampering.
- **Sandboxed exec (optional)**: the `exec` tool is only exposed when `allow.exec` is
  configured and commands run under `bwrap` (no network, read-only root, writable
  workdir only). If `bwrap` is unavailable the tool fails closed; it never falls back to
  un-sandboxed execution.
- **External plugins (opt-in, `plugins_ext/`)**: loaded only with `--with-plugins`.
  Before import, all plugin `.py` files are AST-scanned to reject imports of core-6
  modules; symlinks are rejected; version rollback is refused; loads are audited in
  `logs/plugins-audit.jsonl`. **Without `--sandbox-tools` plugins run in-process and
  must be treated as trusted code** — the AST guard is not a security sandbox.
  `--sandbox-tools` runs `kind=tool` plugins in a fresh `bwrap` child per call
  (`--unshare-net`, `--unshare-pid`, `--die-with-parent`, read-only host root, state root
  writable at the same path, plugin dir read-only at `/plugin`, cleared env, 15s/64KB
  caps). If `bwrap` is missing or cannot create a user namespace, startup fails with
  exit 2 before any artifact is written; there is no in-process fallback. The read-only
  root still makes host files readable (same exposure as the `exec` tool).

## Known limitations

- The tool-level `net` gate does not cover outbound HTTP from the model provider
  (including external `provider` plugins selected via `--provider ext:<name>`).
- `exec` and `--sandbox-tools` sandboxing require `bwrap`; on hosts that restrict
  unprivileged user namespaces, `bwrap` may need privileges.
- External plugin sandboxing covers only `kind=tool`; `provider`, `channel`, `context`
  and `exporter` plugins run in-process.
- Plugin dirs are always imported in-process when loaded (including with
  `--sandbox-tools`): module top-level code runs with host privileges before any
  sandboxed call. Keep `plugins_ext/` / `TERMINUS_PLUGINS_PATH` pointed at trusted
  directories only; the AST guard is not a containment boundary.
- The sandbox output cap is checked after `subprocess.run` buffers stdout/stderr, and
  stderr is not size-capped; a misbehaving tool plugin can still cause host memory
  pressure through unbounded output.
- The token hard budget is checked before each provider call; a single in-flight call can
  still overshoot the cap by its own usage. It is a cost guard, not a hard real-time limit.
- No multi-tenant identity or rate limiting; single-user scope only.
- No telemetry is collected.
