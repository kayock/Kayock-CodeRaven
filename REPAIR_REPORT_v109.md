# REPAIR REPORT — Kayock CodeRaven 1.0.9 (qualification harness correction)

**Date:** 2026-11-30 · **Baseline:** 1.0.8 · **Scope:** findings CR-090 …
CR-091 from the ninth independent inspection, plus the benchmark-reporting
clarification. Independent archive verification of 1.0.8 PASSED (all 337
internal source checksum entries correct); the corrected packaging
workflow is preserved unchanged. No new features, agents, evidence
categories, architectural layers or unrelated functionality.

Suite: **473 passed, 3 platform-skipped** (13 new tests in
tests/test_cr_repairs9.py, including the MANDATED end-to-end
protocol-fixture regression that executes the qualification script's
ACTUAL completion path). ruff clean; bandit 20 LOW / 0 MEDIUM / 0 HIGH.
The corrected live checks report PENDING (infrastructure absent) — never
passed without execution.

## Cumulative repair matrix — CR-001 … CR-089

Every finding from the eight inspection cycles, all repaired with
adversarial regression tests. Per-cycle detail lives in the release
REPAIR_REPORT files; the 1.0.7/1.0.8 enforcement invariants are summarized
in docs/SECURITY.md §14-15 and docs/EVIDENCE_CLASSIFICATION.md.

| ID | First repaired in | Status |
|---|---|---|
| CR-001 | 1.0.1 | Repaired (regression-verified; REPAIR_REPORT_v11.md) |
| CR-002 | 1.0.1 | Repaired (regression-verified; REPAIR_REPORT_v11.md) |
| CR-003 | 1.0.1 | Repaired (regression-verified; REPAIR_REPORT_v11.md) |
| CR-004 | 1.0.1 | Repaired (regression-verified; REPAIR_REPORT_v11.md) |
| CR-005 | 1.0.1 | Repaired (regression-verified; REPAIR_REPORT_v11.md) |
| CR-006 | 1.0.1 | Repaired (regression-verified; REPAIR_REPORT_v11.md) |
| CR-007 | 1.0.1 | Repaired (regression-verified; REPAIR_REPORT_v11.md) |
| CR-008 | 1.0.1 | Repaired (regression-verified; REPAIR_REPORT_v11.md) |
| CR-009 | 1.0.1 | Repaired (regression-verified; REPAIR_REPORT_v11.md) |
| CR-010 | 1.0.1 | Repaired (regression-verified; REPAIR_REPORT_v11.md) |
| CR-011 | 1.0.1 | Repaired (regression-verified; REPAIR_REPORT_v11.md) |
| CR-012 | 1.0.1 | Repaired (regression-verified; REPAIR_REPORT_v11.md) |
| CR-013 | 1.0.1 | Repaired (regression-verified; REPAIR_REPORT_v11.md) |
| CR-014 | 1.0.1 | Repaired (regression-verified; REPAIR_REPORT_v11.md) |
| CR-015 | 1.0.1 | Repaired (regression-verified; REPAIR_REPORT_v11.md) |
| CR-016 | 1.0.1 | Repaired (regression-verified; REPAIR_REPORT_v11.md) |
| CR-017 | 1.0.1 | Repaired (regression-verified; REPAIR_REPORT_v11.md) |
| CR-018 | 1.0.1 | Repaired (regression-verified; REPAIR_REPORT_v11.md) |
| CR-019 | 1.0.1 | Repaired (regression-verified; REPAIR_REPORT_v11.md) |
| CR-020 | 1.0.1 | Repaired (regression-verified; REPAIR_REPORT_v11.md) |
| CR-021 | 1.0.1 | Repaired (regression-verified; REPAIR_REPORT_v11.md) |
| CR-022 | 1.0.1 | Repaired (regression-verified; REPAIR_REPORT_v11.md) |
| CR-023 | 1.0.1 | Repaired (regression-verified; REPAIR_REPORT_v11.md) |
| CR-024 | 1.0.1 | Repaired (regression-verified; REPAIR_REPORT_v11.md) |
| CR-025 | 1.0.2 | Repaired (regression-verified; REPAIR_REPORT_v12.md) |
| CR-026 | 1.0.2 | Repaired (regression-verified; REPAIR_REPORT_v12.md) |
| CR-027 | 1.0.2 | Repaired (regression-verified; REPAIR_REPORT_v12.md) |
| CR-028 | 1.0.2 | Repaired (regression-verified; REPAIR_REPORT_v12.md) |
| CR-029 | 1.0.2 | Repaired (regression-verified; REPAIR_REPORT_v12.md) |
| CR-030 | 1.0.2 | Repaired (regression-verified; REPAIR_REPORT_v12.md) |
| CR-031 | 1.0.2 | Repaired (regression-verified; REPAIR_REPORT_v12.md) |
| CR-032 | 1.0.2 | Repaired (regression-verified; REPAIR_REPORT_v12.md) |
| CR-033 | 1.0.2 | Repaired (regression-verified; REPAIR_REPORT_v12.md) |
| CR-034 | 1.0.2 | Repaired (regression-verified; REPAIR_REPORT_v12.md) |
| CR-035 | 1.0.3 | Repaired (regression-verified; REPAIR_REPORT_v13.md) |
| CR-036 | 1.0.3 | Repaired (regression-verified; REPAIR_REPORT_v13.md) |
| CR-037 | 1.0.3 | Repaired (regression-verified; REPAIR_REPORT_v13.md) |
| CR-038 | 1.0.3 | Repaired (regression-verified; REPAIR_REPORT_v13.md) |
| CR-039 | 1.0.3 | Repaired (regression-verified; REPAIR_REPORT_v13.md) |
| CR-040 | 1.0.3 | Repaired (regression-verified; REPAIR_REPORT_v13.md) |
| CR-041 | 1.0.3 | Repaired (regression-verified; REPAIR_REPORT_v13.md) |
| CR-042 | 1.0.3 | Repaired (regression-verified; REPAIR_REPORT_v13.md) |
| CR-043 | 1.0.3 | Repaired (regression-verified; REPAIR_REPORT_v13.md) |
| CR-044 | 1.0.4 | Repaired (regression-verified; REPAIR_REPORT_v14.md) |
| CR-045 | 1.0.4 | Repaired (regression-verified; REPAIR_REPORT_v14.md) |
| CR-046 | 1.0.4 | Repaired (regression-verified; REPAIR_REPORT_v14.md) |
| CR-047 | 1.0.4 | Repaired (regression-verified; REPAIR_REPORT_v14.md) |
| CR-048 | 1.0.4 | Repaired (regression-verified; REPAIR_REPORT_v14.md) |
| CR-049 | 1.0.4 | Repaired (regression-verified; REPAIR_REPORT_v14.md) |
| CR-050 | 1.0.4 | Repaired (regression-verified; REPAIR_REPORT_v14.md) |
| CR-051 | 1.0.4 | Repaired (regression-verified; REPAIR_REPORT_v14.md) |
| CR-052 | 1.0.4 | Repaired (regression-verified; REPAIR_REPORT_v14.md) |
| CR-053 | 1.0.4 | Repaired (regression-verified; REPAIR_REPORT_v14.md) |
| CR-054 | 1.0.4 | Repaired (regression-verified; REPAIR_REPORT_v14.md) |
| CR-055 | 1.0.4 | Repaired (regression-verified; REPAIR_REPORT_v14.md) |
| CR-056 | 1.0.5 | Repaired (regression-verified; REPAIR_REPORT_v15.md) |
| CR-057 | 1.0.5 | Repaired (regression-verified; REPAIR_REPORT_v15.md) |
| CR-058 | 1.0.5 | Repaired (regression-verified; REPAIR_REPORT_v15.md) |
| CR-059 | 1.0.5 | Repaired (regression-verified; REPAIR_REPORT_v15.md) |
| CR-060 | 1.0.5 | Repaired (regression-verified; REPAIR_REPORT_v15.md) |
| CR-061 | 1.0.5 | Repaired (regression-verified; REPAIR_REPORT_v15.md) |
| CR-062 | 1.0.5 | Repaired (regression-verified; REPAIR_REPORT_v15.md) |
| CR-063 | 1.0.5 | Repaired (regression-verified; REPAIR_REPORT_v15.md) |
| CR-064 | 1.0.5 | Repaired (regression-verified; REPAIR_REPORT_v15.md) |
| CR-065 | 1.0.5 | Repaired (regression-verified; REPAIR_REPORT_v15.md) |
| CR-066 | 1.0.5 | Repaired (regression-verified; REPAIR_REPORT_v15.md) |
| CR-067 | 1.0.6 | Repaired (regression-verified; REPAIR_REPORT_v16.md) |
| CR-068 | 1.0.6 | Repaired (regression-verified; REPAIR_REPORT_v16.md) |
| CR-069 | 1.0.6 | Repaired (regression-verified; REPAIR_REPORT_v16.md) |
| CR-070 | 1.0.6 | Repaired (regression-verified; REPAIR_REPORT_v16.md) |
| CR-071 | 1.0.6 | Repaired (regression-verified; REPAIR_REPORT_v16.md) |
| CR-072 | 1.0.6 | Repaired (regression-verified; REPAIR_REPORT_v16.md) |
| CR-073 | 1.0.6 | Repaired (regression-verified; REPAIR_REPORT_v16.md) |
| CR-074 | 1.0.6 | Repaired (regression-verified; REPAIR_REPORT_v16.md) |
| CR-075 | 1.0.6 | Repaired (regression-verified; REPAIR_REPORT_v16.md) |
| CR-076 | 1.0.6 | Repaired (regression-verified; REPAIR_REPORT_v16.md) |
| CR-077 | 1.0.6 | Repaired (regression-verified; REPAIR_REPORT_v16.md) |
| CR-078 | 1.0.7 | Repaired (regression-verified; REPAIR_REPORT_v17.md) |
| CR-079 | 1.0.7 | Repaired (regression-verified; REPAIR_REPORT_v17.md) |
| CR-080 | 1.0.7 | Repaired (regression-verified; REPAIR_REPORT_v17.md) |
| CR-081 | 1.0.7 | Repaired (regression-verified; REPAIR_REPORT_v17.md) |
| CR-082 | 1.0.7 | Repaired (regression-verified; REPAIR_REPORT_v17.md) |
| CR-083 | 1.0.7 | Repaired (regression-verified; REPAIR_REPORT_v17.md) |
| CR-084 | 1.0.7 | Repaired (regression-verified; REPAIR_REPORT_v17.md) |
| CR-085 | 1.0.8 (REPAIR_REPORT_v108.md) | Repaired - verified manifest-ordered packaging |
| CR-086 | 1.0.8 (REPAIR_REPORT_v108.md) | Repaired - analyzer containment enforced, fail closed |
| CR-087 | 1.0.8 (REPAIR_REPORT_v108.md) | Repaired - reports outside snapshots + fingerprint validation |
| CR-088 | 1.0.8 (REPAIR_REPORT_v108.md) | Repaired - output contracts on all 11 external analyzers |
| CR-089 | 1.0.8 (REPAIR_REPORT_v108.md) | Repaired - LIVE_QUALIFICATION verified + executable scripts |



| CR-090 | 1.0.9 (this report) | **Repaired** - live inference check uses verified production APIs, E2E regression |
| CR-091 | 1.0.9 (this report) | **Repaired** - containment check exercises the production sandboxes, fail closed |

## New-findings matrix (CR-090, CR-091)

| ID | Root cause (verified) | Affected source | Repair | Regression evidence | 1.0.8 behavior | Status |
|---|---|---|---|---|---|---|
| CR-090 | scripts/qualification/live_checks.py called APIs that DO NOT EXIST (ProviderManager.get_usable_model), omitted the mandatory request identity (expected_job_key) while creating a job-scoped authorization context (which the production gate REFUSES — CR-060), treated has_usable_model (configuration-only) as endpoint availability, reported PASS without validating the response, and hardcoded the endpoint | scripts/qualification/live_checks.py | Rewritten against the VERIFIED production interfaces: explicit `--endpoint/--provider-type/--model` (no hardcoded endpoint; env fallbacks), `AIProviderConfig(..., enabled=True)` (the operator's explicit endpoint IS the configuration act; configured context lengths and timeouts preserved), `verify_endpoint_model()` for GENUINE discovery + model-existence verification (model_verified / model_not_offered / empty_inventory / discovery_failed distinguished), `inference_context(job_key=...)` + `chat(..., expected_job_key=...)` supplying the MANDATORY request identity, response VALIDATION (non-empty content, response model == requested, provider identity) before any PASS, honest reporting of actual model identity, response, latency, token usage (provider-reported or disclosed estimates) and remaining configured daily budget from the production token ledger; unavailable infrastructure (connect/timeout) → PENDING, application/config errors → FAIL; fixture inference never substituted for the live check | MANDATED E2E regression `test_end_to_end_genuine_completion_path`: a real local HTTP server speaking the native Ollama protocol drives the script's ACTUAL path — discovery over the wire, exactly one chat request with the verified payload (model/temperature/max_tokens), validated response, latency and usage in the report; plus `test_model_not_offered_is_an_application_error`, `test_unreachable_endpoint_is_pending_not_failed`, `test_completion_server_error_is_an_application_error`, `test_invalid_response_content_fails`, `test_no_hardcoded_endpoint_required`, `test_job_scoped_requests_require_the_identity` (production gate refuses the missing identity, accepts the supplied one — all FAILED on 1.0.8: invented APIs, no validation) | invented APIs, fake PASS | **Repaired** |
| CR-091 | The containment check built a SEPARATE bwrap command instead of exercising the production sandbox, never tested whether the read-only snapshot could be modified, and its network probe could report NET-DOWN merely because the `ip` executable was unavailable | scripts/qualification/live_checks.py | Rewritten to exercise the PRODUCTION sandboxes — `run_sandboxed` (test-runner) and `run_analyzer_command(containment="bwrap")` (analyzer): a harmless confidential host sentinel OUTSIDE every permitted workspace must be INVISIBLE to sandboxed processes; the analyzed snapshot (analyzer cwd, READ-ONLY bind) must NOT be modifiable while the execution-owned scratch (TMPDIR) remains writable; network restriction probed with a CONTROLLED LOCAL connection (socket opened by the script — no `ip` dependency); process cleanup verified on timeout through the production kill metadata (kill_reason=timeout, whole process group killed); the ACTUAL containment tier is reported; FAIL CLOSED — a missing binary or a TEST STUB yields PENDING, weak containment or host execution NEVER claims strong containment passed; command construction and classification are fixture-tested while actual kernel enforcement stays PENDING until genuinely exercised | `test_stub_containment_is_pending_never_passed`, `test_missing_bwrap_is_pending`, `test_sentinel_lives_outside_every_permitted_workspace` (asserted on the REAL command builders: sentinel in no bind list; analyzer cwd strictly READ-ONLY; scratch writable), `test_timeout_cleanup_through_production_sandbox` (exit 124/-9, kill_reason=timeout, process_group_killed), `test_network_probe_classification` (no `ip` dependency), `test_report_contains_actual_tier` (no tier claimed when unavailable — all FAILED on 1.0.8: hand-built command, no snapshot-modify test, `ip`-dependent probe) | unverified containment claims | **Repaired** |

## Benchmark reporting clarification (mandated)

- The historical deterministic recall of 0.4 is a HISTORICAL measurement
  (1.0.1–1.0.7, taken before analyzer containment was enforced) — NOT a
  validated measurement of 1.0.8 or 1.0.9 under strong containment, and
  no claim is made that it applies unchanged.
- The current contained benchmark is reported as UNVERIFIED until executed
  successfully under strong containment (LIVE_QUALIFICATION.md §7).
- UNAVAILABLE analyzers are distinguished from EXECUTED-but-missed: this
  environment's 0-detection run is an execution-coverage gap (analyzers
  fail closed without containment, CR-086), NOT a demonstrated miss; the
  wording was corrected in the benchmark report generator itself so every
  regenerated report carries it (docs/BENCHMARK_RESULTS.md).

## Verification summary

- pytest **473 passed, 3 skipped** · ruff clean · bandit 20 LOW / 0 MEDIUM
  / 0 HIGH
- CR-085 packaging flow re-executed for 1.0.9: zero source-checksum
  failures from a fresh extraction; outer checksum computed after
  verification
- Corrected live checks executed here: inference without an endpoint →
  PENDING (no hardcoded endpoint); containment without real bwrap →
  PENDING (fail closed); the completion path itself is E2E-verified
  against the protocol fixture
- Machine self-audit verdict: NOT QUALIFIED (honest, never overridden)
