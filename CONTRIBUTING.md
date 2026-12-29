# Contributing to Terminus Harness

Thanks for your interest. Terminus Harness is a small, stdlib-only research prototype,
and contributions are welcome as long as they keep the core thin, the defaults
fail-closed, and the test evidence reproducible.

By contributing you agree that your contribution is licensed under the Apache License
2.0 (see `LICENSE`).

## Before you start

- Open an issue before non-trivial work — especially changes to policy, guardrails,
  approvals, audit export, the plugin loader, or anything that changes exit codes.
- Keep changes small and focused. This project values explicit limits and honest
  evidence over feature count.
- Default behavior must not change unless the issue explicitly asks for it. New
  capabilities are opt-in behind explicit flags.

## Development environment

Requirements:

- Python **≥ 3.11** (CI runs 3.11 and 3.12)
- No runtime third-party dependencies (`dependencies = []`); `pytest` is the only test
  dependency

```bash
python -m venv .venv
. .venv/bin/activate
python -m pip install -e . pytest
python -m terminus.run --task tasks/t1_smoke.json --provider mock --channel file
# expect: run: exit=0 turns=8
```

Run the test suite:

```bash
PYTHONPATH=. python -m pytest tests -q
# expect: 471 passed, 1 skipped (as of 0.1.2)
```

The one skip is the real-`bwrap` sandbox smoke on hosts that cannot run `bwrap`. Do not
add skips for other reasons. Run a single test with
`PYTHONPATH=. python -m pytest tests/test_<name>.py -q`.

Sandbox tests (`exec` and `--sandbox-tools`) need `bubblewrap` (`bwrap`) and either root
or usable unprivileged user namespaces. Many laptops, containers and CI runners deny
user namespaces; the suite then uses shims or skips. If you change sandbox code, say in
your PR which environment you actually exercised it in, and state plainly what you could
not verify.

## Code style and constraints

- **Stdlib only.** Do not add runtime dependencies to `pyproject.toml` and do not import
  third-party packages from `terminus/`. (Tests may use `pytest`.)
- **Thin core.** The core is exactly six modules — `agent.py`, `guardrail.py`,
  `session.py`, `tool.py`, `trace.py`, `handoff.py` — capped at **1,200 lines total**.
  Core modules must not import `plugins` or `memory`. New features go in optional,
  opt-in modules; core stays a thin loop.
- **Size budget.** The whole implementation under `terminus/` has a soft budget of
  **7,950 lines** and a hard ceiling of **8,000 lines** (as of 0.1.2: 7,846 lines;
  core 1,012 lines). Prefer a new opt-in module over growing core. If a change cannot
  fit the soft budget, raise it in an issue before writing code.
- **Fail closed.** Missing or invalid policy, guardrail errors, unknown tools, approval
  failures and budget overruns must halt with a non-zero exit rather than proceed.
  Never add a silent fallback around a check.
- **Exit codes.** Startup/configuration/selector errors exit 2 before writing any
  artifact; policy/context violations exit 3. Keep this contract stable.
- **Secrets.** Credentials come only from `TERMINUS_*` environment variables or a 0600
  secrets file; never write them to traces, logs, reports, tests or fixtures. Trace
  output must stay redacted.
- **Style.** Match the surrounding code: Python 3.11+, 4-space indentation, type hints
  where practical, small functions, clear names. No formatter or linter is enforced in
  CI, so keep diffs minimal and readable rather than reformatting untouched code.
- **Tests.** Keep tests deterministic and offline: use the mock provider, temporary
  directories and small fixtures under `tasks/`. Cover the failure path as well as the
  happy path — for a new branch, add a test for each branch. Do not require a real
  provider or network access.
- **Docs.** If you change behavior, limits or exit codes, update `README.md` and
  `SECURITY.md` in the same PR.

## Submitting a pull request

1. Branch from `main`; keep each commit focused, with an imperative subject line
   (e.g. `Add metrics summary for traces`).
2. Run the smoke command and the full test suite; paste the exact pass/skip counts in
   the PR description.
3. In the PR description, cover: what changed and why; user-visible behavior; commands
   run and their results; known limits or follow-ups; docs updated.
4. Make sure no generated files are staged: no `__pycache__/`, `*.pyc`, `.pytest_cache/`,
   `.venv/`, `logs/`, `traces/`, `handoffs/`, `runs/` or `state/` (these are covered by
   `.gitignore`). Do not commit sample runs or approval records.
5. CI runs the suite on Python 3.11 and 3.12 for pushes and pull requests; it must be
   green before merge.
6. Expect review questions about scope and evidence. Changes that grow the core, add a
   dependency, or weaken a fail-closed check need an explicit justification.

## Security

- **Do not commit credentials.** No API keys, tokens, passwords, private URLs or
  internal hostnames in code, tests, fixtures, docs, commit messages or issues. Test
  only with obviously fake values.
- **Report vulnerabilities privately.** Use the hosting platform's private vulnerability
  reporting if available; otherwise open a minimal public issue asking for a private
  channel. Do not include exploit details, sensitive logs or secrets in a public issue.
- **External plugins are trusted code.** Without `--sandbox-tools`, plugins are imported
  and called in-process; the AST guard rejects core-module imports and symlinks but is
  not a security sandbox. With `--sandbox-tools`, only `kind=tool` plugins run in a
  fresh `bwrap` child — the read-only root still makes host files readable (same
  exposure as the `exec` tool), and there is no cgroup limit. Keep these limits
  documented in `SECURITY.md` when you touch the loader.

## Release process

Releases are cut by maintainers; contributors do not need to bump versions.

1. Land changes on `main` with green CI on Python 3.11 and 3.12.
2. Update `CHANGELOG.md` (Keep a Changelog format) and the README evidence snapshot
   (test counts, staged file count/size, CI status, caveats).
3. Bump the version in `pyproject.toml` and confirm the repository tree contains no
   caches, logs, traces, approval records or local state.
4. Run the full test suite and the mock smoke command from a clean environment.
5. Tag the release (annotated tag `vX.Y.Z`) and push `main` plus the tag; wait for CI to
   pass on both.
6. Create a GitHub Release from the tag. While the project is a research prototype,
   mark it as a pre-release, and include the evidence snapshot, known limitations and
   license. Verify the release page is readable without authentication.
7. Never store, print or paste credentials or tokens in release scripts, CI logs or
   release notes. Any release automation must read secrets from the environment only.

Current latest public release: **0.1.2** (see `CHANGELOG.md`).

## License

Apache License 2.0 — see `LICENSE`. Security policy: `SECURITY.md`.
