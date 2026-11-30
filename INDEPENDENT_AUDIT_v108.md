# Independent Audit — Kayock CodeRaven 1.0.8 (final stabilization)

**Date:** 2026-11-30 · **Auditor role:** independent post-repair inspection
of the complete source tree, packaging flow and qualification scripts after
the CR-085…089 cycle.

## 1. Tooling (executed on the release tree)

| Tool | Result |
|---|---|
| pytest | **460 passed, 3 skipped** (39 new CR-085…089 regressions) |
| ruff (project baseline) | All checks passed |
| bandit | 20 findings, all LOW; 0 MEDIUM / 0 HIGH |
| Demonstration vs pristine 1.0.7 | **23 of 39** new regressions FAIL on 1.0.7 |
| CR-085 packaging verification | Zero source-checksum failures from a fresh extraction (the 1.0.7 stale-manifest defect is now structurally impossible) |
| Qualification scripts | local_checks.py exit 0 (5/5 checks); package_readiness.py executed during packaging; live_checks.py honestly PENDING (exit 3) |

## 2. The eighth inspection — confirmed and corrected

1. **CR-085** was reproduced first (23 FAILED lines on a clean 1.0.7
   extraction) and repaired as executable packaging code whose ordering
   makes the stale-manifest failure mode structurally impossible; the
   regression test reconstructs that failure mode and proves the
   verification catches it.
2. **CR-086** closes the largest gap in the analyzer pipeline: consent and
   containment are now two ENFORCED, separately visible requirements. The
   strong tier binds the snapshot READ-ONLY (protecting the CR-087
   immutability guarantee at the OS layer), denies network unless the
   analyzer's external-network consent authorized it, and repository-code
   executors always demand strong isolation. Fail-closed when no tier is
   available — no unrestricted fallback. Actual kernel enforcement remains
   unverified in this environment (disclosed in the qualification report,
   LIVE_QUALIFICATION.md §6 and the code).
3. **CR-087** protects repository integrity twice: reports live in
   execution-owned directories outside the snapshot, and the registry's
   before/after fingerprint validation invalidates any batch whose
   analyzers wrote into the immutable snapshot.
4. **CR-088** removes the last class of fake-clean analyzer results: every
   external analyzer now validates its documented exit-code and output
   contract; malformed/truncated/incomplete output is a FAILED run with an
   accurate error, propagated into qualification and evidence verification.
5. **CR-089** makes the live-qualification documentation executable and
   truthful: a regression test enforces that every documented symbol,
   script and route exists in the source and that the 1.0.7 invented names
   never return; the three qualification scripts run here exactly as
   documented.

## 3. Test-quality findings

- The mandated gitleaks regression proves a repository containing a
  legitimate `.coderaven-gitleaks.json` keeps its exact contents and hash
  after analysis.
- The analyzer-execution negative test instruments the analyzer and proves
  ZERO executions when containment is unavailable.
- Contract tests cover invalid JSON, empty output, truncated output, tool
  configuration failures, valid zero-finding results and genuine findings —
  the mandated six-way distinction.
- Suite pollution risks were found during re-audit (shared sample repo,
  in-process script env mutation) and eliminated; the qualification-script
  test runs as a subprocess.

## 4. Environment-bound limitations (honest disclosure)

1. **No genuine AI endpoint** — inference qualified via protocol fixtures +
   the executable live procedure (live_checks.py, PENDING here).
2. **No kernel containment** — bwrap absent, unshare not permitted; the
   containment STUB exercises the real code path (arg construction, RO
   snapshot bind, network unshare, scrubbed env) and the fail-closed refusal
   is proven; actual kernel enforcement stays UNVERIFIED.
3. **No live GitHub writes** — logic verified at DB/unit level.

## 5. Qualification

Four distinct tiers in docs/RELEASE_QUALIFICATION_REPORT.md. The machine
self-audit verdict remains NOT QUALIFIED and is never overridden.
