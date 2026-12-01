# OUTSTANDING_ISSUES.md

Prioritized repair list for Z.ai. No issue here requires paid APIs. Each item has a measurable acceptance test. Details: `RUNTIME_FAILURE_ANALYSIS.md`.

Status at handoff: **none of P0 is closed in production**. Some P1 fragments exist in source (language filter case-fold, max_files ranking-on-truncate, ALS 1024 cap removed, verification_budget yaml) but are unproven on a clean Full Repository run.

## P0 — operator can finish a real audit

| ID | Issue | Acceptance test |
|---|---|---|
| P0.1 | Git import without branch | Import `https://github.com/kayock/Kayock-CodeRaven` with empty branch on Linux; working tree has `README.md`; no `FETCH_HEAD` error. Pytest clones a local git repo the same way. |
| P0.2 | Live stage/progress | During first Ollama call, `GET /api/audits/{id}` has `stage=ai_analysis` and progress > 0.35 **or** a documented `current_stage` field the dashboard displays. UI screenshot optional; API is required. |
| P0.3 | Timeout ≠ 30 minutes | One injected timeout: `token_usage_log` has a single failed attempt; wall clock < 700s; job event names timeout. No `ProviderUnavailableError` retry on `TimeoutException`. |
| P0.4 | Failed batch does not kill the queue | Fixture 3 batches, first raises timeout: batches 2 and 3 still run; checkpoint lists failed_items for batch 1 only. |
| P0.5 | Inference diagnostics | Job page or `GET /api/audits/{id}/agents` shows model, batch i/n, last error, prompt/completion tokens after a timeout. |

## P1 — honest audits

| ID | Issue | Acceptance test |
|---|---|---|
| P1.1 | Full Repository is exhaustive unless the **job** selects intelligent_audit | Job 65-style `full_repository` with yaml `review_profile: intelligent_audit` still schedules the mode’s reviewer list **or** yaml is `auto` and documented. Checkpoint `adaptive_plan.profile` + `agents` length ≥ mode agents (minus unavailable). |
| P1.2 | Work queue prefers source | 30-file mixed tree, `max_files=400`: first AI batch paths are code, not `.github` / LICENSE. |
| P1.3 | Language case | `languages: ["python"]` selects indexed `Python`. `risk_based_plan` with `Python` includes `logic_reviewer`. |
| P1.4 | Style ≠ defect | Ruff I001 / Bandit B101 stored as informational/tool_warning; B602 remains suspected_defect; verification budget of 3 on a mixed set does not pick I001 first. |
| P1.5 | Analyzer evidence gutter | Bandit numbered snippet `125         with urllib.request.urlopen(` matches source; `evidence_in_source true` on job-65-like fixture. |
| P1.6 | Retrieval vs timeout | First batch of a full repo: file tokens + retrieval + output 4096 must be schedulable inside 600s at measured tok/s **or** retrieval shrinks (context_length stays 32768). Record the arithmetic in the job event. |

## P2 — intelligence

| ID | Issue | Acceptance test |
|---|---|---|
| P2.1 | ALS tool lifecycle | Live Bryce job: event `ALS tool` with hits≥1, then `report` with a finding whose evidence is a substring of the tool result. Unit mock already required. |
| P2.2 | Think channel | If `</think>` never appears before max_tokens, ALS loop records `think_exhausted` and asks for JSON only — not seven silent 1024 fills. |
| P2.3 | Security file targeting | `security_audit` / custom all-scope on sec-eval-corpus includes `sql_vuln.py` and `subprocess_vuln.py` in AI coverage. |
| P2.4 | Specialist pack | Second role’s prompt contains prior finding titles from the same job (already sketched in `specialist_evidence_brief`); test with fake DB. |
| P2.5 | 14B scope | Verification default: AI + security-family analyzer only. Job-65-like 8 slots must not be 8 Ruff I-rules. |

## P3 — ops / UX

| ID | Issue | Acceptance test |
|---|---|---|
| P3.1 | keep_alive | Sequential 7B→critic in one job does not reload weights from disk if RAM allows; document keep_alive seconds. |
| P3.2 | llama.cpp GPU | Optional `-ngl` on P2000 **with operator approval**; CPU `-ngl 0` remains default. Measure tok/s before/after. |
| P3.3 | gitleaks missing | Job 65 already reports unavailable honestly. Keep that; do not fail the audit. |
| P3.4 | Nested retry documentation | USER_MANUAL: “600s is per HTTP attempt; retries can multiply.” After P0.3 this should say “timeouts are not retried.” |

## Explicitly out of scope for the next cycle

- Windows support.
- Paid cloud inference.
- New model downloads / FineSec live eval unless weights already on T7 and the operator asks.
- Rewriting the qualification/benchmark subsystem (CR-124…138) — it is not the blocker for ordinary audits.
- Silent reduction of 32768 context or 4096 max_tokens.

## Suggested first sprint (one engineer, local Ollama)

1. P0.1 ingest HEAD checkout + test.  
2. P0.3 stop timeout retries + test.  
3. P0.4 per-batch catch + test.  
4. P0.2 + P0.5 stage/progress/diagnostics.  
5. P1.1 + P1.2 + P1.3 targeting.  
6. P1.4 + P1.5 finding taxonomy and evidence gutter.  
7. P2.1 ALS mock + one live job if Portable llama.cpp is up.

Stop and ship a 1.1.6 when P0.1–P0.5 pass on Station without Cursor.
