# INDEPENDENT_AUDIT_v116.md — source-level audit of Kayock CodeRaven 1.1.6

Independent Z.ai audit of the FULL application at 1.1.6 (not only changed
modules). Method: full read of the handoff docs; source inspection of every
module in `coderaven/` (~24.5k lines); independent validation of all 15
handoff findings BEFORE repairs; full-suite regression; static analysis;
release packaging verification. The previous independent audits (v101–v115)
remain historical records.

## 1. Validation of the 1.1.5 handoff (all 15 findings re-derived from source)

| # | Finding | Independent verdict |
|---|---|---|
| 1 | FETCH_HEAD import failure | CONFIRMED (`ingest.py` old L107) |
| 2 | Dashboard stuck at 35%/static_analysis | CONFIRMED (`engine.run_job` old L85-91; API/UI read jobs.stage) |
| 3 | Timeout retried to 3×600s | CONFIRMED (`ollama._map_error` + `manager.chat` retry policy) |
| 4 | First failed batch abandons the role | CONFIRMED (`orchestrator.run_role` old L367-369) |
| 5 | 14B verified analyzer findings after reviewer crash | CONFIRMED (stages independent; reporting gap) |
| 6 | No operator-facing diagnostics | CONFIRMED (token ledger backend-only; exception path skipped event recording) |
| 7 | ALS reasoning exhaustion, no end-to-end tools | CONFIRMED (1024 cap removed at handoff; think-fill behavior unhandled) |
| 8 | Security roles not given vuln-bearing files | CONFIRMED (changed-scope targeting) |
| 9 | Poor source prioritization; language case | CONFIRMED (`_select_targets` rank-on-truncate; `risk_based_plan` lowercase vs "Python") |
| 10 | Style rows as suspected_defect | CONFIRMED (`Finding.status` default; no rule taxonomy anywhere) |
| 11 | Verification budget spent on lint | CONFIRMED (severity-only priority) |
| 12 | Verifier stdlib myth (urlopen/file:) | CONFIRMED model error; product kept disputed (correct) |
| 13 | Evidence-in-source fails on gutter | CONFIRMED (`_normalize_code` kept "124     try:") |
| 14 | Dedup concatenation can break evidence | CONFIRMED (COALESCE append) |
| 15 | YAML intelligent_audit shrinks Full Repository | CONFIRMED (`resolve_profile` yaml-as-explicit + risk intersect + language case) |

## 2. Architecture verdict

- The staged engine, durable work queue (CR-018), job-scoped inference
  authorization (CR-037/048/060), CR-025 evidence discipline, CR-036
  refutation grounding, CR-041 analyzer corroboration and the CR-056-083
  reproduction-evidence chain are sound and were preserved unchanged.
- The repaired retry/timeout policy removes the last accidental-complexity
  hotspot called out by ARCHITECTURAL_RECOMMENDATIONS.md.
- The shared Ollama + single llama.cpp topology is preserved; no per-model
  persistent servers were introduced.

## 3. Risks and residual limitations (not defects)

- Batch-budget throughput assumptions (8 tok/s) are conservative until a
  live job supplies measured rates; the arithmetic is disclosed per role.
- `intelligent_audit` risk selection remains a heuristic language/signal
  plan; it is disclosed as such and never silently applied.
- ALS end-to-end tool execution still lacks a live qualification job
  (P2.1); the mock-level lifecycle is tested.
- The P2000 GPU-offload experiment (P3.2) remains operator-approval-gated.
- Benchmark/qualification subsystem (CR-124…138) unchanged, per scope.

## 4. Security & containment

- bwrap containment, analyzer consent gating, zip-slip/symlink ingest
  defenses, git URL allowlist (https/ssh only), fail-closed inference
  authorization, token budgets and adjudication authority checks: all
  regression-tested and unchanged in strength. Migration 33 is additive.
- No new dependency was added (requirements unchanged); no Windows paths.

## 5. Release integrity

- `VERSION` = 1.1.6; CHANGELOG updated; `SHA256SUMS.sources` regenerated
  and verified from a fresh extraction by `scripts/package_release.py`
  (CR-085). Outer zip checksum written next to the zip, not embedded.
- Fixture qualification is complete; live local-model qualification is
  explicitly NOT claimed (see LIVE_QUALIFICATION.md).
