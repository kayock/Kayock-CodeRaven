# REGRESSION_RESULTS_1_1_5.md

**Final qualification sweep on the 1.1.5 repair tree: ONE single
uninterrupted run of the complete suite: 799 tests collected, 788 passed,
11 skipped, 0 failed, 0 error (pytest exit 0).** PATH included the
qualification venv so ruff/bandit analyzer integration executed.

Collection change vs 1.1.4 (792 → 799): +7 tests for CR-139/140/141
(identity regression, one-sided configuration, specialized missing
evidence, specialized provenance recording). No 1.1.4 tests deleted.

## Static and security analysis

- ruff: **All checks passed**
- bandit, production scope (coderaven/ + scripts/): **0 HIGH, 1 documented
  MEDIUM** (B310 fixed-scheme localhost health probe), 64 LOW.

## Executed qualification checks

1. Complete Python regression suite — single uninterrupted run, 788/11/0.
2. Ruff — clean.
3. Bandit production security analysis — 0 HIGH.
4. CR-139 identity-regression tests (unit + production workflow).
5. CR-140 specialized provenance / missing-evidence tests.
6. CR-141 one-sided configuration refusal.
7. Database migrations 1–30 on a fresh live-workspace database.
8. live_checks genuine inference — PASS.
9. live_checks strong containment — PASS.
10. Expanded deterministic benchmark — completed (not an AI intelligence result).
11. Package readiness — executed at packaging of 1.1.5.
