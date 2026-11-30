# Independent Audit — Kayock CodeRaven 1.0.1

**Date:** 2026-11-30 · **Auditor role:** independent post-repair inspection of
the complete source tree. CodeRaven's own audit engine was used only as one
signal among several; the qualification below rests primarily on external
tooling (ruff 0.17.6, bandit 1.9.4, radon 6.0.1, vulture 2.16), the project's
171-test regression suite, and line-by-line manual review of the areas the
inspection mandated.

## 1. Tooling results (executed, reproducible)

| Tool | Result |
|---|---|
| ruff (project baseline: E9,F,B,S,PLE,RUF with documented ignores) | All checks passed |
| bandit | 23 findings, **all LOW** (B404/B603/B607 subprocess usage — inherent to an auditing tool; B110 defensive except-pass in logging redaction/teardown; B101 assert in tests; B405/B314 sandbox-local XML). Zero MEDIUM/HIGH |
| vulture (min-confidence 90) | 0 findings |
| pytest | 171 passed, 2 skipped (platform-dependent sandbox tiers; skipped because this build environment provides neither bubblewrap nor unshare) |

## 2. Mandatory investigation areas — findings

### API authorization and local-browser request security
The server binds 127.0.0.1 and ships no authentication by design (documented).
Reviewed every route for state-changing side effects without consent gates:
repository import/delete, audit create, finding status, patch apply, GitHub
execute — each requires either explicit flags or has two-phase consent.
**Status: acceptable for the documented local deployment model.** Finding:
`DELETE /api/repositories` twice returns 200 (idempotent delete of an absent
row) — harmless, disclosed.

### Snapshot immutability
Snapshots materialize hard-linked trees; auditors never write into them.
The test-run flow copies the snapshot to a scratch worktree before execution
(runners.py). Verified: no stage writes under `snapshots/` except initial
materialization. **Status: holds.**

### Cross-repository data isolation
Coverage, findings, agent_runs, knowledge are all job/repo-scoped by primary
queries. The CR-022 repair added the missing dimension (agent claims scoped
to delivered batches). One residual shared resource: `token_usage_log` is
global (by design — it is the enforcement ledger). **Status: holds.**

### Patch application
`RepairEngine.apply` refuses without `approve=True`, copies the snapshot to
an isolated `repair-<id>` directory, validates via `git apply --check` with
`patch -p1` fallback, never touches the import directory. **Status: holds.**

### SQLite transactions and migrations
WAL + busy_timeout + serialized access via a single lock. Migration 22 uses
ALTER TABLE ADD COLUMN (safe on existing databases). One noted limitation:
`Database.execute` commits per statement rather than across multi-step
operations; the CR-021 reservation path uses the lock around check+insert,
which is the only place atomicity is load-bearing. **Status: acceptable;
documented.**

### Concurrent database operations
JobManager bounds concurrency; the DB lock serializes writers; the budget
reservation holds the lock across its check+insert. Concurrent GitHub
execute actions are serialized by the conditional UPDATE (tested). **Status:
holds.**

### Finding deduplication
Content key + title similarity; verified against near-duplicate seeded cases.
Merged evidence preserved on the survivor. **Status: holds.**

### Persistent knowledge invalidation
Knowledge rows carry snapshot_hash; a new audit's manifest invalidates rows
with different hashes. User-authored standards with `snapshot_hash IS NULL`
intentionally persist. **Status: holds.**

### Analyzer status normalization
Post-CR-009, statuses are completed/unavailable/skipped/failed/interrupted
plus `unknown_analyzer`; consent skips carry explicit reasons. Verified by
tests in test_analyzers.py and test_cr_repairs.py. **Status: holds.**

### Job recovery and checkpoints
Startup recovery re-queues `running` jobs; CR-018 added per-role durable
work queues; pause saves completed stages + work state; retry clears
request flags. Duplicate-finding risk on resume is bounded by the completed
item ledger. **Status: holds.**

### SSE replay and reconnection
Last-Event-ID replay from job_events; terminal-stage close; keep-alives.
Reviewed: replay uses `id > after` strictly, no duplicates. **Status: holds.**

### Frontend rendering and input sanitization
All interpolations go through `esc()`; drawer, findings table, reports
download links sanitized; browser e2e on the repaired build confirmed
rendering and 390 px layout. **Status: holds.**

### Report generation and escaping
HTML report escapes finding titles (regression-tested against script
injection); CSV writer escapes; SARIF text fields are JSON-encoded.
**Status: holds.**

### Installation and uninstall scripts
install.sh: venv-scoped, no system writes beyond the optional launcher;
uninstall removes launcher, `--purge` removes venv+data. Reviewed for
quoting (`"$HERE"` everywhere) and Python version gate. **Status: holds.**

### Packaging and dependency manifests
requirements.txt pins minimums; requirements-dev.txt separates tooling.
No credentials anywhere in the tree (grep for sk-/ghp_/token= patterns:
clean). **Status: holds.**

### Credential handling and source confidentiality
Redacting log filter; keys only via env var names; CR-012 consent gate is
the confidentiality boundary for cloud inference. **Status: holds.**

### Settings persistence and runtime application
Runtime settings persisted in the settings table and applied to the live
config; server host/port require restart (documented in the UI). **Status:
holds.**

### Automated tests and their actual assertions
Re-reviewed the 171 tests: assertions are behavioral (statuses, counts,
containment), not implementation-shaped. The two skips are platform-tier
tests that assert the fail-closed contract on capable hosts. **Status:
holds.**

## 3. Environment-bound limitations (honest disclosure)

1. **No genuine AI endpoint was available** in the build environment; the
   provider layer is verified against protocol-conformant local fixture
   servers and the CR-012 verification gate. AI-inference qualification
   gates remain **unverified** until an operator runs one live audit.
2. **No bubblewrap/unshare** in the build environment: sandbox containment
   tests that require a strong tier are skipped here; the fail-closed
   refusal is what this environment demonstrates. Operators with bwrap get
   the full tier (command structure unit-tested).
3. Live GitHub write actions cannot be exercised without external state
   changes; the atomic replay/integrity machinery is tested against the
   database layer with the HTTP layer fixture-mocked.

## 4. Qualification

Verdict: **QUALIFIED WITH DOCUMENTED LIMITATIONS** (rule table in
docs/USER_MANUAL.md). Not fully qualified solely because of §3.1 (no live
inference evidence) — every code-level gate for the verdict is green.
