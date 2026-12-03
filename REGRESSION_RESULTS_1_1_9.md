# REGRESSION_RESULTS_1_1_9.md

**Machine-generated** from the pytest junit XML artifact
(`/tmp/junit119.xml`) by `scripts/gen_regression_report.py`; raw record:
`regression_results_1_1_9.json`. No counts entered by hand.

Command: `python -m pytest tests/ --tb=short -q --junitxml=/tmp/junit119.xml`

| Metric | Count |
|---|---|
| Collected tests | 872 |
| Passed | 862 |
| Failed | 0 |
| Errors | 0 |
| Skipped (environment-bound: bwrap/GPU/live-model) | 10 |
| Expected failures | 0 |

Invariant: 862 + 0 + 0 + 10
= 872 (collected 872).

## New production-path regression tests (this cycle)

`tests/test_v119_repairs.py` — 10 tests, one or more per repaired defect
(CA-Q1 crash/`no-evidence` check; CA-Q2 real in-run retry; CA-Q3 partial
marking and honest token accounting; CA-Q4 symbol snapping; CA-Q5 honest
read verdict + full-file search; CA-Q6 limitations reach the report; CA-Q7
gate respected in both states; CA-Q8 tier total + filtered pagination).
All previous repair modules (1.1.6–1.1.8) run unchanged in the same suite.

Static analysis: ruff clean; bandit high-severity clean; vulture
(min-confidence 90) findings reviewed, none actionable.
