# REPAIR_REPORT_v116.md — Kayock CodeRaven 1.1.6

Every repair below was traced through the production execution path and is
covered by a regression test (see REGRESSION_RESULTS_1_1_6.md). Line
references are to the 1.1.6 tree.

## P0 — operator-visible reliability

### P0.1 Git import without a branch (RUNTIME_FAILURE_ANALYSIS #1)
- Cause (confirmed): `repo/ingest.py` cloned with `--no-checkout` and then
  ran `git checkout FETCH_HEAD`; FETCH_HEAD is written by `git fetch`, not
  reliably by clone, so URL-only imports failed.
- Repair: clone performs its own default checkout; `--branch` only for an
  explicit branch/tag; an explicit `commit` still detaches. Empty
  `rev-parse HEAD` output refuses the import.
- Tests: `tests/test_v116_repairs.py::TestGitImportDefaultHead` — default
  HEAD, tag, commit, invalid-branch refusal (local bare repos; production
  URL allowlist unchanged).

### P0.2 Live stage/progress (issues #2, #9)
- Cause (confirmed): `engine.run_job` wrote `jobs.stage` AFTER the handler;
  progress only moved on batch success. Job 65 showed 35%/static_analysis
  for 46 minutes.
- Repair: stage + progress floor written BEFORE each handler
  (`STAGE_PROGRESS_FLOOR`); batch-start progress increments; audit-detail
  UI shows running stage; active cards poll every 4 s (web/js).
- Tests: `TestLiveStageProgress::test_stage_written_before_handler_runs`,
  `test_select_targets_ranks_source_first_without_truncation`.

### P0.3 Timeout ≠ 30 minutes (issue #3)
- Cause (confirmed): providers mapped every `httpx.TimeoutException` to
  `ProviderUnavailableError`; `manager.chat` retried it twice → 3×600s.
- Repair: new `ProviderTimeoutError` (subclass, so existing handlers work);
  connect timeouts stay outage-class; `is_timeout_error()` excludes
  deadline expiry from retries in both the ProviderError and transport
  branches; `reconcile_budget` records `kind='timeout'`; per-attempt
  diagnostics events (attempt i/n, elapsed, est. tokens, error) are
  published to the job stream.
- Tests: `TestTimeoutIsNotRetriedAsOutage` — provider mapping,
  single-invocation manager.chat, `kind='timeout'` rows, event fields.

### P0.4 Failed batch does not kill the queue (issue #4)
- Cause (confirmed): a ProviderError escaped `run_role`'s per-group loop;
  the role returned and remaining groups were never attempted.
- Repair: per-batch catch for every exception (CancelledError still
  re-raised); failed items recorded via `checkpoint_cb` (PENDING for
  resume); remaining batches continue; honest final statuses
  (`partial` / `failed` naming provider failure); disclosed cumulative
  failed-inference budget `audit.failed_inference_budget_sec` (1800 s
  default, 0 = unlimited) stops hopeless queues with an explicit event.
- Tests: `TestFailedBatchDoesNotKillQueue` (3 groups, first raises → 2-3
  still run; budget stops the queue with work left PENDING).

### P0.5 Inference diagnostics (issue #6)
- Repair: migration 33 adds `token_usage_log.job_id`; `reconcile_budget`
  binds usage rows to the job; new `GET /api/audits/{id}/inference`
  returns per-attempt rows (provider, model, tokens, kind) + agent-run
  elapsed/error; audit detail carries an `inference_attempts` summary and
  the UI shows a diagnostics panel with a timeout explainer.
- Tests: `TestDiagnosticsAPI::test_inference_endpoint_reports_timeouts`.

## P1 — honest audits

### P1.1 Full Repository stays exhaustive (issue #15)
- Cause (confirmed): `resolve_profile` treated the YAML
  `review_profile: intelligent_audit` as explicit for every mode;
  `intelligent_audit.modes_hint` is full_repository, and the risk plan
  intersected the mode roles down to one agent.
- Repair: job-level `review_profile` (New Audit form / API, validated)
  is honored; YAML-level applies only to matching quick/focused hints;
  `intelligent_audit` is job-only; `production_plan` records a
  `_profile_request` disclosure when a YAML request was not applied.
- Tests: `TestProfileDowngradeGuard` (yaml refusal, job honored, plan
  disclosure, yaml-to-matching-mode).

### P1.2 Work queue prefers source (issue #9)
- Repair: `_select_targets` ranks code first ALWAYS (dotfiles, LICENSE,
  docs, manifests trail); truncation unchanged.
- Test: `TestLiveStageProgress::test_select_targets_ranks_source_first_...`.

### P1.3 Language case (issue #9)
- Repair: `risk_based_plan` case-folds indexed display names; matches now
  include js/ts-family and broader concurrency languages.
- Test: `TestLanguageCaseInsensitive::test_risk_plan_selects_logic_...`.

### P1.4 Style ≠ defect (issues #10, #11)
- Repair: new `audit/classification.py` taxonomy applied at ingest in
  `_stage_static_analysis`: Ruff I/UP/ANN/COM/EM/EXE/ICN/ISC/Q/T10/T20/
  RUF/YTT/PYI + F401/F841/E501/E7xx/BLE001 → `informational`; Bandit
  B101/B110/B112 + debug-statements → `tool_warning`; radon/vulture/
  task-markers → `informational`; everything else stays
  `suspected_defect` (F821, B602, B608, B310 ...). Style rows get an
  honest severity floor. Verification candidacy and the prefilter
  exclude non-defect statuses; priority adds +4 for security families.
  Presentation maps the new statuses to the informational tier.
- Tests: `TestStyleVsDefectClassification` (I001/UP/F401 informational;
  F821 and B602 suspected; B101 tool_warning; candidates exclude style).

### P1.5 Analyzer evidence gutter (issue #13)
- Repair: `_strip_line_number_gutter` in `agents/verifier.py` is applied
  ONLY for analyzer-origin findings before CR-025 matching; AI-origin
  evidence keeps the strict verbatim rule.
- Test: `TestEvidenceGutter` (Bandit-style numbered evidence grounds;
  fabricated AI gutter does not).

### P1.6 Retrieval vs timeout arithmetic (issues #9, cross-cutting)
- Repair: per-role batch budget = f(timeout 600 s, max_output, measured or
  conservative 8 tok/s generation rate, 90 s margin, 60 tok/s prefill)
  capped by the context-derived item budget; published as a job event
  with the full arithmetic. Retrieval skips non-source batches and the
  skip is recorded. Context (32768) and generation (4096) are unchanged.
- Tests: `TestInferenceReliability::test_batch_budget_published_and_bounded`,
  `test_retrieval_skipped_for_non_source_batches`.

## Phase 4 — intelligence

- Dedup evidence preservation (issue #14): the survivor's evidence is no
  longer concatenated with the duplicate's snippet (CR-102 provenance
  stays in `finding_merges`); `test_cr_repairs11.py` updated to assert
  survivor evidence verbatim + merge provenance retained.
- Verifier prompt (issue #12): evidence rules — quote only seen code;
  never assert stdlib/framework behavior without quoted evidence; scope
  analyzer-rule judgments to the call site; deterministic urlopen scheme
  advisory included in the context; `origin_tool` added to the claim.
- Verification prioritization: security-family +4, non-defect statuses
  excluded before budgeting (P2.5: 8 slots cannot go to import-sort).

## Phase 5 — specialists

- ALS think-exhaustion (P2.2): `_analyze_batch_als` counts consecutive
  non-tool responses; after 2 it switches to a bounded JSON-only retry
  (2048) and records `think_exhausted` in meta + a warning event; the
  standing generation budget stays the provider's (no 1024 cap).
  `tests/test_als_protocol.py` updated + new regression.
- Security targeting (issue #8 / P2.3): analyzer-flagged paths are
  unioned into security-family role targets with a disclosure event
  (analyzer-guided, not a completeness claim). security_audit already
  runs scope=all.
- Evidence sharing (P2.4): `specialist_evidence_brief` covered by test
  (prior findings included, own role excluded, non-verification note).
- keep_alive (P3.1): `ProviderConfig.keep_alive` default "5m" used by the
  Ollama provider; "0" restores unload-after-call. Test asserts the
  payload is not hardcoded to 0.

## Honesty

No live local-model qualification is claimed for 1.1.6: the development
sandbox has no Ollama/llama.cpp hardware. Fixture qualification (851-test
suite, new production-path regressions, packaging verification) is
complete. LIVE_QUALIFICATION.md defines exactly what remains.
