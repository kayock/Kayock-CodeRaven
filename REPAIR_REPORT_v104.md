# REPAIR REPORT — Kayock CodeRaven 1.0.4

**Date:** 2026-11-30 · **Baseline:** 1.0.3 · **Scope:** findings CR-044 …
CR-055 from the fourth independent inspection of the actual 1.0.3 archive,
plus the mandatory integrated re-audit of CR-001 … CR-055 as complete
production workflows.

Suite: **314 passed, 2 platform-skipped** (46 new tests in
tests/test_cr_repairs4.py, several demonstrably failing against 1.0.3).
ruff clean; bandit 21 LOW / 0 MEDIUM / 0 HIGH; vulture 0.

## New-findings matrix (CR-044 … CR-055)

| ID | Root cause (verified) | Affected source | Repair | Regression evidence | 1.0.3 behavior | Status |
|---|---|---|---|---|---|---|
| CR-044 | `_executed_reproduction_proof` validated record FIELDS but never whether the recorded behavior demonstrates the claimed defect — a correct-behavior execution proved a defect; the recorder had no production caller and accepted arbitrary descriptive fields | agents/verifier.py | ONE trusted validator (`_validate_execution_evidence`) used by confirmation and refutation: records must be GENERATED from a durable `test_runs` row produced by the trusted sandbox runner (runner identity, command, exit status and isolation cross-checked against the runner's own record); finding UID binding REQUIRED (never optional); snapshot binding required; defect-specific assertions (`defect_behavior` / `absence_proof`) must be declared with observed results; supporting artifacts must EXIST on disk; outcomes classified reproduced / not_reproduced / absence_proven / failed_execution / inconclusive / invalid — only `reproduced` (matched defect assertion under declared exit semantics) proves a defect; a nonzero exit alone or a correct-behavior run never does | `test_successful_execution_without_reproduction_is_not_proof` (FAILED on 1.0.3: proof), `test_unrelated_failure_is_not_proof` (FAILED on 1.0.3), `test_fabricated_execution_metadata_rejected`, `test_mismatched_finding_identity_rejected`, `test_unavailable_artifacts_rejected`, `test_exit_status_mismatch_with_runner_rejected`, `test_missing_finding_uid_rejected` | fields-only validation | **Repaired** |
| CR-045 | `_non_reproducing` accepted matching expected/actual strings, the word "ok" and selected phrases as proof of absence; `_refutation_proof` did not enforce the full evidence contract; ordinary non-reproduction dismissed findings | agents/verifier.py | The phrase heuristics are DELETED; refutation uses the SAME trusted validator — only `absence_proven` (a declared absence assertion verified the claimed mechanism cannot occur: a deterministic contradiction) refutes; ordinary non-reproduction, unrelated successful commands, bare "ok" results and incomplete records are INCONCLUSIVE and leave findings disputed; explicit human adjudication remains the other refutation path | `test_bare_ok_result_is_not_refutation` (FAILED on 1.0.3: false_positive), `test_incomplete_record_never_refutes`, `test_intermittent_defect_stays_disputed`, `test_wrong_finding_identity_never_refutes`, `test_absence_proof_still_refutes` | "ok" refuted | **Repaired** |
| CR-046 | The API substituted "local-operator (undisclosed)"; justification acceptance was length-only; supporting evidence was optional — critical findings could be dismissed without substantive evidence or declared authority | api/routes_findings.py, audit/findings.py | No anonymous fallback exists: gate-relevant statuses require an explicitly DECLARED authority (`declared_local_operator` / `authenticated_identity`, recorded verbatim so self-declared local authority stays distinguishable); proven-claim statuses (verified_defect, false_positive, verified_repair) require SUBSTANTIVE supporting evidence (`evidence_note` ≥ 15 chars ≥ 3 distinct words); justifications must be meaningful (≥ 20 chars, ≥ 5 distinct words — "ok ok ok ok ok" and "aaaa…" are rejected); accepted_risk deliberately requires authority + justification but NOT proof evidence (accepting a risk is not proving a finding false); evidence and authority persist with every adjudication row | `test_missing_identity_rejected` (FAILED on 1.0.3: 200 anonymous), `test_meaningless_justification_rejected` (FAILED on 1.0.3), `test_missing_evidence_for_dismissal_rejected` (FAILED on 1.0.3), `test_missing_authority_rejected` (FAILED on 1.0.3), `test_accepted_risk_requires_authority_not_proof`, `test_legitimate_evidence_backed_adjudication` | anonymous dismissal | **Repaired** |
| CR-047 | The finding status updated BEFORE the adjudication insert, with no transaction — a DB failure left a changed status without the audit record; concurrent adjudications raced on stale states | audit/findings.py, db/database.py | `adjudicate_finding` runs entirely inside ONE `BEGIN IMMEDIATE` transaction (new `Database.transaction()` context manager; `execute()` defers commit inside an open transaction): the current status is re-read INSIDE the transaction (concurrent writers serialize and re-validate against the committed state), the update and the append-only history insert commit or roll back TOGETHER, and events publish only after commit | `test_history_failure_rolls_back_status` (FAILED on 1.0.3: status changed with no audit row), `test_concurrent_conflicting_transitions_serialize` (two independent connections; the second re-validates against the committed state and is refused) | non-atomic | **Repaired** |
| CR-048 | Authorization carried no immutable snapshot identity or normalized destination; job_key/scope were stored but never validated per request; explicit proxy routing bypassed the policy; the ContextVar was not scoped to a manager instance | ai/manager.py | `InferenceAuthorization` now binds manager instance id, normalized destination (scheme://host:port/base), explicit proxy routing and repository snapshot; `inference_context` auto-binds destination+proxy from the authorized provider; EVERY chat attempt validates: request-carried `expected_job_key` against the context (cross-job misuse refused), `expected_snapshot_id` (cross-snapshot refused), endpoint mutation (normalized destination drift refused), proxy enable/change without re-authorization refused, foreign-manager contexts refused, stale generation refused (CR-037); local inference stays convenient under explicit authorization | `test_cross_job_request_identity_refused` (impossible on 1.0.3), `test_cross_snapshot_request_refused` (FAILED on 1.0.3), `test_endpoint_mutation_refused` (FAILED on 1.0.3), `test_proxy_enablement_without_authorization_refused` (FAILED on 1.0.3), `test_foreign_manager_context_refused` (FAILED on 1.0.3) | ambient context only | **Repaired** |
| CR-049 | Standalone re-verification and repair-proposal endpoints had NO authorization context (the 1.0.3 fail-closed manager rejected them); the verify route ALSO wiped verification_json up front, destroying recorded risk acceptance even on failure, and contained a latent `engine_factory()()` double-call crash | api/routes_findings.py, agents/verifier.py, audit/repair.py | The verify route establishes its own scoped context (job_key `verify:{id}`, snapshot-bound, transmission consent inherited ONLY from the original audit's recorded job configuration); repair proposals run inside their own `repair:finding:{id}` context bound to the named provider and snapshot; authorization refusals surface as 403 (the verifier propagates ProviderError ONLY when standalone verification requests it — the audit-engine path is unchanged); prior verification/adjudication evidence is never wiped before verification; the double-call crash is fixed | `test_standalone_verify_surfaces_authorization` (FAILED on 1.0.3: route crashed), `test_standalone_verify_reaches_inference` (FAILED on 1.0.3: route crashed), plus prior-evidence-preservation assertion | crashed / wiped evidence | **Repaired** |
| CR-050 | The transition table contained "repaired" — a status absent from the vocabulary — while the real repair statuses (verified_repair, unverified_repair) were unrepresented | audit/findings.py, audit/qualification.py | ONE authoritative vocabulary: the nonexistent status is gone; the repair lifecycle is modeled (verified_defect → unverified_repair → verified_repair, with recurrence paths back to verified_defect/suspected_defect); verified_repair REQUIRES recorded evidence; the qualification findings gate accounts for every status — an unverified repair blocks critical/high (a patch proposal is not a verified fix) and verified_repair resolves only with recorded repair evidence; API, verifier, reports, frontend and qualification share the same semantics | `test_transitions_cover_every_status` (FAILED on 1.0.3: "repaired" present, repair statuses missing), `test_repair_lifecycle` (FAILED on 1.0.3) | broken vocabulary | **Repaired** |
| CR-051 | `record_agent_review` added the reviewer to agents_json even when fully=False, and qualification inferred role completion from membership + aggregate file state — a complete review by one agent concealed an incomplete review by another | coverage/tracker.py, agents/orchestrator.py, audit/qualification.py | PER-ROLE inspection states (`coverage.role_states_json`, migration 25): each role accumulates its own delivered-vs-acknowledged chunk spans (accurate multi-chunk merging, dedupe, coalescing); role completion = the role's acknowledged spans COVER all delivered spans — never inferred from another reviewer's work; the orchestrator records the ACTUAL delivered chunks with each acknowledgement; duplicate acknowledgements are rejected; qualification's work matrix validates per-role completion from these states (legacy rows fall back to the aggregate signal) | MANDATORY regression `test_partial_review_of_one_role_blocks_qualification` (FAILED on 1.0.3: aggregate concealed B's excerpt-only review), `test_completion_after_full_second_review`, `test_aggregate_state_does_not_leak_between_roles` | membership + aggregate | **Repaired** |
| CR-052 | `set_verification_state` REPLACED ai_state with awaiting_verification/verification_completed, and qualification accepted verification_completed as complete inspection — verifying one finding converted a partially examined file into apparently complete AI coverage | coverage/tracker.py, audit/qualification.py | Verification progress lives in a SEPARATE column (`coverage.verification_state`, migration 25) and NEVER touches ai_state; qualification's COMPLETE_STATES no longer contains verification_completed — inspection completeness and verification progress are independent dimensions; reports/frontend unchanged (ai_state semantics preserved) | `test_verification_never_raises_inspection_coverage` (FAILED on 1.0.3: partial → complete), `test_qualification_ignores_verification_completed` (FAILED on 1.0.3) | verification inflated coverage | **Repaired** |
| CR-053 | After a structured response parsed successfully, EVERY context-group item was marked completed — even with empty examination lists, omitted files or unacknowledged chunks | agents/orchestrator.py | Completion derives from REQUIRED WORK: an item completes only when its file was acknowledged in that batch (empty-but-valid reports satisfy nothing); unacknowledged items stay PENDING with bounded retries and are reported UNRESOLVED after the bound; agent runs finish `partial`, never `completed`, when required work is unresolved; duplicate acknowledgements are rejected without double-counting; recovery resumes unfinished work with valid findings intact | `test_empty_examination_list_completes_nothing` (FAILED on 1.0.3: completed), `test_only_acknowledged_items_complete` (FAILED on 1.0.3), `test_duplicate_acknowledgements_are_harmless`, plus the 1.0.2-era resume test updated to the honest contract | parse = completion | **Repaired** |
| CR-054 | `RepairEngine.propose` passed `self` (the RepairEngine) to `ask_json` instead of the constructed Agent — `agent.complete()` does not exist on the engine, so patch proposals could NEVER reach inference | audit/repair.py | `ask_json` receives the configured agent; the proposal lifecycle closes agent-run records honestly (completed / failed with reason / cancelled); the CR-049 authorization context wraps proposal inference; an API-level regression drives the REAL propose → ask_json → agent → manager.chat → authorization path (only the provider HTTP layer is a protocol fixture — propose and ask_json are NOT mocked) and produces a valid persisted patch | `test_proposal_reaches_real_inference` (FAILED on 1.0.3: inference unreachable), `test_failed_proposal_closes_agent_run` (FAILED on 1.0.3: run left "running") | engine passed as agent | **Repaired** |
| CR-055 | `_validate_diffs` returned errors that `propose` ignored — invalid patches (traversal, mismatched paths, empty diffs) were persisted | audit/repair.py | Validation is ENFORCED before persistence: unsafe paths (safe_relative_path), unsupported operations, empty diffs, malformed unified diffs (missing ---/+++ headers), declared-path vs diff-target disagreement (a/ b/ prefixes normalized), undeclared diff targets, empty modifications, and applicability (removed lines must exist in the current file — whitespace-normalized pre-check; exact application remains gated on the sandbox tier); invalid proposals raise with clear diagnostics (API 422) and nothing is persisted | `test_traversal_rejected`, `test_mismatched_diff_target_rejected` (FAILED on 1.0.3: accepted), `test_nonexistent_target_rejected`, `test_empty_modification_rejected` (FAILED on 1.0.3), `test_malformed_diff_rejected` (FAILED on 1.0.3), `test_non_applicable_hunk_rejected` (FAILED on 1.0.3), `test_invalid_proposal_not_persisted` (FAILED on 1.0.3) | errors ignored | **Repaired** |

## Integrated re-audit (CR-001 … CR-055 as production workflows)

Twelve end-to-end workflow traces were re-examined; the new-defect and
repair evidence for each:

1. **Ingestion → immutable snapshot** — suites unchanged and green; no new gaps.
2. **Planning → chunk delivery → acknowledgement → coverage** — the CR-053
   completion contract + CR-051 per-role states now persist through the
   engine's checkpoint/resume path (resume test updated to the honest
   contract and passing).
3. **AI finding creation → evidence verification** — full evidence chain
   (grounded range + independent proof) re-verified; adversarial negatives
   for AI-text reproduction, weak corroboration (CR-041) unchanged.
4. **Reproduction execution → confirmation or refutation** — one trusted
   validator (CR-044/045) governs BOTH directions; runner-record binding
   cross-checked against the durable `test_runs` store.
5. **Human adjudication → release qualification** — atomic transitions with
   declared authority and evidence (CR-046/047); accepted_risk persists in
   the qualification-consumed format; verified_repair/unverified_repair now
   accounted by the gate (CR-050).
6. **Standalone verification and repair → inference authorization** — both
   endpoints establish explicit contexts (CR-049); the repair path reaches
   REAL inference through ask_json → agent → manager.chat (CR-054) with
   patch validation before persistence (CR-055).
7. **Test execution → classification → qualification** — unchanged, green.
8. **Analyzer execution → evidence provenance** — `analyzer_runs` binding
   (CR-041) unchanged and green.
9. **Benchmarks → ground-truth scoring** — deterministic track reproduced
   (recall 0.4, 138 control FPs); AI track honestly not executed.
10. **GitHub preview → authorized execution** — two-phase consent,
    replay protection and uncertain-outcome recording unchanged.
11. **Cancellation and crash recovery** — reservation recovery (CR-040)
    idempotent; job recovery re-queues through engine stages that
    re-establish per-job authorization; repair proposals close agent-run
    records on failure/cancellation (CR-054).
12. **Install, startup, shutdown, upgrade** — migrations through 25 applied
    on fresh and migrated databases; clean-extraction boot re-verified for
    the 1.0.4 package.

### Additional defects found and fixed during the integrated re-audit

- **Qualification gate repair accounting**: the findings gate treated
  `verified_repair` like an unresolved defect; it now resolves only with
  recorded repair evidence, and `unverified_repair` blocks critical/high.
- **Stale duplicate method definitions** (a verifier proof method and the
  pre-CR-046 `adjudicate_finding`) shadowed their 1.0.4 replacements in
  module scope; both removed — a concrete instance of why the audit demands
  whole-call-chain inspection rather than isolated unit evidence.
- **Test-order dependence** in the v4 suite (snapshot-id hardcoding in a
  helper) — fixed by binding records to the finding's actual snapshot.
- **Latent `engine_factory()()` crash** in the 1.0.3 standalone verify route
  (fixed as part of CR-049).

## Verification summary

- pytest: **314 passed, 2 skipped** · ruff clean · bandit 21 LOW / 0 MEDIUM /
  0 HIGH · vulture 0
- Machine self-audit verdict: NOT QUALIFIED (honest, never overridden — see
  RELEASE_QUALIFICATION_REPORT.md)
