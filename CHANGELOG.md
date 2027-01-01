# Changelog

All notable changes to Terminus Harness are recorded here.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).
While the project is a pre-1.0 research prototype, releases in the 0.1.x series are
published as GitHub pre-releases. Dates below are the release dates.

> **0.2.0 is the current latest public release.**

## [0.2.0] - 2027-01-01

First minor release after stages 0–3 of the internal long-term plan passed — pre-release.
Tag `v0.2.0`. Content equals 0.1.5 (see below) plus the stage evidence recorded in the
public README snapshot.

**Release evidence:** staged tree `499 passed, 1 skipped` (full repository `525 passed,
1 skipped`); CI green on Python 3.11 and 3.12. Implementation 7,905 lines, core 1,012.

### Stage evidence (internal, summarised)

- Fixed 5-task scenario (L3, file+pattern checks), 3 repeats on a real provider:
  15/15 passed after one task was redesigned to be checkable with the built-in tools
  (byte/line metadata instead of sha256).
- Deployed re-check on the installed CLI (`/opt/terminus/venv`): 5/5 passed, 30,954
  tokens, guardrail denials 0; run.json carries the `obs/v2` version block.
- Audit loop: audit pack build → verify ok; prune keeps raw traces 90 d and daily
  ledgers 400 d; credential-rotation script drill (backup 0600, read-back, rollback).
- Backup: daily systemd timer archives the state root to an encrypted remote
  (snapshot 13,891 B), plus a best-effort daily ledger line per run.

### Unchanged vs 0.1.5

- No new modules beyond 0.1.5; the `obs/v2` P1 fields, budget observability,
  guardrail `rule_id` and version constant are as described in the 0.1.5 entry.

## [0.1.5] - 2027-01-01

Observability schema v2 (P1, additive) — pre-release. Tag `v0.1.5`.

**Release evidence:** staged tree `499 passed, 1 skipped` (full repository `525 passed,
1 skipped`); CI green on Python 3.11 and 3.12. Implementation 7,905 lines, core 1,012.

### Added

- **Run version block (`run.json["version"]`, schema `obs/v2`)**: computed once per run and
  frozen for that run — `runtime`, `policy_sha256` (sha256 of the loaded policy file),
  `skills_sha256` (hash over existing skill roots when `--with-plugins` is used, else
  `null` with `skills_reason`), and `model {provider, model}`. Hashes only — no bodies or
  credentials.
- **Budget observability**: `run.json["budget"]` gains `max_total_tokens` (effective cap =
  `min(policy.budget.max_total_tokens, TERMINUS_MAX_TOTAL_TOKENS)`) and `hit` (whether the
  hard token stop fired); the existing keys are unchanged.
- **Guardrail `rule_id`**: `stamp_trace` adds `attrs.rule_id` to `guardrail` events
  (`policy.allow`, `credential.gate`, `approval.scope`, `guardrail.required`,
  `guardrail.error`, …) without changing core-6, `trace.KINDS` or `EVENT_KEYS`.

### Changed

- `__version__` (0.1.5) is the runtime version reported in the version block.
- `terminus.context_provider.token_cap` is public (was `_token_cap`); `run.py` reuses it
  for the budget block.

### Tests

- `tests/test_obs_v2.py` (6 cases): version block shape/policy sha/frozen, budget block
  cap+hit, backward-compatible `run.json` keys, guardrail `rule_id` stamping, skill-root
  hashing, no bodies in the version block.

## [0.1.4] - 2026-12-31

Packaging fix (pre-release). Tag `v0.1.4`.

**Release evidence:** staged tree `493 passed, 1 skipped` (full repository `519 passed,
1 skipped`); CI green on Python 3.11 and 3.12. Implementation 7,837 lines, core 1,012.

### Changed

- **The dev-only benchmark harness no longer ships in distributions.** `terminus/bench.py`
  (which references a local comparison CLI) is excluded at build time: a `setup.py` build
  hook (`build_py`) drops `terminus.bench`, and `MANIFEST.in` excludes
  `terminus/bench.py` from the sdist. Verified on 0.1.4: the wheel contains 53 files and
  no `bench`, the installed wheel passes the mock smoke (`exit=0 turns=8`), and the sdist
  contains no `bench`. The module stays in the repository for tests and acceptance
  checks (2.3/2.6).
- Positioning wording: this project is a **governed execution base** (thin harness plus
  an auditable governance layer); it is not a general-purpose coding agent.

## [0.1.3] - 2026-12-30

Feature + hardening release (pre-release). Tag `v0.1.3`.

**Release evidence:** staged tree `493 passed, 1 skipped` (full repository `519 passed,
1 skipped`); CI green on Python 3.11 and 3.12. Implementation 7,837 lines, core 1,012.

### Added

- `python -m terminus.hetero_review`: independent heterogeneous review of a code/evidence
  artifact by a second provider (strict `hetero-review/v1` JSON report; records provider/model,
  prompt & subject sha256, usage; optional `--primary` verdict comparison; malformed reviews
  fail closed). Offline use is optional; the default reviewer is `qwen`.
- Hard cumulative token budget (B-57): optional `policy.budget.max_total_tokens` or
  `TERMINUS_MAX_TOTAL_TOKENS`; the provider wrapper raises `BudgetExceeded` before the next
  model call once cumulative `usage.total_tokens` reaches the cap (last in-flight call may
  still overshoot slightly). Invalid values are a policy error.

### Changed

- `terminus/agent.py`: `MAX_STEPS` is now 24 (was 8). `policy.budget.max_steps` is honoured
  up to 24 instead of being silently clamped to 8; regression tests added.
- Module docstrings trimmed to one-line summaries with links under `docs/modules/`
  (V1.6 soft cap 7,950 lines; implementation 7,837, core unchanged at 1,012).
- Independent Qwen review fixes: `context` `keep_recent_tools=0` trimming bug and
  trailing-tool orphan edge; plugin `entry` path containment, `sys.modules` registration,
  `ensure_ascii`; external-plugin env path resolution, AST core-import guard forms,
  non-UTF-8 handling, NaN/Inf timeout rejection, symlink dir rejection, audit write errors;
  sandbox workdir/plugin_dir validation and payload fail-closed placement; runtime
  `select_plugin` meta-dict support and multi-tool message validation.
- README/SECURITY updated with current evidence snapshot and known limitations.
- Internal M1 medium-scale coding-pilot fixtures and reports are not part of the distributed
  package (and no coding-capability claim is made).

## [0.1.2] - 2026-12-30

Hotfix for the opt-in `--sandbox-tools` plugin sandbox under real `bwrap`.
Tag `v0.1.2` (`e20cc2f`), published as a pre-release.

**Release evidence:** `471 passed, 1 skipped`; staged tree 116 files / 1,132,512 bytes;
CI green on Python 3.11 and 3.12.

### Added

- Test coverage for the `/tmp` mount decision (both branches), bringing the suite from
  470 to 471 passing tests (the one skip is the real-`bwrap` smoke on hosts that cannot
  run `bwrap`).
- Documented real-`bwrap` plugin-sandbox verification (Ubuntu 24.04, root): writing
  inside the state root works; writing to `/etc` fails with `Errno 30` (read-only);
  network is unreachable (`Errno 101`); the environment is cleared to
  `HOME/LC_CTYPE/PATH/PWD/TERMINUS_SANDBOX`; the plugin directory is remounted
  read-only at its own path. On a non-root host without user namespaces, startup exits 2
  (fail-closed) and writes no artifacts.
- Documented opt-in `--with-plugins` A/B result (`suite_v1`, deepseek-flash,
  pre-registered, single run): off 5/10 passed (60,501 tokens) vs on 10/10 passed
  (25,947 tokens); 86,448 of the 300,000-token cap used. Descriptive only — L2 tasks
  are skill-targeted, so this is not a general performance claim.

### Changed

- README evidence snapshot updated to 0.1.2 (test count, plugin-sandbox smoke, A/B note);
  version bumped in `pyproject.toml`.

### Fixed

- **Plugin sandbox mount (bug A):** the plugin directory is now remounted read-only at
  its own path (`--ro-bind <plugin_dir> <plugin_dir>`) instead of `/plugin`. Under a
  read-only host root, `bwrap` could not create `/plugin`
  (`bwrap: Can't mkdir /plugin: Read-only file system`); the runner now receives the
  host absolute path, and tests assert there is no `/plugin` mount.
- **`/tmp` shadowing (bug B):** `--tmpfs /tmp` is omitted when the workdir, plugin
  directory or runner path lives under `/tmp`, so the state root and runner are no
  longer hidden from the sandboxed process.

### Security

- `--sandbox-tools` remains fail-closed: a missing or unusable `bwrap` makes startup
  exit 2 before any artifact is written, with no in-process fallback.
- No change to the trust boundary: only `kind=tool` plugins are sandboxed; the
  read-only root still exposes host files read-only (same as the `exec` tool).

### Caveats

- The sandbox has no cgroup CPU/memory limits; caps are 15s per call and 64KB output.
- A sandboxed plugin runs in a fresh one-shot child per call, so module-level state does
  not persist between calls (persist state under the state root instead).
- `provider`, `channel`, `context` and `exporter` plugins still run in-process and must
  be treated as trusted code.
- The A/B result is a single pre-registered run on skill-targeted tasks; treat it as
  descriptive evidence, not a benchmark.
- Hosts that deny unprivileged user namespaces cannot run `--sandbox-tools` without
  privileges.

## [0.1.1] - 2026-12-30

Feature release: opt-in external plugins, shared library/memory scopes, memory audit and
metrics. Tag `v0.1.1` (`35b7c04`), published as a pre-release. Default behavior is
unchanged — every new capability is opt-in.

**Release evidence:** `470 passed, 1 skipped`; staged tree 116 files / 1,131,237 bytes;
CI green on Python 3.11 and 3.12; published source tree verified free of generated
artifacts.

### Added

- **External plugin host (opt-in, `--with-plugins`):** loads `plugins_ext/` manifests
  (`name`, `kind`, `version`, `api_version: "1"`, `entry`; optional `timeout_s`);
  rejects core-6 imports via an AST scan, rejects symlinks, refuses version rollback,
  and appends an audit record to `logs/plugins-audit.jsonl`. Supported kinds: `skill`,
  `memory`, `provider`, `channel`, `context`, `tool`, `exporter`.
- **Explicit plugin selectors:** `--provider ext:<name>` and `--channel ext:<name>`
  (default `mock`/`file` unchanged; external providers never join the default provider
  list); `--context-plugin <name>` appends a pure `transform(messages, policy)` after
  the built-in context trim, with role/tool-pairing validation (violations exit 3);
  `--with-exporters a,b` runs best-effort `export(run_json, trace_path)` and records
  failures in `run.json["plugins"]["exporter_errors"]` without changing the exit code.
- **`--sandbox-tools`:** runs `kind=tool` plugins per call in a fresh `bwrap` child
  (`--unshare-net`, `--unshare-pid`, `--die-with-parent`, read-only host root, state
  root writable at the same path, plugin directory read-only, cleared environment,
  15s / 64KB caps). Fail-closed: no probe pass means exit 2 before artifacts; there is
  no in-process fallback.
- **Shared library and memory audit:** `--role` driven by policy `identity.roles`;
  shared skills/memory are read-only with `all` / `roles:a,b` / `private:<role>`
  scopes; memory writes append a hash-chained audit line to
  `logs/memory-audit.jsonl` (metadata only, never memory text); the shared-memory
  publish API rejects duplicate IDs and over-cap records.
- **Observability:** `python -m terminus.metrics traces/<trace>.jsonl` emits a
  `metrics/v1` JSON summary (model/tool/guardrail event counts, usage presence,
  handoff count).

### Changed

- Public README and SECURITY documents updated for 0.1.1: new evidence snapshot, opt-in
  quick-start examples, and explicit limitations (plugins are trusted code by default;
  sandboxing covers only `kind=tool`; read-only root remains readable; provider egress
  is not covered by the tool-level `net` gate).
- Release packaging: added `.gitignore` for caches, virtualenvs, logs, traces, handoffs,
  runs and state; the published tree contains 116 files and no generated pytest
  artifacts.
- Version bumped to 0.1.1.

### Fixed

- No runtime bug fixes in this release. (Two `--sandbox-tools` mount bugs found under
  real `bwrap` are fixed in 0.1.2.)

### Security

- External plugins are **trusted code** unless `--sandbox-tools` is used: the AST guard
  and symlink checks are not a security sandbox, and in-process plugins can do anything
  the harness process can.
- `--sandbox-tools` fails closed: `bwrap` absence or a failed user-namespace probe
  exits 2 before any artifact is written.
- Loads, rejections and version changes are audited in `logs/plugins-audit.jsonl`;
  memory writes are hash-chained in `logs/memory-audit.jsonl` (metadata only).

### Caveats

- **Known issue in 0.1.1:** `--sandbox-tools` fails under real `bwrap` because of two
  mount bugs (plugin-dir mount and `/tmp` shadowing). **Use 0.1.2 if you need sandboxed
  tools.** The 0.1.1 CI suite exercised the sandbox with shims on hosts that cannot run
  real `bwrap`.
- External providers selected with `--provider ext:<name>` do not retry or stream, report
  unknown cost (`cost_usd=0`), and only count tokens against quotas.
- Only `kind=tool` plugins are sandboxed; `provider`, `channel`, `context` and `exporter`
  plugins run in-process.
- Sandboxed tool calls do not persist module-level plugin state between calls.
- The provider HTTP path (including external providers) is outbound and not covered by
  the tool-level `net` gate.

## [0.1.0] - 2026-12-30

First public release. Tag `v0.1.0` (`5e8adec`), published as a pre-release
(research prototype), Apache-2.0.

**Release evidence:** `401 passed, 1 skipped`; staged tree 95 files / 995,088 bytes; CI
green on Python 3.11 and 3.12.

### Added

- Core harness around a single policy file (`terminus/policy.json`, or
  `POLICY=/path/to/policy.json`): deny-by-default allowlists for `write` / `net` /
  `deliver` / `exec`, budgets, context trimming, approval scopes and trace retention.
- Fail-closed guardrails: anything not explicitly allowed halts; denials and halts are
  recorded as trace events.
- Budgets and quotas: max steps, max tool calls, max cost, daily run/token limits.
- Append-only JSONL traces with redaction and rotation (`traces/`, `logs/m1/run.json`).
- Approval closed loop: `approval.scopes` plus `approver` (`cli` | `deny` |
  `feishu_otp`); decisions persisted under `logs/approvals/apr-*.json` (OTP plaintext
  is never stored).
- Audit export: `python -m terminus.audit_export build|verify|prune` — manifest,
  per-file sha256s, hash chain, optional HMAC-SHA256 seal, retention policy
  (R0 90d / R1 400d / R2 permanent).
- Optional sandboxed `exec` tool under `bwrap` (`--unshare-net`, `--unshare-pid`,
  read-only root, one writable workdir); exposed only when `allow.exec` is non-empty;
  fails closed when `bwrap` is unavailable.
- `terminus` console entry point, mock provider, file channel, OpenAI-compatible provider
  and channel adapters, deterministic fixtures under `tasks/`, and a pytest suite.

### Security

- Credentials come only from environment variables or a 0600 secrets file (`TERMINUS_`
  prefix) and are never written to traces, logs or reports.
- Tool paths resolve inside the state root; writes are restricted by the policy `write`
  allowlist.
- Audit export detects tampered evidence files or manifests; HMAC-SHA256 verifies with
  the right key and fails with a wrong key.
- Sandboxed exec never falls back to un-sandboxed execution.

### Caveats

- Research prototype, not production hardened: no multi-tenant identity, no network
  tool, single-user model.
- Provider HTTP traffic is outbound and not covered by the tool-level `net` gate.
- `approver="feishu_otp"` needs `TERMINUS_FEISHU_APP_ID` / `_APP_SECRET` / `_CHAT_ID`
  (outbound message only); without them it fails closed.
- `prune` uses file mtimes and never deletes `packs/`; there is no locking against
  concurrent writers.
- `bwrap` is required for sandboxed exec; on hosts that restrict unprivileged user
  namespaces it may need privileges (the one skipped test is the real-`bwrap` smoke on
  such hosts).

[Unreleased]: https://github.com/Seldash/terminus-harness/compare/v0.1.2...main
[0.1.2]: https://github.com/Seldash/terminus-harness/compare/v0.1.1...v0.1.2
[0.1.1]: https://github.com/Seldash/terminus-harness/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/Seldash/terminus-harness/releases/tag/v0.1.0
