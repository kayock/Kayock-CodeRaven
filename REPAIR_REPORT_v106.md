# REPAIR REPORT — Kayock CodeRaven 1.0.6

**Date:** 2026-11-30 · **Baseline:** 1.0.5 · **Scope:** findings CR-067 …
CR-077 from the sixth independent inspection of the actual 1.0.5 archive,
plus the mandatory conservative-classification architectural policy and the
integrated re-audit of CR-001 … CR-077.

Suite: **391 passed, 3 platform-skipped** (40 new tests in
tests/test_cr_repairs6.py; superseded contracts migrated across v1/v3/v4/v5
suites). Demonstration: **39 of the 40 new regressions FAIL against the
pristine 1.0.5 archive** and pass on 1.0.6. ruff clean; bandit 20 LOW / 0
MEDIUM / 0 HIGH; vulture 0.

## Architectural policy: conservative evidence classification

Implemented as specified in docs/EVIDENCE_CLASSIFICATION.md and enforced
consistently across evidence evaluation, verification verdicts, the API and
qualification: observed execution facts (1) are distinguished from
deterministic analyzer findings (2), AI hypotheses (3), supporting evidence
(4), independent defect proof (5) — now exclusively the trusted-harness
analyzer rule — refutation (6, human adjudication only), human adjudication
(7), accepted risk (8) and inconclusive evidence (9). No universal
automatic verification mechanism for arbitrary defects was invented;
unresolvable claims retain unresolved statuses.

## New-findings matrix (CR-067 … CR-077)

| ID | Root cause (verified) | Affected source | Repair | Regression evidence | 1.0.5 behavior | Status |
|---|---|---|---|---|---|---|
| CR-067 | `output_contains`/`exit_status` matches classified `reproduced` and auto-verified defects — an arbitrary command printing a marker proved the claim | agents/evidence.py, agents/verifier.py | Observed facts vs proven claims separated: generic matches classify `behavior_observed` → `requires_human_review` (supporting evidence recorded); trusted-harness `analyzer_rule` evaluator (application-controlled rule re-established on the exact snapshot) is the only automatic defect-proof path (`harness_established` → `trusted_harness_rule` proof); `evaluator v2` labels every result with an `observed_fact`; spec vocabulary v2 | MANDATED regression `test_marker_without_execution_never_verifies` (FAILED on 1.0.5: auto-verified), `test_generic_observation_with_ai_confirmation_needs_adjudication` (FAILED on 1.0.5), positives `test_harness_rule_establishes_defect`, `test_harness_rule_not_firing_is_inconclusive` | arbitrary output verified defects | **Repaired** |
| CR-068 | `output_not_contains` on complete capture classified `absence_proven` → `false_positive` — one run's missing marker dismissed findings | agents/evidence.py, agents/verifier.py | Automatic absence classification REMOVED; ordinary non-reproduction and absence observations are `inconclusive`; `_refutation_proof` returns None for executed evidence (documented); dismissal only via human adjudication (tested through the real adjudication API) | `test_unrelated_successful_command_inconclusive`, `test_missing_marker_never_false_positive`, `test_intermittent_defect_not_dismissed_by_one_run`, `test_absence_proof_still_refutes` (renamed semantics; all FAILED on 1.0.5: auto-false-positive) | missing marker dismissed | **Repaired** |
| CR-069 | `absence_symbol` substring search treated arbitrary text absence as deterministic contradiction | agents/evidence.py | Syntax-aware Python resolution via AST (defs, classes, assignments, imports/aliases, dotted names); unsound resolution (syntax errors) → inconclusive; aliases/imports count as defined names; results are observed facts with explicit caveats about aliases, dynamic dispatch, generated code and cross-file references; an unrelated missing symbol never dismisses | `test_ast_resolution_observed_facts` (new capability), `test_unrelated_missing_symbol_never_dismisses` (FAILED on 1.0.5: dismissed), `test_dynamic_binding_documented_not_disproven` | substring absence dismissed findings | **Repaired** |
| CR-070 | The command was supplied separately at execution; no persisted plan; network policy could differ from the preview; arbitrary runs could attach retroactively | api/routes_findings.py, db, testing/runners.py | Complete immutable execution plans (`reproduction_plans`, migration 27): finding/snapshot/job/spec pinned hash/exact command/environment/isolation policy/resource limits/network authorization frozen with `plan_hash`; approval required; execution consumes the approved plan exactly (the endpoint accepts NO command); atomic claiming via `Database.execute_rowcount` (replay → 409, concurrent claims → exactly one wins); stale/voided plans rejected; run rows bind `plan_id` | `test_command_substitution_rejected` (FAILED on 1.0.5), `test_network_policy_frozen_in_plan`, `test_replay_and_concurrent_execution_refused` (FAILED on 1.0.5), `test_stale_voided_plan_refused`, `test_unattached_execution_record_rejected` (FAILED on 1.0.5), E2E replay assertion | free-form execution | **Repaired** |
| CR-071 | `EXECUTION_STATUSES_SUITABLE` included `failed` — infrastructure failures satisfied generic assertions | agents/evidence.py | Suitable = completed WITH an observed exit; `execution_incomplete` classification for refused/cancelled/interrupted/no-exit records; record-time AND proof-time enforcement | `test_missing_executable_never_satisfies_assertions` (FAILED on 1.0.5: exit 127 satisfied), `test_interrupted_execution_not_suitable` (FAILED on 1.0.5) | failed runs produced evidence | **Repaired** |
| CR-072 | Symlinked parent directories passed artifact checks; check-then-read races split verification and consumption | agents/evidence.py | Full-path component symlink discipline from the execution-owned artifact directory (recorded in the runner manifest); single-descriptor access (O_NOFOLLOW) hashing and reading through the same fd; regular-file identity via fstat; containment re-verified after resolution; EVERY artifact validated unconditionally at proof time | `test_symlinked_parent_directory_rejected` (FAILED on 1.0.5: passed the check), `test_symlinked_parent_with_forged_manifest_rejected` (FAILED on 1.0.5), `test_unrelated_execution_directory_rejected` | parent symlinks accepted | **Repaired** |
| CR-073 | HTTPException raised inside a broad `except Exception` → intended 4xx became 500 with internal details | api/routes_findings.py | `except HTTPException: raise` ordering; ProviderError → 403 with accurate message; internal failures → 500 with exception CLASS only (no details); authoritative execution records preserved on failure | `test_refused_sandbox_reports_422_not_500` (FAILED on 1.0.5: 500), `test_invalid_specification_reports_422`, `test_internal_error_500_without_internal_details` (FAILED on 1.0.5: leaked), `test_expired_claim_is_409_not_500` | 4xx → 500 leaks | **Repaired** |
| CR-074 | `reproduction_execute` called `verify_finding` without the standalone authorization context — refused inference was suppressed as "unavailable" | api/routes_findings.py, agents/verifier.py | Deterministic-only re-verification by default (`allow_ai=False`, labelled `deterministic_only`); AI re-verification routed through the SAME authorized standalone chain (recorded provider/model/destination binding, consent check) and labelled `ai_verified`; authorization failures surface as 403 — never suppressed, never silently transmitted | `test_ai_reverification_with_real_provider` (FAILED on 1.0.5 — no authorized path), `test_refused_authorization_surfaced_not_suppressed` (FAILED on 1.0.5: silent), `test_deterministic_default_without_provider` | unauthorized/suppressed inference | **Repaired** |
| CR-075 | Scope verification walked the staging tree — successful deletions were invisible and undeclared deletions unflagged | audit/repair.py | Complete before/after manifests: created/modified/deleted computed separately (content + size + permission bits); exact agreement with the APPROVED operations required; undeclared deletions rejected; failed deletions reported | `test_legitimate_single_file_deletion_applies` (FAILED on 1.0.5: failed), `test_mixed_create_modify_delete_applies` (FAILED on 1.0.5), `test_failed_deletion_reported` (FAILED on 1.0.5) | deletions invisible | **Repaired** |
| CR-076 | `patch_hash` was computed at APPLICATION time; proposals carried no integrity binding; rejected/stale patches could apply | audit/repair.py | `_patch_validation_hash` binds exact text + target manifest + operation types + snapshot identity AT PROPOSAL VALIDATION (atomic insert); apply REQUIRES it (legacy/missing → refuse until revalidated+reapproved), reloads authoritative state under the lock, refuses rejected proposals, revalidates the bound hash before applying | `test_propose_binds_validation_hash` (FAILED on 1.0.5), `test_mutation_between_proposal_and_application_refused` (FAILED on 1.0.5), `test_missing_validation_hash_refused` (FAILED on 1.0.5), `test_rejected_patch_refused_without_renewed_authorization` (FAILED on 1.0.5) | late integrity | **Repaired** |
| CR-077 | No chronology enforcement; spec hash derived at recording time, not pinned at approval; same-job/same-snapshot substitution possible | agents/verifier.py, db | `spec_hash` pinned at approval (migration 27; legacy unpinned specs marked `legacy_unpinned` — re-approval required); plan approval and execution start/completion identities persisted; strict chronology validated at record AND proof time; run records without plan binding rejected; revoked/modified specifications rejected | `test_execution_before_assertion_rejected` (FAILED on 1.0.5: accepted), `test_revoked_approval_rejected` (FAILED on 1.0.5), `test_modified_specification_rejected` (FAILED on 1.0.5), `test_legacy_unpinned_specification_rejected` (FAILED on 1.0.5), `test_same_job_evidence_substitution_rejected` (FAILED on 1.0.5) | no chronology | **Repaired** |

## Integrated re-audit (CR-001 … CR-077) — additional genuine defects found and repaired

1. **Multi-section unified-diff parsing collapsed sections** — a `---`
   header following a COMPLETE section reused the section, and blank
   separator lines inflated hunk line counts; both produced wrong
   validation results for exactly the multi-file patches CR-061 was meant
   to secure. Fixed (new-section-on-complete-header; blank lines are
   context only while a hunk still expects lines).
2. **`Database.execute` returned lastrowid, not rowcount** — the atomic
   plan-claim guard was incorrect. Added `execute_rowcount` and used it for
   the transition guard.
3. **`sorted()` over manifest dicts** raised TypeError for 3+ file patches
   in the validation-hash binding. Fixed with an explicit key.
4. **Reproduction plan resource limits were persisted but never honored** —
   `run_command` now executes under the approved plan's frozen limits.
5. Test-contract migration: every superseded v1/v2 evidence contract in
   the regression suites was migrated to the 1.0.6 conservative policy —
   the suites now exercise the new semantics end to end, including
   adjudication-based dismissal through the real adjudication API.

## Verification summary

- pytest: **391 passed, 3 skipped** · ruff clean · bandit 20 LOW / 0 MEDIUM
  / 0 HIGH · vulture 0
- Demonstration against pristine 1.0.5: 39/40 new regressions FAIL
- Machine self-audit verdict: NOT QUALIFIED (honest, never overridden)
- Trust boundaries updated: docs/EVIDENCE_PROVENANCE.md §1.0.6;
  classification specification: docs/EVIDENCE_CLASSIFICATION.md
