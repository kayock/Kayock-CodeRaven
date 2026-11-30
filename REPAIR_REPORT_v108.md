# REPAIR REPORT — Kayock CodeRaven 1.0.8 (final stabilization)

**Date:** 2026-11-30 · **Baseline:** 1.0.7 · **Scope:** findings CR-085 …
CR-089 from the eighth independent inspection. No new features, agents,
evidence categories or architectural layers. Existing functionality,
configuration, user data, model contexts and timeouts preserved.

Suite: **460 passed, 3 platform-skipped** (39 new tests in
tests/test_cr_repairs8.py). Demonstration: **23 of the 39** new regressions
FAIL against the pristine 1.0.7 archive. ruff clean; bandit unchanged
(20 LOW / 0 MEDIUM / 0 HIGH). Packaging qualification now EXECUTES the
CR-085 flow (zero checksum failures verified from a fresh extraction).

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
| CR-085 | 1.0.8 (this report) | **Repaired** - verified manifest-ordered packaging |
| CR-086 | 1.0.8 (this report) | **Repaired** - analyzer containment enforced, fail closed |
| CR-087 | 1.0.8 (this report) | **Repaired** - reports outside snapshots + fingerprint validation |
| CR-088 | 1.0.8 (this report) | **Repaired** - output contracts on all 11 external analyzers |
| CR-089 | 1.0.8 (this report) | **Repaired** - LIVE_QUALIFICATION verified + executable scripts |


## New-findings matrix (CR-085 … CR-089)

| ID | Root cause (verified) | Affected source | Repair | Regression evidence | 1.0.7 behavior | Status |
|---|---|---|---|---|---|---|
| CR-085 | The 1.0.7 archive shipped a STALE SHA256SUMS.sources: the manifest was regenerated AFTER the zip was built, so the archive contained the previous cycle's manifest — `sha256sum -c` produced 23 failures on a clean extraction (reproduced and confirmed before repair) | scripts/package_release.py (new), packaging flow | The mandated ordered flow is now CODE, not procedure: `build_and_verify_release()` generates the manifest only after content is final, excludes the manifest itself and runtime artifacts (`__pycache__`, `.pytest_cache`, `data/`, `*.pyc`, caches), builds the archive, extracts into a FRESH directory, requires ZERO `sha256sum -c` failures, and only then computes the outer checksum. The flow is regression-tested, including detection of the stale-manifest failure mode | `test_packaging_manifest_ordering` (FAILS on 1.0.7: no verification existed), `test_manifest_excludes_runtime_artifacts_and_itself`; the 1.0.8 release itself was packaged through this flow with zero failures | stale manifest shipped | **Repaired** |
| CR-086 | External analyzers executed via `run_command_bounded` with NO OS containment — a scrubbed environment is not a filesystem or network sandbox; analyzers processing untrusted repositories ran with full host access | analyzers/base.py (run_tool), testing/sandbox.py, analyzers/registry.py | Containment enforced at the run_tool boundary for ALL external analyzer execution (audits, probes, benchmarks, trusted-harness evaluations): bwrap strong tier binds the snapshot READ-ONLY, tmpfs scratch, `--unshare-all` unless the analyzer's external-network consent authorized it, scrubbed env + execution-owned writable binds; weak unshare tier only with explicit weak-tier authorization — and repository-code-executing tools (declared `repo_code` risk, e.g. eslint) ALWAYS require strong isolation; NO containment available → FAIL CLOSED (honest `unavailable`, no unrestricted fallback). Native in-process source inspection is explicitly distinguished and unaffected. Containment tier recorded on every AnalyzerResult. The test suite exercises the real code path through a containment stub; ACTUAL kernel enforcement remains UNVERIFIED here (disclosed) | `test_external_analyzers_fail_closed_without_containment` (instrumented: ZERO executions; FAILED on 1.0.7: ran uncontained), `test_native_inspection_runs_without_containment`, `test_repo_code_executors_require_strong_isolation` (FAILED on 1.0.7), `test_bwrap_args_bind_snapshot_readonly` + `test_network_authorized_analyzer_keeps_network_namespaces` (exact argv policy), `test_containment_tier_recorded_on_results`, `test_containment_and_consent_are_separate` | uncontained external execution | **Repaired** |
| CR-087 | Gitleaks wrote `.coderaven-gitleaks.json` INSIDE the analyzed repository and deleted it afterwards — could overwrite/delete a legitimate repository file | analyzers/cli_tools.py, analyzers/registry.py | Reports go to execution-owned temporary directories OUTSIDE the immutable snapshot (unique mkdtemp paths, cleaned up in finally); every analyzer invocation reviewed for equivalent writes (ruff `--no-cache`, eslint no `--cache`, tsc `--noEmit`, others stdout-only — gitleaks was the sole offender); the registry computes a snapshot content fingerprint BEFORE and AFTER each external-analyzer batch — any analyzer write into the snapshot invalidates the ENTIRE batch (fail closed, honest error); trusted-harness single runs get the same validation | MANDATED regression `test_mandated_gitleaks_report_never_touches_snapshot` (repo with a legitimate .coderaven-gitleaks.json — contents and hash UNCHANGED after analysis; report path asserted outside the snapshot; FAILED on 1.0.7: report written into the repo), `test_analyzer_write_into_snapshot_invalidates_batch` (whole-batch invalidation), `test_harness_evaluations_validate_snapshot_immutability` | report wrote into snapshots | **Repaired** |
| CR-088 | Analyzers derived `completed` from accepted exit codes without validating structured output — ruff reported `completed` with ZERO findings when JSON parsing failed (silently clean), semgrep accepted exit 2, shellcheck accepted exit 2/3, pip-audit ignored parse failures | analyzers/cli_tools.py (all 11 external analyzers) | Per-analyzer documented contract enforcement (`_output_problem` + `_finish_failed`): valid exit-code set AND required output schema (ruff/eslint/shellcheck/hadolint/gitleaks JSON lists; bandit/semgrep/pyright/osv/npm-audit objects with required keys; tsc text diagnostics) — malformed, missing, truncated or incomplete output is `failed` with an accurate `error` field, NEVER a clean result or complete coverage; tool-reported scan errors surfaced (bandit/semgrep `errors`); valid zero-finding results remain `completed`; status propagates into qualification and evidence verification (failed analyzers are inconclusive, never confirmations) | `test_ruff_invalid_json_is_never_clean` (FAILED on 1.0.7: fake clean), `test_ruff_empty_output_is_never_clean`, `test_ruff_truncated_output_fails`, `test_ruff_valid_zero_findings_completed`, `test_ruff_genuine_findings_completed`, `test_ruff_config_failure_fails`, `test_semgrep_exit_2_is_failure`, `test_shellcheck_exit_2_is_failure`, `test_tsc_diagnostics_without_parseable_lines_fail`, `test_pyright_missing_schema_fails`, `test_bandit_missing_results_key_fails`, `test_status_propagates_into_evidence_verification` | fake clean results | **Repaired** |
| CR-089 | LIVE_QUALIFICATION.md named non-existent APIs (InferenceManager, build_corpus, /api/jobs/{id}/pause), never requested an actual completion, exposed the host FS read-only in the bwrap example (no confidentiality), and would have silently skipped large files over the indexing limit | LIVE_QUALIFICATION.md, scripts/qualification/* (new) | The doc now names only VERIFIED symbols (ProviderManager(config, db, events=None), AIProviderConfig, generate_corpus, /api/audits/{job_id}/pause, indexing.max_file_size) with a regression test enforcing every documented import/function/route and rejecting the 1.0.7 invented names; discovery actually requests a completion (native `ollama` provider type or OpenAI-compatible /v1, both documented); the bwrap probe demonstrates CONFIDENTIALITY (HOME + /etc tmpfs, network down, bound dir readable); large-file uses a ~1.5 MB context-challenge file or documents explicit temporary indexing-limit authorization; clean-repo testing uses a deliberately constructed fixture; ground-truth manifests are never exposed to reviewing agents (CR-019 holdout + prompt isolation); executable scripts: local_checks.py (5 checks — PASSED here), package_readiness.py (executed during packaging), live_checks.py (inference + containment, honestly PENDING) | `test_documented_symbols_match_source`, `test_correct_symbols_exist_in_source`, `test_pause_route_is_audits_scoped`, `test_qualification_scripts_compile_and_run` (all FAILED on 1.0.7: invented names, no scripts) | non-executable, partly wrong doc | **Repaired** |

## Re-audit and integrated fixes

- The gitleaks contract (exit 0 with no report = documented clean result)
  and pyright's bit-flag exit codes (0-7, not 0-4) were corrected during
  the re-audit of the CR-088 implementation itself.
- The registry containment gate initially covered native analyzers too —
  caught by the qualification scripts and fixed (native inspection is
  unaffected by OS containment).
- The v8 suite initially polluted the session sample repository (writer
  and gitleaks tests) — tests now operate on private copies; the
  qualification-script test runs as a subprocess to respect the script's
  workspace ownership.

## Verification summary

- pytest **460 passed, 3 skipped** · ruff clean · bandit 20 LOW / 0 MEDIUM
  / 0 HIGH
- Demonstration against pristine 1.0.7: **23/39** new regressions FAIL
- Packaging qualification: CR-085 flow executed — zero checksum failures
  from a fresh extraction; outer checksum computed after verification
- Machine self-audit verdict: NOT QUALIFIED (honest, never overridden);
  live inference / kernel containment / live benchmark remain PENDING
  (LIVE_QUALIFICATION.md)

