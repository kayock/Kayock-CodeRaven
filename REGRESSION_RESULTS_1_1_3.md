# REGRESSION_RESULTS_1_1_3.md

**Final qualification sweep: ONE single uninterrupted run of the complete
suite (not partitioned): 756 tests collected, 746 passed, 10 skipped,
0 failed, 0 error (pytest exit 0).**

- New CR-124…CR-131 suite (tests/test_cr124_131.py): every-trial
  qualification, four-trial mandatory regression (invalid 100% trial never
  yields a qualified +30), within/between-group boundaries, identical-arms
  refusal, matrix/compare_runs/compare_trials/ablation/API consistency,
  observed-containment scenarios, patch application semantics, contracts,
  production-import scan, retrieval normalization.
- 1.1.2-era suites updated to the authoritative qualification shapes
  (documented in REPAIR_REPORT_v1130.md).
- Test-isolation defect found and fixed during the single-run sweep:
  tests that entered the app lifespan (`with TestClient(app)`) leave the
  global context closed on shutdown, so later bare-TestClient API tests in
  tests/test_phase4_findings.py served from a stale closed connection.
  The three affected tests now drive the real lifespan — the actual
  production startup path — over the same env-configured database.
  Reproduced first as 3 failures in the single-run order (they passed in
  the partitioned order); verified fixed in the same order.
- Static: ruff — All checks passed. The lint config now explicitly exempts
  the intentionally-defective corpus fixtures (benchmarks/corpus*) from
  fixes; their content hashes are benchmark identity.
- Security: bandit — production scope (coderaven/ + scripts/) reports
  0 HIGH, 2 MEDIUM (B608 parameterized-query construction with internal
  identifiers only, matching the documented S608 review; B310 fixed-scheme
  localhost health probe), 61 LOW. Whole-tree HIGH findings originate
  exclusively in third-party .venv package internals, not project code.
- Clean-room packaging verification recorded in the release qualification
  report and CONTINUE-FROM-HERE.md.

## Single-run evidence

- Command: `.venv/bin/python -m pytest tests/ --tb=line -q
  -p no:cacheprovider` with the project venv on PATH.
- Collection check immediately before the run: `756 tests collected in
  0.53s`; per-file progress in the sweep log sums to 756 executed tests
  with 10 skip markers; `PYTEST_EXIT=0`.

## Module results (from the final single run)

- tests/test_cr124_131.py: ...............................                                          [100%]
- tests/test_cr116_123.py: .........................                                                [100%]
- tests/test_cr104_115.py: .........................................                                [100%]
- tests/test_cr_repairs.py: .s.......................................ss............................  [100%]
- tests/test_cr_repairs2.py: ..............................................ssss.......                [100%]
- tests/test_cr_repairs3.py: .......................ss............                                    [100%]
- tests/test_cr_repairs4.py: ..............................................                           [100%]
- tests/test_cr_repairs5.py: ......................................                                   [100%]
- tests/test_cr_repairs6.py: ........................................                                 [100%]
- tests/test_cr_repairs7.py: ......................................                                   [100%]
- tests/test_cr_repairs8.py: ...............................                                          [100%]
- tests/test_cr_repairs9.py: .............                                                            [100%]
- tests/test_cr_repairs10.py: ........................                                                 [100%]
- tests/test_cr_repairs11.py: ...............................................                          [100%]
- tests/test_phase2_benchmarks.py: ................................                                         [100%]
- tests/test_phase3_structured.py: ....................                                                     [100%]
- tests/test_phase4_findings.py: ....................                                                     [100%]
- tests/test_phase5_verification.py: .........                                                                [100%]
- tests/test_phase6_intelligence.py: .....................                                                    [100%]
- tests/test_phase7_8_profiles.py: ..........                                                               [100%]
- tests/test_platform.py: ..s..............                                                        [100%]
- tests/test_engine.py: ..........                                                               [100%]
- tests/test_api.py: .................                                                        [100%]
- tests/test_providers.py: .........                                                                [100%]
- tests/test_security.py: .................                                                        [100%]
- tests/test_reports.py: ........                                                                 [100%]
- tests/test_index.py: .........                                                                [100%]
- tests/test_analyzers.py: ..................                                                       [100%]

(28 test modules; conftest.py and cr_helpers.py are shared helpers.)

## Release qualification report (1.1.3)

| Gate | Result |
|---|---|
| Package readiness (outer checksum, clean extraction, SHA256SUMS.sources zero failures, VERSION/`__version__` consistency, startup + `/api/health` version match) | **PASS** (all five sub-checks) |
| Complete regression, single uninterrupted run (release tree) | 756 collected / 746 passed / 10 skipped / 0 failed / 0 error, pytest exit 0 |
| Static analysis (ruff, production + tests + scripts) | All checks passed (corpus fixtures intentionally exempt: their content hashes are benchmark identity) |
| Security analysis (bandit, production scope `coderaven/` + `scripts/`) | 0 HIGH; 2 documented MEDIUM (B608 parameterized-identifier query construction; B310 fixed-scheme localhost health probe); whole-tree HIGH findings are third-party `.venv` internals only |
| Browser e2e on the extracted archive (dashboard, Benchmarks & Ablations view, console errors) | PASS — dashboard and Benchmarks & Ablations view render with no console errors; brand version matches the running backend (v1.1.3); benchmark run row rendered from a production-interface seed; the ablation panel shows the HONEST pending state ("capability status is pending, never assumed measured") because the fixture-executor qualification run does not persist as a measurement |
| Corpus packaging (1.1.2 defect) | corpus fixtures present in the archive (verified per build); packaging fails if absent |
| Live-model intelligence gates | **pending** (no authorized endpoint in this environment) — honestly disclosed in LIVE_QUALIFICATION.md |

