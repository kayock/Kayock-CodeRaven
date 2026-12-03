# INDEPENDENT_SOURCE_AUDIT_v1110.md

Independent Z.ai audit of the repaired 1.1.10 tree, hunting for the Job 66
defect families across the whole application. Method: full call-chain
tracing of every long-lived loop, clamp, progress write, recovery path and
provider boundary; arithmetic verification against shipped defaults;
execution of suspect paths against a scratch DB where cheap. One finding
reproduced by execution; the rest verified by code trace plus arithmetic.

## Confirmed defects found and repaired (CR-127..CR-136)

| ID | Family | Defect | Evidence |
|---|---|---|---|
| CR-127 | recovery/queues | startup recovery re-queued rows but never scheduled them — interrupted audits dead on restart, all controls refusing | reproduced by execution |
| CR-128 | false progress | per-role progress share not divided across roles — 99% after 2 of 11+ roles (Job 66 symptom class) | arithmetic |
| CR-129 | clamp/budget | verifier budget read a nonexistent config hop and clamped to 2000 tokens — context-overflow failures for every verification on constrained configs | arithmetic |
| CR-130 | budget mismatch | retrieval attachment left `batch.estimated_tokens` stale — retrieval-filled batches passed the gate and died deterministically at the provider guard, re-failing every resume | code trace + arithmetic |
| CR-131 | write amplification | full multi-MB checkpoint JSON dumped per batch and per deferred item under the global DB lock | measured (~18 ms/dump, 3.2 MB) |
| CR-132 | cancellation | the cooperative CancelToken was never cancelled — thread-stage work ran to completion against cancelled jobs | grep + trace |
| CR-133 | event-loop starvation | FTS index build and investigation scans ran synchronously inside async paths | trace |
| CR-134 | false progress | post-AI-stage progress write (0.7) unconditional — zero-inspection audits still advanced the bar | trace |
| CR-135 | honesty accounting | succeeded-after-retry items stayed in failed/retried lists — fully-complete runs mislabeled `partial` | trace |
| CR-136 | manufactured expectation | recovery counted deferred (infeasible) items as work it would run | trace |
| CR-137 | recovery work loss | retry-exhausted items never persisted to the durable state — recovery silently skipped them | instrumented reproduction |
| CR-138 | recovery work loss | segment parent crediting was single-level — nested splits left original items uncredited | instrumented reproduction |

All twelve repaired with production-path regression evidence (see
REPAIR_REPORT_v1110.md).

## Families audited clean

- Nontermination (post-CR-124/125/126): all split paths strict-shrink;
  ALS loop capped; structured-output retries bounded; patch/repair/evidence
  loops provably progress.
- Provider construction: connect-vs-deadline timeout mapping, non-retryable
  timeouts, reservation ledger reconciled on every exit path.
- Failed-batch recovery mechanics (CR-C identity, segment-parent credit):
  correct; completed and deferred work never re-run.
- Specialist routing × BudgetPlan: the CA-Q7 gate holds; no regression.
- Event-bus backpressure: subscriber queues bounded with drop accounting.

## Residual minors (documented in OUTSTANDING_ISSUES.md, not repaired here)

- One info event per pre-filter-excluded finding (hundreds on style-heavy
  jobs) — cosmetic volume.
- SSE replay delivers the first 500 persisted events per connection;
  older history needs a higher Last-Event-ID.
- `snap.file_content` re-reads from disk per call (no per-snapshot cache) —
  a performance opportunity, not a correctness defect.

## Qualification honestly not performed here

No live-model inference (no inference hardware in this environment) and no
real systemd operation. LIVE_QUALIFICATION.md LQ-1..LQ-10 gate deployment;
nothing live is claimed in this release.
