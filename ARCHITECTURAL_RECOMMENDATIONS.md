# ARCHITECTURAL_RECOMMENDATIONS.md

Recommendations from Station/Portable 1.1.5 live use (jobs 56–65), not from greenfield theory. Challenge existing decisions where measurements warrant it.

## What to keep

- Local-first inference authorization (job-scoped, fail-closed, LAN allowlist).
- Analyzer honesty (`completed` / `unavailable` / `skipped`) — gitleaks missing on job 65 was correctly reported.
- Independent verification that **does not** treat 14B agreement as proof (job 65 B310 stayed `disputed_finding`).
- Compact JSON for small models (WRN/Debug recovered or first-passed when they actually ran).
- Single shared Ollama + one llama.cpp for Bryce — do **not** spawn per-model persistent servers.
- 32768 context as a **capacity**, not an obligation to fill it every call.
- Containment (`bwrap`) and snapshot immutability.

## What to remove or shrink

1. **Global `review_profile: intelligent_audit` as a yaml default.** It silently turned Full Repository into one specialist (job 65). Mode keys already encode intent. Use `auto`. Intelligent audit should be a checkbox on the job.
2. **Timeout-as-unavailable retries.** This is accidental complexity that turned a 10-minute generation into a 30-minute failure with worse UX.
3. **Treating every analyzer row as `suspected_defect`.** Inflates qualification and verification until 14B argues with Ruff import-sort.
4. **`--no-checkout` + `FETCH_HEAD`.** Extra git state machine for no benefit; clone default HEAD.
5. **Dashboard coupling to `completed_stages`.** Operators need current work, not the last checkpoint.
6. **Duplicate intelligence narratives.** CONTINUE/INDEPENDENT_AUDIT/REPAIR_REPORT history is valuable archive; new work should not add another parallel qualification ontology. One job, one coverage matrix, one verification record.

## Inference reliability

- One HTTP attempt per logical complete() on timeout; retry only connect/reset.
- Record `kind=timeout` separately from `failed` in `token_usage_log`.
- If Ollama returns 4096 tokens and then times out, treat as truncated JSON and run the **existing** repair/retry **once**, not two more full 600s generations of the same prompt.
- Sequential jobs (`max_concurrent_jobs=1`) on a 4GB P2000 + CPU llama.cpp is the measured stable point. Concurrent 7B+Bryce (jobs 56+58) is how you get 600s timeouts.
- `keep_alive: 0` is honest RAM policy and brutal UX (reload 7B then critic). Recommend `keep_alive: 5m` during a job, 0 after job end.

## Context construction (without shrinking 32768)

- Context length is the **maximum** the backend will allocate, not the target prompt size.
- Rank files by language/analyzer hits/graph **before** grouping.
- Cap **files per batch** (already 4 in orchestrator) **and** retrieval chars so that `prefill_s + 4096/tok_s < timeout_s` using last measured tok/s (job 59 Bryce ~8.6 t/s CPU; 7B on P2000 was faster when unloaded).
- Job 65 retrieval 13287 chars on a batch that started with yaml/gitignore is waste. Retrieval should attach to **code** items.

## Structured output and failed batches

- `request_structured` already has bounded JSON repair. Provider exceptions must not skip it **and** must not abort the role (issues P0.3–P0.4).
- Empty CompactBatch `findings: []` is valid JSON and currently counts as success (jobs 57, 63). For security_reviewer, require either findings or an explicit per-file `examined` with `fully_examined` — already partly true — and flag “0 findings + analyzer B602 on an examined file” as a coverage contradiction, not a silent pass.

## ALS

- Keep native `{"tool","args"}`. Do not switch Bryce to OpenAI tools.
- Persist steps. Frame untrusted evidence (already done).
- Thinking models need a **think budget**, not a smaller model context.
- Ollama cannot load this GGUF; llama.cpp `--no-jinja` is required. Document that as topology, not a temporary hack.

## Specialists and evidence sharing

- Hypotheses from 1.1.5 (7B discover, WRN security, Bryce investigate, Debug logic, critic challenge, 14B adjudicate) remain **hypotheses**. This window did not produce a clean bake-off on the same files.
- Do not run all roles on all files. Pass a **finding pack** (implemented) + analyzer hits for those paths.
- 14B is a good focused verifier (~2 min, ~200 tokens out) and a bad discovery model on this GPU. Keep it off the 10-batch 32k discovery path.

## Cross-file investigation

- Graph retrieval fired on job 65 (`graph: true`, 6 sections) but the batch was docs. Cross-file only matters after code files are in the batch.
- ALS `find_callers` / `search_text` is the right API; it was never successfully invoked in CR jobs 56/59.

## Finding classification

- Split **tool hygiene** vs **defect hypothesis** at ingest.
- Verification budget applies to hypotheses.
- Independent proof remains: deterministic corroboration, reproduction, or human — not 14B confidence 1.0 (job 65 already encodes this in `evidence_standard`).

## Scheduling / resources (measured)

| Resource | Measurement |
|---|---|
| Station RAM | 22 GiB; ~10 GiB used at handoff |
| Portable RAM | 45 GiB; llama.cpp RSS ~3.0 GiB idle after sleep, 4.3–4.9 GiB while generating |
| P2000 | 4 GiB; 7B Q4_K_M ~2.9 GiB VRAM when loaded; **0% / 8 MiB** at handoff idle |
| Bryce tok/s | ~8.6 (CPU, `-ngl 0`) **recorded** |
| 14B verify | ~90–140s/finding **recorded** job 65 |
| 7B discovery | 600s timeout at 7293+4096 **recorded** job 65 |

On-demand load is correct. Concurrent heterogeneous CPU+GPU jobs are not, on this hardware.

## Progress and time-to-green

An ordinary operator should see: “AI 1/10, model 7B, 120s elapsed, 7k prompt tokens” — not a stuck 35% bar. Practical full-repo on this lab: static <1s; each 4-file 7B batch must stay well under 600s; skip style verification; 8 security verifications ~15 min. Job 65’s 46 min was mostly three stacked timeouts plus 14B.

## Install / config

- Ship `auto` review profile.
- Example yaml with placeholders, not lab IPs, in git.
- `coderaven.yaml` stays gitignored (already).
- Install script already exists; Windows docs should be marked unsupported for this product line rather than tested.

## Complexity that is still earning its keep

Fingerprint + historical classification, authorization contexts, sandbox tests, package checksum flow (CR-085). Do not rip these out to “simplify” — they are why CodeRaven is not a chatbot wrapper.

## Complexity that is not

Retrying timeouts; FETCH_HEAD; yaml intelligent_audit overriding Full Repository; displaying last completed stage; dumping Ruff I001 into the verifier.
