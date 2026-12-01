# EVIDENCE_MANIFEST.md

## Published (this GitHub repository)

| Artifact | Location |
|---|---|
| Source | https://github.com/kayock/Kayock-CodeRaven |
| Branch | `main` |
| Release tag preserved | `v1.1.5` (pre-handoff packaged release) |
| Handoff docs | `CONTINUE-FROM-HERE.md`, `LIVE_QUALIFICATION_1_1_5.md`, `RUNTIME_FAILURE_ANALYSIS.md`, `OUTSTANDING_ISSUES.md`, `ARCHITECTURAL_RECOMMENDATIONS.md`, `SANITIZED_RUNTIME_CONFIGURATION.md`, `INSTALL_AND_UPGRADE.md`, this file |
| ALS / routing tests | `tests/test_als_protocol.py`, `tests/test_specialist_routing.py` |
| Checksums | `SHA256SUMS.sources` (inner); outer zip checksum next to the zip, not always in git (`.gitignore` has `SHA256SUMS`) |

The **handoff commit SHA** is `git log -1 --format=%H` on `main` after this publication. Compare the installed tree with `git status` (expect only gitignored `data/` and `coderaven.yaml`).

The outer zip checksum is written next to the zip by `scripts/package_release.py` (`SHA256SUMS`, gitignored). Do not embed that digest in files that are themselves inside the zip.

## Local operator archive (not on GitHub)

Root: `/home/kayock/Applications/Kayock-CodeRaven/data/handoff-1.1.5/`

| Path | Contents |
|---|---|
| `runtime-evidence/job-{56..65}.json` | Config, agents, analyzers, events, coverage, AI findings, adaptive_plan, prefilter, verification |
| `runtime-evidence/jobs_56_65_index.json` | Compact index |
| `runtime-evidence/token_usage_log_tail.json` | Token ledger from id ≥ 280 |
| `runtime-evidence/verification_urlopen_samples.json` | Job 65 B310 verification_json |
| `runtime-evidence/fetch_head_repro.txt` | Local clone `--no-checkout` + `checkout FETCH_HEAD` failure |
| `runtime-evidence/resources_handoff.txt` | `free` / `nvidia-smi` at archive time |
| `Kayock-CodeRaven-1.1.5.zip` + `SHA256SUMS` | Copied after `package_release.py` (also under `/home/kayock/Applications/`) |

These JSON files include **source excerpts** from audited repos (Bandit evidence, paths). Keep them private.

## What is missing from all archives

- Full model transcripts (Ollama/llama.cpp do not persist them; CodeRaven stores ≤2k chars only on the structured parse path).
- Per-second GPU traces during job 65.
- Job 56 ALS raw generations (only token counts 7×1024).

## Integrity

Job rows 56–65 were exported read-only from `data/coderaven.db`. Original DB left in place. Audited repos were not modified.
