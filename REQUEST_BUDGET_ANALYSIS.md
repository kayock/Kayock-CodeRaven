# REQUEST_BUDGET_ANALYSIS.md — CR-124 root-cause analysis

## The 1.1.9 arithmetic (defective)

```
gen_time_s          = max_output / gen_rate          # 4096 / 8 = 512 s
prefill_time_s      = timeout - gen_time - margin    # 600 - 512 - 90 = -2 → 0
time_budget_tokens  = prefill_time_s * prefill_rate  # 0
effective_budget    = max(1200, min(item_budget, time_budget_tokens))
                                                     # max(1200, 0) = 1200  ← CLAMP
source_budget       = max(600, effective - fixed_overhead - retrieval)
                                                     # max(600, 0)  = 600   ← CLAMP
```

Job 66 measurements: the configured generation budget (4096 tokens) at the
assumed 8 tok/s costs an estimated 512 s; with the 90 s safety margin this
already exceeds the 600 s request timeout, so the time-based prefill budget
was ZERO. Two minimum-value clamps then manufactured capacity that did not
exist: `effective_budget = 1200` and `source_budget = 600`.

Meanwhile the fixed instructions actually assembled into EVERY batch
(sequential specialist evidence brief + repository standards + dependency
manifests) measured ~1287 tokens. The minimum possible request — fixed
overhead + per-file framing + a one-token source piece — was ~1327 tokens.
**No batch could ever fit the manufactured 1200-token budget.** The
submission gate rejected every assembled batch, the splitter requeued
pieces that could never shrink below the overhead, and the run never
submitted a single inference request.

## Why "increase the minimum" is not a repair

Raising the 1200 floor would just move the failure threshold. The defects
are structural: (1) a HARD capacity (model context) was mixed with a SOFT
estimate (timeout arithmetic) inside one clamped expression; (2) clamps
converted an infeasible plan into a silently fabricated one; (3) the
overhead was an assumed constant (1200) instead of a measurement, so the
plan's bookkeeping disagreed with reality by ~100%; (4) nothing detected
infeasibility, so the queue split forever.

## The repaired arithmetic (coderaven/agents/budget.py)

`compute_request_budget()` separates the constraints:

1. **Capacity (hard)**: `item_capacity` derives from the model context
   (32768) exactly as before — never exceeded by any plan value.
2. **Time (soft, estimated)**: `time_budget_tokens =
   max(0, timeout − max_output/gen_rate − margin) × prefill_rate`. These
   are ESTIMATES, not guaranteed execution times.
3. **Feasible time budget**: if `time_budget ≥ fixed_overhead +
   MIN_SOURCE(64) + framing(40)`, then `effective = min(capacity,
   time_budget)` — a genuine minimum of the two bounds, no clamp.
4. **Time-infeasible fallback**: otherwise the plan sizes requests to the
   context capacity (the only hard bound), sets `time_feasible = False`
   and publishes an actionable note naming the numbers and the operator
   settings that restore feasibility (raise timeout, lower max_output,
   supply a measured generation rate). Requests may then hit the request
   timeout — an honest per-batch failure recorded by the existing P0.4
   path — instead of an application stall. Nothing configured is silently
   reduced or raised.
5. **Measured overhead**: the orchestrator measures the fixed overhead
   from the strings the role actually assembles
   (`estimate_tokens(extra_preamble + standards + manifests)`), not a
   config constant.
6. **Source budget**: `effective − fixed_overhead − retrieval_budget −
   framing`, with retrieval bounded by its configured maximum and dropped
   entirely if it would leave less than MIN_SOURCE for source content.
7. **Infeasibility is explicit**: if even the capacity bound cannot carry
   `fixed_overhead + MIN_SOURCE + framing`, the plan returns
   `feasible=False` with a reason naming the overhead, the budget and the
   configuration changes that would fix it. The orchestrator then defers
   EVERY pending item with that reason, publishes one error event, and
   finishes the role honestly `partial` — no splitting, no requests, no
   manufactured progress.

## Job 66 re-derived under the repaired arithmetic

- time_budget = 0 → time-infeasible → fallback: effective = capacity
  (≈19900 tokens at reserve 0.35), disclosed via a batch-budget note.
- source_budget ≈ 19900 − 1287 (measured) − 2500 (retrieval cap) − 40
  ≈ 16073 → batches of real source fit → requests flow.

## Interaction with CR-125 termination

The plan removes the systemic infeasibility, but the splitter must still
terminate for locally-infeasible pieces (overhead ≈ capacity, huge single
lines, irreducible fragments). CR-125 (orchestrator gate + measured
splitters) guarantees that independently: strict-shrink splitting, 24
attempts per item, global split/queue caps, identical-result deferral.
