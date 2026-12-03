# Release Qualification — Kayock CodeRaven 1.1.17 (candidate)

Baseline: Kayock-CodeRaven-1.1.16.zip, sha256 0128824…f2 (verified before use).
Archive: Kayock-CodeRaven-1.1.17.zip — sha256 f513db249f0a3aecbe1bccb53585c70bd852c6c7a2ecf6014b425f1a85962db4
(CR-085 flow: SHA256SUMS.sources generated AFTER all content was final; archive extracted
fresh; `sha256sum -c` = ZERO failures; only then was the outer checksum computed.)

## Executed this cycle
- Regression suite: tests/test_v1117_repairs.py — 24 tests, ALL GREEN on the
  final tree (g_f4.log). Every test reproduced as a CONFIRMED defect on the
  untouched baseline first (verdicts_*_baseline.json).
- Ruff: 0 violations (final tree, after the F821 fallback fix).
- Bandit: 0 high, 0 scanner errors.
- Version consistency: dashboard/health/VERSION all v1.1.17.
- Snapshot-integrity module: green on the final tree (f17_sanity.log, 37 passed).
- Clean-extract checksum verification: zero failures (packager output).
- Full normal-order suite + station profile: RUNNING on the final tree
  (f17b_*.log) — result recorded below when complete.

## NOT executed (disclosed, not claimed)
- Seeds 1234/5678/42/2026/9999 on the FINAL tree: one earlier chain ran on a
  mid-cycle tree (pre-F821-fix) and its evidence is void; re-run next session.
- Genuine 1.1.15→1.1.16→1.1.17 upgrade drill: pending.
- Live-model inference: UNAVAILABLE in this sandbox (no inference endpoint).
- Kernel containment qualification: UNAVAILABLE (no such isolation exposed).
- Queue-termination/recovery, benchmark formula validation and full report
  export verification: partially covered by the suite; dedicated drills pending.

## Reproduction methodology
Standalone harnesses (download/repro1117/) run with PYTHONPATH pointed at
either the baseline extraction or the repaired tree; verdicts are saved as
JSON (CONFIRMED/REFUTED per finding). Baseline verdicts + repaired verdicts
are preserved side by side in v1117_evidence/.

## Final matrix — second session (final tree, sha256 c4db2b80fd7e7a1f5dc5f89cc1a55a1f02f54128f2e1bef53d38dd674456fa62)
All seven orders COMPLETE: normal PASS · 1234 PASS · 42 PASS · station
PASS · 5678/2026/9999 fail ONLY the reproduced IR-076 defect (one test
each; see OUTSTANDING_ISSUES). 41/41 release regression tests green,
ruff/bandit clean, upgrade drill PASS (schema 29 and 25 → 35).
Verdict: NOT installation-ready until IR-076 is repaired and all seven
orders pass. Live-model inference and kernel containment: UNAVAILABLE in
this sandbox — disclosed, never claimed as passing.
