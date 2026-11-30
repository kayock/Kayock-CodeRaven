# REPAIR REPORT — Kayock CodeRaven 1.0.10 (qualification harness + Station operational)

**Date:** 2026-11-30 · **Baseline:** 1.0.9 · **Scope:** findings CR-092 …
CR-093 from the tenth independent inspection, plus operational defects
discovered and repaired during genuine Station qualification under real
Bubblewrap 0.11.1 and authorized local inference. No new features, agents,
evidence categories, architectural layers or unrelated functionality.

Suite: see Verification summary below (extended by tests in
`tests/test_cr_repairs10.py`). ruff clean; bandit LOW-only baseline preserved.
Live checks **PASSED** on Station (genuine inference + strong containment).

## Cumulative repair matrix — CR-001 … CR-093

Every finding from the prior inspection cycles remains repaired. Per-cycle
detail lives in the earlier REPAIR_REPORT files; 1.0.7/1.0.8 enforcement
invariants are summarized in docs/SECURITY.md §14-15 and
docs/EVIDENCE_CLASSIFICATION.md.

| ID | First repaired in | Status |
|---|---|---|
| CR-001 … CR-089 | 1.0.1–1.0.8 | Repaired (see REPAIR_REPORT_v101…v108) |
| CR-090 | 1.0.9 (REPAIR_REPORT_v109.md) | Repaired — verified production inference APIs + E2E fixture |
| CR-091 | 1.0.9 (REPAIR_REPORT_v109.md) | Repaired — production sandboxes exercised, fail closed |
| CR-092 | 1.0.10 (this report) | **Repaired** — containment probe emits final JSON after all checks |
| CR-093 | 1.0.10 (this report) | **Repaired** — exact `QUALIFICATION-OK` response validation |

## New-findings matrix (CR-092, CR-093)

| ID | Root cause (verified) | Affected source | Repair | Regression evidence | 1.0.9 behavior | Status |
|---|---|---|---|---|---|---|
| CR-092 | Containment probe printed `PROBE-JSON` before completing the analyzer snapshot-write test; workspace-write OSError was recorded as `failed:…` (never matched `BLOCKED`); analyzer scratch was not an execution-owned writable bind; exit status and host-side snapshot immutability were not validated; temp dirs could leak | `scripts/qualification/live_checks.py` | `_build_containment_probe(..., check_snapshot_write=…)` runs ALL applicable checks then emits a single final `PROBE-JSON`; workspace write OSError → `BLOCKED`; execution-owned `analyzer_scratch` bound writable with scrubbed `HOME`/`TMPDIR`; host-side `_dir_fingerprint` before/after → `analyzer_snapshot_immutable`; actual exit status validated (`runner_exit_ok` / `analyzer_exit_ok`); all five temp dirs cleaned in `finally` | Executes ACTUAL generated analyzer & runner probes; nonzero exit fails; host-side snapshot mutation fails; temp-dir cleanup asserted (`tests/test_cr_repairs10.py`) | premature JSON / incomplete validation | **Repaired** |
| CR-093 | Live inference check accepted any nonempty response instead of the requested `QUALIFICATION-OK` | `scripts/qualification/live_checks.py` | Require `raw_content.strip() == "QUALIFICATION-OK"`; preserve model and provider identity checks; incorrect response → FAIL (exit 1); unreachable endpoint → PENDING (exit 3) | Positive (exact + whitespace) and negative (6 wrong/empty) protocol-fixture regressions; unreachable vs wrong-response distinction; spoofed model/provider identity failures | nonempty fake PASS | **Repaired** |

## Station operational defects repaired during genuine qualification

These were confirmed against the live Ubuntu Station install under real
bwrap and authorized Ollama endpoints; each has a regression in
`tests/test_cr_repairs10.py` (or is covered by production path re-execution).

| Defect | Root cause | Repair |
|---|---|---|
| `bwrap_operational()` false-negative | Probe lacked `/usr` (and friends) RO binds on empty bwrap rootfs | Bind `/usr` (+ try `/lib`, `/lib64`, `/bin`) read-only in operational probe |
| Analyzer CLIs missing inside bwrap | `--tmpfs /home` hid isolated venv under `/home/.../.venv` | `_runtime_ro_binds()` RO-binds ONLY `sys.prefix` when outside `/usr`/`/lib`/`/bin` |
| `RLIMIT_NPROC=512` on desktop | Linux enforces NPROC per-UID; Station already had ~1000 threads | Headroom from `_current_uid_threads()` capped at host soft/hard limits |
| Provider `test_connection` 500 | `OllamaProvider` / `OpenAICompatibleProvider` missing `BaseProvider` | Subclass `BaseProvider` |
| `POST /api/audits` 500 | `CreateAuditRequest` lacked consent fields | Fail-closed defaults: `analyzer_consent=[]`, `allow_external_inference=False` |
| Agent batch unpack crash | `analyze_batch` unpacked `Batch` instead of `batch.to_messages(...)` | Call `to_messages(task_prompt)` when present |
| Trusted LAN blocked | Engine treated all non-loopback as requiring `allow_external_inference` without honoring `trusted_lan_endpoints` | Honor RFC1918 LAN when host ∈ `audit.trusted_lan_endpoints` |
| Verifier ignored job provider | Verifier Agent fell back to default Station provider | Read provider/model from `jobs.config_json` |
| Vulture `failed` on dead code | Exit code `3` (findings present) treated as failure | `STATUS_COMPLETED` for exit codes `(0, 3)` |
| Packaging leaked runtime | `package_release.py` zipped entire tree (incl. `data/`, `.venv`) | Archive only `_included()` sources + `SHA256SUMS.sources` |
| Dashboard `#/new-audit` → Overview | Router looked up `Views["new-audit"]` but view is `Views.newAudit` | CamelCase fallback in `web/js/main.js` |

## Genuine operational qualification (Station)

Executed on Ubuntu Station (`eric-UbuntuStation`, LAN `10.0.0.202`) with
Bubblewrap 0.11.1 and authorized endpoints only (no new persistent inference
servers; no model-config changes):

- **Station Ollama** `http://127.0.0.1:11434` — `qwen2.5:3b` (CPU)
- **Portable Ollama** `http://10.0.0.45:11434` — `phi4-mini:latest`, `llama3.2:3b` (GPU)

| Gate | Result | Evidence |
|---|---|---|
| Live inference (`live_checks.py inference`) | **PASS** | Exact `QUALIFICATION-OK`; model/provider identity; tokens+latency recorded |
| Strong containment (`live_checks.py containment`) | **PASS** | bwrap 0.11.1; sentinel invisible; snapshot immutable; scratch writable; network blocked; timeout PG cleanup |
| Local qualification (`local_checks.py`) | **PASS** | 5/5 |
| Deterministic seeded-defect benchmark (bwrap) | **EXECUTED** | Expected 10 / Detected 4; recall **0.40**; strict unmatched claims 138; precision 4/142 ≈ 2.82% |
| Controlled-defect AI audit (Job 2, `qwen2.5:3b`) | **EXECUTED** | 525.54s; 9,939 tokens / 8 calls; 6 findings under bwrap; reports SHA-256 |
| Clean-repo FP control (Job 3) | **EXECUTED** | 0 static findings; 1 AI claim kept inconclusive; **0 verified FPs** |
| Pause / resume / cancel (Jobs 4–5) | **PASS** | Durable checkpoint; resume without re-running completed batches; cancel closes agent_runs |
| Large-file context (Job 6) | **PASS** | 1.8 MB / 89,999 lines → 99 chunks / 33 batches; >2 MB honestly excluded |
| Full repository (Job 8, `phi4-mini`) | **EXECUTED (limited)** | Static analyzers completed under bwrap (incl. fixed vulture); most AI specialist roles failed structured-output validation on `phi4-mini`; verifier historically fell back to Station (fixed) |
| Full / security audits (`llama3.2:3b`) | **IN PROGRESS / see final package notes** | Portable GPU; structured output more reliable than `phi4-mini` |
| Patch proposal validation | **PASS (negative path)** | CR-055/061/062 rejected malformed AI diffs (HTTP 422/409) before persistence |
| Browser functional QA | **PASS** | Dashboard v1.0.10; 19 nav sections; New Audit form loads after router fix; health/models/analyzers/findings populated; 0 JS errors observed |
| Package / static / functional / production | **SEPARATE** | Negative machine verdicts never overridden |

### Outstanding gates (honestly disclosed)

1. **Live GitHub external writes** — consent/replay verified locally; no external writes performed.
2. **Optional analyzers not installed** — Semgrep, ESLint, tsc, Pyright, Gitleaks, Hadolint, OSV-Scanner, npm-audit remain unavailable (honestly reported).
3. **Small-model structured-output reliability** — `phi4-mini` frequently fails BatchReport JSON validation; prefer instruction-following models (`llama3.2:3b`, coder models) for full multi-agent audits.
4. **Machine self-audit verdict** — remains NOT QUALIFIED / insufficient-evidence unless a production self-audit later passes (never overridden).

## Verification summary

- CR-092 / CR-093 + Station operational regressions in `tests/test_cr_repairs10.py`
- Live checks: inference PASS + containment PASS on Station
- Deterministic contained benchmark executed (recall 0.40)
- Packaging: CR-085 flow + runtime exclusion fix
- Apache-2.0 LICENSE preserved; local `coderaven.yaml` / `data/` / `.venv/` gitignored and excluded from ZIP
