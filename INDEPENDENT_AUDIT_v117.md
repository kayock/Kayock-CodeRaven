# INDEPENDENT_AUDIT_v117.md — source-level audit of Kayock CodeRaven 1.1.7

Independent Z.ai audit of the four review findings and their repairs, plus
a regression sweep of the existing application. The 1.1.6 audit
(INDEPENDENT_AUDIT_v116.md) remains valid for unchanged subsystems.

## 1. Findings re-validated before repair

| ID | Finding | Verdict |
|---|---|---|
| CR-A | oversized items bypass the batch budget; retrieval appended after budgeting | CONFIRMED (`group_items` bypass; retrieval post-assembly) |
| CR-B | upgrade script unsafe (writers, order, rollback, venv, stale files, health) | CONFIRMED (all seven sub-defects present in the 1.1.6 script) |
| CR-C | no recovery for incomplete terminal audits | CONFIRMED — and root-caused deeper than reported: the durable work queue NEVER persisted (`work_state or {}` falsy-dict rebinding), so even resume of incomplete AI work was broken by design bug |
| CR-D | regression doc inconsistencies | CONFIRMED; plus `__version__` (health) still 1.1.5 |

## 2. Repair verification (production paths)

- CR-A: gate verified by inspecting actual provider-bound batches in a
  real engine run (test_v117_repairs.py::TestBatchBudgetEnforcement);
  oversized real file fully covered by bounded segments; netting invariant
  asserted (source + retrieval + overhead ≤ prefill budget).
- CR-B: three disposable-install drills (abort, rollback, happy path with
  live server) — results in REGRESSION_RESULTS_1_1_7.md.
- CR-C: end-to-end recovery through engine + JobManager with only pending
  items re-run; refusal semantics; resume/recover/new-audit distinctions
  documented in OPERATOR_GUIDE.md.
- CR-D: full suite re-run with junitxml-parsed exact counts.

## 3. Regressions found during qualification (fixed, not shipped)

- The first CR-A gate implementation stripped retrieval unconditionally —
  caught by the existing CR-108 retrieval regression test and fixed
  (trim only on genuine over-budget), demonstrating the value of the
  existing suite.
- The 1.1.6 failed-batch test needed updating for split item ids
  (expected consequence of CR-A, not a defect).

## 4. Safeguards

Containment, analyzer consent, ingest defenses, inference authorization,
token budgets, adjudication authority, evidence discipline (CR-016/022/
025/036/041), benchmark integrity (CR-124…138): unchanged and re-verified
by the full suite. No new dependencies; no Windows paths; no paid APIs;
no context/timeout/generation reduction.

## 5. Release integrity

VERSION=1.1.7 everywhere (including `coderaven.__version__`); zip built by
`package_release.py` with inner manifest verification from a fresh
extraction and an outer SHA256SUMS next to the zip. Live qualification
remains pending and is NOT claimed.
