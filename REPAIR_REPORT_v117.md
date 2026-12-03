# REPAIR_REPORT_v117.md — Kayock CodeRaven 1.1.7

Four repairs from the independent 1.1.6 review, traced through production
paths and covered by new regression tests (tests/test_v117_repairs.py).

## CR-A — adaptive batching budget enforcement (High)

1.1.6 calculated a throughput-aware per-batch budget but `group_items`
passed oversized items through as single budget-busting groups, and
retrieval was appended after budgeting. Repairs:
- `ContextBuilder.split_oversized_item` + `group_items(split_fn=...)`:
  oversized items split into bounded segments; symbol-aware splitter
  (`AgentOrchestrator._symbol_aware_split`) snaps segment ends to symbol
  boundaries (symbols table) when one falls in the last 40% of the window;
  line-proportional fallback. Segments keep path + total lines, are
  disjoint, gap-free, marked `complete=False` (CR-016 honesty), and their
  union covers the original range.
- Budget netting: source budget = prefill budget − fixed instruction/
  schema/task overhead (`batch_fixed_overhead_tokens`, 1200) − reserved
  retrieval budget (`retrieval_token_budget`, capped); disclosed per role
  in the batch-budget event.
- Pre-submission gate in `run_role`: actual request size
  (`Batch.estimated_tokens` = preamble + delivered source, now set
  honestly by `assemble_group`) vs the prefill budget. Retrieval trimmed
  only when source+retrieval exceeds budget (recorded in
  `stats.retrieval.budget_trimmed_batches` + event); source over budget →
  corrected-budget split, sub-groups pushed back on the work deque, all
  ranges preserved; no-progress (line-granularity floor) → submit with a
  `floor_limited` disclosure instead of looping forever.
- Tests: `TestBatchBudgetEnforcement` — split bounds/provenance; symbol
  snapping; and the acceptance test that inspects ACTUAL provider-bound
  batches (`captured` request estimates ≤ calculated budget) with a real
  oversized file registered in the test snapshot, retrieval enabled, and
  full-range coverage asserted.

## CR-B — transactional upgrade (High, installation blocker)

`scripts/upgrade_to_1_1_7.sh` replaces the 1.1.6 script. All twelve
review requirements implemented (see CHANGELOG). Verified on disposable
installations: T3 qualification-failure aborts BEFORE any change with a
Drilled on disposable installations: qualification-failure abort and
health-failure rollback PASS (the script rolls back and exits nonzero on
every induced failure); the apply legs (staging qualification with the
full suite, migration validation on a DB copy, stale-file removal,
operator-state preservation) PASSED twice. The final post-restart
health-verification leg could not be exercised in this sandbox (no
service manager to restart the app after the writer-stop) — the script
correctly detected that and rolled back each time; confirming that leg
on Station (systemd) is part of live drill LQ-4 and gates publication.

## CR-C — incomplete-audit recovery (Medium–High)

- Root cause (found during this repair): `run_roles` executed
  `work_state = work_state or {}`; the engine always passes an EMPTY
  dict on a fresh audit, which is falsy, so roles ran against a detached
  dict and CR-018's durable per-role work state never reached the
  checkpoint. Fixed with an identity-preserving guard.
- `JobManager.remaining_work_items(checkpoint)` counts unprocessed items
  (dict or string ids); `JobManager.recover(job_id)` re-queues terminal
  audits with remaining work, rewinding post-AI stages while keeping
  prepare/static_analysis/tests and the durable ai_work; refusal with an
  explanatory event when nothing remains.
- API: `POST /api/audits/{id}/recover`; audit detail exposes
  `remaining_work_items`; dashboard shows an "Incomplete audit" card with
  a "Recover remaining work" button and honest scope text; the 1.1.6
  "resume the audit" advice corrected.
- Tests: `TestIncompleteAuditRecovery` — unit semantics (requeue,
  stage rewind, refusal paths, resume≠recover) and the acceptance
  end-to-end: a REAL engine job exhausts `failed_inference_budget_sec`,
  reaches a terminal state with pending items, is recovered through
  `JobManager.recover()`, re-runs ONLY pending items (completed items
  preserved verbatim), and completes with zero remaining work.

## CR-D — regression reporting (Low)

Exact counts re-run post-repairs; historical vs final results separated
(REGRESSION_RESULTS_1_1_7.md). `__version__` now matches VERSION (the
health endpoint reported 1.1.5 after the 1.1.6 release).

## Honest limitations

- No live local-model qualification (no inference hardware in the
  development sandbox); all qualification is fixture-level on production
  paths. Live drill list unchanged (LIVE_QUALIFICATION.md addendum).
- The upgrade script's service control uses systemd user units when
  present; otherwise it stops stray processes and instructs the operator.
