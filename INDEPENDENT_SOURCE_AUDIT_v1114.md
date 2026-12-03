# Independent Source Audit — 1.1.14

Auditor: independent reproduction harness (upload/coderaven_1113_independent_checks.py + raw results) against source archive 59074f59… (1.1.13), re-run against the corrected tree.

## Confirmed defects (all reproduced at runtime, including through the HTTP lifecycle)

| ID | Defect | Reproductions | Repair location |
|---|---|---|---|
| CR-179 | Snapshot materialization contradicts indexing exclusions | .git/config, node_modules, oversized source, index limit, HTTP Git audit failure | coderaven/repo/snapshot.py (_materialize manifest-driven, _verify_materialized bidirectional) |
| CR-180 | Original manifest identity not enforced | paired file+row loss passes; row-hash rewrite passes | coderaven/repo/snapshot.py (verify_snapshot_integrity recompute) + coderaven/repo/index.py (canonical_manifest_rows) |
| CR-181 | Newly created large binaries unverifiable | same-size binary swap passes | coderaven/repo/index.py walk (exclusion + streaming hash) |
| CR-182 | Partial examination credited as completed | HTTP partial-ack audit: coverage partial, recovery refused | coderaven/agents/orchestrator.py (range + full-ack binding, real file extent) + coderaven/agents/context.py (real total_lines) |
| CR-183 | Explicit test refusal overridden | persisted run_tests true, runner invoked | coderaven/api/routes_audits.py (tri-state, explicit grant only) + coderaven/audit/engine.py (provenance) + coderaven/audit/qualification.py (insufficient evidence) |
| CR-184 | Pending mandatory work permits complete verdict | 2 required/1 completed → complete | coderaven/audit/engine.py _stage_summarize (pending identity accounting) |

## Rejected false-positive claims

None of the six were disproven: each was reproduced twice on 1.1.13 (harness + targeted test where applicable) before repair.

## Regression failure classification

The 33 independent-environment failures were traced individually (see REGRESSION_FAILURE_ANALYSIS.md): 8 direct analyzer-availability, 11 harness-evidence-establishment, 14 downstream of missing analyzer findings. Zero application defects in that set; the honest 'unavailable'/'not_run' disclosures are required behavior. Tool-dependent tests now carry reasoned skipif preconditions.

## Interaction audit (repaired subsystems)

Repository ingestion → indexing → snapshot exclusion/materialization → canonical identity → retrieval/investigation → context budgeting/segmentation → acknowledgements → work queues → coverage aggregation → audit completeness → recovery/restart → test authorization → qualification/reporting were exercised as a CHAIN by: the realistic-Git HTTP e2e (import→audit→report), the shuffled-seed full-suite runs (order-dependent interactions), the station suite (route-based lifecycle + ALS), and the six-defect harness (inspect DB rows, manifests, coverage, reports, provider requests — not just return values). Cross-subsystem regressions found during this cycle's repair (FileSlice declared-vs-real extent, tuple arity at the coverage call site) were caught by the suite and fixed before the final runs.
