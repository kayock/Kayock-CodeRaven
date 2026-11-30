# Independent Audit — Kayock CodeRaven 1.0.2

**Date:** 2026-11-30 · **Auditor role:** independent post-repair inspection
of the complete source tree after the CR-025..034 cycle, including the
mandated re-examination of every 1.0.1 repair.

## 1. Tooling (executed on the release tree)

| Tool | Result |
|---|---|
| pytest | **231 passed, 2 skipped** (platform-dependent sandbox tiers; fail-closed refusal demonstrated in this environment) |
| ruff (project baseline) | All checks passed |
| bandit | 21 findings, all LOW (subprocess usage inherent to an audit tool, documented docs/SECURITY.md §7); zero MEDIUM/HIGH |
| vulture (90 %+ confidence) | 0 |

## 2. The second inspection's core claim, confirmed

The 1.0.1 release contained **incomplete repairs**: CR-025's evidence gate
was cosmetic (an 80-char prefix plus an AI-supplied boolean), and CR-026 had
silently regressed — the repair had landed in the wrong file during 1.0.1
lint cleanup, leaving bwrap's network mode with a malformed command, while
the 1.0.1 test asserted with substring matching and stayed green. Both were
reproduced against 1.0.1 code before repair and are now covered by
exact-behavior assertions. This validates the audit's demand that
regression assertions must establish the intended guarantee, not merely
exercise the code path.

## 3. Mandatory re-examination areas — findings

- **Analyzer execution** (CR-009 follow-up): `run_tool` bounded capture +
  group kill + scratch HOME — REPAIRED (was a genuine gap).
- **bwrap availability vs capability**: probe added; presence without a
  working user-namespace kernel now resolves to refuse — REPAIRED.
- **Sandbox filesystem/disk exhaustion**: RLIMIT_FSIZE/NOFILE added —
  REPAIRED. Extraction-bomb ceiling unchanged.
- **Sandbox environment/descriptors**: scrubbed env verified; no inherited
  fds (close_fds default); stdin=DEVNULL — holds.
- **Benchmark ground-truth isolation**: staging scan + manifest exclusion
  verified intact; scorer FP/duplicate accounting verified — holds.
- **Context chunking / coverage / durable recovery**: overlap continuity,
  range accuracy, resume-without-duplication tests green — holds.
- **GitHub consent & uncertain outcomes**: replay protection intact;
  uncertain-outcome recording added — REPAIRED.
- **API authorization boundaries**: local-only model unchanged; two-phase
  consent gates verified on all state-changing routes — holds.
- **Snapshot immutability**: no stage writes into snapshot trees; analyzers
  now cannot either (scratch env, bounded runner, no cwd writes) — holds.
- **Concurrent database transactions**: BEGIN IMMEDIATE for the budget
  ledger verified across two independent connections — REPAIRED/holds.
- **Frontend security & report escaping**: esc() coverage and report
  escaping suites green — holds.

## 4. Environment-bound limitations (honest disclosure, unchanged from 1.0.1)

1. **No genuine AI endpoint available** — inference qualification gates
   remain UNVERIFIED; the CR-032 central authorization gate is verified
   against stub providers and classification unit tests.
2. **No bwrap/unshare in this build environment** — strong-tier containment
   demonstration requires a capable host; fail-closed refusal is what is
   demonstrated here. The bwrap command CONSTRUCTION is now exact-arg-tested.
3. **Live GitHub writes not performed** (policy) — replay/atomicity verified
   at the DB layer; uncertain-outcome path is code-reviewed and unit-anchored
   by migration columns.

## 5. Qualification

Tiers are reported separately in docs/RELEASE_QUALIFICATION_REPORT.md:
package readiness PASS; static qualification PASS; functional qualification
PARTIAL (environment-bound gates unverified); production qualification NOT
CLAIMED. The machine self-audit verdict remains NOT QUALIFIED and is never
overridden by adjudication.
