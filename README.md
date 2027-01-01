# Terminus Harness

A thin, pluggable, evidence-oriented agent harness (stdlib only; Python ≥ 3.11).

Terminus wraps a model loop with **governed execution**: one policy file, fail-closed
guardrails, budgets/quotas, trace records, an approval closed loop, and an auditable
export format. It is a research-grade prototype — see **Status** below.

## 0.2.0 evidence snapshot

- **Stage 0–3 evidence (internal)**: a fixed 5-task L3 scenario passes 15/15 on a real
  provider (deepseek-flash) after one task was redesigned to use byte/line metadata
  (the built-in tools cannot compute hashes); the installed CLI re-check scores 5/5
  (30,954 tokens); audit pack build/verify passes; daily encrypted state backup and a
  best-effort daily ledger line are wired via systemd timers.
- **Observability schema `obs/v2` (P1)**: every `run.json` now carries a frozen `version`
  block (`runtime`, `policy_sha256`, `skills_sha256` or `null`+reason, `model {provider, model}`)
  and `budget.max_total_tokens` / `budget.hit`; guardrail trace events get a stable
  `rule_id` (`policy.allow`, `credential.gate`, `approval.scope`, …) stamped after flush.
  Hashes only — no prompts, args or credentials.
- **Tests**: `499 passed, 1 skipped` in the staged tree (`525 passed, 1 skipped` in the full
  repository; CI runs Python 3.11 and 3.12 on GitHub Actions). The one skip is the
  real-`bwrap` sandbox smoke when the host cannot run `bwrap`.
- **Distribution excludes the dev-only benchmark**: `terminus/bench.py` is omitted from the
  built wheel and sdist (`setup.py` build hook + `MANIFEST.in`); wheel = 53 files with no
  `bench`, installed-wheel mock smoke `exit=0 turns=8`. The module stays in the repository
  for the test suite.
- **Hard token budget (B-57)**: optional `policy.budget.max_total_tokens` or
  `TERMINUS_MAX_TOTAL_TOKENS`; the provider wrapper aborts before the next model call once
  cumulative `usage.total_tokens` reaches the cap (`BudgetExceeded`); the last in-flight
  call may still overshoot slightly.
- **Step budget**: `agent.MAX_STEPS = 24` (was 8); policy `budget.max_steps` is honoured
  up to 24; regression tests cover both the >8 path and the 24 ceiling.
- **Sandboxed exec (real `bwrap` smoke, Ubuntu 24.04 as root)**: `echo ok` works; writing
  outside the workdir fails (read-only root); writing inside the workdir works; network is
  unreachable (`Errno 101`).
- **Audit export**: `build` → `verify` ok; a tampered evidence file or manifest is
  detected; HMAC-SHA256 signing verifies with the right key and fails with a wrong key.
- **External plugins (opt-in)**: manifest-gated loader (`plugins_ext/`) with a core-6
  import guard, symlink rejection, version anti-rollback and an audit JSONL; optional
  adapters for `provider`, `channel`, `context`, `exporter` and `tool` plugins;
  `--sandbox-tools` runs `kind=tool` plugins per call inside `bwrap` (fail-closed).
- **Plugin sandbox (real `bwrap` smoke, Ubuntu 24.04 as root)**: with `--sandbox-tools`,
  writing inside the state root works; writing to `/etc` fails (`Errno 30`, read-only);
  network is unreachable (`Errno 101`); env is cleared to
  `HOME/LC_CTYPE/PATH/PWD/TERMINUS_SANDBOX`; the plugin dir is remounted read-only at
  its own path. On a non-root host without user namespaces startup exits 2 (fail-closed).
- **`--with-plugins` A/B (suite_v1, deepseek-flash, pre-registered, single run)**:
  off 5/10 passed (60,501 tokens) vs on 10/10 passed (25,947 tokens); total 86,448 of
  the 300,000-token cap. L2 tasks are skill-targeted, so this is descriptive only.
- **Shared library & memory audit**: `--role` (policy `identity.roles`); shared
  skills/memory are read-only with `all` / `roles:a,b` / `private:<role>` scopes;
  memory writes append a hash-chained audit line (`logs/memory-audit.jsonl`, metadata
  only), and the shared-memory publish API rejects duplicate IDs and over-cap records.
- **Observability**: `python -m terminus.metrics traces/<trace>.jsonl` emits a `metrics/v1`
  JSON summary (model/tool/guardrail event counts, usage presence, handoff count).
- **Independent heterogeneous review (opt-in)**: `python -m terminus.hetero_review --provider qwen
  --file <artifact> --out review.json [--primary prev.json]` asks a second provider to review
  code/evidence and validates a strict JSON verdict (`pass|fail|uncertain` + findings);
  reports record provider/model, prompt & subject sha256 and usage; malformed reviews fail closed.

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
- **External plugin host (opt-in)**: `--with-plugins` loads `plugins_ext/` manifests
  (`name`, `kind`, `version`, `api_version: "1"`, `entry`; optional `timeout_s`), rejects
  core-6 imports and symlinks, refuses version rollback and appends
  `logs/plugins-audit.jsonl`. Supported kinds: `skill`, `memory`, `provider`, `channel`,
  `context`, `tool`, `exporter`.
  - `--provider ext:<name>` / `--channel ext:<name>` — explicit selectors (default
    `mock`/`file` unchanged; external providers never join the default provider list).
  - `--context-plugin <name>` — pure `transform(messages, policy)`, stacked **after** the
    built-in context trim, with role/tool-pairing validation (violations exit 3).
  - `--with-exporters a,b` — best-effort `export(run_json, trace_path)`; errors are
    recorded in `run.json["plugins"]["exporter_errors"]` and never change the exit code.
  - Tools: `name`/`risk`/`call(args, ctx)`; `--sandbox-tools` runs each call in a fresh
    `bwrap` child (network/pid namespaces unshared, read-only root, state root writable at
    the same path, plugin dir read-only at `/plugin`, cleared env, 15s / 64KB caps,
    fail-closed — no in-process fallback). Requires a usable `bwrap` at startup.

## Quick start

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e .
python -m terminus.run --task tasks/t1_smoke.json --provider mock --channel file
# expect: run: exit=0 turns=8
```

Optional opt-ins:

```bash
python -m terminus.run --task tasks/t1_smoke.json --provider mock --channel file --with-plugins --role default
python -m terminus.run --task tasks/t1_smoke.json --provider mock --channel file --with-plugins --sandbox-tools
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

Metrics:

```bash
python -m terminus.metrics traces/<trace>.jsonl --compact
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
- **External plugins are trusted code.** Without `--sandbox-tools` they are imported and
  called in-process; the AST guard only blocks core-6 imports and symlinks — it is not a
  security sandbox. Point `plugins_ext/` at trusted directories only. `--sandbox-tools`
  runs `kind=tool` plugins per call under `bwrap`; it still exposes host files read-only
  (`--ro-bind / /`, same as the `exec` tool), does not persist module-level plugin state
  between calls, and requires `bwrap` plus unprivileged user namespaces (or root). Other
  plugin kinds are not sandboxed. Plugin loading/import always happens in-process (also
  with `--sandbox-tools`), so plugin top-level code runs with host privileges — point
  plugin dirs at trusted code only. The 64KB output cap is applied after the child exits
  (stderr uncapped), so a misbehaving plugin can still cause host memory pressure.
- `--with-exporters` is best-effort (errors recorded, exit code untouched); context
  plugin violations exit 3; unknown/misconfigured selectors exit 2 before creating
  artifacts.

## Documentation

- Module notes (original module docstrings): `docs/modules/`
- Changelog: `CHANGELOG.md`
- Contributing guide: `CONTRIBUTING.md`

## License

Apache License 2.0 — see `LICENSE`. Security notes: `SECURITY.md`.
