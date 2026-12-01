# CONTINUE-FROM-HERE.md

**Project:** Kayock CodeRaven **v1.1.5** (from v1.1.4)
**State:** 2026-12-01 — 1.1.1 production-integration and correctness
release: CR-104…CR-115 repaired with production-path integration tests.
All intelligence capabilities are now wired into their intended production
workflows (see PRODUCTION_INTEGRATION_MATRIX.md for the traced call chains).

## What changed in 1.1.1 (production integration completed)

- CR-104 capability probing runs under the audit job's authorization
  (job identity carried on every probe; outcomes classified
  supported/unsupported/unauthorized/transport_unavailable/untested;
  only definitive results cached against provider+backend+model+config
  identity; authorization failures NEVER cached as unsupported).
- CR-105 compact schemas are the production small-model path
  (`audit.response_mode`), with per-batch acknowledgement requests,
  safe assembly (delivered paths only) and reliability recording; the
  comprehensive BatchReport contract is preserved (`response_mode: batch`).
- CR-106 adaptive orchestration: `resolve_profile` + `production_plan`
  run at audit initialization; the plan (profile, agents, reasons, scope)
  is persisted in the job checkpoint; intelligent_audit targets by risk
  signals; exhaustive_audit keeps the complete queue; explicit agents are
  preserved; classification tasks route to the configured SAME-provider
  `classification_model` (provider/endpoint never change).
- CR-107 structured edit specs drive `RepairEngine.propose()`
  (`audit.patch_mode`, edit_spec default; unified-diff fallback explicit);
  diffs are generated in-application; strategy + validation hash recorded
  (`patches.patch_strategy`); approval/staging gates unchanged.
- CR-108 relevance-ranked retrieval supplies reviewer context per batch
  (`audit.retrieval_context` + per-job override, token budget
  `audit.retrieval_token_budget`); bounded read-only investigation
  (find_callers/find_tests) runs for fresh findings with recorded outcomes.
- CR-109 aggregate benchmark recall uses UNION semantics everywhere
  (`detected == combined_detected`; legacy double-count sum removed).
- CR-110 both corpora are generation-time sanitized (comments stripped)
  and validated fail-closed for answer leakage; corpus versions bumped
  (1.1.1-seeded-v3 / 1.1.1-expanded-v2); all 52 seeded defects re-validated.
- CR-111 `scripts/ablation.py` executes BOTH configurations per capability
  (real job-config overrides), records run identities, deltas and variance;
  capabilities are `measured` only when both arms complete — otherwise
  `pending_live_model` or `failed`.
- CR-112 comparison enforces full equivalence (corpus hash/version, scorer,
  provider/model, containment, analyzer availability, case identity) with
  declared experimental variables and refusal reasons; exploratory mode
  never yields definitive rankings.
- CR-113 benchmark run configurations are persisted BEFORE execution
  (`benchmark_runs`, migration 33) and resume validates compatibility —
  incompatible resumes are refused, never mixed.
- CR-114 `audit/historical.py` classifies findings across snapshots via
  stable fingerprints (existing/moved/new/resolved/recurring; conservative
  legacy matching only for fingerprint-less findings).
- CR-115 checkpoints and progress docs updated from actual source.

## Verify (re-run to confirm)

```bash
.venv/bin/pytest tests/test_cr104_115.py -q      # integration-first suite
.venv/bin/pytest tests/ -q                       # full regression
.venv/bin/ruff check coderaven/ tests/ scripts/
.venv/bin/bandit -r coderaven/ -q
python scripts/package_release.py . 1.1.1        # packaging + checksums
```

## Open gates (environment-bound, honestly pending)

1. Live-model intelligence qualification (tiers 4-5): structured-output
   success rate, AI-track recall/precision, adversarial precision gain,
   patch validity improvements, genuine ablation AI columns.
2. Strong-containment enforcement (bwrap) on the operator Station.
3. Live GitHub write actions (DB-level consent verified only).

## Packaging status

Kayock-CodeRaven-1.1.1.zip built via the established workflow; inner
SHA256SUMS.sources verified with zero failures; outer SHA-256 recorded in
the separate SHA256SUMS file.


## Final state (2026-12-01, 1.1.3 packaging complete)

- Deliverable: Kayock-CodeRaven-1.1.3.zip — inner SHA256SUMS.sources
  verified with zero failures; outer SHA-256 in SHA256SUMS.
- The validation-bypass defect CLASS is eliminated: one authoritative
  qualification system (coderaven/benchmarks/qualification.py) with every
  consumer routed through it (CROSS_CONSUMER_VALIDATION_MATRIX.md).
- CR-124…CR-131 repaired; corpus fixture packaging defect from 1.1.2
  found, disclosed and fixed; 1.1.3 packaging verifies corpus presence.
- Final single uninterrupted regression: 756 collected / 746 passed /
  10 skipped / 0 failed / 0 error; ruff clean; bandit production scope
  0 HIGH. A test-isolation defect found only in single-run order was
  reproduced, fixed (test_phase4_findings.py drives the real lifespan)
  and re-verified in the same order. The package-readiness gate also
  caught a stale `__version__` constant (1.0.10 in coderaven/__init__.py
  vs VERSION 1.1.3) — fixed and re-qualified.
- Remaining: live-model qualification gates (tiers 4-5) — honestly pending.


## Final state (2026-12-01, 1.1.4 complete)

- Deliverable: Kayock-CodeRaven-1.1.4.zip — inner SHA256SUMS.sources
  verified with zero failures; outer SHA-256 in SHA256SUMS.
- CR-132…CR-138 repaired inside the ONE authoritative qualification
  system; no competing validation or patch implementations exist.
- Final single uninterrupted regression on the release tree: 792
  collected / 782 passed / 10 skipped / 0 failed / 0 error; ruff clean;
  bandit production scope 0 HIGH / 1 documented MEDIUM; package readiness
  PASS (457 archive entries, 254 corpus fixtures, zero checksum
  failures); browser e2e PASS (honest tiers + pending states visible).
- Behavioral repair requires executed oracles; the patch evaluator runs
  the production repair workflow exclusively; execution tiers and
  containment provenance derive from trusted run-bound records.
- Live-model qualification gates (tiers 4-5) remain honestly pending.
- Next: run the genuine local qualification protocol in
  LIVE_QUALIFICATION.md on an operator Station with a configured local
  endpoint; the authoritative evaluator will only then publish
  completed_comparable capability results.


## Final state (2026-12-01, 1.1.5 Station qualification)

- CR-139…CR-141 repaired (identity-based behavioral regression;
  specialized provenance for quantization/review profile/containment;
  union configuration comparison).
- Regression: 799 collected / 788 passed / 11 skipped / 0 failed.
- Genuine inference and strong bwrap live_checks: PASS.
- Expanded AI 52-defect benchmark: **not completed** in this session
  (one genuine logic_audit hit the 1200s outer wait after a 2048-token
  generation). Do not treat that incomplete job as a completed
  intelligence measurement.
- Version identifiers: 1.1.5.
