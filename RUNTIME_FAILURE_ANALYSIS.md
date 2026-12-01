# RUNTIME_FAILURE_ANALYSIS.md

Each item: confirmed observations, source, cause class, reproduction, proposed repair, risks, tests.  
**Cause class:** Confirmed = demonstrated in code + runtime. Suspected = code path fits measurements but one link untraced.

Line numbers refer to the 1.1.5 tree at handoff (post-qualification repairs). They will shift after P0 patches.

---

## 1. GitHub import fails with FETCH_HEAD when branch is omitted

**Observations (confirmed).**  
`ingest_git` clones with `--no-checkout`, then checks out `FETCH_HEAD` if neither branch nor tag is set. A local reproduction (`git clone --no-checkout <this-repo> /tmp/.../repo`) created **no** `.git/FETCH_HEAD`. `git checkout FETCH_HEAD` → `error: pathspec 'FETCH_HEAD' did not match any file(s) known to git`. `git checkout HEAD` succeeded.

Repo 44 (`Kayock-voice` from `https://github.com/kayock/Kayock-Voice`) exists in the Station DB, so import can succeed when a branch/tag is supplied or when git writes FETCH_HEAD for other reasons. The no-branch path is the broken one.

**Source.** `coderaven/repo/ingest.py` — `ingest_git` (clone args ~103–108).

```107:108:coderaven/repo/ingest.py
        checkout = ["-C", "repo", "checkout", "FETCH_HEAD" if not (branch or tag) else (branch or tag)]
        _run_git(checkout, cwd=tmp)
```

**Cause (confirmed).** `FETCH_HEAD` is populated by `git fetch`, not by `git clone --no-checkout`. After a clone, the correct default is `HEAD` (or `origin/HEAD`).

**Reproduction.** Dashboard/API git import with URL only, empty branch. Or the clone/`checkout FETCH_HEAD` commands above.

**Repair.** Checkout `HEAD` when branch and tag are omitted. Optionally `clone` without `--no-checkout`. Do not invent a default remote branch name.

**Risks.** Repos whose default branch is not what the operator expected still need an explicit branch field — that is honest, not a regression.

**Tests.** Unit/integration: clone a local bare repo with `--no-checkout` omitted-branch path; assert working tree files exist and `rev-parse HEAD` matches the source default. Negative: invalid branch still raises `IngestError`.

---

## 2. Dashboard stays at 35% / `static_analysis` during AI analysis

**Observations (confirmed).** Jobs 58, 63, 64, 65 (during 7B) reported `stage=static_analysis`, `progress=0.35` while `agent_runs` showed a running security reviewer and events included `stage: ai_analysis`. Job 65 later completed; during the 30-minute 7B call the UI would have shown 35%.

**Source.**

```74:91:coderaven/audit/engine.py
            for stage in STAGES:
                ...
                self.events.publish(job_id, "info", f"stage: {stage}", stage=stage)
                await handler(job_id, checkpoint, cancel)
                completed.append(stage)
                ...
                self.db.update("jobs", job_id, {
                    "stage": stage, "checkpoint_json": json.dumps(checkpoint, default=str),
                })
```

`jobs.stage` is written **after** the handler returns. During `_stage_ai_analysis`, the last written stage is `static_analysis`. Progress 0.35 is written at the end of static analysis (`engine.py` ~341) and only incremented after a **successful** AI batch (`orchestrator.py` ~343–347). A hanging/failing first batch never moves the bar.

Dashboard reads `a.stage` / `a.progress` from `/api/audits` (`web/js/views1.js`).

**Cause (confirmed).** Stage column = last completed stage, not current handler.

**Reproduction.** Start any AI audit; poll `/api/audits/{id}` during the first model call.

**Repair.** Before `await handler(...)`, set `stage` to the upcoming stage (and optionally `progress` to a stage floor: prepare 0.05, static 0.15, ai 0.35–0.70, …). Publish the same on SSE. Increment progress on batch **start**, not only success. Keep honest coverage (do not mark files examined).

**Risks.** Resume/pause at stage boundaries still uses `completed_stages`; do not add the in-progress stage to `completed_stages` until the handler finishes.

**Tests.** Engine unit: mock a slow `_stage_ai_analysis`; assert DB `stage=="ai_analysis"` while it runs. API fixture: job in AI with progress ≥ 0.35 and stage string `ai_analysis`.

---

## 3. Qwen Coder 7B “fails after ~30 minutes” despite 600s timeout

**Observations (confirmed).** Job 65 security_reviewer: `error = ProviderUnavailableError: ollama-portable: request timed out after 600s`, wall **1805s**, `calls=1`, `prompt_tokens=0` on `agent_runs`. `token_usage_log` ids 319–321: three rows `7293+4096` kind=`failed`, timestamps 600s / 1202s / 1805s after agent start.

**Source.**

```39:41:coderaven/ai/ollama.py
        if isinstance(exc, httpx.TimeoutException):
            return ProviderUnavailableError(f"{self.name}: request timed out after {self.timeout}s")
```

```618:665:coderaven/ai/manager.py
        for attempt in range(max_retries + 1):  # max_retries default 2
            ...
            except ProviderError as exc:
                retryable = isinstance(exc, (ProviderUnavailableError,))
                if attempt < max_retries and retryable:
                    await _backoff_sleep(...)
                    continue
                raise
```

```377:385:coderaven/ai/structured.py
        try:
            ...
                response, _u = await agent.complete(msgs)
        except Exception as exc:
            meta["provider_error"] = str(exc)
            raise
```

Timeouts are classified as **unavailable** (retryable). Three HTTP attempts × 600s ≈ 1800s. `complete()` counts as one call because retries sit inside `manager.chat`. Generation can still produce 4096 tokens and then time out on stream close — token log shows 4096 completion with `failed`.

**Cause (confirmed).** Retry policy treats deadline expiry like a transient outage.

**Reproduction.** Any Ollama request that hits `timeout` with default `max_retries=2`. Job 65: Full Repository, 32k ctx, first batch 4 units + 13k retrieval chars.

**Repair.** Do **not** retry `TimeoutException` / timeout-mapped `ProviderUnavailableError`. Surface attempt index, elapsed, prompt tokens, `num_ctx`, `max_tokens` on the job event. Keep 600s as the per-request limit; do not lower it silently. Optional later: distinguish “model still generating” vs “endpoint down” if Ollama exposes it.

**Risks.** True brief network blips will fail faster (usually desirable). Connect errors can remain retryable.

**Tests.** Fake provider raises timeout-mapped unavailable; assert `chat` is invoked **once**. Job event contains `timeout` and `attempts=1`.

---

## 4. Audit 65: first AI batch fails and remaining nine batches are abandoned

**Observations (confirmed).** Event: `analyzing batch 1/10 (4 delivery units)`. Checkpoint `roles.security_reviewer`: `batches: 0`, `failed_batches: 0`, `error: ProviderUnavailableError...`. No events for batches 2–10. `work_state` empty.

**Source.** `analyze_batch` → `request_structured` **re-raises** provider exceptions (above). `run_role` only `continue`s when `report is None`. An exception hits:

```367:369:coderaven/agents/orchestrator.py
        except Exception as exc:
            log.exception("agent %s crashed", agent.role.key)
            agent.finish_run("failed", f"{type(exc).__name__}: {exc}")
```

which **returns** without iterating remaining `groups`.

**Cause (confirmed).** Timeouts are fatal to the whole role, not to the batch.

**Reproduction.** Job 65 record; or inject `ProviderUnavailableError` on first `complete()`.

**Repair.** Catch provider/timeout errors **per batch**, record `failed_items` for that group, `continue` to the next group, finish `partial` if any batch succeeded or `failed` if none did. Persist `work_state` so retry/resume can skip completed groups.

**Risks.** Ten timed-out batches could run 10×600s. Combine with “do not retry timeouts” and/or a job-level inference time budget **disclosed** to the operator (not a silent context shrink).

**Tests.** Orchestrator with 3 groups; first complete() raises timeout; assert groups 2–3 still invoked and run status `partial` or `failed` with `failed_items` listing only group 1.

---

## 5. Qwen Coder 14B completes eight verifications while the primary reviewer fails

**Observations (confirmed).** Job 65: reviewer failed; eight `finding_verifier` runs on `cr-qwen-coder-14b`, each 1 call, 129–261 completion tokens, all `completed`. Verification stage `disputed_finding: 7`. This is **not** 14B succeeding at discovery. It verified **analyzer** survivors after discovery produced nothing.

**Source.** Verification is a later engine stage (`_stage_verification`) using `finding_verifier` overlay → `false_positive` specialist → 14B. Discovery failure does not skip verification of static findings.

**Cause (confirmed, by design).** Stages are independent. The operator-visible issue is missing explanation: “reviewer failed; verifier still ran on Bandit/Ruff.”

**Reproduction.** Job 65.

**Repair.** Job summary must state reviewer outcome vs verifier outcome separately. Do not treat 14B verification as a substitute for 7B discovery. Optionally skip AI verification when the discovery role crashed **only if** the operator opts in; default should still verify analyzer findings but labeled as such.

**Tests.** Summary JSON includes `roles.security_reviewer.status=failed` and `verification.completed>0` without implying AI examined source.

---

## 6. Missing operator-facing inference diagnostics

**Observations (confirmed).** During job 65 the UI showed 35% / static_analysis. `agent_runs.calls=1` hid three HTTP timeouts. No dashboard field for `num_ctx`, elapsed, retry, batch 1/10 failure reason until the role finished. Structured events empty because the exception never reached parse recording.

**Source.** Diagnostics exist in `token_usage_log` and `job_events` but the audit card does not query them. Timeouts skip `record_structured_event`.

**Cause (confirmed).** Telemetry is backend-only and incomplete on the exception path.

**Repair.** Job detail: live batch i/n, model, prompt/completion tokens, elapsed, last error. Persist a `provider_attempts` row even on timeout. SSE event on each retry/timeout.

**Tests.** API `/api/audits/{id}/agents` includes last_error and attempt_count after a timeout fixture.

---

## 7. Bryce ALS reasoning exhaustion; no end-to-end tools

**Observations (confirmed).** Job 56: 7×1024, 0 tools. Job 59: 3 generations under 4096, completed, 0 tool events. llama.cpp journal: ~8.6 tok/s CPU (`-ngl 0`). Direct probe: `n_gen` past 1024 toward 4096 inside `<think>`.

**Source.** Historical cap in `_analyze_batch_als` (removed at handoff; now `await self.complete(transcript)` using provider 4096). `split_reasoning` in `coderaven/ai/openai_compat.py` can empty `content` when the whole budget is `<think>`. `parse_als_tool_call` prefers post-`</think>` JSON (`als_protocol.py`).

**Cause.**  
- 1024 cap: **confirmed** harmful (job 56).  
- No tools in job 59: **confirmed absence**; **suspected** that the model emitted a Compact/`report` path or unparsed think without an allowlisted tool. Transcripts were not stored.  
- 4096 think-fill: **confirmed** on the aborted probe; **not** proven for job 59.

**Reproduction.** Job 56 records; ALS job with `llamacpp-portable` / `als-bryce-q4km`.

**Repair.** Keep 4096. Persist every ALS step (raw text hash, parsed tool, hits). Operator-approved options: stop at `</think>`+JSON; or llama.cpp `chat_template_kwargs.enable_thinking=false` **only** for ALS JSON turns. Do not lower context 32768.

**Tests.** Existing `tests/test_als_protocol.py` (post-think parse, no `max_tokens=1024`). Add: mock complete() returning think-only then tool JSON; assert `InvestigationInterface.execute` called.

**Acceptance.** One live job with event `ALS tool search_text` (or `read_range`) **and** a subsequent `report` finding grounded in returned evidence.

---

## 8. WhiteRabbitNeo not given vulnerability-bearing files

**Observations (confirmed).** Job 57 targets: `README.md`, `authz.py`, `path_safe.py`. Mode `quick_review` scope `changed` (`audit/modes.py`). Corpus planted files `sql_vuln.py`, `subprocess_vuln.py` were **not** in the AI batch; Bandit still reported them because analyzers scan the snapshot.

**Cause (confirmed).** Changed-file targeting + `max_files=3`, not a WRN parser failure (`structured_events` first_pass).

**Reproduction.** `quick_review` on a repo whose recent git changes are docs/helpers, with vulns in uncommitted-unchanged files.

**Repair.** Security qualification and `security_audit` must use scope `all` (or an explicit path list). Document that Quick Review is not a vulnerability census. Optional: union analyzer-hit paths into security_reviewer targets (disclosed as analyzer-guided, not full coverage).

**Tests.** Fixture snapshot with changed README and unchanged `sql_vuln.py`; quick_review must disclose `sql_vuln.py` not_examined; security_audit/custom all-scope must include it.

---

## 9. Poor source prioritization / context selection

**Observations (confirmed).**

- Job 63 `max_files=4` → ci.yml, gitignore, ARCHITECTURE.md, CHANGELOG.md (pre-ranking).
- Ranking fix applies **only if** `len(paths) > limit` (`engine._select_targets`).
- Job 65 `max_files=400` with ~34 files: ranking skipped; batch 1/10 still started on `.github/workflows/package-check.yml`, `.gitignore`, `LICENSE`, `README.md`. Retrieval still injected 13287 chars.

Language case: indexed `Python` vs filter `python` (jobs 60–61, 0 targets) — **confirmed** in `languages.py` `EXTENSION_MAP` display name `"Python"` vs `_select_targets` exact match (now case-insensitive in the handoff tree).

Risk plan (`profiles.risk_based_plan`) compares `"python" in langs` against display `"Python"` — **confirmed** code mismatch. Job 65 reasons omitted `logic_reviewer` despite Python sources; `api_reviewer`/`database_reviewer` were dropped because they are not in `full_repository` mode agent list.

**Cause (confirmed)** for ordering + language case in risk plan. Retrieval size on batch 1 is **recorded**, not independently proven as the timeout cause (timeout also occurs from 4096 gen at low tok/s).

**Repair.** Score work items (language in CODE set, analyzer hits, graph degree) **always**, not only when truncating. Case-fold risk languages. Do not put 13k retrieval in front of four tiny files without a budget that leaves generation time inside 600s — keep 32768 capacity but **batch smaller**.

**Tests.** Full-repo 10 mixed files, `max_files=400`: first AI batch paths are `.py`/`.js` not `.md`. `risk_based_plan` with language `Python` selects `logic_reviewer`.

---

## 10. Formatting/modernization warnings classified as suspected defects

**Observations (confirmed).** Analyzer `Finding.status` default `suspected_defect` (`analyzers/base.py`). Job 58: 859 Ruff I001/UP*/F401 etc. stored as suspected defects. Dashboard/summaries use that status (`reports`, `presentation.py`).

**Cause (confirmed).** No style-vs-defect taxonomy at ingest.

**Repair.** Map Ruff I/UP/ANN/COM and Bandit B101/B105-on-non-secret to `informational` or `tool_warning`, excluded from `verify_min_severity` and qualification “defect” counts. Keep the rows visible.

**Tests.** Bandit B101 and Ruff I001 persist with non-defect status; B602 remains `suspected_defect`.

---

## 11. Verification budget consumed by low-value analyzer findings

**Observations (confirmed).** Job 61 prefilter 815→477 with **unlimited** budget. Job 65 budget 8: survivors were Bandit/Ruff including B310, not AI claims (`origin_type=analyzer`). Filter `_priority` adds only +3 for AI vs severity-weighted analyzer mediums (`filtering.py` ~162–174).

**Cause (confirmed).** Budget caps count, not value. Style findings remain medium.

**Repair.** Combine issue 10 with priority: AI + security-family first; skip `tool_warning`. Job 65 already deferred 8 via budget — good once inputs are defects.

**Tests.** Mixed 20 I001 + 2 B602 + 1 AI: budget 3 survivors are B602/AI, not I001.

---

## 12. Verifier reasoning: `urlopen` does not support file URLs

**Observations (confirmed).** Job 65 finding 6309 verification_json `ai.reasoning`: “`urllib.request.urlopen` … does not inherently support file:/ or custom schemes.” Python’s `urllib.request.urlopen` **does** support `file:` (stdlib). CodeRaven marked `disputed_finding` because refutation evidence was not grounded — **correct product behavior**.

**Cause (confirmed) as model error, not a CodeRaven logic bug.** Prompting/model quality. Bandit B310 is about scheme allowlists; the 14B refutation attacked a straw man.

**Repair.** Verifier system prompt: do not assert stdlib behavior without quoting CPython docs or local helpers; prefer “scheme not constrained in this call” vs “urlopen cannot open file URLs”. Optional deterministic note when evidence contains `urlopen(` without scheme allowlist.

**Tests.** Fixture B310 + urlopen(request): verifier may refute or confirm but must not be auto-accepted as false_positive from the stdlib myth. Existing disputed path should remain.

---

## 13. Evidence-in-source fails despite valid-looking analyzer evidence

**Observations (confirmed).** Finding 6309: `location_valid true`, evidence is a numbered excerpt:

`124     try:\n125         with urllib.request.urlopen(`

Snapshot source lines are **not** prefixed with `124     `. `ev in src` False; `_normalize_code` still False (numbers remain).

**Source.** `VerificationEngine.deterministic_checks` + `_normalize_code` (`verifier.py` ~112–115, 211–221). CR-025 requires the **full** evidence string.

**Cause (confirmed).** Analyzer evidence includes `line_number + spaces + code`. Matcher does not strip the gutter.

**Repair.** When `origin_type==analyzer`, strip leading `^\s*\d+\s` per evidence line before normalize, **or** match using file+line_start only plus a short code token. Do not weaken AI-origin CR-025.

**Tests.** Insert Bandit-style numbered evidence vs fixture file; `evidence_in_source` becomes true. AI evidence that is not in the file still fails.

---

## 14. Potential deduplication inconsistencies

**Observations.** Job 65 prefilter excluded **11 duplicates** by `finding_fingerprint` before verification. Dedup stage later merges by `dedup_key` / similarity (`engine._stage_dedup`). Two B310s on the same file different lines both survived as distinct findings (6309, 6310) — **correct** if fingerprints include line/symbol.

**Cause.** **Not confirmed as a bug.** Fingerprint is designed to be location-sensitive (`audit/fingerprint.py`). Risk: layered merge concatenating evidence (`COALESCE(evidence)+merged snippet`) can **break** later evidence-in-source (issue 13) if a merge runs first.

**Repair.** Do not concatenate unrelated snippets into `evidence`. Store merge provenance only in `finding_merges` (already written). Add a qualification check: merged evidence still matches source or is flagged.

**Tests.** Two identical I001 different files: not merged. Two identical B602 same line: merged. After merge, `evidence_in_source` still true or explicitly `merged_unverified`.

---

## 15. Full Repository Audit → risk-targeted, one discovery specialist

**Observations (confirmed).** Job 65 mode `full_repository`, plan `intelligent_audit`, scope `risk_targeted`, agents `[security_reviewer]`. Reasons listed `api_reviewer` and `database_reviewer` then dropped (`_constraint`: not in mode agent list). `logic_reviewer` absent (language case in `risk_based_plan`).

**Source.**

```83:93:coderaven/agents/profiles.py
    explicit = (job_cfg or {}).get("review_profile") or getattr(
        cfg_audit, "review_profile", "auto")
    if explicit and explicit != "auto" and explicit in PROFILES:
        return explicit, PROFILES[explicit]
```

Station `coderaven.yaml` `audit.review_profile: intelligent_audit` is treated as explicit for **every** mode, including Full Repository. Comment in the same function claims exhaustive is preserved unless the job asks — **contradicted by yaml-as-explicit**.

`full_repository` mode agents do not include `api_reviewer`/`database_reviewer`, so risk hits those keys and they vanish.

**Cause (confirmed).** Global profile override + mode/role intersection + language case.

**Repair.** `auto` should mean: quick_review→quick, full_repository→exhaustive_audit. Store `intelligent_audit` as an explicit **job** option, not a yaml override of Full Repository. Case-fold languages. If risk selects roles outside the mode, **add them** or disclose “dropped: api_reviewer”.

**Tests.** `full_repository` + yaml intelligent_audit **must not** reduce below mode agents unless the **job** sets the profile. `Python` in files → `logic_reviewer` in risk plan.

---

## Cross-cutting: 7B 4096-token fill

Jobs 58, 62, 65: completion_tokens 4096 with failed or recovered parse. **Recorded.** Compact schema + thinking/long prose vs 600s. Not a context-length bug (do not reduce 32768). Batching and retrieval size are the levers.
