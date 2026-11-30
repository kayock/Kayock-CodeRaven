# REPAIR REPORT — Kayock CodeRaven 1.0.2

**Date:** 2026-11-30 · **Baseline:** 1.0.1 · **Scope:** findings CR-025 …
CR-034 from the second independent inspection, the mandatory re-examination
of every CR-001..CR-024 repair, and additional defects discovered during
that re-examination.

Suite: **231 passed, 2 platform-skipped** (60 new tests in
tests/test_cr_repairs2.py). Several v2 tests demonstrably FAILED against the
1.0.1 code during development (observed, cited per row below).

## New-findings matrix (CR-025 … CR-034)

| ID | Root cause (verified) | Affected source | Repair | Regression evidence | 1.0.1 behavior | Status |
|---|---|---|---|---|---|---|
| CR-025 | Evidence check accepted an 80-char first-line prefix anywhere in the file; AI-supplied `execution_path_possible` treated as execution-path evidence | agents/verifier.py | FULL evidence (whitespace-normalized) must ground in the EXACT cited range (`evidence_in_range`); strict range validation rejects missing/malformed/reversed/out-of-bounds ranges; verification now requires INDEPENDENT proof: deterministic analyzer corroboration (same file+category+overlapping range), a provided reproduction, or recorded human adjudication — the AI boolean is recorded as `ai_reasoning_only` and never satisfies proof; refutation evidence must also ground in real source | `test_prefix_evidence_no_longer_verifies` (FAILED on 1.0.1), `test_truncated_prefix_attempt_blocked`, `test_reversed_range_rejected`, `test_missing_range_rejected`, `test_malformed_range_rejected`, `test_loose_grounding_never_verifies`, `test_analyzer_corroboration_establishes_proof`, `test_human_adjudication_establishes_proof` | 80-char prefix + AI boolean ⇒ verified_defect | **Repaired** |
| CR-026 | Network-enabled bwrap branch combined four flags into ONE argv element (bwrap would fail); the 1.0.1 test used substring matching and missed it — the 1.0.1 "fix" had landed in the wrong file during lint cleanup | testing/sandbox.py, tests/test_cr_repairs.py | Each flag is its own argv element; network mode relaxes ONLY net/uts namespaces — PID/IPC/cgroup/mount isolation retained; test now uses exact list-membership assertions | `test_network_mode_flags_are_separate_argv_elements` (FAILED on 1.0.1), `test_network_mode_retains_other_isolation`, `test_default_mode_full_unshare` | combined arg; weak test | **Repaired** |
| CR-027 | `os.getpgid(proc.pid)` after reaping → ProcessLookupError → fallback no-op; orphaned descendants escaped; Windows claimed tree kill it cannot do | testing/sandbox.py | PGID captured at spawn (start_new_session ⇒ pgid = child pid) BEFORE any wait; killpg(captured pgid) effective after parent reaped (groups persist while members live); final sweep keeps FIRST successful kill metadata; Windows reports `windows_no_tree_kill` honestly | `test_parent_exits_before_children` (orphaned 30 s sleeper killed; FAILED on 1.0.1), `test_timeout_kills_group`, `test_cancel_kills_group`, `test_output_cap_kills_group`, `test_normal_completion_metadata`, `test_windows_honesty` | orphans survived parent exit | **Repaired** |
| CR-028 | Reader threads never joined before results returned; descendants holding inherited pipes could hang or truncate summaries | testing/sandbox.py | Bounded deterministic reader shutdown (`join(3s)` per stream) after group kill closes pipe write-ends; `capture_incomplete` metadata when a detached descendant still holds the pipe (fully contained only by bwrap PID-namespace teardown — disclosed); truncation metadata preserved | `test_repeated_short_lived_commands` (20 runs, complete summaries), `test_high_volume_output_complete_and_capped` | race / possible hang | **Repaired** |
| CR-029 | Unavailable/skipped runners ignored when another passed; unknown/inconsistent outcomes accepted | audit/qualification.py, audit/engine.py | Explicit mandatory (= frameworks detected in the immutable snapshot) / optional (operator-configured) policy: mandatory runner without genuine passing evidence ⇒ fail; optional unavailability ⇒ documented limitation warn; unknown outcomes rejected; count-consistency validation (counts must sum, exit 0 with failed>0 rejected); every mandatory runner required for unconditional qualification | `test_unavailable_mandatory_runner_not_concealed` (FAILED on 1.0.1), `test_unknown_outcome_rejected`, `test_inconsistent_counts_rejected`, `test_exit_zero_with_failed_tests_rejected`, `test_optional_runner_unavailable_is_limitation_only` | passing secondary runner concealed | **Repaired** |
| CR-030 | Coverage gate used a negative incomplete-list; excluded/unsupported/unknown states escaped; scope derived from coverage records; exclusions unauthorized | audit/qualification.py | POSITIVE validation: only `fully_examined`/`verification_completed` count complete; scope derived from the immutable snapshot (+ targets for scoped audits); authorized exclusions require reason+authorized_by, unauthorized ⇒ fail; unknown states ⇒ fail; empty scope ⇒ vacuous fail; required ROLE coverage validated separately from file aggregation (agents_json) | `test_unauthorized_exclusion_fails`, `test_authorized_exclusion_removes_scope`, `test_unknown_state_fails`, `test_vacuous_empty_scope_fails`, `test_role_coverage_checked_separately` | 'excluded' escaped the gate | **Repaired** |
| CR-031 | Findings gate checked only 3 statuses — disputed and INCONCLUSIVE critical/high findings escaped; accepted_risk accepted without authority | audit/qualification.py | Risk-aware matrix: every non-resolved status on critical/high blocks (verified, suspected, human-review, disputed, inconclusive — inconclusive is never a false positive); accepted_risk resolves ONLY with recorded authority (authorized_by + justification, checked per finding); matrix-tested across statuses × severities | `test_unresolved_critical_blocks` (5 statuses, FAILED on 1.0.1 for disputed/inconclusive), `test_inconclusive_is_not_false_positive`, `test_false_positive_does_not_block`, `test_accepted_risk_without_authority_blocks`, `test_accepted_risk_with_authority_warns`, `test_low_severity_same_statuses` | disputed/inconclusive escaped | **Repaired** |
| CR-032 | Transmission consent enforced at selected call sites; no central gate; httpx followed redirects (silent destination change) | ai/manager.py, ai/openai_compat.py, ai/ollama.py, audit/engine.py | ONE fail-closed gate in `manager.chat` (the funnel for agents, verification, structured repair, retries, benchmarks, resumed audits): authorization context binds audit/provider/model, set by the engine per job and cleared after each stage AND on any provider reconfiguration; robust URL classification (loopback / RFC1918-LAN requiring explicit trusted_lan / external requiring allow_external / invalid refused); `follow_redirects=False` on all provider HTTP clients | `test_chat_fails_closed_without_authorization` (FAILED on 1.0.1), `test_chat_loopback_without_context_fails_closed`, `test_authorized_loopback_chat_succeeds`, `test_provider_switch_refused`, `test_lan_requires_explicit_trust`, `test_providers_disable_redirects` | no central gate | **Repaired** |
| CR-033 | Reservation reconciliation and usage recording were separate DB ops; retries could double-count; unknown/failed consumption not represented; BEGIN IMMEDIATE missing for cross-connection safety | ai/manager.py, db/database.py (migration 23) | Atomic idempotent reconciliation: ONE transaction guarded by `state='open'` releases the reservation and records usage (idempotent no-op on retry); usage kinds reported/estimated/unknown/failed/none distinguish certainty; cancellations mid-request record unknown consumption; transport failures record 'failed' estimates conservatively; reserve/reconcile use BEGIN IMMEDIATE — safe across SEPARATE database connections; provider limitations documented in the docstring | `test_reconcile_idempotent` (FAILED on 1.0.1), `test_failed_possible_records_estimate`, `test_none_state_records_nothing`, `test_cross_connection_concurrency` (two Database instances) | double-count risk | **Repaired** |
| CR-034 | `if ids and resolved_model not in ids` — an EMPTY model inventory passed as verified identity | ai/manager.py, audit/engine.py | Four explicit outcomes: model_verified / empty_inventory / empty_inventory_accepted (explicit consent, marked verified=False and announced honestly) / discovery_failed / model_not_offered; engine records an UNVERIFIED warning for consented unverified endpoints | `test_empty_inventory_rejected_without_consent` (FAILED on 1.0.1), `test_empty_inventory_accepted_only_with_consent_and_unverified_flag`, `test_verified_model_status`, `test_failed_discovery_not_verified` | empty inventory = verified | **Repaired** |

## Re-examination of CR-001 … CR-024 (mandatory follow-up) — additional confirmed defects

| Finding | Root cause | Repair | Regression evidence |
|---|---|---|---|
| Analyzer subprocesses buffered UNBOUNDED output and left descendants alive after timeout (same defect class as CR-006/CR-008, surviving in `run_tool`); env defaulted HOME to the operator's real home | analyzers/base.py | `run_tool` now uses `run_command_bounded` (streaming capped capture, pgid-captured group kill, bounded joins) with a throwaway scratch HOME/TMPDIR — never the operator's environment; safe on immutable snapshots (no cwd writes) | `test_analyzer_env_scrubbed_and_bounded`, `test_analyzer_timeout_kills_descendants` |
| bwrap PRESENCE treated as CAPABILITY | testing/sandbox.py | `bwrap_operational()` probe (`--unshare-all --die-with-parent true`) cached; a broken/namespace-less bwrap resolves to refuse instead of a failing sandbox run | `test_bwrap_probe_honest` |
| Uncertain external-write outcomes recorded as clean failures — an operator retry could double-post to GitHub | github/client.py | Timeouts/protocol errors mid-flight ⇒ action status `uncertain` with `outcome_certainty` explaining the write MAY have been applied; clean rejections recorded `definitely_not_applied` (migration 23 column) | code-reviewed; external writes not performed (policy) |
| `run_sandboxed` allowed unbounded per-file disk growth inside sandboxes | testing/sandbox.py | RLIMIT_FSIZE (512 MB/file) + RLIMIT_NOFILE (1024) added to the preexec limits | covered by sandbox suite |
| 1.0.1 test asserted `--unshare-pid` by SUBSTRING — the exact weak-assertion pattern the second audit warned about | tests/test_cr_repairs.py | exact list-membership assertions; kept as the CR-026 regression | `test_network_mode_flags_are_separate_argv_elements` |

## Re-verification of earlier repairs (no defects found in these areas)

- CR-001 tier model & fail-closed behavior — re-confirmed (probe refusal demonstrated in this environment; `resolve_level` network-downgrade path gone).
- CR-002 outcome classes — re-confirmed and extended by CR-029 policy; all five 1.0.1 evidence tests still pass.
- CR-003 location/range validation — superseded and strengthened by CR-025 strict ranges.
- CR-005 scope policy — strengthened by CR-030 positive validation; precedence rule intact.
- CR-009 consent gate — re-confirmed; analyzer risk metadata unchanged; benchmark zero-consent verified.
- CR-010 replay protection — re-confirmed; extended by uncertain-outcome handling.
- CR-011/024 PR ingestion — pagination/error-transparency test still green.
- CR-012 strict provider selection — now layered UNDER the CR-032 central gate (defense in depth).
- CR-015/016/017 chunking and ranges — suite green; trailing-newline fix intact.
- CR-018 durable queues — resume test green.
- CR-020 benchmark isolation — no-deletion test green; run-scoped IDs unchanged.
- CR-021 budget — superseded by CR-033 atomic ledger; old tests updated and green.
- CR-013/014 security.py — zip-dir and Windows-hazard suites green.

## Files touched

coderaven/agents/verifier.py · coderaven/ai/{manager.py, openai_compat.py, ollama.py} ·
coderaven/audit/{engine.py, qualification.py} · coderaven/testing/sandbox.py ·
coderaven/analyzers/base.py · coderaven/github/client.py · coderaven/db/database.py (migration 23) ·
coderaven/config.py · tests/test_cr_repairs.py (contract update) · tests/test_cr_repairs2.py (new)

## Verification summary

- pytest: **231 passed, 2 skipped** (platform-dependent sandbox tiers)
- ruff: **All checks passed** · bandit: 21 findings, all LOW · vulture (90 %+): 0
- Extracted-archive qualification: suite + boot from a clean extraction (package tier)
