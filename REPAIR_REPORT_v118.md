# REPAIR_REPORT_v118.md — Kayock CodeRaven 1.1.8

Five repairs from the independent 1.1.7 review, each verified on the
production path and covered by new regression evidence.

## CR-E — rollback before backup exists (High, installation blocker)

Confirmed in the 1.1.7 script: the database-writer failure path invoked
`on_failure` (which restored) BEFORE the backup directory was created —
a restoration from a nonexistent backup. The 1.1.8 script replaces the
implicit flow with an explicit transaction state machine; `on_failure`
dispatches on the recorded state:
- preflight / service_shutdown / backup_completed / staging_qualification
  → NO restoration; previously active services restarted; actual failure
  reported; exit 1. The drill E1 fails writer shutdown before backup and
  proves the installation is unchanged and no restoration is attempted.
- installation_modification and later → full CR-F restoration.

## CR-F — rollback while database writers are active (High)

`restore_previous` is now a verified sequence: stop services/processes →
require a writer-inspection tool (fail closed if unavailable) → wait for
zero database writers (refuse restoration otherwise) → preserve the
failed installation (`<target>.failed-<stamp>`) when feasible → full
rsync restore → manifest-diff verification + venv smoke test → restart
only previously active units → verify restored VERSION and application
health. Any failed step prints MANUAL RECOVERY instructions and exits 2;
success is claimed only when every step verified. Drills G6 (writers +
multiple services), G4 (restoration failure), F1 (health failure after
startup) and G7/S1 (startup failure, successful upgrade) exercise it.

## CR-G — incomplete environment restoration (High)

- Isolated dependency staging: a throwaway venv installs requirements
  first; the working venv is modified only in the
  installation_modification state, after qualification passes. Drill G1
  proves a dependency failure leaves the working venv untouched.
- The rollback backup INCLUDES `.venv` (byte-verified via manifest plus a
  byte-count check) and `.git` is excluded from stale-file removal
  (drills S1/F1 verify both survive).
- Service definitions and per-unit active/inactive states are recorded
  before stopping; only previously active units are restarted. Drill G6
  uses a two-unit service-manager fixture (FIXTURE — real systemd
  qualification still required; see UPGRADE_ROLLBACK_QUALIFICATION.md).
- Unavailable writer-detection utilities are a FAILED precondition
  (drill G5: a PATH without fuser/lsof fails closed before anything is
  stopped).
- Every backup and restoration operation is verified (manifest diff of
  all non-cache files + venv byte count + venv smoke test).

## CR-H — mandatory request budget bypass (Medium–High)

Confirmed: the 1.1.7 gate's "line granularity floor — submitting as-is"
branch allowed an oversized request through. Repairs:
- `ContextBuilder._fragment_line`: character-fragment segmentation for
  extremely long lines — fragment k/n of line L covering chars [a, b),
  each fragment's estimate (proportional chars/4 + 60-token delivery
  overhead) within the budget, union reconstructing the line exactly.
- `assemble_group` delivers fragments with an explicit PARTIAL provenance
  header and fragment fields on `FileSlice`.
- The gate's floor branch now attempts fragment segmentation and only
  DEFERS (explicit reason, preserved pending in the durable work queue,
  never examined, never discarded) when even a minimal fragment cannot
  fit — the submit-as-is path is gone.
- A fail-closed CHOKE in `Agent.complete`/`Agent.complete_constrained`
  (orchestrator sets `agent.request_budget_tokens` from the calculated
  prefill budget; verifier agents from the model context minus output
  reservation) refuses every inference request over budget — covering
  structured-output retries (whose appended correction messages grow the
  request), investigation followups, refine calls and ALS paths. The
  refine path catches the refusal and skips with a recorded reason,
  keeping already-collected findings.
- Acceptance: `TestGateNeverSubmitsOversized` inspects ACTUAL provider-
  bound batches for a snapshot file containing one enormous line with
  retrieval enabled and proves every request estimate ≤ the calculated
  budget, fragment provenance is delivered, and coverage is complete;
  `TestRequestBudgetChoke` proves retries cannot bypass.

## CR-I — regression documentation (Low)

The 1.1.7 document's totals were arithmetically inconsistent and its
new-test count was wrong. 1.1.8 counts are machine-generated from junit
XML by `scripts/gen_regression_report.py` into
`regression_results_1_1_8.json`; REGRESSION_RESULTS_1_1_8.md is rendered
from that artifact (final suite: 862 collected,
852 passed, 0 failed, 0 errors,
10 skipped, 0 expected failures) —
see REGRESSION_RESULTS_1_1_8.md.

## New regression tests

`tests/test_v118_repairs.py` — 6 tests (fragment segmentation,
fragment delivery with provenance, choke refusals, retry budget guard,
production-path gate enforcement with an oversized single line, deferral
recoverability). The 1.1.7 module (5 tests) runs unchanged and passing —
previous repairs remain effective.
