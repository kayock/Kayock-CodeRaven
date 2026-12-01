# DEVELOPMENT_PROGRESS.md — Kayock CodeRaven 1.1.0

Working document: status of every phase of the intelligence upgrade from
v1.0.10. Updated at every checkpoint. Completion levels:
`planned / in-progress / implemented / tested / qualified` (qualified =
executed in a production-like environment; most live-model gates are
environment-bound and stay honestly pending — see LIVE_QUALIFICATION.md).

| Phase | Scope | Status | Evidence |
|---|---|---|---|
| 0 | Baseline retrieval + claim verification | **tested** | tag v1.0.10; suite re-run; claims checked in code |
| 1.1 | 1.1.0 phases 1-10 (CR-094…CR-103 + intelligence modules) | **delivered** | v1.1.0 archive; 181/181 checksums |
| 1.2 | 1.1.1 production integration (CR-104…CR-115) | **PRODUCTION-INTEGRATED** | tests/test_cr104_115.py integration suites; PRODUCTION_INTEGRATION_MATRIX.md |
| 1 | Benchmark integrity CR-094…CR-103 | **tested** | `benchmarks/scoring.py`, runner rewrite, corpus rebuild, fingerprints, dedup provenance, batch accounting; 47 adversarial tests in `tests/test_cr_repairs11.py` |
| 2 | Scientific benchmark & evaluation platform | in-progress | corpus versioning/hash landed with CR-100; expanded corpus + metrics module + adapters below |
| 3 | Small-model structured-output reliability | planned | |
| 4 | Finding precision + intelligent noise reduction | planned | fingerprint layer landed (CR-101); presentation layers below |
| 5 | Evidence-focused adversarial verification | planned | |
| 6 | Repository intelligence + cross-file reasoning | planned | |
| 7 | Adaptive agent orchestration | planned | |
| 8 | Patch-generation intelligence | planned | |
| 9 | Incremental review + dashboard + security review | planned | |
| 10 | Measurement-driven development (ablations) | planned | |
| 11 | Comprehensive regression qualification + independent audit | planned | |
| 12 | Genuine inference + live qualification gates | planned (environment-bound) | |
| 13 | Documentation + deliverables | planned | |
| 14 | Final verified ZIP packaging | planned | |

## Phase 1 detail (implemented + tested)

- `coderaven/benchmarks/scoring.py` (new): schemas, bipartite matching,
  union combined scoring, verification classification, analyzer accounting.
- `coderaven/benchmarks/runner.py`: scoring query fixed (CR-095), combined
  per-case scores (CR-094), verification semantics (CR-097), analyzer
  accounting (CR-098), durable case results + resume (CR-099).
- `coderaven/benchmarks/corpus.py`: per-case file sets; genuinely clean
  controls + difficult negative controls (CR-100); `corpus_version`,
  `corpus_hash`.
- `coderaven/audit/fingerprint.py` (new): stable finding fingerprints.
- `coderaven/audit/engine.py`: fingerprint persistence; dedup stage
  provenance + conservative layered merge (CR-102).
- `coderaven/agents/orchestrator.py`: fingerprint persistence for AI findings.
- `coderaven/agents/context.py`: `BatchSet`/`BatchAccounting` (CR-103).
- `coderaven/db/database.py`: migration 29 (benchmark_case_results,
  finding_merges, findings.finding_fingerprint).
- `tests/test_cr_repairs11.py`: 47 adversarial regression tests.

Regression policy: after every phase, the FULL suite must pass with zero
failures before the next phase starts (v1.0.10 behavior preserved except
where a confirmed defect was repaired).


## 2026-12-01 — 1.1.3 experimental integrity and final stabilization

- ONE authoritative experimental qualification system established
  (qualification.py A–F layers) and verified consumed by every comparison,
  trial, matrix, ablation, reporting, API and CLI path.
- CR-124…CR-131 repaired with integration-first regressions
  (tests/test_cr124_131.py; cross-consumer consistency matrix).
- 1.1.2 packaging defect found and fixed: corpus fixture sources restored
  and now verified during packaging.
- Test-isolation defect found by the single-uninterrupted-run sweep:
  tests that entered the app lifespan left the global context closed on
  shutdown, so later bare-TestClient API tests served from a stale
  connection. Fixed by driving the real lifespan in those tests
  (test_phase4_findings.py) — the actual production startup path.
- Lint baseline: ruff config exempts the intentionally-defective corpus
  fixtures from mutation-risk (their content hashes are benchmark
  identity); production code lints clean.
- Full single-uninterrupted regression over 28 modules: 0 failed /
  0 error; ruff clean; bandit production scope zero HIGH (whole-tree
  HIGH findings are all third-party .venv internals); clean-room archive
  verification.


## 2026-12-01 — 1.1.4 final experimental integrity repairs (CR-132…138)

- CR-132: complete normalized effective-configuration comparison in the
  authoritative validator (all nine supported switches + production
  defaults + both-record configuration keys); reproduced four-trial
  scenario now statistically_insufficient with the invalid trial rejected.
- CR-133: capability-specific activation contracts; experiments refuse
  unless the arms' OBSERVED execution evidence establishes the difference;
  evidence binding + unrelated-job rejection at trial level.
- CR-134: behavioral repair requires an executed before/after behavioral
  oracle via the production sandbox; disappearance logic removed;
  regressions detected by failure-count comparison.
- CR-135: evaluator-private patch engine deleted; evaluation exercises
  RepairEngine propose → authorized apply → oracle; ambiguous anchors
  refused by production validation; original repos never modified.
- CR-136: complete specialized measurement-contract records (manifest
  identity, experiment type, execution tier from records, binding,
  completion); tier honestly "unknown" without inference records.
- CR-137: honest execution-tier vocabulary; benchmark records derive the
  tier from execution records; unknown tiers never qualify or compare.
- CR-138: containment observations bound to the run's own jobs with
  per-analyzer bindings; deterministic track reports its actual
  in-process tier; unbounded historical query removed.
- Suite-hang defect found and fixed: a leaked fixture provider in the new
  integration tests made later benchmark tests execute real AI jobs
  against a dead endpoint; per-test cleanup restored.
- 1.1.3-era tests updated to the stricter authoritative semantics
  (arm-honest activation, honest tiers); obsolete patch-engine tests
  removed with the engine.
