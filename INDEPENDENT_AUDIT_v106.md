# Independent Audit — Kayock CodeRaven 1.0.6

**Date:** 2026-11-30 · **Auditor role:** independent post-repair inspection
of the complete source tree after the CR-067…077 cycle and the mandated
conservative-classification architectural correction.

## 1. Tooling (executed on the release tree)

| Tool | Result |
|---|---|
| pytest | **391 passed, 3 skipped** |
| ruff (project baseline) | All checks passed |
| bandit | 20 findings, all LOW; 0 MEDIUM / 0 HIGH |
| vulture (90 %+ confidence) | 0 |
| Demonstration vs pristine 1.0.5 | 39 of 40 new regressions FAIL on 1.0.5 |

## 2. The sixth inspection's claims — confirmed and corrected

All eleven findings were reproduced against 1.0.5 before repair. The
architectural conclusion: evidence semantics remained insufficient because
observed facts and proven claims were conflated. 1.0.6 implements the
explicit nine-category classification (docs/EVIDENCE_CLASSIFICATION.md),
enforced from the evaluators through the verdict mapping, the API and the
qualification gate. The only automatic defect-proof path is the trusted
harness (application-controlled analyzer rules re-established against the
exact snapshot); refutation is exclusively human adjudication.

## 3. Integrated re-audit — additional genuine defects found and repaired

1. Multi-section diff parsing collapsed sections and mis-counted hunks
   (blank separators) — undermining CR-061 exactly for multi-file patches.
2. `Database.execute` returned lastrowid rather than rowcount — the atomic
   claim guard required a new `execute_rowcount` primitive.
3. Manifest sorting compared dicts directly (TypeError for 3+ files).
4. Approved plan resource limits were persisted but not enforced.
5. Two production API contexts (session vs request) were conflated in the
   test harness; the executing context now governs sandbox tier selection.

## 4. Test-quality findings

- The mandated adversarial demonstrations all FAIL on 1.0.5 and PASS on
  1.0.6, including the mandatory marker-without-execution case, the
  missing-marker dismissal, the unrelated missing symbol, plan replay and
  concurrent claiming, symlinked-parent artifacts, the 4xx-to-500 leak,
  the refused-authorization suppression, deletion scope, proposal-time
  integrity and the chronology violations.
- Both prohibited and legitimate behaviors are covered for every repair
  (e.g. harness rule fires → verified; rule silent → inconclusive;
  deletion patch → applied; undeclared/failed deletion → rejected).
- The AI re-verification path is qualified with a REAL protocol-fixture
  provider through the authorized chain — not merely a no-provider
  environment (per CR-074's explicit requirement).

## 5. Environment-bound limitations (honest disclosure)

1. **No genuine AI endpoint** — protocol fixtures + real subprocess
   execution; a live authorized audit remains UNVERIFIED.
2. **Strong sandbox containment** — this environment lacks bwrap/unshare;
   fail-closed refusal is exact-tested and reproduction tests authorize
   the explicitly-host tier for trusted commands (recorded honestly). No
   unsafe host fallback was introduced for qualification results.
3. **No live GitHub writes** — logic verified at DB/unit level.

## 6. Qualification

Four distinct tiers in docs/RELEASE_QUALIFICATION_REPORT.md. The machine
self-audit verdict remains NOT QUALIFIED and is never overridden.
