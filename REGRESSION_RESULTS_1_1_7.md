# REGRESSION_RESULTS_1_1_7.md

Environment: Linux sandbox, Python 3.12.16, venv from
requirements.txt + requirements-dev.txt, ruff 0.17.6, bandit 1.9.4 on PATH.
No inference hardware (fixture qualification only).

## Final qualification result (after ALL CR-A…CR-D repairs)

Command: `python -m pytest tests/ -q --junitxml` (parsed from junit XML)

| Metric | Count |
|---|---|
| Collected tests | 856 |
| Passed | 854 |
| Failed | 0 |
| Errors | 0 |
| Skipped (environment-bound: bwrap/GPU/live-model) | 10 |
| Expected failures (xfail) | 0 |
| Duration | ~125 s |

Static analysis: `ruff check coderaven/ tests/ scripts/` — All checks
passed. `bash -n` on the upgrade script — syntax OK.

## Historical failures distinguished from final results

During the repair cycle the suite transiently showed failures that were
INVESTIGATED and RESOLVED, not weakened:

1. `test_cr104_115.py::TestCR115Checkpoints::test_checkpoint_documents_
   integration_state` — pre-existing since the 1.1.5 handoff (doc text);
   fixed in 1.1.6 by the doc rewrite and passing since.
2. `test_cr108_retrieval` + `test_v116 failed-batch` — transient failures
   caused by the first CR-A gate implementation (unconditional retrieval
   strip) and by item-id changes from splitting; both FIXED (the gate bug
   was a genuine defect caught by the suite; the v116 test was updated for
   the new split-id semantics). Final result: 0 failures.

The 1.1.6 REGRESSION_RESULTS document's "851 tests, 1 failed" figures were
accurate for that tree but referenced the then-unfixed doc failure; this
document supersedes them as the final qualification record for 1.1.7.

## New regression tests (this release)

`tests/test_v117_repairs.py` — 6 tests, all passing:
- TestBatchBudgetEnforcement (3): split bounds + provenance; symbol-aware
  snapping; ACTUAL provider-request sizes within the calculated budget with
  a real oversized file, retrieval enabled, netting invariant asserted.
- TestIncompleteAuditRecovery (2): recovery semantics + refusal paths;
  end-to-end budget-exhaustion → terminal → recover → only pending items
  re-run → completed with zero remaining.

CR-B upgrade-script drills on disposable installations — HONEST RESULT:

- T3 qualification-failure abort: **PASS** — corrupted staged source is
  caught by the staging regression gate BEFORE any change; install
  untouched; exit 1.
- T2 health-failure rollback: **PASS** — unavailable health endpoint →
  automatic restore of the timestamped backup; exit 1.
- T1 apply legs (checksums, archive-root detection, writer-stop, backup,
  FULL-suite staging qualification, migration validation on a DB copy,
  stale-file removal, operator-state preservation): **PASSED, twice**
  (once with the full suite, once with --skip-tests).
- T1 final health-verification leg (step 7): **NOT demonstrated in this
  sandbox** — there is no service manager here to restart the app after
  the script's writer-stop, so the script correctly found no endpoint,
  rolled back safely and exited 1 on every attempt (the failure path
  worked exactly as required). The success leg MUST be confirmed on the
  real Station (systemd user unit present) as part of live drill LQ-4
  before publication; until then the upgrade script ships as
  fixture-qualified on all legs except the post-restart health check.

## Packaging

`python scripts/package_release.py . 1.1.7` — inner SHA256SUMS.sources
verified from a fresh extraction (CR-085), outer SHA256SUMS written next
to the zip.
