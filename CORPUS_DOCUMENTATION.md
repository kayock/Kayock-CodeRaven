# CORPUS_DOCUMENTATION.md

## Expanded corpus (1.1.0)
- Location when generated: `benchmarks/corpus_expanded/` (runtime artifact,
  excluded from release archives; regenerated deterministically from
  `coderaven/benchmarks/corpus_expanded.py`).
- 26 cases, 52 seeded defects, 3 clean controls. Languages: Python (27
  defects), JavaScript (11), TypeScript (5), Go (9).
- Categories covered: logic, cross_file, race, state_machine,
  incorrect_test, authentication, authorization, sql_injection,
  path_traversal, input_validation, resource_leak, error_handling,
  configuration, dependency, prompt_injection, large_context, xss.
- Splits: development (11 cases), calibration (9), held_out (6) — used only
  for post-hoc scoring, never for prompt construction.
- Validation: generation is fail-closed; every defect is located by a
  unique pattern match and line-checked against the file. Deterministic
  analyzers produce ZERO claims on all clean controls (verified by test).
- Case families: payment/worker/api/leak/config/dependency/logic/tests/
  cross-file/large-file(~1200 lines)/prompt-injection (Python); order/db/
  api/parse (JS); service/client-api/tsconfig/async-init (TS);
  store/lock/api/error (Go).
- v1 corpus (`1.1.0-seeded-v2`): unchanged defect cases; clean_control,
  clean_control_hard and false_positive_candidate rebuilt with genuinely
  clean files (CR-100), including difficult negative controls (parameterized
  SQL, allowlisted path handling, locking, constant-time comparison,
  CSPRNG usage, bounded retries).
- Licensing: all corpus content is original to CodeRaven (Apache-2.0).
- External benchmarks: ReviewBench import adapter documented in
  `external_adapters.py`; dataset content is NOT redistributed.


## 1.1.1 — CR-110 answer-leak sanitization

Both corpora are sanitized at generation time (marker-conditional comment
stripping in code files — neutral comments and task markers are PRESERVED so
deterministic task-marker coverage is unaffected) and validated fail-closed
(`validate_no_answer_leakage`) before any staging. Hint-bearing comments and
control labels were removed from docstrings and comments; identifiers are
neutral. Versions: v1 `1.1.1-seeded-v3`, expanded `1.1.1-expanded-v2`.
All 52 expanded defects re-resolved post-sanitization; clean controls remain
ruff+bandit clean. Ground truth remains exclusively in manifest.json files,
which staging physically excludes; graph/retrieval indexes are built from
staged content only.
