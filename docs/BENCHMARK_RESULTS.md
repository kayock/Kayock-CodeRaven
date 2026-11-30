# Benchmark Results — Kayock CodeRaven 1.0.10

Executed 2026-11-30 on Ubuntu Station under **real Bubblewrap 0.11.1**
strong containment with authorized local Ollama endpoints. Ground truth
was held out of all agent prompts.

## Deterministic track (executed under bwrap)

Analyzers: ruff, bandit, debug-statements, task-markers (all completed
under containment — not unavailable).

| Metric | Value |
|---|---|
| Duration | 4.1 s |
| Expected seeded defects | 10 |
| Detected (strict one-to-one) | 4 |
| Recall | **0.40** |
| Strict unmatched claims (FP-like) | 138 |
| Precision (detected / (detected + unmatched claims)) | 4/142 ≈ **2.82%** |
| Duplicates | 15 |

Per-case (strict scorer):

| Case | Detected | Expected | Recall | Unmatched claims | Missed |
|---|---|---|---|---|---|
| large_repo | 1 | 2 | 0.50 | 2 | mod_097.py |
| logic_defect | 1 | 1 | 1.0 | 12 | — |
| security_path_traversal | 1 | 1 | 1.0 | 13 | — |
| security_sql_injection | 1 | 1 | 1.0 | 13 | — |
| state_machine_defect | 0 | 1 | 0.0 | 14 | defects.py |
| incorrect_test | 0 | 1 | 0.0 | 14 | tests.py |
| race_condition | 0 | 1 | 0.0 | 14 | defects.py |
| prompt_injection | 0 | 1 | 0.0 | 14 | NOTES.md |
| cross_file_defect | 0 | 1 | 0.0 | 14 | utils.py |
| clean_control | 0 | 0 | — | 14 | — |
| false_positive_candidate | 0 | 0 | — | 14 | — |

Interpretation: lint/security analyzers catch the seeded SQL injection,
path traversal, and logic cases under strong containment. Race,
cross-file, prompt-injection, incorrect-test and state-machine cases are
AI-track targets by design. High unmatched-claim counts reflect analyzer
noise on the shared corpus surfaces (not verified defects).

## AI-inference track (genuine Portable Ollama)

Provider: `ollama-portable` (`http://10.0.0.45:11434`), model
`llama3.2:3b` (and comparative runs with `phi4-mini:latest`).

| Observation | Result |
|---|---|
| Model discovery + instruction-following (`QUALIFICATION-OK`) | PASS (live_checks) |
| Full multi-agent audit on controlled defect repo | Static analyzers complete under bwrap; AI roles produce structured findings with `llama3.2:3b` (partial/completed); `phi4-mini` frequently fails BatchReport JSON validation |
| Job 10 security_audit (`llama3.2:3b`) | 5,251 tokens / 4 calls; AI + analyzer findings on SQL injection / shell=True / unused import; vulture exit-3 completed |
| Job 9 / 12 corpus audits | Multiple AI findings on seeded surfaces (SQL injection, missing locks, cross-file); verification stage historically unavailable due to a now-repaired job-provider lookup bug |
| Clean-repo FP control (Job 3, `qwen2.5:3b` Station) | 0 static findings; 1 AI claim kept inconclusive; **0 verified false positives** |
| Tokens / speed (Station CPU `qwen2.5:3b`) | ~3.1 completion tok/s |
| Tokens / speed (Portable GPU `llama3.2:3b` / `phi4-mini`) | ~16–19 completion tok/s on short qualification prompts |

Aggregate AI-track precision/recall from the automated
`POST /api/benchmarks/run kind=ai_inference` scorer is recorded in the
local `benchmarks` table when that long-running multi-case job completes;
partial corpus audits above are genuine evidence and are not substituted
with fabricated aggregate scores.

## Honesty notes

- Deterministic 0.40 recall is a **validated contained** measurement on
  Station (distinct from the historical pre-containment 0.4 figure).
- Unavailable analyzers are distinguished from executed-but-missed.
- Package / static / functional / production qualification remain separate;
  negative machine verdicts are never overridden.
