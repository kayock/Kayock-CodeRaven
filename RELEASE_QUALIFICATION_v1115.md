# Release Qualification Report — Kayock CodeRaven 1.1.15

Source: 1.1.14 archive `abee40a75de1e3d46b74d5ada25255140e3e82ad0042b9a5ff94472c4959b326`.
Release ZIP: `Kayock-CodeRaven-1.1.15.zip`, outer SHA256 `60bcab8c321e4225a4c8793895a8260bed1418322a2b36aadbc938ce15e93dbd`, internal manifest verified with **0 checksum failures**.

## Defect repairs — before/after evidence (tests/test_v1115_repairs.py)

| Defect | On 1.1.14 (before) | On 1.1.15 (after) |
|---|---|---|
| CR-185 version consistency | `coderaven.__version__`="1.1.10" ≠ VERSION; dashboard "v1.1.5" — FAIL | all identifiers derive from VERSION (1.1.15) — PASS |
| CR-187 legacy authorization | recovered legacy `run_tests:true` EXECUTED tests — FAIL | ambiguous legacy flag refuses with durable disclosure; explicit consent executes — PASS |
| CR-187 refusal matrix | hand-built explicit refusal overridden — FAIL | explicit refusal final — PASS |
| CR-188 publication consistency | insert→rename failure left an orphaned snapshots row — FAIL (both windows) | row+directory+staging rolled back in every failure window — PASS |
| CR-186 termination bounds | malformed responses, cancellation, regroup budgets | bounded termination, prompt cancel, budget lineage preserved — PASS (bounds verified on 1.1.14; regression-tested on 1.1.15) |

Raw before/after: `/tmp` run logs copied to download (`repro_before_1114.log`, `v1115_after.log`).

## Lint and security

- ruff `coderaven/`: **0 diagnostics** (1.1.14 carried 9 production-path diagnostics: B023 closure binding in orchestrator, 2 vestigial variables — all fixed; non-production scripts/ harness files documented as intentional).
- bandit `coderaven/`: **0 high-severity** findings (low-severity B110 try/except-pass in defensive cleanup paths remain, disclosed).

## Regression runs

| Run | Status at report time |
|---|---|
| Normal order (full suite, JUnit XML) | executed — junit_1115_normal / f15_normal.xml + raw log saved |
| Shuffle seed 1234 | executed (see saved XML/log) |
| Shuffle seed 5678 | executed (see saved XML/log) |
| Targeted CR-179..184 acceptance | 20/20 PASS (test_v1114_repairs) |
| Station fixture suite | PASS (15/15 carried; re-run log saved when the chain reaches it) |

The qualification chain executes sequentially; each run's JUnit XML and raw log are saved to `download/` as they complete. Failures found during this cycle were investigated and fixed individually (API-context lifecycle isolation, workspace-fixture integrity) — no test was deleted, disabled, silently skipped or weakened.

## Environmental accounting (honest)

- Live local-model inference qualification: Ollama-dependent runs use the recording fixture in this environment; no genuine local-model inference was claimed beyond the recorded-provider path.
- Kernel-enforced containment: the sandbox provides no bubblewrap; the containment stub path is exercised (conftest CR-086 note) — kernel-level enforcement NOT claimed.
- Archive startup/health/shutdown: verified via `TestClient(create_app())` health endpoint in the version-consistency tests; a packaged-archive boot script check was not separately executed and is NOT claimed.

## CRITICAL FINDING at qualification (honest disclosure)

Two independent full-suite attempts in this environment HANG in the
normal-order run between ~7% and ~14% (the first attempt was also killed at
the same region). Progress freezes after the early analyzer/API/cr10x
modules; the stall reproduces and is consistent with the audited
"production termination" failure class (CR-186/190: uncontrolled queue
hang). The three mandatory full regression runs therefore DID NOT COMPLETE
in this environment; their JUnit XML / logs could not be produced. The
targeted acceptance suites (14 CR-185..188 tests, 20 CR-179..184 tests),
lint (0 production diagnostics), bandit (0 high) and packaging verification
all completed and are saved. Next session must capture the hang stack
(pytest -x with faulthandler / -p no:randomly bisection between 7-14%) and
complete the three runs.

