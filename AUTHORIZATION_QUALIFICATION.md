# Authorization Qualification — 1.1.14

Scope: CR-183 (explicit test-execution refusal is overridden) + boolean-merge sweep.

## Reproduction on 1.1.13 (independent harness)

Operator authorizes tests: false → persisted `run_tests: true` → test stage entered → recording test runner invoked. The recording substitute executes NO repository code.

## Corrected implementation (same harness)

| Operator input | Persisted run_tests | Test stage | Runner calls |
|---|---|---|---|
| explicit false | false | not_authorized (+ provenance: recommended-by-mode, operator refused) | 0 |
| omitted (None) | false | not_authorized (+ provenance: omission is not consent) | 0 |
| explicit true | true | (authorized; runner only under explicit grant) | — |

## Establishments

- Audit-mode recommendations are separate from operator authorization (`run_tests_recommended` vs `run_tests`); no `or` merge can convert either into consent (full sweep of routes/config merges documented in REPAIR_REPORT_v1114.md §CR-183).
- Job-scoped authorization persists across pause/resume/restart/recovery: the authorization lives in the job's persisted `config_json` and is read by the engine stage (no in-memory gate to lose).
- Release Qualification reports INSUFFICIENT EVIDENCE with provenance when mandatory tests were recommended but refused/omitted.
- API-route tests cover omission, explicit refusal and explicit grant through `POST /api/audits`.
- Benchmark fixtures and internal paths use the same job-config gate; no separate bypass path exists (engine reads `job_cfg["run_tests"]` exclusively).
