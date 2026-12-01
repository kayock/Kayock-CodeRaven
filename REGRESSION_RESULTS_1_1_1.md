# REGRESSION_RESULTS_1_1_1.md

Partitioned complete regression (26 modules, every collected test covered):

| Module | Result |
|---|---|
Exact per-module results from the recorded run (work/final_regression.log):

| test_cr104_115.py | 41 passed |
| test_cr_repairs.py | 68 passed + 3 platform-skipped |
| test_cr_repairs2.py | 53 passed + 4 platform-skipped |
| test_cr_repairs3.py | 35 passed + 2 platform-skipped |
| test_cr_repairs4.py | 46 passed |
| test_cr_repairs5.py | 38 passed |
| test_cr_repairs6.py | 40 passed |
| test_cr_repairs7.py | 38 passed |
| test_cr_repairs8.py | 31 passed |
| test_cr_repairs9.py | 13 passed |
| test_cr_repairs10.py | 24 passed |
| test_cr_repairs11.py | 47 passed |
| test_phase2_benchmarks.py | 32 passed |
| test_phase3_structured.py | 20 passed |
| test_phase4_findings.py | 20 passed |
| test_phase5_verification.py | 9 passed |
| test_phase6_intelligence.py | 21 passed |
| test_phase7_8_profiles.py | 10 passed |
| test_platform.py | 16 passed + 1 platform-skipped |
| test_engine.py | 10 passed |
| test_api.py | 17 passed |
| test_providers.py | 9 passed |
| test_security.py | 17 passed |
| test_reports.py | 8 passed |
| test_index.py | 9 passed |
| test_analyzers.py | 18 passed |

Final sweep: **690 passed + 10 platform-conditional skips, 0 failed / 0 error** across all 26 modules (union of partitioned runs covers the complete collected collection).
Static: ruff clean. Security: bandit -r coderaven/ — no MEDIUM/HIGH.
Browser E2E: agent-browser live session — navigation, Intelligence Hub,
Relationship Graph, Retrieval Diagnostics, Benchmarks, Provenance all
rendering real backend data; zero page errors.
Pending live-model gates (tiers 4-5) honestly retained — see
LIVE_QUALIFICATION.md.
