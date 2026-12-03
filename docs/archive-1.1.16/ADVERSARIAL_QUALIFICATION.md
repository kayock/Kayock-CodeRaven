# ADVERSARIAL_QUALIFICATION.md

Independent adversarial qualification for 1.1.10 (`tests/test_v1110_adversarial.py`,
19 tests, all passing). Design rule: fixture agents stand ONLY at the
provider submission boundary; every earlier layer is the real application
(orchestrator, ContextBuilder, work queue, budget plan, gate, splitter,
progress accounting, recovery plumbing). All execution is bounded by
watchdogs on the real CancelToken, and termination is asserted explicitly.

## Coverage against the required boundary list

- Fixed prompt overhead exceeding the effective request budget →
  `test_infeasible_budget_defers_all_with_diagnostic` (19800-token
  overhead vs capacity): every item deferred with the actionable reason,
  zero inference, role honest-partial, progress stays at the floor.
- Empty source allocation → empty/minimal files complete honestly
  (assemble-group framing only).
- Zero available prefill time → Job 66 arithmetic asserts the
  capacity-fallback plan is disclosed and feasible
  (`test_zero_prefill_time_falls_back_to_capacity_disclosed`).
- Very slow inference throughput assumptions → 2 tok/s in the property
  grid; time-infeasible fallback asserted for every combination.
- Extremely long source lines → 5000-char line fragment tiling: ranges
  never exceed the real line, fragments strictly shrink, coverage
  contiguous (`test_fragment_ranges_never_exceed_actual_content`).
- Irreducible source fragments → provenance-smaller-than-reality item
  defers instead of looping
  (`test_identical_split_result_defers_not_loops`).
- Oversized schemas and retrieval context → retrieval-enabled runs with
  the CR-130 re-measurement (submission-gate acceptance tests).
- Repeated identical split results → identical-coverage detection defers;
  per-item attempt cap asserted (24).
- Mixed feasible and infeasible batches → 12 adversarial oversized items:
  every item completed or deferred-with-reason, global caps hold
  (`test_split_caps_bound_the_gate`).
- Large repositories → 3100-symbol / 40-file runs terminate inside
  deadlines with bounded events
  (`test_dashboard_queries_responsive_during_run`, Job 66 regression).
- Provider timeouts and malformed responses → P0.4 failure path:
  `test_failed_batch_then_success_continues` (later batches still run,
  failed items stay pending).
- Interrupted audits and recovery → v117 recovery suite + CR-127
  startup-scheduling regression; CR-136 deferred-aware recovery counts.
- Cancellation during segmentation → prompt exit (<15 s bound, real
  CancelToken mid-run).
- Cancellation during inference → hung provider call + cancel: exits
  promptly once the request unblocks, no post-cancel batches.
- Multiple specialist roles → run_roles deferred-state roundtrip; CR-128
  share division.
- Existing production configuration carried forward from 1.1.5 →
  `test_legacy_115_config_still_drives_planner`.

## Property-based budget invariants (7200 combinations)

Full grid over timeout (5) × max_output (3) × gen rate (4) × margin (3) ×
overhead (5) × capacity (4). Invariants asserted for every combination:
(I1) plan never exceeds the hard capacity; (I2) time-feasible ⇒
`effective == min(capacity, time_budget)` exactly; (I3) feasible ⇒ ≥
MIN_SOURCE source room after overhead+retrieval+framing; (I4) infeasible ⇒
actionable reason and no source room; (I5) retrieval ≤ configured maximum.

## Result

Suite totals (machine-generated): 881 passed /
0 failed / 10 skipped across
891 collected tests, adversarial module included.
