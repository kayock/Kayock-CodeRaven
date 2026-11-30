# Independent Audit — Kayock CodeRaven 1.0.3

**Date:** 2026-11-30 · **Auditor role:** independent post-repair inspection
of the complete source tree after the CR-035..043 cycle, including the
mandated cumulative re-examination of CR-001 … CR-043 and the regression
tests themselves.

## 1. Tooling (executed on the release tree)

| Tool | Result |
|---|---|
| pytest | **268 passed, 2 skipped** (platform-dependent sandbox tiers) |
| ruff (project baseline) | All checks passed |
| bandit | 21 findings, all LOW; 0 MEDIUM / 0 HIGH |
| vulture (90 %+ confidence) | 0 |

## 2. The third inspection's core claims, confirmed

All nine findings were reproduced against the 1.0.2 code before repair.
The most consequential confirmations:

- CR-035: the 1.0.2 reproduction-proof path accepted a single nonempty
  string populated directly from model output — a full bypass of the CR-025
  independent-proof intent. The v3 test `test_ai_reproduction_text_never_verifies`
  verified as `verified_defect` on 1.0.2 and now stays suspected.
- CR-036: the 1.0.2 refuted branch keyed refutation acceptance on the
  ORIGINAL finding's grounding flag — the verifier's own refutation evidence
  was never validated. `test_fabricated_refutation_evidence_disputed_not_dismissed`
  produced false_positive on 1.0.2.
- CR-037: the shared mutable authorization dict is incompatible with the
  concurrent job model; the ContextVar design removes the shared state
  entirely and adds per-retry revalidation.

## 3. Cumulative re-audit — additional genuine defect found and repaired

- **Verification context leak (fixed)**: the verification stage's
  authorization context manager did not exit when the loop raised — later
  stages of the same task could have run under verification authorization.
  Now wrapped in try/finally (regression: covered by the stage structure;
  all engine suites green).
- **Test-suite contamination (fixed)**: stub providers from authorization
  tests leaked into the session-scoped manager, flipping
  `verifier_available` in the end-to-end engine scenario. The pollution was
  a test-quality defect (exactly the class the audit mandates hunting);
  teardown fixtures now remove every stub.

## 4. Test-quality findings (regression tests themselves)

- Adversarial negatives now exist for every security-sensitive repair:
  AI-text-as-proof, fabricated refutation, parallel-task context theft,
  stale-context use, provider switch on loopback, malformed URLs,
  env-proxy inheritance, evidence-free API dismissal, unauthorized
  exclusions, wrong-semantics corroboration, reservation leaks.
- Weak patterns corrected: several 1.0.2-era tests asserted implementation
  details (attribute presence) rather than behavior; they were rewritten to
  behavioral contracts. No test relies on excessive mocking of the code
  under test; fakes are injected at the provider HTTP/LLM boundary only.

## 5. Environment-bound limitations (honest disclosure)

1. **No genuine AI endpoint** — the CR-037/CR-038 authorization gate, CR-040
   ledger paths and CR-043 proxy isolation are verified against injected
   fakes and construction-level assertions; a live end-to-end inference run
   remains UNVERIFIED.
2. **No bwrap/unshare in this build environment** — strong-tier containment
   is demonstrated only as fail-closed refusal; bwrap command construction
   is exact-arg-tested.
3. **No live GitHub integration** — consent/replay/uncertain-outcome logic
   verified at the DB and unit level; no external writes performed.

## 6. Qualification

Tiers reported separately in docs/RELEASE_QUALIFICATION_REPORT.md: package
readiness PASS; static qualification PASS; functional qualification PARTIAL
(environment-bound gates unverified); production qualification NOT CLAIMED.
The machine self-audit verdict remains NOT QUALIFIED and is never overridden.
