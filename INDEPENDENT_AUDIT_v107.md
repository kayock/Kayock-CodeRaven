# Independent Audit — Kayock CodeRaven 1.0.7 (stabilization release)

**Date:** 2026-11-30 · **Auditor role:** independent post-repair inspection
of the complete source tree after the CR-078…084 cycle and the
inference-authorization consistency fix.

## 1. Tooling (executed on the release tree)

| Tool | Result |
|---|---|
| pytest | **429 passed, 3 skipped** |
| ruff (project baseline) | All checks passed |
| bandit | 20 findings, all LOW; 0 MEDIUM / 0 HIGH |
| Demonstration vs pristine 1.0.6 | **34 of 38** new regressions FAIL on 1.0.6 |

## 2. The seventh inspection — confirmed and corrected

All seven findings and the authorization inconsistency were reproduced
against 1.0.6 before repair. The stabilization approach follows the
mandate: NO new proof engine, NO new evidence categories — each repair
centralizes an existing security decision behind one boundary and enforces
it at the production path:

1. **Analyzer policy** — every analyzer execution (audits, probes,
   benchmarks, harness evaluations, proof-time revalidation) passes
   `registry.authorize_analyzer`; the harness additionally requires the
   fail-closed `evidence_safe` allowlist and the audit job's recorded
   consent.
2. **Claim semantics** — automatic defect proof is restricted to
   analyzer-origin findings whose exact rule, path, range (and optionally
   pinned tool version) match the re-established result. AI claims keep
   supporting-evidence status.
3. **Isolation** — the effective tier is frozen into the approved plan
   (migration 28), enforced by the runner, revalidated before process
   creation, and verified after execution; refusals are recorded honestly.
4. **Pre-execution integrity** — specification, plan hash, bindings and
   chronology are validated and the plan atomically claimed in one
   transaction BEFORE any side effect.
5. **Artifact containment** — root-identity binding + full descriptor-
   relative traversal + bounded reads + unconditional manifest-derived
   validation at proof time, failing closed where unsupported.
6. **Inference authorization** — one shared service for both verification
   endpoints; consent applies only to genuinely external destinations.

## 3. Test-quality findings

- The mandated regressions all FAIL on pristine 1.0.6 and PASS on 1.0.7,
  with side-effect sentinels proving the substituted/tampered commands
  never ran (no execution records, plans not consumed).
- The analyzer-execution negative test instruments the analyzer itself and
  proves ZERO executions through the harness bypass path.
- Both prohibited and legitimate behaviors are covered for every repair.
- The AI paths are qualified with protocol-fixture providers through the
  real authorized chain — loopback, trusted LAN, refused external,
  changed-destination refusal and fresh re-authorization.

## 4. Environment-bound limitations (honest disclosure)

1. **No genuine AI endpoint** — protocol fixtures + real subprocess
   execution; live authorized audits remain UNVERIFIED (see
   LIVE_QUALIFICATION.md for the operator procedure).
2. **Strong sandbox containment** — bwrap/unshare are absent here; the
   strong-tier path is exercised via fail-closed refusal (the mandated
   strong-plan regression proves no host execution) and via the frozen-tier
   mechanism; a live bwrap demonstration remains operator work.
3. **No live GitHub writes** — logic verified at DB/unit level.

## 5. Qualification

Four distinct tiers in docs/RELEASE_QUALIFICATION_REPORT.md. The machine
self-audit verdict remains NOT QUALIFIED and is never overridden.
