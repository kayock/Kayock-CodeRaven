# Outstanding Issues — 1.1.14 (cycle evidence frozen mid-run)

## Resolved this cycle
- CR-179..CR-184 all reproduced on 1.1.13, repaired, and re-verified with the
  independent harness (DEFECT_REPRODUCTION_RESULTS.md).
- The 33 independent-environment regression failures classified individually:
  analyzer-dependency gaps (REGRESSION_FAILURE_ANALYSIS.md); reasoned skipif
  preconditions added to tool-dependent tests; zero application defects there.
- Seed-5678 CR-116 residual, shared test-state contamination, archive-run
  incompleteness: resolved (see analysis doc).

## Open at evidence freeze (honest disclosure)
1. The full regression chain (normal + seeds 1234/5678 + station + archive
   from the final ZIP) was still executing when evidence was frozen. The
   six-defect harness verification completed (all green); the full-suite
   numbers for 1.1.14 were not yet captured. Next session: read
   /tmp/chain14.log + /tmp/junit_run_*.xml, or re-run.
2. Live-model qualification remains separate and is NOT claimed.
3. Boundary: a total rewrite of fs+index+stored manifest constitutes a
   DIFFERENT content identity; external-ledger comparison out of scope
   (disclosed, SNAPSHOT_MANIFEST_QUALIFICATION.md).
