# Independent Audit — Kayock CodeRaven 1.0.5

**Date:** 2026-11-30 · **Auditor role:** independent post-repair inspection
of the complete source tree after the CR-056…066 cycle, including the
mandated integrated re-audit over complete production call chains.

## 1. Tooling (executed on the release tree)

| Tool | Result |
|---|---|
| pytest | **352 passed, 2 skipped** |
| ruff (project baseline) | All checks passed |
| bandit | 20 findings, all LOW; 0 MEDIUM / 0 HIGH |
| vulture (90 %+ confidence) | 0 |

## 2. The fifth inspection's claims — confirmed and corrected

All eleven findings were reproduced against 1.0.4 before repair. The
architectural conclusion of this cycle: verification defects kept recurring
because trust boundaries were implicit. 1.0.5 makes them explicit and
enforced (docs/EVIDENCE_PROVENANCE.md): assertion outcomes are computed by
application-controlled evaluators from runner-owned records; caller-supplied
outcomes are structurally inexpressible (the recorder signature no longer
accepts them); execution provenance, artifact integrity and specification
immutability are re-validated at proof time, not merely at record time.

## 3. Integrated re-audit — additional genuine defects found and repaired

1. The `patches` schema never contained the lifecycle columns the apply
   path wrote (application state silently lost since the feature existed).
2. Execution status was never persisted (CR-065 root cause predating 1.0.4).
3. `git status`-based scope verification could not function in plain
   working copies — replaced with content comparison.
4. A helper block lost during the CR-061 rewrite (caught by the suite).

## 4. Test-quality findings

- The mandated adversarial demonstrations all FAILED against 1.0.4 and PASS
  on 1.0.5: fabricated assertion results, cross-job/snapshot/finding
  evidence reuse, arbitrary host-path artifacts, mutated artifacts,
  truncated-output absence, historical-consent destination changes, the
  one-correct-plus-nonexistent-removed-lines patch, dry-run-success/actual-
  failure application, missing role evidence under complete aggregate
  coverage, and the complete CR-059 API workflow.
- The complete reproduction workflow is qualified through the REAL API
  (approve → preview → authorize → execute → evaluate → record → re-evaluate)
  with a genuine subprocess; no fabricated `test_runs` rows participate in
  the workflow qualification. Validator-level unit tests deliberately keep
  fabricated-row cases ONLY as rejection-path evidence.
- 1.0.4's test contract relied on optional identity bindings; every direct
  inference call across the suite now carries its request identity.

## 5. Environment-bound limitations (honest disclosure)

1. **No genuine AI endpoint** — evidence evaluation, identity bindings and
   the reproduction workflow are verified against protocol-conformant
   fixtures and REAL subprocess execution; a live authorized audit remains
   UNVERIFIED.
2. **Strong sandbox containment** — this environment lacks bwrap/unshare;
   the reproduction E2E test authorizes the explicitly-host tier for a
   trusted command (recorded honestly). Strong-tier demonstration remains a
   gate; the fail-closed refusal path is exact-tested.
3. **No live GitHub writes** — logic verified at the DB/unit level.

## 6. Qualification

Four distinct tiers in docs/RELEASE_QUALIFICATION_REPORT.md. The machine
self-audit verdict remains NOT QUALIFIED and is never overridden.
