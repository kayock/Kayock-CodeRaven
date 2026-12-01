# INDEPENDENT_AUDIT_v1140.md — independent inspection of the 1.1.4 work

Method: whole-source re-read of the affected production call chains
(qualification.py equivalence/trial/experiment layers, ablation.py
specialized evaluators, runner.py containment + tier + activation
producers, provenance.py, repair.py production workflow, sandbox.py);
integration tests through the real engine and the protocol-conformant
fixture; a final SINGLE UNINTERRUPTED regression run of the complete
suite (792 collected / 782 passed / 10 skipped / 0 failed / 0 error);
ruff clean; bandit production scope 0 HIGH; clean-room package
verification.

## Confirmed and fixed during this audit

1. **Analyzer inventory compared by the wrong branch** — after adding the
   CR-132 normalized-configuration comparison, the `analyzers` inventory
   (a list, not configuration) was caught by the new config phase before
   the dedicated analyzer branch, changing the structured refusal message.
   Fixed: `analyzers` excluded from the config phase; the dedicated
   identity/availability branch owns it.
2. **Fixture-provider leak in the new integration tests** — the CR-135
   tests injected a protocol-fixture provider into the session-scoped
   manager without cleanup; a later benchmark test then attempted real AI
   benchmark execution against the dead fixture endpoint and the suite
   stalled (py-spy: asyncio wait inside
   `test_ai_benchmark_requires_provider`). Fixed with per-test cleanup;
   the exact hang sequence verified green.
3. **Stale lint residual** — an unused variable (`inference_job_ids`) and
   an unused import (`hashlib`) left from the evaluator rewrite; removed.
4. **Bandit B608/B314 findings on the new queries** — the run-bound
   containment/inference queries interpolate only the placeholder count;
   every value is bound via `?` parameters. Documented with `# nosec`
   justifications matching the established ruff.toml policy (S608/S314).
   Production scope returns 0 HIGH / 1 pre-existing documented MEDIUM
   (B310 localhost health probe, unchanged from 1.1.3).
5. **Superseded 1.1.3 test semantics updated, not weakened** — four
   record builders and two executor helpers encoded the pre-CR-133/137
   semantics (existence-only activation, free-form tiers). Updated to
   arm-honest evidence + honest tier vocabulary; the three tests of the
   REMOVED alternative patch engine were deleted with the engine and
   replaced by production-workflow regressions. No assertion was loosened.

## Verification of the defect-class elimination

- Every comparison consumer still routes through the single authoritative
  validator (routing table in EXPERIMENTAL_QUALIFICATION_ARCHITECTURE.md);
  no competing validation, aggregation or patch application implementation
  exists (source scans TestCR130/TestCR135).
- Rejected trials cannot enter qualified aggregates; refused comparisons
  carry no delta; unknown execution tiers cannot qualify; activation
  evidence without observed behavioral difference cannot publish
  improvements; containment observations are run-bound — each enforced at
  the authority, not by consumer convention.

## Disclosed limitations

- Live-model qualification gates remain pending (no local endpoint in
  this environment); AI-dependent ablation arms are pending_live_model,
  never measured. Patch and incremental live measurements remain pending.
- Patch-evaluation behavioral oracles exist only for corpus cases that
  ship executable tests (v1 corpus); expanded-corpus cases without an
  oracle report unresolved outcomes — never repairs.
- model_digest comes from Ollama-style endpoints; other backends record
  the limitation and qualification stays conservative.
- Kernel-level bwrap enforcement remains environment-dependent and
  honestly pending; the deterministic track's in-process executions are
  now CORRECTLY labelled as not kernel-contained.
- Pre-1.1.4 persisted records without an execution tier refuse definitive
  comparisons (conservative; disclosed).
