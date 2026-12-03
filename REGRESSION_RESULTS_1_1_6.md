# REGRESSION_RESULTS_1_1_6.md

Environment: Linux sandbox (no inference hardware, no bubblewrap — the
suite's documented containment stub is used), Python 3.12.16, venv from
requirements.txt + requirements-dev.txt. Analyzer CLIs (ruff 0.17.6,
bandit 1.9.4) present on PATH.

## Full regression suite

- Command: `python -m pytest tests/ -q` (junitxml parsed)
- Result: **851 tests — 850 passed, 1 failed (pre-existing, see below),
  0 errors, 10 skipped (environment-bound: bwrap/gpu/live-model)**
- Duration: ~125 s.
- The single failure,
  `test_cr104_115.py::TestCR115Checkpoints::test_checkpoint_documents_integration_state`,
  is a DOC-consistency test introduced by the 1.1.5 handoff rewrite of
  CONTINUE-FROM-HERE.md (it dropped the CR-115 reference the test checks).
  It fails on the pristine 1.1.5 handoff tree (verified by `git stash`
  run) and passes on the 1.1.6 tree after the doc rewrite. NOT a code
  failure.

## New production-path regressions (this release)

`tests/test_v116_repairs.py` — 24 tests, all passing:
- TestGitImportDefaultHead (4): default-HEAD import, tag, commit, refusal
- TestTimeoutIsNotRetriedAsOutage (2): provider mapping; single-attempt
  manager.chat with kind='timeout' ledger rows + diagnostics event
- TestFailedBatchDoesNotKillQueue (2): continuation past failed batch;
  failed-inference budget stops the queue with work PENDING
- TestLiveStageProgress (2): stage written before handler (ai_analysis
  visible mid-run with progress ≥ 0.35); always-ranked source-first queue
- TestProfileDowngradeGuard (3): yaml refusal, job honored, disclosure
- TestLanguageCaseInsensitive (1)
- TestStyleVsDefectClassification (4)
- TestEvidenceGutter (1): Bandit gutter grounds, AI gutter does not
- TestInferenceReliability (3): keep_alive payload; batch budget event +
  bounds; retrieval skip for docs batches
- TestSpecialistCoordination (1): evidence brief includes prior findings,
  excludes own role
- TestDiagnosticsAPI (1): /inference endpoint + audit-detail summary

Updated existing suites: `tests/test_als_protocol.py` (think-exhaustion
regressions), `tests/test_cr_repairs11.py` (merge evidence provenance).

## Static analysis

- `ruff check coderaven/ --config ruff.toml`: **All checks passed**
  (pristine 1.1.5 tree had 4 pre-existing errors; the 1.1.6 tree
  introduces none and fixes the pre-existing ones in touched files).

## Packaging

- `python scripts/package_release.py . 1.1.6`: inner `SHA256SUMS.sources`
  regenerated, zip built, checksums verified from a FRESH EXTRACTION
  (CR-085), outer `SHA256SUMS` written next to the zip.

## What this does NOT qualify

- No live local-model (Ollama/llama.cpp) execution was possible here.
  Every fix is fixture-qualified on the production code path; live
  qualification steps are listed in LIVE_QUALIFICATION.md and must be run
  on Station/Portable before the release is published.
