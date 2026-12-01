# INDEPENDENT_AUDIT_v1110.md — pre-release inspection of the 1.1.1 work

Method: whole-source re-read of every changed module; production-path
integration tests through the real engine/authorization with a protocol-
conformant Ollama-style HTTP fixture; partitioned complete regression;
static + security analysis; browser E2E against the live server; clean-room
package verification. CodeRaven's own findings were not the primary
evidence — the regression suite and the live browser session are the gates.

## Findings raised and fixed during this audit
1. **Bipartite matcher used-left invariant missing** (scoring integrity):
   `maximum_matching` could assign one claim to two ground-truth defects,
   inflating detected counts (observed 4 vs honest 3 on the v1 corpus).
   Repaired with `used_left` tracking + `TestScoringMatcherInvariant`.
2. **Capability cache returned stale entries after provider config
   changes** — `get_cached` now recomputes the current identity
   (config-aware invalidation; `test_config_change_invalidates_cache`).
3. **`stats["failed_items"]` key dropped** from run_role's stats init during
   the CR-108 edit — any failed batch crashed run_role into the generic
   failed path (KeyError swallowed by the honest run-failure handler).
   Restored; TestDurableWorkQueue passes again.
4. **`job_config_overrides` undefined in `_run_ai`** (F821) — ablation
   toggles never reached the audit job config. Threaded through.
5. **Legacy repair tests broke under the new edit-spec default** — resolved
   by making the unified-diff fallback EXPLICITLY selectable per request
   (`RepairRequest.patch_mode`) and per config (CR-107 requirement), plus
   module-scoped fallback fixtures; the fallback validation semantics are
   unchanged and still tested.
6. **Fake provider fixtures lacked `structured_request` kw** — updated to
   the current provider contract (production call shape).
7. **Old capability/comparison/provenance tests pinned stale expectations**
   (1.1.0 corpus version, missing provenance dimensions, probe tolerated as
   non-request) — updated to the 1.1.1 classified API.
8. Batch-accounting/indentation defects introduced and repaired during
   integration (caught by ruff/ast before release).

## Residual risks (disclosed, not hidden)
- Live-model intelligence gates remain pending (tiers 4-5 of
  LIVE_QUALIFICATION.md); fixture tests establish protocol behavior, not
  AI reasoning quality.
- The dashboard Intelligence views are wired and browser-verified against
  seeded data; they render honest pending states where no records exist.
- Graph call edges remain approximate with certainty labels; retrieval is
  never counted as examination.
- Sanitized synthetic corpus is not equivalent to a secret external
  benchmark; ReviewBench import requires the operator's pinned manifest.
