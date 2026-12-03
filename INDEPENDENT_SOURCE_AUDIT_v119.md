# INDEPENDENT_SOURCE_AUDIT_v119.md — application source audit

Independent Z.ai audit of the CodeRaven application (v1.1.8 tree) across
the twelve priority areas. Method: full read of the priority modules with
each candidate defect confirmed by code trace, caller analysis and — where
possible — execution against a live scratch database. Four findings were
reproduced by execution before repair; the rest by unambiguous code trace.

## Confirmed defects (all repaired in 1.1.9)

| ID | Area | Defect | Reproduced by execution |
|---|---|---|---|
| CA-Q1 | Audit completion / qualification | leaked loop variables crash `evaluate` when a mandatory runner never ran; otherwise double-counts the last run | YES |
| CA-Q2 | Audit completion / recovery | bounded retry of unacknowledged items was dead code (`pending` consumed before the loop) | YES |
| CA-Q3 | Cross-file investigation / context | focused evidence emitted 4000-char excerpts with the retriever's `complete` header, and emitted manifest-excluded sections | YES |
| CA-Q4 | Context budgeting / batching | symbol-aware split queried nonexistent column `path` (schema: `file_path`) — feature never executed | YES |
| CA-Q5 | Native tools / investigation | 12KB read cap misreported `total_lines`/`complete`; search missed matches beyond the cap | YES |
| CA-Q6 | Report accuracy | `summary["limitations"]` never written — disclosed limitations absent from all reports | code trace |
| CA-Q7 | Specialist routing | routing ran with `adaptive_routing: false` while authorization allowed only the job model — whole AI stage failed closed | code trace |
| CA-Q8 | Dashboard diagnostics | tier-filtered findings `total` was the filtered page size, breaking pagination | code trace |

## Areas audited clean

- Repository import and indexing (ingest, index, snapshot, graph, languages):
  walks, zip/git guards, manifest hashing, incremental graph state correct.
- Inference reliability (manager retry/timeout/budget ledger, providers,
  structured output): retry classes, idempotent reservation reconcile,
  timeout-not-retried policy behave as documented.
- Classification/deduplication (findings, classification, fingerprint,
  historical): conservative merges, fail-closed taxonomy, stable
  fingerprints.
- Evidence verification (verifier): strict range/evidence grounding,
  refutation grounding, independent-proof gating.
- Job recovery / work-queue resume (CR-C identity-preserving fix): correct.
- Ordinary-user operation (CLI, config defaults, audit routes, SSE):
  localhost defaults, env overrides, lifespan shutdown, SSE replay correct.

## Safeguards

Containment, analyzer consent, ingest defenses, inference authorization,
token budgets, adjudication authority, evidence discipline and benchmark
integrity: unchanged. The repairs are behavior corrections, not safeguard
changes. One incidental correctness improvement came out of the new tests
themselves (true line count for newline-terminated files).

## Qualification honestly not performed here

- Live model inference (no local inference hardware in this environment):
  all inference-path checks are fixture/scripted; live-model behavior is
  covered by the updated LIVE_QUALIFICATION requirements.
- Real systemd service operation (no systemd): the manual installation
  steps are written for the Ubuntu Station and must be exercised there.
