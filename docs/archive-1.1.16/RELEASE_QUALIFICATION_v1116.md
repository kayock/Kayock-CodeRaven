# Release Qualification Report — Kayock CodeRaven 1.1.16 (WORK IN PROGRESS)

Source: 1.1.15 queue-fix candidate audit (CodeRaven-1.1.15-queue-audit.md; candidate SHA 8ff39861…, patch = orchestrator retry regroup without re-split).

## Repairs completed this cycle (all reproduced before repair)

- CR-191 durable queue (reproduced: faulthandler stack at run_role; hang in test_checkpoint_resume_no_duplicates):
  1. retry regroup NO LONGER re-splits — same work items/ids re-queued; oversized items queue alone; submission-budget gate untouched.
  2. completion checks ack claim + item-range span SEPARATELY (segment batches are window-capped by design; the old all-chunks gate made segments never completable — the hang's root).
  3. parent-failure crediting: a parent whose EVERY segment exhausts retries is durably recorded failed.
- CR-192 request-budget floor (reproduced: source_budget_tokens=64 with 1853 retrieval tokens): SOURCE_FLOOR_TOKENS=600 restored per the planner's documented contract; retrieval shrinks to make room. Fixed mass 1-line fragmentation.
- CR-193 snapshot integrity disclosure merge (reproduced: KeyError 'problems'): manifest-identity refusal now merges the bidirectional content problems (extracted _collect_content_problems helper).
- CR-194 binary manifest identity (canonical_manifest_rows ignores language for binary=1 rows — historical CR-172 simulation can now reach the size-checked path). [applied — verify pending]
- CR-189 isolation (reproduced: test_v1114 tamper tests corrupted the SHARED snapshot 1 → 22/33/10/7/16 failures per order): tamper tests now use disposable_snapshot; CONTINUE-FROM-HERE.md re-annotated with CR-104..CR-115 state (checkpoint documentation consistency).

## Regression coverage added
- tests/test_v1116_repairs.py: 13 tests — all 12 §4 segmented-work scenarios (full/partial/missing acks, repeated+overlapping, oversized, retry exhaustion, budget deferral, interruption, checkpoint recovery no-duplicate, coverage accounting, deterministic termination) + genuine 1.1.15→1.1.16 DB upgrade tests.

## Evidence (download/v1116_evidence/)
- m16_{normal,1234,5678,42,2026,9999}.log/.xml + station: full matrix on the PRE-isolation-fix tree — failures: 22/22/33/10/7/16, station 0. This is the honest BEFORE evidence of the order-dependence.
- iso_engine.log: test_engine 12/12 alone (order-dependence confirmation).
- fix1.log: post-fix verification of snapshot-integrity modules (incomplete at cutoff).

## NOT DONE (cutoff) — next session MUST
1. Run tests/test_cr170_171_snapshot_integrity.py + test_v1114_repairs.py + test_index.py + test_engine.py + test_cr_repairs6.py + test_cr_repairs.py + test_v1116_repairs.py + test_v117_repairs.py + test_v118_repairs.py + test_cr104_115.py; fix remaining (incl. test_binary_content_hash_verified ERROR seen in fix1.log; v117/v118 FakeAgents ack fully_examined False → update to True per CR-191 semantics; cr_repairs11 fingerprints).
2. Re-run the FULL matrix (normal, 1234, 5678, 42, 2026, 9999, station) on the final tree.
3. v117/v118 budget-gate test updates are EXPECTED test updates (CR-191 makes never-acking items deliver 1+2×; sibling test_retry_exhaustion_is_bounded codifies ≤3/unit).
4. Package Kayock-CodeRaven-1.1.16.zip + SHA256SUMS + clean-extract run + startup/health/version checks + CHANGELOG.
5. Live-model inference and kernel containment remain UNAVAILABLE/UNVERIFIED (as before).
