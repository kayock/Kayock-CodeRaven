# Kayock CodeRaven 1.0.0 — Independent Full-Source Audit Report

**Audit date:** 2026-11-30
**Auditor:** Independent audit pass over the complete CodeRaven source tree
(61 Python modules, frontend JS/CSS/HTML, test suites), performed before
packaging. The audit used external deterministic tools plus manual review of
security-critical paths. CodeRaven's own audit engine was NOT the sole
evidence source (spec §20 requirement).

## 1. Methodology

| Track | Tooling | Scope |
|---|---|---|
| Lint / correctness | Ruff 0.17.6 (rules: E9, F, B, S, PLE, RUF with documented ignores) | `coderaven/`, `tests/` |
| Security scan | Bandit 1.9.4 (`-r coderaven/`) | all backend code |
| Dead code | Vulture 2.16 (min-confidence 90) | all backend code |
| Complexity | Radon 6.0.1 (cyclomatic) | all backend code |
| Functional | Project test suite (pytest): 105 tests | unit + integration + API |
| Manual review | Line-by-line review | security module, ingestion, sandbox, verifier, GitHub consent gates, frontend XSS surfaces |

## 2. Findings and repairs

The following defects were found and repaired during the audit. Each repair
was followed by a re-run of the affected tests and the full suite.

| # | Finding | Severity | Origin | Repair |
|---|---|---|---|---|
| 1 | `F821` undefined name `Optional` in `analyzers/native_tools.py` (latent NameError) | high | Ruff | import restored / `__all__` declared |
| 2 | `F821` undefined name `AuditEngine` in `core/jobs.py` type hint | medium | Ruff | `TYPE_CHECKING` import added |
| 3 | `TestRunner.persist()` referenced undefined `job_id` — test-run persistence would crash | high | Ruff F821 (introduced during refactor) | signature corrected; callers updated |
| 4 | `EventBus.publish(None, ...)` violated the `job_events` FK constraint (user adjudication events crashed the endpoint) | high | pytest | job-less events now broadcast without persistence |
| 5 | `run_job()` cleared `pause_requested`/`cancel_requested` at start — pre-set pauses were ignored | high | pytest | flags are only cleared by explicit resume/retry |
| 6 | Cancellation observed by the engine left the job in `running` status | medium | pytest | engine marks `cancelled` before propagating |
| 7 | pytest JUnit parser read `tests` attribute from the wrong XML node — test counts always 0 | high | pytest | parser aggregates all `testsuite` elements |
| 8 | Missing `import sys` in `testing/runners.py` (`sys.executable` in runner commands) | high | Ruff F821 | import added |
| 9 | `JobManager` asyncio primitives bound to a stale event loop crashed the pump task after restart | medium | pytest | queue/semaphore recreated in `start()`; pump cancelled in `shutdown()` |
| 10 | `_parse_unittest_summary` and engine stage handlers used sloppy dynamic imports / duplicated logic | low | manual | replaced with direct helpers |
| 11 | Dashboard had horizontal overflow at 390 px viewport (off-canvas drawer extended scroll width) | medium | browser check | drawer uses `transform`; `overflow-x: hidden` on mobile; explorer grid collapses |
| 12 | 7 dead parameters / redundant conditions (vulture 90 %+) | low | Vulture | all removed; callers updated |
| 13 | 379 style/correctness lint issues (unused imports, `Optional` style, import order) | low | Ruff | auto-fixed; project baseline now passes clean |

## 3. Security review (manual, per boundary)

- **Path containment** (`core/security.py`): traversal, drive letters, NUL
  bytes and symlink escapes rejected; used by ingestion, snapshot reads,
  file API, patch validation. Tested (17 security tests).
- **Archive safety**: zip-slip, symlink entries, device entries, entry-count
  and uncompressed-size ceilings enforced before extraction. Tested with
  malicious archives.
- **Git ingestion**: argument-list `git` invocation only (no shell), hooks
  disabled (`core.hooksPath=/dev/null`), credential prompts disabled,
  `file://` and `http://` rejected, shell metacharacters rejected in URLs.
- **SQL**: every user value is parameterized (`?`). Interpolated fragments
  are internal constants only (table/column names from fixed dictionaries).
  Bandit B608: **zero findings**. Ruff's S608 is suppressed at the project
  level after line-by-line review (ruff 0.17 cannot suppress S608 on
  multi-line f-strings) — justification recorded in `ruff.toml` and here.
- **Subprocess**: no `shell=True` anywhere. Analyzer and test execution use
  argument lists with scrubbed environments. Bandit reports 22 LOW findings
  (subprocess import/call + defensive `except-pass`) — reviewed and accepted:
  a code-auditing tool must execute analyzer/test processes; acceptance is
  documented here and in docs/SECURITY.md.
- **XSS (frontend)**: all dynamic content rendered through an HTML-escaping
  helper; regression test asserts `<script>` injection into a finding title
  is escaped in HTML reports; the live dashboard uses the same `esc()`
  helper for every interpolation.
- **Prompt injection**: repository content is wrapped in untrusted-data
  framing with delimiter neutralization (`<|` → `<\u200b|`); agents receive
  explicit instructions to treat file content as data and report injection
  attempts; a dedicated corpus case exercises this.
- **GitHub writes**: two-phase (preview → execute) with explicit
  `authorized=true` parameter AND a token from a user-configured env var.
  Unauthorized execution stores `declined` and sends nothing (tested).
- **Credential hygiene**: log/report redaction patterns (Bearer, sk-, gh_,
  xox, key=value) applied to every log record; keys are read only from
  env vars; a regression test covers the redactor.

## 4. Static-analysis results at audit time

- Ruff: **All checks passed** (project baseline in `ruff.toml`).
- Bandit: **22 findings, all LOW** (B404/B603/B607 subprocess usage inherent
  to analyzer execution; B110 defensive except-pass in logging redaction and
  agent teardown). Zero MEDIUM/HIGH.
- Vulture (90 %+ confidence): **0 findings**.
- Radon: worst cyclomatic complexity `D (28)` in `reports/common.py:
  assemble_report` — a pure data-assembly function guarded by many optional
  fields; accepted with rationale (fully covered by report tests).

## 5. Test results

```
104 passed, 1 skipped (platform-dependent unshare test) in ~15 s
```

Coverage areas: security boundaries (17 tests), ingestion/indexing/snapshots,
analyzer honesty (unavailable ≠ completed), provider protocol conformance
against local fixture servers (streaming, usage accounting, thinking-model
splitting, structured-output repair), full audit pipeline, pause/resume/
cancel/retry + startup recovery, coverage states, dedup, all six report
formats (incl. SARIF 2.1.0 shape and PDF magic bytes), API contract, sandbox
refusal and execution, qualification verdict table, benchmark corpus +
deterministic scoring, GitHub consent gates, knowledge invalidation, and
credential redaction.

## 6. What this audit does NOT establish

- Live inference against real Ollama/llama.cpp/LM Studio/OpenAI deployments
  was not available in the build environment; provider code is verified
  against protocol-conformant local fixture servers (clearly labeled as
  such). See Known Limitations in README.md.
- Tools not installed in the build environment (gitleaks, shellcheck,
  hadolint, osv-scanner, semgrep, eslint, tsc, pyright) are verified for
  honest "unavailable" reporting and correct invocation construction, not
  for full output parsing against every tool version.
- AI-agent analysis quality (recall/precision of model-driven findings) is
  benchmarked only when a model is configured (`ai_inference` track); the
  deterministic track was executed and reported (62.5 % analyzer recall on
  the seeded corpus, honest false-positive accounting).

## 7. Verdict

The application starts, ingests and indexes repositories, runs deterministic
analyzers with honest status reporting, executes audit jobs through all
eleven checkpointed stages, produces evidence-validated findings, tracks
inspection coverage separately per dimension, exports all six report
formats, and enforces its security boundaries as documented. The release is
**qualified with documented limitations** per the release-readiness table in
docs/USER_MANUAL.md.
