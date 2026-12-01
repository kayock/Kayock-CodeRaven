# LIVE_QUALIFICATION_1_1_5.md

Measured Station/Portable qualification for Kayock CodeRaven 1.1.5.  
**Not** a completed 52-defect benchmark. AI agreement is not proof.

**Stations:** CodeRaven on Station (localhost:8420). Inference on Portable: Ollama 0.32.15 `:11434`, llama.cpp `llama-server` `:11435` (`-c 32768 --timeout 600 --sleep-idle-seconds 120 --no-jinja -ngl 0`).  
**Context/timeout:** 32768 / 600s per HTTP request (configured). Wall-clock can exceed 600s because of retries.

Raw JSON for jobs 56–65 is in the **local** evidence archive (`EVIDENCE_MANIFEST.md`). This file states only what those records support.

## Legend

- **Recorded:** copied from `jobs`, `agent_runs`, `token_usage_log`, `job_events`, `structured_events`, `findings`, `coverage`, or llama.cpp/Ollama process observation.
- **Derived:** arithmetic on recorded timestamps or token fields.
- **Missing:** not stored by CodeRaven (no per-request GPU traces, no saved model transcripts except truncated structured_event snippets).

## Effective runtime (sanitized)

| Setting | Value |
|---|---|
| Default model | `cr-qwen-coder-7b` (Ollama) |
| Classification | `cr-qwen-coder-3b` |
| Bryce | `als-bryce-q4km` via llama.cpp, **not** Ollama (qwen35 GGUF `ssm_beta_alpha` vs Ollama `ssm_beta`) |
| WRN | `kayock-whiterabbitneo-7b` |
| Debug | `cr-debug-v3-3b` |
| Critic | `cr-code-review-critic-7b` |
| Adjudication | `cr-qwen-coder-14b` |
| `max_tokens_per_call` | 4096 |
| `max_concurrent_jobs` / `agents` | 1 / 1 (after contention jobs 56+58) |
| `review_profile` | `intelligent_audit` (global yaml) |
| `verification_budget` | 8 (yaml; job 61 ran before this cap) |
| Ollama `keep_alive` | 0 (unload after each call) |

## Jobs 56–65

| Job | Label / mode | Models | Result (recorded) |
|---|---|---|---|
| 56 | als-bryce-tool-exec-v2 / quick_review | `als-bryce-q4km` | Agent **failed**. 7 calls, 21539+7168 tokens, all 1024-token completions. 0 AI findings. Coverage AI 0/9. Error text: structured-output validation (ALS path, not Compact JSON). |
| 57 | wrn-investigation-followups / quick_review | WRN | Agent **completed**. CompactBatch first_pass (1957+552). **0 AI findings.** Targets: `README.md`, `authz.py`, `path_safe.py` only. Bandit still flagged `sql_vuln.py` B608 and `subprocess_vuln.py` B602 on the whole snapshot. |
| 58 | black-arena-isolated-specialists / quick_review | 7B then critic | **Cancelled.** 7B timed out 600s (token log: 17057+4096 failed, multiple attempts). Static: 859 Ruff + 143 Bandit. Progress stuck 0.35 / `static_analysis` during AI. |
| 59 | als-bryce-lifecycle-4096 / quick_review | Bryce 4096 cap | Agent **completed**. 3 calls, 5939+2040 (878+554+608). **No ALS tool events.** 0 AI findings. Examined README+authz only. |
| 60 | debug-v3-logic-sec-eval / custom_audit | Debug V3 | **Completed, skipped AI.** `languages: ["python"]` vs indexed `Python` → **0 targets**. |
| 61 | black-arena-7b-critic-pack / custom_audit | 7B, critic, 14B | **Cancelled.** Same 0-target language bug. Prefilter: 815 → 477 survivors (338 duplicate). 14B verification started; cancelled to avoid unbounded 14B on Ruff nits. |
| 62 | debug-v3-logic-sec-eval-nofilter | Debug V3 | **Completed.** CompactBatch recovered attempt 2 after 1598+4096 then 1791+130. AI finding: path traversal on `path_vuln.py` with a correct quote; **line_start=20 on a 9-line file** → quarantined (`requires_human_review`). Independently the file does `ROOT / name` without sanitizing. |
| 63 | black-arena-7b-critic-nofilter | 7B, critic | **Cancelled.** `max_files=4` without ranking selected `.github/workflows/ci.yml`, `.gitignore`, `ARCHITECTURE.md`, `CHANGELOG.md`. 7B first_pass 14349+107, **0 AI findings**. Critic still generating when cancelled. |
| 64 | black-arena-python-4-7b-critic | 7B | **Cancelled** during 7B on four Python adapter/init files. No AI findings persisted. |
| 65 | Full Repository / Kayock-Voice (git) | 7B discovery, 14B verify | **Completed.** 7B **failed** after **~1805s** (`ProviderUnavailableError` timeout 600s). Token log: **three** 7293+4096 `failed` rows ~602s apart. Event: batch **1/10**. Remaining 9 batches **not attempted** (`batches: 0`, `failed_batches: 0`, exception path). 14B: **8/8** verification calls completed (~2–2.5 min each). 0 AI discovery findings. Plan: `intelligent_audit` / `risk_targeted` / **only `security_reviewer`**. |

### Job 65 timing (derived)

- Reviewer start 1796150717.44 → finish 1796152522.39 = **1804.96 s** (~30.1 min).
- Token fails at +600s, +1202s, +1805s from start. Matches `timeout: 600` × `max_retries: 2` (+ initial) in `ProviderManager.chat`.
- Job wall 1796150716.56 → 1796153479.22 = **2762.7 s** (~46 min) including 14B verification.

### Job 65 verification (recorded)

- Prefilter: 27 input, 11 duplicate excluded, 8 deferred by budget, **8 survivors**.
- Stage counts: `disputed_finding: 7`, `unavailable: 1`, confirmed/refuted 0.
- Sample B310 (`openai-speech-adapter/adapter.py:125`): deterministic `location_valid: true`, **`evidence_in_source: false`**. 14B **refuted** Bandit with the false claim that `urllib.request.urlopen` does not support `file:` URLs. CodeRaven correctly did **not** dismiss the finding (`disputed_finding`; refutation ungrounded).

## ALS / 1024-cap

| Observation | Class |
|---|---|
| Job 56 every completion_tokens=1024 | Recorded |
| Empty post-think content with LlamaCpp `split_reasoning` | Recorded in prior session + code in `openai_compat.split_reasoning` |
| Job 59 completions 878/554/608 with 4096 budget | Recorded |
| Job 59 no InvestigationInterface events | Recorded (no ALS tool messages in `job_events`) |
| Direct llama.cpp probe filled 4096-token think at ~8.6 tok/s, no tool JSON | Recorded from llama.cpp journal (`n_gen`, `tg ≈ 8.6 t/s`); probe aborted |
| Successful CR-orchestrated tool → evidence → report | **Missing / not observed** |

## Contention

Jobs 56 and 58 overlapped (`max_concurrent_jobs` was 2). llama.cpp RSS **4.3–4.9 GB**, ~400% CPU, `-ngl 0`. 7B simultaneously hit 600s timeout. After `max_concurrent_jobs: 1`, job 63 7B returned 14349+107 without timeout. **Recorded** token logs; **estimated** that CPU contention contributed (no cgroup traces stored).

## Static analyzers on Black Arena (job 58, recorded counts)

859 Ruff + 143 Bandit. Dominant Ruff: I001, UP045, UP006, BLE001, RUF059, F401, EXE002. Dominant Bandit: B101, B110, B310, B105, B608, B603. Independent read of `storage/db.py` B608: table names are code literals; values parameterized — **likely false positive as SQLi**, still messy identifier interpolation. B105 hits include scoring dict keys (`"pass": "wait"`) — **false positives**. Status stored as `suspected_defect` (analyzer default).

## What was **not** measured

- Per-token GPU traces for job 65 (P2000 idle at handoff: 8 MiB / 4096 MiB, 0% util — **recorded after** jobs finished).
- Saved full model transcripts (only ≤2000 char snippets in structured_events when parse path is used; job 65 7B never got a structured_event because the HTTP layer raised).
- 52-defect corpus recall/precision for 7B/WRN/14B/Bryce/Debug as a complete matrix.
- FineSec / SovereignSec / Code Security Auditor live jobs in 56–65.

## Specialist hypotheses vs this window

| Hypothesis | This window |
|---|---|
| 7B primary discovery | JSON can succeed (job 63). Job 65 failed on timeout before any Compact JSON. Targeting often excluded vuln/source files. |
| WRN security | Parser OK; 0 findings on non-vuln changed files. |
| Bryce investigation | Loads; reports without tools; 1024 cap was harmful. |
| Debug V3 logic | One real path-traversal quote; bad line number quarantined. |
| Critic challenge | Not completed on a source batch. |
| 14B adjudication | Completes focused verification; reasoning can be factually wrong; product correctly keeps disputed. |
| Analyzers deterministic | Yes; classification as “defect” is the product bug. |
