# REGRESSION_RESULTS_1_1_4.md

**Final qualification sweep: ONE single uninterrupted run of the complete
suite: 792 tests collected, 782 passed, 10 skipped, 0 failed, 0 error
(pytest exit 0).**

- Collection change vs 1.1.3 (756 → 792): +38 new tests in
  tests/test_cr132_138.py; +1 deterministic-containment test added to
  tests/test_cr124_131.py; −3 obsolete tests removed with the deleted
  evaluator-private patch engine (they tested the removed component;
  production-workflow equivalents live in TestCR135ProductionPatchWorkflow).
  All other 1.1.3 modules preserved; the 1.1.3 test-isolation repairs are
  intact (single-run order is green).
- 1.1.3-era comparison-path tests updated to the stricter authoritative
  semantics mandated by CR-133/137: arm-honest activation evidence with
  execution binding, honest execution-tier vocabulary
  (protocol_fixture/genuine on records), and tier assertions. These tests
  encoded the superseded existence-only/free-form-tier semantics and are
  documented in REPAIR_REPORT_v1140.md §"1.1.3-era records updated".

## Defect reproductions performed before repair

- **CR-132 (runtime, pristine 1.1.3)**: the exact four-trial scenario
  returned `completed_comparable` with qualified baseline mean 0.70 and
  improvement −0.15. After repair: the incompatible trial is rejected with
  the named config-drift reason, the qualified baseline mean is 0.40
  (accepted trials only), the status is `statistically_insufficient`,
  improvement None, and the contaminated 0.70 survives only as labelled
  diagnostic statistics.
- **CR-134/135 (source inspection)**: the evidence-disappearance logic and
  the `_apply_patch_text`/`str.replace(old, new, 1)` engine were present
  verbatim in 1.1.3; both are gone and the production workflow replaces
  them (negative source scans in TestCR134/TestCR135).
- **CR-138 (source inspection)**: the unbounded
  `SELECT ... FROM analyzer_runs ORDER BY id DESC LIMIT 200` query and the
  det-track registry-resolution block were present verbatim; both are
  replaced by run-bound, execution-derived evidence.

## Suite-hang defect found and fixed during qualification

- The CR-135 integration tests injected a protocol-fixture provider into
  the SESSION-scoped manager without cleanup. A later benchmark test
  (`test_platform.py::TestBenchmarks::test_ai_benchmark_requires_provider`)
  then saw a "usable provider" and executed real AI benchmark jobs
  against the dead fixture endpoint — the suite stalled in an asyncio
  wait (diagnosed with py-spy). Fixed with per-test cleanup; the exact
  hang sequence (CR-135 module → platform benchmarks) verified green.

## Static and security analysis

- ruff: **All checks passed** (corpus fixtures intentionally exempt —
  their content hashes are benchmark identity).
- bandit, production scope (coderaven/ + scripts/): **0 HIGH, 1 documented
  MEDIUM** (B310 fixed-scheme localhost health probe in
  package_readiness.py — unchanged from 1.1.3), 64 LOW. The new run-bound
  queries interpolate ONLY the placeholder count; every value is bound
  via `?` parameters (documented `# nosec B608` justifications, same
  policy as ruff.toml S608/S314). Whole-tree HIGH findings are third-party
  .venv internals only.

## Executed qualification checks (task list §12 mapping)

1. Complete Python regression suite — single uninterrupted run, 792/782/10/0/0.
2. Ruff static analysis — clean.
3. Bandit production security analysis — 0 HIGH.
4. Authoritative qualification tests — TestCR132/133/136/137 modules.
5. Within-group and cross-group comparison tests — TestCR132 +
   TestCR125 (updated) suites.
6. Capability activation evidence tests — TestCR133ActivationEvidence.
7. Specialized patch experiment tests — TestCR135/TestCR136 +
   TestCR128 (updated).
8. Actual isolated patch application tests — the CR-135 integration tests
   drive `RepairEngine.propose` → `RepairEngine.apply` (production
   disposable staging) on real repositories.
9. Behavioral repair qualification tests — TestCR134BehavioralOracles +
   the genuine-repair integration test.
10. Specialized incremental experiment tests — TestCR130 suite (updated).
11. Execution-tier provenance tests — TestCR137ExecutionTiers.
12. Containment isolation and historical-contamination tests —
    TestCR138ContainmentBinding (6 scenarios).
13. Benchmark interruption and resume tests — preserved suites
    (test_cr_repairs.py checkpoint/resume, CR-099/123 modules).
14. Browser regression tests — performed at packaging (extracted app,
    dashboard + Benchmarks & Ablations view, console errors).
15. Database migration and upgrade tests — preserved migration suites;
    no new migrations were required by 1.1.4.
16. Extracted-package startup and health checks — performed at packaging
    (package_readiness gate).
