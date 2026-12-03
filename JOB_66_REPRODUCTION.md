# JOB_66_REPRODUCTION.md — production-path reproduction, before/after

Machine evidence: `job66_evidence_before.json` (1.1.9 tree) and
`job66_evidence_after.json` (repaired tree). Generator:
`scripts/job66_repro.py` (committed, re-runnable). Fixture inference agent
stands ONLY at the provider submission boundary — everything before it
(orchestrator, ContextBuilder, group_items, budget plan, submission gate,
segmentation, progress accounting, event bus) is the real application code.

## Conditions reproduced (Job 66)

- request timeout 600 s, generation budget 4096 tokens, assumed
  throughput 8 tok/s, margin 90 s, context 32768;
- Kayock-Voice-shaped repository: `app/adapter.py` (2000 lines),
  `app/server.py` (800), `verify_package.py` (300);
- sequential specialist execution with a production-sized fixed preamble
  (~1287 tokens: specialist brief + standards + manifests) via the same
  `run_role` parameter the engine uses;
- full-audit specialist role over the durable work queue.

## BEFORE (1.1.9) — the defect, bounded at the watchdog

| Metric | Value | Production signature |
|---|---|---|
| Duration | 2.5 s until watchdog forced stop | never terminated (120 s+ observed) |
| Budget-enforced splits | 4378 in 2.5 s | 6657 in 120 s |
| Inference submissions | **0** | zero |
| Model tokens | **0** | zero |
| Job progress | **0.99** | 99% |
| Published events | 4359 (cap-limited) | 13340 |
| Batches completed | 0 | 0 |

The watchdog (event cap) had to cancel the run — unbounded, exactly like
Job 66. Root cause chain: zero time budget → clamped 1200/600 budgets →
every assembled batch (~1327 tokens minimum) over budget → gate split →
`_fragment_line` regenerated same-size fragments from the BUDGET constant
with `b−a` always `(budget−60)×4` regardless of real content → each piece
split into ≥2 same-size pieces → exponential requeue → per-batch progress
bumps saturated the bar at 0.99 → event flood.

## AFTER (1.1.10) — same conditions, real run

| Metric | Value |
|---|---|
| Duration | 0.0 s (no watchdog needed) |
| Inference submissions | **21** through the real boundary |
| Batches completed | 21 |
| Items completed | 23 / 23 |
| Deferred | 0 |
| Budget-enforced splits | 0 |
| Published events | 23 |
| Job progress | 0.4 (= completed share × AI stage share, exact) |
| Agent run status | completed |

The corrected implementation terminates without any watchdog, produces
feasible requests (every batch ≤ the plan budget), completes all work,
keeps progress honest (0.40 = 23/23 items × the AI stage's 0.40 share of
the bar) and stays inside bounded events. Cancellation remains responsive
(dedicated adversarial tests cancel during segmentation and during
in-flight inference).

## Reproduction harness notes

- The watchdog demonstrates the BEFORE behavior safely (event cap /
  deadline); the AFTER run needs no watchdog.
- The harness asserts `inference_calls == 0` on 1.1.9 — proving the loop
  lived entirely BEFORE the provider boundary, which is why 862 green
  regression tests (none executed the gate under time-infeasible
  arithmetic) missed it.
