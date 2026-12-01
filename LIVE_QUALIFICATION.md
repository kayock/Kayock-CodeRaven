# LIVE_QUALIFICATION.md (1.1.1)

Qualification tiers (unchanged policy — negative results are never
overridden):

1. **Package readiness** — clean extract, checksums, import + startup.
2. **Static qualification** — ruff + bandit + full pytest suite.
3. **Functional qualification** — deterministic benchmark tracks, protocol
   fixture qualification for structured output, graph/retrieval end-to-end.
4. **Genuine intelligence qualification** — REQUIRES a real local model
   endpoint. PENDING in this build environment.
5. **Production qualification** — operator Station with strong containment.

## Verified components (symbols verified against source, CR-089)

- `ProviderManager` — job-scoped inference authorization (CR-037/060) and
  CR-104 capability probing under the SAME authorization.
- `AIProviderConfig` — provider identity, context length, timeouts,
  optional `classification_model` for CR-106 same-provider routing.
- `generate_corpus` (v1) and the expanded corpus generator — ground truth
  isolation enforced by staging (CR-019) and leakage validation (CR-110).
- Audit control routes: `/api/audits/{job_id}/pause`, resume, cancel.
- Review profiles, adaptive plan, retrieval context, bounded investigation,
  structured edit patches — all wired into the production audit workflow
  (see PRODUCTION_INTEGRATION_MATRIX.md).

## Gates pending live models (do NOT mark passed without real inference)
- >= 90% valid structured responses (small-model benchmark tasks)
- combined AI-track recall improvement on the expanded corpus
- adversarial-pass precision gain vs token cost
- duplicate reduction >= 40% without losing unique valid findings
- valid patch proposal rate improvement (edit specs vs raw diffs)
- ablation matrix AI columns (CR-111: capability-on vs capability-off runs)

## How to qualify (operator)

```bash
./scripts/install.sh
python scripts/qualification/local_checks.py            # tiers 1/2/3
python scripts/qualification/live_checks.py inference \
    --endpoint http://127.0.0.1:11434 --provider-type ollama --model <model>
python scripts/qualification/live_checks.py containment  # tier: bwrap
python scripts/ablation.py --corpus expanded --provider ollama-local \
    --model <model>            # CR-111: runs BOTH configurations per capability
# dashboard: Intelligence section exposes profiles, graph, retrieval,
# contribution, structured-output reliability, benchmark history, ablations.
```

Record results in BENCHMARK_RESULTS.md with the run provenance block.


## 1.1.3 live-qualification additions

- scripts/ablation.py executes every supported experiment through the
  authoritative qualification system; with a live endpoint the arms record
  actual activation evidence and the qualification verdicts are genuine.
- Patch-generation qualification: propose → validate → disposable apply →
  syntax → behavioral repair → regression assessment, per arm, on shared
  immutable manifests. Protocol fixtures qualify the path only.
- Incremental-review qualification: shared base/head revisions, changed-
  only scope, historical comparison, equivalence vs complete-review
  baseline. Production-safe synchronous execution (coderaven/audit/sync.py).
- Containment gates: strong containment claims require per-operation
  evidence; requested-but-unavailable stays negative. Negative machine
  verdicts are never overridden.


## 1.1.4 live-qualification additions

- All live gates remain honestly pending; the 1.1.4 repairs make the
  FUTURE genuine measurements stricter, not weaker: patch-generation
  qualification will require executed behavioral oracles (production
  sandbox before/after runs), capability experiments require observed
  activation evidence establishing the arms' difference, and execution
  tiers are derived from trusted records (unknown tiers can never pass
  as genuine).
- The patch-evaluator integration path is production-only: genuine local
  model testing exercises RepairEngine propose → authorized apply →
  behavioral oracle exactly as an operator workflow would (CR-135).
- Qualification tiers remain: package readiness / static / functional /
  genuine intelligence / production qualification. Negative machine
  verdicts are never overridden.

## 1.1.5 Station live-qualification

- `live_checks.py inference --endpoint http://127.0.0.1:11434 --provider-type ollama --model qwen2.5:3b` → PASS.
- `live_checks.py containment` → PASS (bubblewrap 0.11.1, strong probes).
- Expanded deterministic benchmark completed (see BENCHMARK_RESULTS.md).
- Full expanded AI benchmark and 90% structured-output target: **not
  completed**. Incomplete genuine jobs are not published as
  `completed_comparable` intelligence.
