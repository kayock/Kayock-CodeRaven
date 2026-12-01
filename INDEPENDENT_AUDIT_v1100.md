# INDEPENDENT_AUDIT_v1100.md — pre-release inspection of the 1.1.0 work

Scope: benchmark scoring, corpus, structured-output pipeline, filtering,
presentation, verification, graph/retrieval, orchestration profiles, patch
edits, API endpoints, packaging. Method: source re-read of every changed
module + adversarial tests + full-suite regression + clean-package checks.
Not a self-audit shortcut: CodeRaven's own findings were NOT the primary
evidence — every phase ships tests written against the spec, and the
regression suite is the authoritative gate.

## Findings raised and fixed during this audit
1. `generate_unified_diff` used an invalid default argument (`"a/" + path`)
   — fixed to None-or-labeled form (caught by test collection).
2. `CapabilityRegistry.probe` called a non-existent manager accessor —
   fixed to `manager.get()` (caught by capability tests).
3. `InvestigationPack.render` mutated a copy, so truncated sections were
   still marked complete in manifests — fixed to mutate in place (caught by
   render-budget test).
4. `build_focused_context` stripped section content that
   `ContextBuilder.focused_evidence` consumed — fixed (KeyError caught by
   retrieval test).
5. `GraphBuilder.build` crashed on first build (state None) and reused
   per-file state from the wrong table — fixed (incremental test).
6. Route patterns required a leading `@` that `ast.unparse` does not emit —
   fixed (route-edge test).
7. Filter priority originally ranked low severity above critical (inverted
   rank arithmetic) — fixed (budget/priority tests).
8. `evidence_requirement` referenced the wrong parameter name after
   refinement — fixed.

## Residual risks (disclosed, not hidden)
- AI-dependent gates are pending live-model qualification (Phase 12 tiers).
- Graph call edges for dynamic languages remain approximate; certainty
  labels are carried everywhere the data is exposed.
- The dashboard UI does not yet surface the new intelligence endpoints;
  API + data are shipped, UI wiring is roadmap 1.2.x.
- Windows testing remains subject to the documented 1.0.x sandbox limits.
