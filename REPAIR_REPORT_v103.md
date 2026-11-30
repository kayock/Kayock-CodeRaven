# REPAIR REPORT — Kayock CodeRaven 1.0.3

**Date:** 2026-11-30 · **Baseline:** 1.0.2 · **Scope:** findings CR-035 …
CR-043 from the third independent inspection (several incomplete repairs of
earlier findings) plus the mandatory cumulative re-audit of CR-001 … CR-043.

Suite: **268 passed, 2 platform-skipped** (37 new adversarial tests in
tests/test_cr_repairs3.py). Key v3 tests demonstrably FAILED against 1.0.2
during development (noted per row). ruff clean; bandit 21 LOW / 0 MEDIUM /
0 HIGH; vulture 0.

## New-findings matrix (CR-035 … CR-043)

| ID | Root cause (verified) | Affected source | Repair | Regression evidence | 1.0.2 behavior | Status |
|---|---|---|---|---|---|---|
| CR-035 | `_independent_proof` accepted ANY nonempty `finding.reproduction` string — a field the orchestrator fills directly from AI output. A suggested procedure is not an executed one | agents/verifier.py, agents/base.py, agents/orchestrator.py | Reproduction PROPOSALS (AI text) and EXECUTIONS are now separate: proof requires `reproduction_evidence_json` recorded ONLY via `record_reproduction_execution` (command, environment, isolation tier, expected vs actual behavior, exit status, artifacts, executed_at, authorized_by) and BOUND to the exact snapshot_id and finding uid; executing repository code requires recorded authorization and a declared isolation tier; without independent proof the finding stays suspected | `test_ai_reproduction_text_never_verifies` (FAILED on 1.0.2: verified), `test_executed_reproduction_verifies`, `test_reproduction_binding_wrong_snapshot_rejected`, `test_reproduction_missing_fields_rejected`, `test_recorder_requires_authorization_and_fields` | AI text = proof | **Repaired** |
| CR-036 | The refuted branch validated the ORIGINAL finding's `evidence_in_source` flag, never the refutation evidence itself; invented refutation + confidence ≥ 0.7 dismissed genuine findings | agents/verifier.py `apply_verdict` | Refutation evidence is independently grounded (`_refutation_grounding`: full-text + cited-range containment, recorded in the verification record); false_positive now requires INDEPENDENT refutation proof — an executed non-reproduction record, or recorded human adjudication; confidence scores and AI agreement never dismiss; grounded-but-unproven refutations stay disputed | `test_fabricated_refutation_evidence_disputed_not_dismissed` (FAILED on 1.0.2: false_positive), `test_irrelevant_genuine_excerpt_disputed`, `test_grounded_but_unadjudicated_refutation_disputed`, `test_executed_non_reproduction_establishes_false_positive`, `test_human_adjudicated_refutation_establishes_false_positive` | invented evidence dismissed | **Repaired** |
| CR-037 | ONE shared mutable `self._authorization` dict on ProviderManager; concurrent jobs overwrote/cleared each other; stored job_id never enforced per request | ai/manager.py, audit/engine.py | Authorization is an IMMUTABLE `InferenceAuthorization` carried in a ContextVar (`manager.inference_context(job_key=…)`), bound to exact provider, model, destination policy and scope; every task spawned inside inherits ONLY its own context — no cross-job inheritance, no shared mutation, completion/cancellation of one job cannot touch another; REVALIDATED before every retry and after acquiring the concurrency slot; provider configuration changes bump a generation counter that invalidates every existing context (stale = refused); structured-output repair, verification, benchmarks and resumed jobs run inside their own contexts | `test_concurrent_jobs_different_model_permissions` (impossible to express safely on 1.0.2), `test_parallel_tasks_no_cross_job_contamination` (FAILED on 1.0.2: shared dict), `test_stale_context_after_provider_reconfiguration`, `test_job_completion_cannot_clear_another_jobs_context` | shared dict | **Repaired** |
| CR-038 | The loopback branch returned BEFORE provider/model binding — a local destination bypassed explicit selection restrictions | ai/manager.py `_authorize_inference` | Identity checks (provider, model, context validity/generation) are enforced FIRST for EVERY destination class; then normalized destination validation (scheme http/https, hostname, port, base path via urllib.parse — malformed URLs refuse); loopback stays convenient but never bypasses identity; authorized LAN inference documented (docs/SECURITY.md §10) | `test_loopback_provider_switch_refused` (FAILED on 1.0.2: allowed), `test_malformed_url_refused`, `test_non_http_scheme_refused`, `test_endpoint_port_and_path_normalized` | loopback bypass | **Repaired** |
| CR-039 | Role coverage = role appears in ≥ 1 file's agents_json — a reviewer assigned 100 files that examined 1 passed | audit/qualification.py, audit/engine.py | The engine PERSISTS the expected role-by-file work-unit matrix at prepare time (checkpoint `expected_role_work`); qualification validates ACTUAL work against the persisted plan as an INDEPENDENT check (evaluated even when aggregate coverage is incomplete): each (role, file) unit must show the role in agents_json AND a complete coverage state; partial/failed agent activity satisfies nothing (no review recorded → missing); authorized exclusions and specialist sub-scopes are legitimately absent; re-qualification of resumed jobs validates against the ORIGINAL plan | `test_specialist_one_of_many_assigned_files_fails` (1.0.2: passed), `test_full_specialist_scope_passes`, `test_specialist_subset_scope_is_legitimate`, `test_partial_specialist_activity_cannot_count`, `test_authorized_exclusions_are_not_expected_work` | 1-file review passed | **Repaired** |
| CR-040 | chat's loop handled only CancelledError/ProviderError/HTTPX errors — unexpected exceptions from parsing/callbacks/streaming left reservations open forever | ai/manager.py `chat` | Catch-all `except Exception`: reconciles the reservation conservatively (usage kind `unknown` — the provider may have processed the request) and re-raises the ORIGINAL failure untouched; idempotent `state='open'` guard prevents duplicate charges when cancellation and exception cleanup overlap; `recover_abandoned_reservations(max_age)` implements the documented crash policy (open reservation with no usage record older than max_age → reconciled with an estimated unknown-certainty record; runs at manager startup; idempotent) | `test_unexpected_exception_reconciles_reservation` (FAILED on 1.0.2: reservation left open), `test_recovery_of_abandoned_reservations` (+ idempotency) | reservations leaked | **Repaired** |
| CR-041 | Analyzer corroboration matched origin_type != 'ai' + category + nearby range — an unrelated same-category finding at a neighboring line from an analyzer that never ran "proved" an AI claim | agents/verifier.py `_independent_proof` | Provenance required: origin_type == 'analyzer' (authenticated deterministic output only), the identified analyzer must have a RECORDED successful run for the SAME JOB (new durable `analyzer_runs` table, populated by the static stage — migration 24), rule SEMANTICS must map to the claimed category (RULE_CATEGORY_MAP — a ruff style finding cannot prove a security claim), invalidated analyzer findings (false_positive/disputed/inconclusive) excluded, evidence bound to the same snapshot AND same job (stale cross-job evidence excluded), overlap tolerance ±3 retained; the corroboration record states the tool establishes only what its rule checks | `test_neighbor_finding_without_provenance_rejected` (FAILED on 1.0.2: accepted), `test_wrong_semantics_rejected`, `test_invalidated_analyzer_finding_rejected`, `test_distant_location_rejected` | weak corroboration | **Repaired** |
| CR-042 | `POST /api/findings/{id}/status` updated the DB directly — no transition policy, no justification, no authority record; arbitrary updates bypassed release gates | api/routes_findings.py, audit/findings.py, db/database.py | Centralized `adjudicate_finding` (audit/findings.py): validates transitions against `FINDING_STATUS_TRANSITIONS`, requires adjudicator identity + meaningful justification (≥ 10 chars), persists an append-only `adjudications` audit-trail row, records accepted_risk in the EXACT format the qualification gate consumes (`verification_json.risk_acceptance.authorized_by/justification`), gate-relevant statuses record manual adjudication in verification_json; re-verification never erases adjudication history; no external authentication introduced — the API stays local-only with per-request declared operator authority (documented) | `test_dismiss_high_severity_without_justification_rejected` (FAILED on 1.0.2: silently updated), `test_valid_adjudication_persists_trail`, `test_invalid_transition_rejected`, `test_accepted_risk_format_consumed_by_qualification`, `test_reverification_preserves_adjudication_history` | arbitrary updates | **Repaired** |
| CR-043 | httpx clients disabled redirects but INHERITED environmental proxies — HTTP(S)_PROXY/ALL_PROXY could silently route source-bearing traffic through an unintended host | ai/openai_compat.py, ai/ollama.py, config.py | All provider HTTP clients built with `trust_env=False` (environment can never route or authenticate inference traffic); explicit per-provider `proxy` config field honored ONLY when explicitly configured and documented; same policy for model discovery and inference (both client constructions); destination classification/authorization unchanged and applied to both paths | `test_clients_never_inherit_env_proxies` (FAILED on 1.0.2: inherited), `test_env_proxies_do_not_change_construction` (HTTP_PROXY/HTTPS_PROXY/ALL_PROXY set), `test_explicit_proxy_honored_when_configured` | env proxies inherited | **Repaired** |

## Mandatory cumulative re-audit (CR-001 … CR-043) — results

- **Alternate API paths**: grep-verified — no other route or module mutates
  finding status (dedup bumps merged_count only). All manual transitions now
  flow through `adjudicate_finding`.
- **Job recovery & authorization**: recovery re-runs stages through the
  engine, which re-creates job-scoped contexts per stage — resumed jobs
  cannot inherit another job's (or a stale) authorization; re-qualification
  uses the persisted expected-role matrix from prepare.
- **Provider configuration changes**: providers are (re)configured only via
  the config file at process start (no hot-reload route exists); the
  generation counter invalidates any context created before a manager
  reload, and stage-level re-authorizations cover restarts.
- **Verification context leak (NEW DEFECT FOUND + fixed)**: the 1.0.3
  verification stage's context manager did not exit on exception — wrapped
  in try/finally so a raising verification loop cannot leak verification
  authorization into later stages of the same task.
- **Benchmark integrity**: benchmark inference flows through engine stages
  (job-scoped contexts); ground-truth staging scan + strict scorer
  unchanged; deterministic track reproduced (recall 0.4, 138 control FPs).
- **Token accounting**: atomicity/idempotency re-verified across two
  connections; exception-safe reconciliation added (CR-040).
- **Sandbox containment**: pgid-capture, exact-arg bwrap, bounded captures
  and capability probe all re-verified by the existing suites; no bwrap in
  this environment (fail-closed refusal demonstrated; construction exact-
  arg-tested).
- **Static analyzer execution**: bounded capture + group kill + scratch HOME
  intact; `analyzer_runs` provenance added WITHOUT changing analyzer
  behavior.
- **GitHub action authorization**: two-phase consent, replay protection and
  uncertain-outcome recording unchanged.
- **Database transaction integrity**: BEGIN IMMEDIATE for budget
  operations; migration 24 (findings.reproduction_evidence_json,
  analyzer_runs, adjudications) applied cleanly on fresh and migrated DBs.
- **Frontend/API consistency**: escaping suites green; health/version at
  1.0.3; adjudication responses carry adjudicator + recorded flags.
- **Test-quality review**: adversarial negatives added for EVERY
  security-sensitive repair above; several weak 1.0.2 assertions were
  replaced by exact-contract assertions (e.g. substring bwrap matching was
  already fixed in 1.0.2; the 1.0.2 reproduction-as-proof test is now the
  CR-035 negative test); session-fixture hygiene fixed (stub providers are
  cleaned up so tests cannot contaminate later scenarios — this pollution
  was itself a test-quality defect found during the cycle).

## Files touched

coderaven/agents/verifier.py · coderaven/agents/base.py (reproduction field
semantics documented) · coderaven/ai/{manager.py, openai_compat.py, ollama.py} ·
coderaven/audit/{engine.py, findings.py, qualification.py} ·
coderaven/api/routes_findings.py · coderaven/config.py ·
coderaven/db/database.py (migration 24) · tests/test_cr_repairs{,2,3}.py

## Verification summary

- pytest: **268 passed, 2 skipped**
- ruff: All checks passed · bandit: 21 LOW / 0 MEDIUM / 0 HIGH · vulture (90 %+): 0
- Package tier: clean-extraction suite + boot from the 1.0.3 zip
