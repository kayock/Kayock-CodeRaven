# Recovery & Completeness Qualification — 1.1.14

Scope: CR-182 (partial examination permanently credited) and CR-184 (pending mandatory work permits a complete verdict).

## 1.1.13 reproductions (independent, HTTP route)

- Partial acknowledgement: coverage `partially_examined`, specialist `completed`, required 1 / completed 1 / remaining 0 / recovery REFUSED — partial work permanently credited as done.
- Summary stage: required 2, completed 1, failed 0, deferred 0 → `completeness: complete` with a claim that no mandatory work remains unfinished.

## Corrected implementation

- Completion binding: an item completes ONLY when (a) the agent acknowledged FULL examination and (b) the item's required range is fully spanned by delivered chunks (judged against the file's REAL extent, not the plan's estimate). Partial acknowledgements stay pending on the bounded-retry path, then durable unresolved disclosure.
- Work accounting: pending = required identities without a completed/failed/deferred terminal state; pending blocks `obligations_clean` exactly like failed/deferred; summary discloses `pending_work_items/count`.
- Recovery: pending/partial items remain recoverable (remaining work > 0); successful findings, token accounting and coverage records are preserved by the unchanged recovery path.
- Aggregation: segmented items complete per-range; parent crediting cascades (CR-138) without double-crediting (CR-139); agent status, work queue, coverage and the final report agree.

## Verification matrix (real `_stage_summarize`)

| Required | Completed | Failed | Deferred | Pending | Verdict |
|---|---|---|---|---|---|
| 2 | 1 | 0 | 0 | 1 | partial (pending 1 disclosed) |
| 4 | 1 | 1 | 1 | 1 | partial (each count disclosed) |
| 2 | 2 | 0 | 0 | 0 | obligations clean (0 pending, 0 failed) |

The terminal-state matrix test (test_v1114_repairs.py::TestPendingWorkCompleteness) drives the production summary stage; no assertion was weakened.
