# INDEPENDENT_AUDIT_v1120.md — pre-release inspection of the 1.1.2 work

Method: whole-source re-read of every changed module; integration tests
through the real engine and a protocol-conformant Ollama-style HTTP
fixture; partitioned complete regression (27 modules, 0 failed / 0 error);
ruff clean; bandit csv — zero HIGH findings; clean-room package
verification (191 checksums, 0 failures, import OK, VERSION 1.1.2).

## Findings raised and fixed during this audit
1. **Migration 34 ordered before CREATE TABLE** — fresh databases failed to
   create `benchmark_runs` entirely (caught by the CR-113 regression suite).
   Reordered; all migration-dependent suites green.
2. **Second unguarded graph-channel source** — `search()` fused graph hits
   into the lexical channel independently of the focused-context gate, so
   the repository-graph arm leaked into the retrieval arm. Both sources now
   thread `include_graph` (verified by channel-tag assertions).
3. **`_capability_activation` broke on sqlite3.Row.get** — activation
   evidence silently reduced to structured-request counts. Hardened.
4. **Broken multi-line import in the incremental evaluator** — repaired
   after ruff flagged the residue.
5. **Lifecycle `status` unbound in the ablation loop** when both arms
   completed without exceptions (UnboundLocalError) — initialized and
   classified.

## Disclosed limitations (not defects)
- The graph-channel DELIVERY within `build_focused_context` resolves only
  when the affected file's graph chunk materializes; where it does not, the
  graph arm degenerates to the lexical arm (recorded honestly in the
  ablation activation evidence — the arms are never presented as different
  when their production behavior is not).
- `model_digest` is available only from Ollama-style endpoints; other
  backends record the limitation and resume applies conservative refusal.
- Live-model qualification gates remain pending (no endpoint in this
  environment); all AI-dependent ablation arms are `pending_live_model`,
  never "measured".
