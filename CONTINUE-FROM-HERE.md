# CONTINUE-FROM-HERE.md

**Project:** Kayock CodeRaven **v1.1.5**  
**Handoff:** 2026-12-01 — Z.ai takes over development. This is the last Cursor-credit allocation for this project.  
**Installed tree:** `/home/kayock/Applications/Kayock-CodeRaven` on Station (`eric-UbuntuStation`).  
**Published tree:** https://github.com/kayock/Kayock-CodeRaven (`main`)

Do **not** start another broad feature cycle. Repair the confirmed operational failures in `RUNTIME_FAILURE_ANALYSIS.md` in priority order (`OUTSTANDING_ISSUES.md`). Acceptance tests are listed there.

## What this tree contains (1.1.5 live qualification)

Uncommitted-at-handoff repairs now in source (qualify before treating as production-proven):

- Native ALS protocol (`coderaven/ai/als_protocol.py`) mapped to read-only `InvestigationInterface`.
- Removal of the 1024-token ALS generation cap (job 56: 7×1024 think-fill, 0 tools).
- Specialist routing: Debug V3 for `logic_reviewer`, critic for adversarial, 14B for verification/false-positive.
- Sequential specialist evidence pack (`AgentOrchestrator.specialist_evidence_brief`).
- Case-insensitive language filter (`python` vs indexed `Python`).
- `max_files` truncation prefers source languages over dotfiles/docs **only when truncating**.
- `verification_budget` support (Station yaml: 8). Still consumed by analyzer style findings unless classification changes.
- Job recovery finalizes `cancelling` rather than re-queueing abandoned jobs.

These are **not** a completed intelligence qualification. See `LIVE_QUALIFICATION_1_1_5.md`.

## Read in this order

1. This file
2. `LIVE_QUALIFICATION_1_1_5.md` — measured jobs 56–65
3. `RUNTIME_FAILURE_ANALYSIS.md` — production-path root causes
4. `OUTSTANDING_ISSUES.md` — prioritized repairs + acceptance tests
5. `ARCHITECTURAL_RECOMMENDATIONS.md`
6. `SANITIZED_RUNTIME_CONFIGURATION.md`
7. `INSTALL_AND_UPGRADE.md`
8. `EVIDENCE_MANIFEST.md`

Detailed runtime JSON (job events, tokens, findings) is **not** on GitHub. It lives in the operator handoff archive (see `EVIDENCE_MANIFEST.md`).

## Constraints (do not violate)

- Windows is off-limits for this deployment.
- Preserve 32768 context length and 600-second **per-request** timeout. Do not silently shrink them. Nested retries currently multiply wall-clock (job 65: ~1800s for one batch).
- Do not reduce generation `max_tokens` without operator approval.
- Preserve shared Ollama (`:11434`) and llama.cpp (`:11435`) backends and existing model files.
- No paid APIs, new credentials, or model downloads unless the operator asks.
- Do not modify audited repositories (Black Arena live install, Kayock-Voice, etc.). Isolated clones under `data/repos/` are operator state, not product source.
- AI agreement is not independent proof. Analyzer output is not automatically a software defect.
- Containment (`bwrap`), inference authorization, and evidence provenance stay fail-closed.

## Immediate engineering focus

P0 — operator-visible reliability:

1. Git clone without `--branch` must checkout `HEAD`, not `FETCH_HEAD`.
2. Dashboard must show **in-progress** stage (`ai_analysis`), not last completed (`static_analysis` @ 35%).
3. Provider timeouts must not be retried as “unavailable” for 3×600s, and a failed first batch must not abort remaining batches.
4. Inference errors must be visible on the job page (timeout, tokens, batch index, retries).

P1 — audit intelligence:

5. Global `review_profile: intelligent_audit` must not silently shrink Full Repository Audit to one specialist.
6. Work-queue ordering must prefer source over docs even when `max_files` is not truncating.
7. Analyzer style findings (Ruff `I001`/`UP*`, Bandit `B101`) must not enter `suspected_defect` / verification budget as if they were defects.
8. Evidence-in-source must not require Bandit’s `NNN     code` line prefixes to appear in the file.

P2 — ALS / specialists:

9. Bryce ALS: end-to-end tool execution inside CodeRaven (still unproven on live jobs).
10. Do not send thinking models a 1024-token cap; also do not let `<think>` consume the full 4096 budget with no JSON.

## Verify after clone

```bash
.venv/bin/pytest tests/test_als_protocol.py tests/test_specialist_routing.py \
  tests/test_engine.py::test_language_filter_matches_python_case_insensitively \
  tests/test_engine.py::test_max_files_truncation_prefers_source_over_dotfiles -q
.venv/bin/pytest tests/ -q   # full regression; expected skips are environment-bound
```

Live Station/Portable inference is **not** required to compile or unit-test. It is required to close P0 timeout/ALS items.

## Packaging

Use `python scripts/package_release.py . 1.1.5` only after source is final. That script regenerates `SHA256SUMS.sources`, builds the zip, and verifies checksums from a fresh extraction (CR-085).

## Prior 1.1.x notes (abbreviated)

- 1.1.1–1.1.4: CR-104…CR-138, qualification system consolidation, packaging checksum flow.
- 1.1.5 Station: CR-139…CR-141; live Phi-4 / Portable inference work preceded specialist library and jobs 56–65.
- Historical packaging claims in older CONTINUE sections remain historical; this handoff supersedes “what to do next”.
