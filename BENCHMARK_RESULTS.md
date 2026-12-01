# BENCHMARK_RESULTS.md (1.1.0 build environment)

Environment: Linux 5.10 sandbox, no live model endpoint, no bubblewrap
(stubbed per CR-086), analyzers available (ruff, bandit, debug-statements,
task-markers), scorer `scoring-2`, expanded corpus `1.1.0-expanded-v1`.

## Deterministic track — expanded corpus (measured 2026-12-01)

- Cases: 26; expected defects: 52; **detected: 1; recall: 1.9%**;
  false positives: 19; duplicates: 0.
- Python defect cases were scanned by all four analyzers (full scans);
  JavaScript/TypeScript/Go cases receive NO deterministic coverage from this
  toolset — the four Python-only analyzers complete but cannot see those
  languages. This is the honest deterministic baseline and the concrete
  motivation for the AI track and repository-retrieval upgrades.
- Clean controls (js/ts/go clean_util): zero claims; full-scan clean-control
  FP accounting applies to Python-only scans (CR-098 disclosure).
- Strict matching notes: bandit B608 titles carry "SQL injection" wording
  (matched via title marker); ruff lint observations (e.g. unused imports
  in defect fixtures) count as unmatched claims — reported, not hidden.
- The v1.0.10 Station result (deterministic recall 0.40 on the v1 corpus)
  remains the reference for that corpus; this environment reproduces the v1
  deterministic suite in-regression (`test_platform.py::TestBenchmarks`).

## AI track, ablation matrix, small-model targets

Pending live-model qualification (LIVE_QUALIFICATION.md). The 90%
structured-response target, cross-file recall improvement, duplicate
reduction ≥ 40%, and patch-validity targets are measurable development
targets — they are NOT claimed as achieved here. All protocol-level
behavior is fixture-qualified (phase test suites).


## 1.1.1 verification state (this build environment)

- Partitioned regression over the complete collection: see
  REGRESSION_RESULTS_1_1_1.md in the release archive (per-file pass/fail
  counts; union covers every collected test).
- Static: ruff clean; bandit: no MEDIUM/HIGH findings.
- Browser E2E: agent-browser session against the live server — navigation,
  Intelligence Hub (profiles/plan/routing), Benchmarks (honest completeness
  badges), Relationship Graph (real edges + certainty), Retrieval
  Diagnostics (real delivered context with budget), Finding Provenance;
  zero page errors.
- Deterministic benchmark (expanded corpus, CR-110-sanitized): 52 expected,
  52 validated post-sanitization; union recall semantics verified
  end-to-end; matcher double-assignment defect fixed.
- Pending live-model gates unchanged (tiers 4-5): structured-output success
  rate, AI recall/precision gains, ablation AI arms, containment tier.


## 1.1.3 status

No genuine-model intelligence measurements exist in this environment: all
AI-dependent ablation arms report pending_live_model through the
authoritative qualification system. Fixture-tier runs qualify the
experimental harness only. The reproduced 1.1.2 comparison failures
(incompatible secondary trial averaging +30 points; cross-corpus trial
groups; equivalence-matrix false comparable) are now structurally
impossible: every trial and group passes the single authority before any
aggregate or delta is published.


## 1.1.4 status

The 1.1.3 statement holds and is strengthened: comparisons now additionally
require complete experimental-configuration agreement (CR-132), capability
activation evidence that establishes the arms' observed difference
(CR-133), honest execution-tier classification (CR-137) and run-bound
containment provenance (CR-138). Patch-evaluation behavioral repair now
requires an EXECUTED before/after behavioral oracle through the production
sandbox — source-text change, evidence disappearance or patch identity
never establish repair (CR-134); the evaluation path exercises the
PRODUCTION repair workflow exclusively (CR-135). No genuine-model
measurements exist in this environment; all AI-dependent arms remain
pending_live_model through the authoritative qualification system.

## 1.1.5 Station measurements

Inbound 1.1.4 archive verified. After CR-139…141:

- **Deterministic expanded** (`1.1.1-expanded-v2`, hash
  `0260caf0da817353faa9fb9085c48d71c2fe24654cccd8fe3469933fb6ca4bd7`):
  detected 1, recall 0.01923, unmatched analyzer findings 19, duration
  4.4s, tier `deterministic_only`, requested containment `bwrap`.
- **Genuine inference**: Ollama `qwen2.5:3b`
  (`digest 357c53fb…`, quantization `Q4_K_M`, context_length 32768,
  timeout 600, max_tokens 2048 — unchanged). live_checks PASS.
- **Genuine AI expanded 52-defect run**: not completed. A production
  `logic_audit` on `py_payment_defects` recorded analyzer findings under
  bwrap and an interrupted `logic_reviewer` (1969/2048 tokens). Incomplete
  runs are not scored as completed intelligence.

These figures are not compared to historical 1.0.10 AI scores (incompatible
methodology).
