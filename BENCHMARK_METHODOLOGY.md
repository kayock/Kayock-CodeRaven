# BENCHMARK_METHODOLOGY.md

## Corpora
- **v1 corpus** (`benchmarks/corpus.py`, version `1.1.0-seeded-v2`): the
  original 12 cases, with clean controls rebuilt (CR-100).
- **Expanded corpus** (`benchmarks/corpus_expanded.py`, version
  `1.1.0-expanded-v1`): 26 cases / 52 validated seeded defects across
  Python, JavaScript, TypeScript, Go + 3 clean-control cases. Splits:
  development / calibration / held_out (scoring respects the split tag).
  Every ground-truth entry is resolved and validated at generation time by
  a UNIQUE `expect_pattern` match; the corpus hash (SHA-256 over all case
  files) is recorded in every benchmark record. Validator hints never ship
  in manifests; staging physically excludes manifests (CR-019), so ground
  truth never enters agent prompts.

## Tracks
- **deterministic**: analyzers only (ruff, bandit, debug-statements,
  task-markers). No AI. Per-case analyzer accounting distinguishes
  completed/unavailable/skipped/failed/interrupted/invalid (CR-098); a
  clean-control false-positive total is only meaningful when every selected
  analyzer completed.
- **ai_inference**: full audit jobs with a configured model; AI and
  deterministic findings scored separately; combined scoring = union of
  matched ground-truth identities (CR-094); verification decisions
  classified per CR-097.

## Matching
Strict CR-004 semantics over a deterministic maximum-cardinality bipartite
matching (CR-096): exact canonical file identity, semantic identity (title
marker OR category), line distance ≤ 5, strongest-distance preference, fully
order-independent. Matching rules are never weakened.

## Durability & resume
Every case outcome is persisted to `benchmark_case_results` the moment it is
scored; `resume_run_id` continues an interrupted run without double scoring;
failed/timed-out cases stay in the denominators; `partial_run` is flagged.

## Reproducibility
Every run records: CodeRaven version, git identity, corpus version + hash,
scorer version, prompt template version + hash, provider/model, context and
output limits, analyzer inventory + availability, OS/CPU/memory/accelerator,
containment tier, runtime, token usage, and complete case outcomes
(`provenance.py`). Unavailable metadata stays None — never invented.

## Comparative evaluation
`comparison.py` refuses comparisons across differing corpus hashes, scorer
versions or incomplete runs; repeated trials report mean/stdev/min/max;
the significance heuristic is deliberately conservative (non-overlapping
one-sigma ranges only).


## 1.1.2 — effective configuration identity and honest aggregation

Benchmark identity is the normalized EFFECTIVE configuration (migration
34): implementation version, corpus version+hash, scorer, prompt-template
hash, provider type + normalized endpoint + proxy flag, model identifier +
endpoint-reported digest (unavailability disclosed), temperature/top_p,
context and output limits, review profile, experimental switches, analyzer
inventory, containment requirement. Resume rebuilds the manifest and
refuses ANY changed key. Aggregation is single-authority (`_aggregate_ai`)
for fresh and resumed runs. Ablations carry an explicit lifecycle and
activation evidence; fixture-tier execution is never reported as a genuine
intelligence measurement.


## 1.1.3 — one authoritative qualification system

All comparison semantics (direct, repeated-trial, equivalence matrix,
ablation, specialized experiments, API, dashboard, CLI) flow through
`coderaven/benchmarks/qualification.py`: measurement manifests bind corpus
CONTENT hashes separately from runtime snapshot ids; experimental policies
declare variables, dependent fields, permitted trial-level variation,
measurement contracts and minimum accepted trials; EVERY trial is qualified
before its measurements enter any aggregate; between-group equivalence
verifies the intended difference actually exists. Specialized experiments
(patch / incremental) qualify on their own contracts — recall is never
manufactured. Observed containment derives exclusively from execution
records (migration 35); requested containment never substitutes for
enforcement.


## 1.1.4 — complete configuration, activation contracts, honest tiers

- Within-group and between-group equivalence compare the COMPLETE
  normalized effective experimental configuration: every supported switch
  (with its production default substituted when a record omits it) plus
  any configuration key both records carry — configuration drift inside a
  group is refused and new fields cannot bypass enforcement (CR-132).
- Experiments publish improvements ONLY when capability-specific
  activation contracts are satisfied by OBSERVED execution evidence:
  baseline arm = capability executed zero times, modified arm = actually
  executed, modes/strategies differ where applicable; evidence must be
  bound to the trial's execution (CR-133).
- Execution tiers use the honest vocabulary (genuine / protocol_fixture /
  deterministic_only / mixed / not_applicable / unknown) derived from
  trusted execution records; unknown tiers never qualify or compare
  (CR-137).
- Containment observations bind to THIS benchmark run's execution records
  with per-analyzer bindings; the deterministic track reports its actual
  in-process tier — never registry resolution or unrelated historical
  records (CR-138).
