# REGRESSION_RESULTS_1_1_8.md

**Machine-generated.** Counts below are produced by
`scripts/gen_regression_report.py` from the pytest junit XML artifact
(`/tmp/junit118.xml`); the raw machine record is
`regression_results_1_1_8.json`. No counts in this document were entered
or reconciled by hand.

## Final qualification result (after ALL CR-E…CR-I repairs)

Command: `python -m pytest tests/ --tb=short -q --junitxml=/tmp/junit118.xml`

| Metric | Count |
|---|---|
| Collected tests | 862 |
| Passed | 852 |
| Failed | 0 |
| Errors | 0 |
| Skipped (environment-bound: bwrap/GPU/live-model) | 10 |
| Expected failures (xfail) | 0 |

Invariant: collected = passed + failed + errors + skipped
(852 + 0 + 0 + 10
= 862).

Static analysis: `ruff check coderaven/ tests/ scripts/` — see
REPAIR_REPORT_v118.md for the exact output line.

## New regression tests (this release)

`tests/test_v118_repairs.py` — 6 tests, all passing:
- TestFragmentSegmentation (2): fragment bounds/provenance/coverage;
  fragment delivery with PARTIAL provenance and exact reconstruction.
- TestRequestBudgetChoke (2): choke refuses oversized complete/constrained
  requests; structured-output retries cannot bypass the budget.
- TestGateNeverSubmitsOversized (2): production-path gate enforcement with
  an oversized single line + retrieval (acceptance); deferral preserves
  work for recovery.

## Historical results distinguished

- 1.1.7 document claimed 856/854/10 — arithmetically inconsistent
  (854 + 10 = 864 > 856) and six new tests claimed vs five present. This
  document and `regression_results_1_1_8.json` supersede it; the 1.1.7
  totals are retained as historical only, not as qualification evidence.
- Transient failures during the 1.1.8 repair cycle (two test-API
  mismatches in the NEW tests themselves: AppContext attribute name and
  LLMResponse signature) were fixed in the tests, not in production code;
  final run: 0 failures.
