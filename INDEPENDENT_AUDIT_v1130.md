# INDEPENDENT_AUDIT_v1130.md — independent inspection of the 1.1.3 work

Method: whole-source re-read of the qualification chain (qualification.py,
comparison.py, ablation.py, runner.py, engine.py, provenance.py, sync.py,
routes_intelligence.py); integration tests through the real engine and the
protocol-conformant fixture; a final SINGLE UNINTERRUPTED regression run of
the complete suite (756 collected / 746 passed / 10 skipped / 0 failed /
0 error); ruff clean; bandit production scope (coderaven/ + scripts/)
0 HIGH; clean-room package verification.

## Confirmed and fixed during this audit
1. **1.1.2 ZIP omitted the corpus fixture sources** (benchmarks/corpus*
   fixture files) — the packaging cleanup of 1.1.2 removed tracked files.
   Restored; 1.1.3 packaging verifies corpus presence. (1.1.2
   functionality was preserved because the corpus modules regenerate their
   fixtures, but the delivered archive was incomplete — disclosed.)
2. **The consolidated validator had lost the completeness gate** — the
   1.1.2 completeness/partial-run refusal was not carried into
   qualification.equivalence_check; restored so every consumer inherits it
   (caught by test_incomplete_run_refused).
3. sqlite3.Row .get crashes in qualify_trial and _observe_containment —
   the same defect class caught twice before; both hardened.
4. Interrupted trials (error records) were classified as whole-experiment
   failure — reclassified as rejected trials with preserved reasons
   (CR-124 semantics).
5. statistics import + zip(strict) lint residuals — cleaned; ruff
   All checks passed.

## Confirmed and fixed during the final single-run sweep
6. **Test-isolation defect (single-run order only)**: tests that entered
   the app lifespan (`with TestClient(app)`) leave the global context
   closed on shutdown; later bare-TestClient API tests in
   tests/test_phase4_findings.py then served from a stale closed
   connection (`sqlite3.ProgrammingError: Cannot operate on a closed
   database`). The affected tests now drive the real lifespan — the
   actual production startup path — over the same env-configured
   database. Reproduced as 3 failures in single-run order (they passed in
   the earlier partitioned order); the final single run is 0 failed.
7. **Lint/security baseline clarification**: ruff flagged 60 findings
   exclusively inside the intentionally-defective benchmark corpus
   fixtures; modifying them would change corpus identity hashes, so the
   lint config now exempts benchmarks/corpus* explicitly (production code
   lints clean). Bandit whole-tree HIGH findings originate exclusively in
   third-party .venv internals; production scope reports 0 HIGH / 2
   documented MEDIUM.
8. **Stale package version constant**: `coderaven/__init__.py` declared
   `__version__ = "1.0.10"` while VERSION said 1.1.3; the package-
   readiness gate caught it (health endpoint reported the stale version
   and the version-consistency check refused). Fixed; readiness now
   passes version consistency and startup+health. The correction exposed
   a stale pinned literal in tests/test_api.py::test_system_status
   (hard-coded "1.0.10" — it passed only because the constant was stale
   too); the test now asserts the API reports the application version
   constant, so the property can never silently drift again.

## Disclosed limitations
- Live-model qualification gates remain pending (no local endpoint in this
  environment); AI-dependent ablation arms are pending_live_model, never
  measured. Patch and incremental live measurements remain pending.
- model_digest comes from Ollama-style endpoints; other backends record the
  limitation and resume stays conservative.
- The patch evaluator's disposable application implements structured
  edit-spec and unified-diff application with stale-hunk rejection; it
  never promotes to the original repository and never bypasses the
  production approval gate (which remains available for real workflows).
