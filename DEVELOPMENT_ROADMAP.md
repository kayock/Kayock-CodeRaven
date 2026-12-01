# DEVELOPMENT_ROADMAP.md — CodeRaven 1.1.0

## Shipped in 1.1.0
- Phase 1: CR-094…CR-103 benchmark-integrity repairs (all confirmed,
  all repaired, all regression-tested).
- Phase 2: expanded multi-language corpus (52 defects, 26 cases, splits),
  metrics module, provenance, ReviewBench adapter, comparison layer.
- Phase 3: constrained decoding + capability probing, compact schemas,
  staged recovery, reliability accounting.
- Phase 4: evidence requirements, pre-verification filter, presentation
  tiers, provenance endpoint.
- Phase 5: focused investigation packs, de-anchored adversarial checklist,
  verification cache.
- Phase 6: relationship graph with certainty labels, FTS5/BM25 retrieval
  with RRF, budgeted focused context, bounded investigation interface,
  intelligence API.
- Phase 7: review profiles, risk-based plans, configured-model routing,
  contribution metrics.
- Phase 8: structured edit specs, strict matching, in-application diffs.
- Phase 10: ablation runner + comparison guards.

## Next (1.2.x candidates)
- Live-model qualification of all AI-dependent targets (90% structured
  validity, cross-file recall, duplicate reduction, patch validity) using
  scripts/qualification/live_checks.py + scripts/ablation.py.
- SWE-CARE (CodeFuse-CR-Bench, Apache-2.0) import adapter.
- Dashboard views consuming the new intelligence endpoints (graph explorer,
  retrieval diagnostics, agent contribution) — endpoints shipped, UI wiring
  pending.
- Optional local embeddings behind the existing retrieval interface
  (measured first; never mandatory).
