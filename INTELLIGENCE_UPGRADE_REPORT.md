# INTELLIGENCE_UPGRADE_REPORT.md — CodeRaven 1.1.0

CodeRaven 1.1.0 evolves the v1.0.10 audit orchestration platform into an
intelligent software investigation platform. Every upgrade is measured or
honestly disclosed as unmeasured; nothing was weakened to improve numbers.

## What was implemented

1. **Benchmark integrity (Phase 1)** — CR-094…CR-103 repaired (see
   REPAIR_REPORT_v1100.md); combined scoring now uses union-of-matched-GT
   semantics; the expanded corpus replaces dirty clean controls.
2. **Scientific evaluation platform (Phase 2)** — 52 seeded defects across
   Python/JavaScript/TypeScript/Go in 26 cases (development/calibration/
   held-out splits) + 3 clean controls; `benchmarks/metrics.py` publishes
   exact formulas and leaves undefined metrics undefined; `provenance.py`
   records reproducibility metadata for every run; `external_adapters.py`
   implements a version-pinned ReviewBench import adapter (MIT, verified
   available) with human-adjudication support; `comparison.py` enforces
   run equivalence and reports trial variance.
3. **Structured-output reliability (Phase 3)** — provider-native JSON-schema
   output for Ollama (`format`) and OpenAI-compatible endpoints
   (`response_format`) with live capability probing and cached results;
   compact task-specific schemas (DefectHypothesis, ExaminationReport,
   EvidenceRequest, VerifierContribution) with a safe assembler that never
   manufactures findings; staged recovery pipeline (parse → schema →
   semantic validation → targeted corrections → bounded retries) with
   reliability accounting persisted to `structured_events`.
4. **Finding precision (Phase 4)** — category-appropriate evidence
   requirements; staged pre-verification filter (location → evidence →
   malformed → duplicate → priority) with auditable decisions and honest
   budget deferral; presentation tiers without invented confidence scores;
   `/api/findings/{id}/provenance` exposes origins, fingerprints, merges and
   pre-filter decisions.
5. **Adversarial verification (Phase 5)** — focused investigation packs
   (affected source, enclosing function, dependency-graph callers, imports,
   guards, tests, manifests) replace repository-batch context; the critic is
   de-anchored (never sees the reviewer's confidence/verdict) and works
   through an explicit challenge checklist; verification verdicts are cached
   only while snapshot identity + source content + criteria version +
   provider/model all match.
6. **Repository intelligence (Phase 6)** — deterministic relationship graph
   (call/inherit/test/route/model edges with exact/inferred/ambiguous/
   unresolved certainty) extracted incrementally at snapshot time; local
   retrieval (FTS5 BM25 + LIKE fallback, symbol lookup, graph expansion,
   RRF fusion); budgeted focused context with delivered-range manifests;
   bounded read-only investigation interface (8 operations, request/token
   budgets, snapshot-validated paths).
7. **Adaptive orchestration (Phase 7)** — four review profiles with explicit
   scope disclosures; risk-based specialist selection from languages +
   graph signals; model routing restricted to operator-configured models;
   per-agent contribution metrics.
8. **Patch intelligence (Phase 8)** — structured search-and-replace edit
   specs validated against the authorized snapshot; strict unambiguous
   matching (diagnostic-only whitespace hints); unified diffs generated
   deterministically in-application; validation-time integrity hash binds
   proposal + snapshot.
9. **Measurement-driven acceptance (Phase 10)** — ablation runner
   (scripts/ablation.py) comparing baseline vs capability-on configurations
   over the expanded corpus; the comparison layer refuses inequivalent runs.

## What is measured vs pending

- **Measured here (no live model):** deterministic track over the expanded
  corpus (see BENCHMARK_RESULTS.md); corpus validation; protocol-level
  structured-output behavior with fixtures; dedup/filter/presentation
  behavior on real audits; graph/retrieval end-to-end.
- **Pending live models:** the 90% valid-structured-response target,
  AI-track recall/precision improvements, adversarial-pass precision gain,
  ablation matrix AI columns. Live qualification scripts are provided; the
  gates stay honestly pending (LIVE_QUALIFICATION.md).


## 1.1.1 — production integration completed (CR-104…CR-115)

The 1.1.0 helper modules are now connected to their production workflows
(see PRODUCTION_INTEGRATION_MATRIX.md for the full traced call chains):

- **Constrained generation under authorization** (CR-104): probes carry the
  job identity; outcomes classified (supported/unsupported/unauthorized/
  transport_unavailable/untested); cache bound to provider+backend+model+
  config identity with config-change invalidation.
- **Compact schemas in production** (CR-105): `audit.response_mode`
  selects the narrow small-model contract (findings via the default model,
  bounded acknowledgement request possibly routed to the configured
  same-provider classification model); safe assembly into the standard
  findings/coverage records; comprehensive mode preserved.
- **Adaptive orchestration** (CR-106): profile resolution + risk-based plan
  persisted per audit; same-provider classification routing pre-authorized
  via the model set declared in `inference_context`; unauthorized switches
  still refused fail-closed.
- **Structured patch generation** (CR-107): `RepairEngine.propose` requests
  edit specs, matches strictly against the authorized snapshot, generates
  the diff in-application, records strategy + validation hash; per-request
  and config fallback to unified diffs; approval/staging untouched.
- **Retrieval in reviewer workflows** (CR-108): per-batch focused evidence
  with delivered-range recording; bounded read-only investigation for fresh
  findings.
- **Benchmark integrity** (CR-109…CR-113): union aggregates everywhere;
  corpora sanitized + leakage-validated; genuine ablation execution (both
  arms) with honest statuses; full equivalence checks with declared
  experimental variables; immutable run configurations + resume binding.
- **Historical comparison** (CR-114): `_stage_historical` +
  `compare_findings` over stable fingerprints.
- **Dashboard** (§13): Intelligence Hub, Relationship Graph, Retrieval
  Diagnostics, Focused Investigation, Benchmarks & Ablations, Finding
  Provenance views — all backed by the production endpoints, verified in a
  real browser session.
- **Independent-audit finding (this release)**: the bipartite matcher could
  double-assign one claim to two ground-truth defects (Kuhn's used-left
  invariant missing) — repaired with a regression test; historical inflated
  recall corrected.


## 1.1.2 — benchmark integrity and stabilization (CR-116…CR-123)

- Constrained-generation and all other ablation switches now drive REAL
  production behavior; activation evidence (observed, not requested) is
  recorded per case and summarized per run.
- Explicit experiment lifecycle; refused comparisons can never be reported
  as measured; deltas only under completed_comparable.
- Comprehensive comparison-equivalence validator over EFFECTIVE settings
  (13+ dimensions incl. temperature, sampling, digests, prompt hashes,
  profile, retrieval strategy, verification config, containment).
- Repeated-trial aggregation excludes incomplete/incompatible trials from
  qualified means with reasons; diagnostic-only statistics labelled.
- Benchmark resume binds the normalized EFFECTIVE configuration (migration
  34) including endpoint, digest, sampling and prompt hashes.
- Containment provenance: requested vs observed, fixture flagged.
- One authoritative benchmark aggregation shared by uninterrupted and
  resumed execution (CR-123) — scoring semantics identical by construction.
