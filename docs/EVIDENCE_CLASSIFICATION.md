# Conservative Evidence Classification — Kayock CodeRaven 1.0.6

This document is the authoritative specification of what CodeRaven's
evidence system may claim, and how each claim is classified. It implements
the 1.0.6 architectural policy (CR-067 … CR-069):

> Generic assertions cannot safely establish arbitrary software claims.
> A deterministic evaluator proving that a substring exists is NOT
> equivalent to proving the software defect described in a finding.
> Where the application cannot establish that evidence proves the specific
> claim, the finding retains an unresolved status. Fewer verified findings
> are preferable to misleading verified findings.

## The nine classification categories

| # | Category | Examples | Where produced |
|---|---|---|---|
| 1 | **Observed execution facts** | "process exited 1", "marker present in complete stdout capture", "symbol not defined per AST resolution", "marker absent from complete capture" | `agents/evidence.evaluate_assertion` — every result carries `observed_fact` |
| 2 | **Deterministic analyzer findings** | bandit B608 on app/main.py re-established against the exact snapshot | analyzer registry runs (audit static stage; `analyzer_rule` evaluator) |
| 3 | **AI-generated hypotheses** | finding text, reproduction text, verifier verdicts, `execution_path_possible` booleans | agents; always labeled reasoning, never evidence |
| 4 | **Evidence supporting a hypothesis** | matched generic output/exit assertions (category 1 facts relevant to the claim) | classification `behavior_observed` |
| 5 | **Independently established defect proof** | trusted-harness analyzer rule re-confirmed on the exact snapshot + strict grounding + AI confirmation | classification `harness_established` → `verified_defect` |
| 6 | **Independently established refutation** | — only explicit human adjudication — executed evidence can NEVER refute (CR-068/069) | `adjudicate_finding` |
| 7 | **Human adjudication** | `false_positive` / `verified_defect` / `accepted_risk` with declared authority + substantive justification + evidence note | `audit/findings.adjudicate_finding` |
| 8 | **Accepted risk** | recorded risk acceptance with authority and justification | adjudication decisions |
| 9 | **Inconclusive evidence** | ordinary non-reproduction, missing markers, empty output, unrelated commands, intermittent one-run failures, unsound symbol resolution, incomplete executions | classification `inconclusive` / `execution_incomplete` |

## Evidence-classification vocabulary (`evaluate_spec`)

| Classification | Meaning | Verifier mapping |
|---|---|---|
| `harness_established` | An independently maintained, application-controlled analyzer rule re-established the deterministic defect signature against the EXACT snapshot | With strict grounding + AI confirmation → `verified_defect` (independent proof kind `trusted_harness_rule`) |
| `behavior_observed` | Generic output/exit assertions matched — OBSERVED FACTS only | `requires_human_review` when the AI confirmed (supporting evidence recorded in `verification_json.supporting_evidence`); repository-controlled output can never certify the claim |
| `execution_incomplete` | The evidence-collection process did not complete (refused, cancelled, interrupted, no observed exit) | No evidentiary effect; the record is honest diagnostics |
| `inconclusive` | Nothing decisive observed — including ordinary non-reproduction and absence observations | No status conversion; AI refutations stay `disputed_finding` |
| `invalid` | Contradictory results, binding failures, tampered records | No proof; disclosed |

Removed in 1.0.6: `reproduced` (generic matches are no longer automatic
proof) and `absence_proven` (no automatic refutation from missing markers
or substring absence).

## Evaluator semantics

| Evaluator | What it establishes | What it can never do |
|---|---|---|
| `exit_status` | The observed process exit code | Prove the defect; a nonzero exit is a fact, not a proof |
| `output_contains` | A marker occurred in a complete capture | Prove the defect — printing a marker without executing the affected functionality changes nothing |
| `output_not_contains` | A marker was absent from a COMPLETE capture | Prove absence — one run's output does not establish impossibility (CR-068) |
| `absence_symbol` | Syntax-aware resolution (Python AST: defs, classes, assignments, imports/aliases, dotted names); unsound resolution → inconclusive | Dismiss a finding — symbol absence does not disprove aliases, dynamic dispatch, generated code, or cross-file references (CR-069) |
| `analyzer_rule` | An application-controlled analyzer rule re-fired against the exact immutable snapshot (trusted harness) | Nothing automatic for claims the rule does not semantically encode; a non-firing rule is an honest inconclusive |

## Why executed evidence cannot refute

Complete output capture establishes what a command EMITTED, not what the
software CANNOT DO. Test execution coverage is not proof of absence;
intermittent and environment-dependent defects are not disproven by one
non-reproducing run (CR-068). Refutation is therefore exclusively a
human adjudication (category 6/7), optionally informed by observed facts
recorded honestly.

## Database, API and qualification consistency

- `assertion_specs`: v2 specifications, hash-pinned AT APPROVAL TIME
  (`spec_hash`, migration 27); revoked/legacy-unpinned specifications
  cannot anchor new evidence.
- `reproduction_plans`: the complete execution plan (finding, snapshot,
  job, specification, exact command, environment, isolation policy,
  resource limits, network authorization) frozen with `plan_hash`;
  atomic claiming (`execute_rowcount` guard) prevents replay and
  concurrent execution; consumed plans record their run identity.
- `test_runs`: `plan_id` + `started_at` bind executions to plans and
  provide the chronology identities; qualification and reproduction
  validation consume these authoritative records.
- API (`/reproduction/*`): spec approval → plan approval → execution of
  the approved plan exactly; deterministic-only re-verification by
  default, AI re-verification through the authorized standalone chain
  (CR-074), accurate HTTP outcomes (CR-073).
- Qualification: `requires_human_review` remains an unresolved status —
  the findings gate accepts only `verified_defect`, `false_positive` and
  `accepted_risk` with recorded authority.


## 1.0.7 stabilization additions (CR-078/079/084)

- **Trusted-harness authorization:** the `analyzer_rule` evaluator executes
  ONLY through the authoritative registry policy boundary
  (`authorize_analyzer` / `authorized_run` — the same consent/execution-risk
  policy as audits, probes and benchmarks), ONLY for analyzers on the
  fail-closed `evidence_safe` allowlist, and ONLY under the audit job's
  recorded analyzer consent. Unavailable/unauthorized → inconclusive.
- **Claim binding:** `harness_established` requires the finding to BE the
  analyzer's own deterministic claim (analyzer origin, same tool, exact
  bracket-token rule identity, exact canonical path, intersecting source
  range, optionally pinned tool version). Rule observations relevant to
  broader AI claims are recorded as observed facts (`behavior_observed` —
  supporting evidence requiring human adjudication); the application does
  not attempt semantic equivalence for arbitrary AI claims.
- **Completion semantics:** every approved assertion is mandatory —
  `harness_established` and `behavior_observed` require EVERY assertion to
  have completed and matched; unsupported or unavailable mandatory
  assertions keep the whole specification inconclusive; partial
  observations are preserved per-assertion without overstating completion.


## 1.0.8 additions (CR-086/088)

- **Analyzer status accuracy:** `completed` requires BOTH a contract-valid
  exit code AND valid structured output; malformed, missing, truncated or
  incomplete analyzer output is `failed` (never a clean result), and failed
  analyzers are inconclusive in evidence verification — a harness rule can
  never re-establish evidence from a run that did not produce valid output.
- **Containment visibility:** every analyzer result records the enforced
  containment tier (`containment`); unauthorized or uncontained external
  execution is refused before the analyzer runs.
