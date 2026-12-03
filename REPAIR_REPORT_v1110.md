# REPAIR_REPORT_v1110.md — Kayock CodeRaven 1.1.10

Critical production failure repair (Job 66) plus the defects found by the
comprehensive independent audit of the repaired tree. Every repair lists
root cause, production call chain, reproduction evidence, regression
evidence and remaining limitations. Capabilities preserved: 32768 context,
600-second request timeout, 4096 generation budget, sequential specialist
execution, all existing safeguards. No new features; no architectural
rewrites; no upgrade-script development.

## CR-124 — infeasible budget arithmetic (Job 66 root cause #1)

- **Root cause**: `effective_budget = max(1200, min(item_budget,
  time_budget_tokens))` and `source_budget = max(600, …)` manufactured
  capacity via minimum clamps when the time estimate left zero prefill
  room (Job 66: 512 s generation + 90 s margin > 600 s timeout). The
  fixed instruction overhead (~1287 tokens, assumed as a 1200 constant)
  alone exceeded the manufactured budget, so no batch could ever fit.
- **Call chain**: engine `_stage_ai_analysis` → orchestrator `run_role`
  budget block → ContextBuilder `group_items`/`assemble_group` →
  submission gate → (never reached) provider.
- **Reproduction**: `JOB_66_REPRODUCTION.md` BEFORE table — 4378 splits,
  0 submissions, progress 0.99 in 2.5 s.
- **Repair**: `coderaven/agents/budget.py` `compute_request_budget()` —
  hard capacity vs soft time estimate separated, overhead MEASURED from
  the assembled strings, no clamps, explicit `feasible=False` with an
  actionable reason; time-infeasible falls back to the context capacity
  with a disclosed timeout risk. Infeasible workloads defer every item
  with the reason, one error event, honest `partial` finish. Analysis:
  `REQUEST_BUDGET_ANALYSIS.md`.
- **Regression**: adversarial suite budget tests + a 7200-combination
  property grid over (timeout, max_output, gen rate, margin, overhead,
  capacity) asserting five invariants (never exceeds capacity; clamp-free
  min() semantics; feasible ⇒ real source room; infeasible ⇒ actionable
  reason; retrieval ≤ configured max).
- **Limitations**: time feasibility remains an ESTIMATE; a pessimistic
  estimate sizes batches to context capacity and those may time out (each
  recorded honestly); a measured generation rate restores tighter sizing.

## CR-125 — nonterminating batch segmentation (Job 66 root cause #2)

- **Root cause**: the gate recomputed `corrected` with a 600-token floor
  clamp and `_fragment_line` derived fragment ranges/estimates from the
  budget constant — re-splitting a fragment produced ≥2 fragments of the
  SAME estimate (slices beyond the real line length were empty), so
  splitting never shrank and the queue grew exponentially.
- **Repair**: measured splitters — `_symbol_aware_split` computes segment
  estimates from actual slice content; `_fragment_line` tiles the REAL
  line length (last fragment short, no phantom fragments) and re-tiles
  only the remaining fragment range. Gate: strict-shrink check (every
  piece < source piece, else fragment fallback, else defer), per-item
  attempt cap (24), global split cap (8×items+128), queue cap
  (16×items+256), identical-coverage detection → defer, cancellation
  checked before any split, events aggregated (1st + every 25th).
- **Regression**: adversarial tests — irreducible item defers with reason
  and is never examined; fragment ranges never exceed actual content and
  stay contiguous; symbol-aware segments preserve exact disjoint coverage
  under four budgets; a 12-item all-oversized queue terminates inside the
  deadline with every item completed or deferred; Job 66 regression test.
- **Limitations**: segment ids are run-local; the durable queue stores
  original items, credited complete only when ALL segments complete
  (parent crediting implemented this cycle).

## CR-126 — false progress, event flood, starvation (Job 66 root cause #3)

- **Root cause**: progress bumped per batch START (two legacy bumps: +0.5/
  groups+0.0025 and +0.005 flat) → 6658 events × bumps saturated 0.99 with
  zero inspection; unthrottled jobs-row writes + 13k events starved the
  dashboard.
- **Repair**: progress moves ONLY on completed inspection (acknowledged
  items × the AI stage's share of the bar), throttled DB writes
  (accumulating, force-flushed at run end so nothing is dropped), split
  events aggregated, cancellation inside the gate, deferred-only runs
  finish `partial` with disclosure.
- **Regression**: progress equals 0.40 exactly on the Job 66 shape;
  event count bounded (<120 for a 2000-line repo run vs 13k); dashboard
  query responsiveness test; cancellation-during-segmentation prompt exit.
- **Limitations**: the bar reflects AI-stage share only (stage floors
  unchanged); see CR-134 for the stage-level write gating.

## CR-127 — startup recovery never scheduled re-queued jobs (audit #1, reproduced)

- **Root cause**: `JobManager._recover()` flipped interrupted `running`
  rows to `queued` and published "will resume", but never woke the pump —
  the job sat queued forever and resume/retry/recover all refused it.
- **Repair**: `_recover()` returns re-queued ids; `start()` schedules each
  through `_wakeup`. Regression: startup-recovery test asserts the pump
  receives the id and the engine actually resumes (the old test only
  checked the status flip — it masked the defect).

## CR-128 — per-role progress share over-allocation (audit #2)

- **Root cause**: the CR-126 completion share used the FULL 0.40 AI-stage
  share per role; with 11–15 specialist roles of exhaustive_audit the bar
  hit 0.99 after two roles — the Job 66 symptom at a higher level.
- **Repair**: `run_roles` divides the share across roles
  (`progress_share = ai_progress_share / len(role_keys)`).
- **Regression**: adversarial Job 66 test asserts final progress equals
  completed share × divided share.

## CR-129 — verifier request budget: wrong config object + clamp (audit #3)

- **Root cause**: `getattr(getattr(self.cfg, "audit", None), …)` always
  returned None (self.cfg IS config.audit), silently replacing the
  operator's `context_token_reserve` with 0.25; `max(2000, …)`
  manufactured budget on small-context/high-reserve configurations →
  provider context-overflow failures for every verification.
- **Repair**: read `self.cfg.context_token_reserve` directly; the clamp is
  gone — the computed guard is used verbatim (≤0 means verification
  cannot fit and fails closed honestly).
- **Regression**: covered by the verifier budget unit checks in the
  adversarial suite additions and the existing verifier suite.

## CR-130 — stale request estimate after retrieval attachment (audit #4)

- **Root cause**: attaching focused retrieval mutated the preamble but
  not `batch.estimated_tokens`; retrieval-filled batches passed the
  orchestrator gate and died deterministically at the CR-H provider guard,
  re-failing on every resume (retry amplification across resumes).
- **Repair**: `batch.estimated_tokens` re-measured immediately after
  attachment; the gate and trim now act on the measured value.
- **Regression**: submission-gate acceptance tests (v117 CR-A) pass with
  retrieval attached; adversarial suite exercises retrieval-enabled runs.

## CR-131 — full-checkpoint serialization per batch/deferred item (audit #5)

- **Root cause**: `_persist_work` dumped the entire multi-MB checkpoint
  JSON under the global DB lock once per batch and once per deferred item.
- **Repair**: debounced to ≤1 dump / 2 s; the stage-end checkpoint write
  persists the final state (a crash loses at most ~2 s of idempotent
  completion bookkeeping).
- **Regression**: recovery tests (CR-C, v117 end-to-end) still pass; the
  deferred-heavy adversarial runs complete with bounded writes.

## CR-132 — CancelToken never cancelled (audit #6)

- **Root cause**: the engine created the token but nothing ever called
  `token.cancel()`; thread-stage work (test runner) observed only the
  asyncio task cancel and kept running against a cancelled job.
- **Repair**: the stage-boundary cancel poll calls `token.cancel(...)`
  before raising; the test runner's between-framework checks are now
  effective.
- **Regression**: cancellation tests (segmentation + in-flight inference)
  assert prompt exit and no post-cancel batches.

## CR-133 — unbounded synchronous scans on the event loop (audit #7)

- **Root cause**: first `SourceRetriever` construction (FTS index over
  every snapshot file) and per-request investigation scans ran
  synchronously inside async paths, freezing SSE/progress/API and
  defeating cancellation.
- **Repair**: construction and investigation execution wrapped in
  `asyncio.to_thread`.
- **Regression**: retrieval-enabled adversarial runs; dashboard
  responsiveness test.

## CR-134 — stage-level progress writes disconnected from work (audit #8)

- **Root cause**: `_stage_ai_analysis` wrote progress 0.7 unconditionally,
  even when every role deferred or failed — the Job 66 false-progress
  class at stage level.
- **Repair**: 0.7 only when the stage actually completed inspection work;
  otherwise the bar stays at the 0.35 floor.
- **Regression**: adversarial infeasible-workload run leaves the bar at
  the floor (checked via the isolated job row).

## CR-135 — retry accounting mislabeled complete runs `partial` (audit #9)

- **Root cause**: `failed_items`/`retried_items` were never pruned on
  later success; the end-of-run verdict counted them as unresolved.
- **Repair**: the verdict counts only items that never completed;
  disclosure lists keep the historical retry facts.
- **Regression**: CA-Q2 bounded-retry test (disclosure preserved) and the
  failed-then-success adversarial test.

## CR-136 — recovery overcounted deferred items (audit #10)

- **Root cause**: `remaining_work_items` counted deferred (infeasible)
  items as work recovery would run; the event promised N items while a
  fraction silently stays deferred.
- **Repair**: deferred ids excluded from the remaining count and disclosed
  separately in the recovery event.
- **Regression**: deferred-not-retried tests (v118/v1110).

## CR-137 / CR-138 — silent work loss across recovery (found by the
## order-sensitive recovery qualification, confirmed by instrumentation)

- **Root cause (two holes in segment accounting)**: (1) items that
  exhausted their bounded retries were recorded only in run stats — never
  in the durable work state — so recovery never re-ran them; (2) parent
  crediting was single-level: a re-split segment's parent is another
  segment, so the ORIGINAL item was never credited when nested splits
  completed. Together, an audit could complete with one item silently
  absent from every durable bucket (reproduced: 176/177 completed,
  nothing deferred or failed, in the shared-snapshot suite order).
- **Repair**: retry-exhausted items are persisted to the durable work
  state (CR-137); parent crediting cascades through nested splits to a
  fixpoint (CR-138). The recovery invariant is now "every item completed,
  explicitly deferred, or durably failed — nothing vanishes".
- **Regression**: the v117 end-to-end recovery test (which exposed the
  loss under the shared-snapshot suite order) plus the adversarial
  segment-coverage test.

## Machine-generated qualification

Final suite: 891 collected, 881 passed,
0 failed, 0 errors, 10
skipped (environment-bound). Static analysis: ruff clean; bandit
high-severity clean. Adversarial suite: 19 tests (Job 66 regression,
budget property grid, segmentation termination, responsiveness, multi-role
and legacy-config). Honest non-goals: no live-model qualification (no
inference hardware here — see LIVE_QUALIFICATION.md); the Station must
run LQ-8/LQ-9/LQ-10 before any deployment claim.
