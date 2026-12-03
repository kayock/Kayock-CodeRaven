# Kayock CodeRaven

**v1.1.18** — a local-first, autonomous code auditing and release
qualification platform. CodeRaven audits repositories with deterministic
static analyzers and configurable AI agents, independently verifies every
significant AI finding against the actual source, tracks real inspection
coverage, runs repository tests in a sandbox, and issues evidence-based
release qualification verdicts — all on your machine, with your models.

1.1.3 consolidated every experimental comparison, repeated-trial
aggregation, equivalence decision and ablation qualification behind ONE
authoritative qualification system (`coderaven/benchmarks/qualification.py`),
so no consumer can bypass validation, include rejected trials in qualified
aggregates, or publish a delta for a refused comparison (CR-124…CR-131).
1.1.4 hardened the same system: equivalence now compares the COMPLETE
normalized experimental configuration, experiments require capability
activation evidence that establishes the arms' observed difference,
behavioral repair requires executed behavioral oracles through the
production sandbox, the patch evaluation exercises the production repair
workflow exclusively, execution tiers are derived from trusted records,
and containment provenance is bound to the benchmark run that produced it
(CR-132…CR-138; see REPAIR_REPORT_v1140.md and
EXPERIMENTAL_QUALIFICATION_ARCHITECTURE.md).

## Why CodeRaven

CodeRabbit-style review services send your code to someone else's cloud.
CodeRaven is the local alternative: source code stays on your machine,
inference goes only to the model endpoints you configure (Ollama, llama.cpp,
LM Studio, any OpenAI-compatible API), and nothing is ever fabricated — an
analyzer that did not run is reported as unavailable, a finding that could
not be verified stays *suspected*, and a partial audit says so.

## Feature summary

- **10 audit modes** — Quick Review, Full Repository, Security, Logic,
  Architecture, Regression, Test Coverage, Release Qualification,
  Adversarial, Custom.
- **16 specialist AI agents** — architect, logic/security/concurrency/
  dependency/database/API/frontend/test/performance/packaging/regression/
  documentation reviewers, independent finding verifier, adversarial
  reviewer, final coordinator. Agents share models sequentially; context
  packing handles repos larger than the model window.
- **16 static analyzers** with a plugin interface (Ruff, Bandit, Semgrep,
  ESLint, tsc, Pyright, Gitleaks, ShellCheck, Hadolint, OSV-Scanner,
  pip-audit, npm audit, Radon, Vulture + two built-ins). Honest status for
  every tool: completed / unavailable / skipped / failed / interrupted.
- **Independent verification engine** — deterministic checks (location
  validation, evidence-in-source, guard search, test lookup) always run;
  AI verification adds a challenge pass. AI agreement is never proof.
- **Coverage tracking** — separate AI / static / test dimensions with eight
  honest states per file, a coverage matrix (which agent examined which
  file), and published metric definitions.
- **Persistent repository intelligence** — architecture summaries,
  dependency maps, finding history, user-defined standards and review
  instructions, auto-invalidated when content changes.
- **Sandboxed test execution** — pytest, unittest, jest, vitest,
  playwright; offline by default, resource-limited, run on an isolated
  copy. Explicit per-audit authorization required.
- **Release qualification** — rule-based verdicts (qualified /
  qualified-with-limitations / not-qualified / insufficient-evidence) with
  a published decision table. No manufactured quality scores.
- **Reports** — Markdown, HTML, PDF, JSON, CSV, SARIF 2.1.0 with SHA256
  manifest.
- **GitHub integration** — public repo auditing without auth; PR ingestion;
  write actions (comments, check-runs) are two-phase with explicit consent.
- **Benchmarks** — 61 seeded defects across Python/JS/TS/Go with validated
  ground truth (held-out cases never shown to agents), union-combined
  scoring, durable checkpoints + resume, provenance, and a ReviewBench
  import adapter.
- **Repository intelligence (1.1.0)** — relationship graph with certainty
  labels, FTS5/BM25 retrieval with RRF fusion, budgeted focused context,
  bounded read-only investigation, review profiles, structured edit specs
  for patches, provider-native constrained structured output.
- **Dashboard** — 19-section dark UI with live SSE progress, coverage
  matrix, verification center, and pause/resume/cancel/retry controls.

## 1.1.18 on Ubuntu Station

RC9 was installed on Ubuntu Station (Python 3.14.4) over an existing 1.1.9
service. The operator database migrated from schema 33 to 35 and kept its
repositories, jobs, and findings. Health reports `1.1.18` on
`127.0.0.1:8420`, with the existing LAN proxy left on `10.0.0.202:8420`.

Live checks on a disposable fixture (known defects plus clean controls),
not a source audit:

- Import, indexing, and the dependency graph (the fixture produced the
  expected `app.py` → `pricing.py` and `app.py` → `store.py` edges).
- Bandit completed in the sandbox and detected all four seeded defects
  (SQL injection, shell injection, `eval`, hardcoded password). It also
  reported the low-severity subprocess-import warning. It did not flag
  the clean control or the parameterized query.
- Sandboxed Ruff completed with zero findings. The snapshot has no Ruff
  config, and the sandbox does not inherit the host `ruff.toml`, so the
  host-only `S` rules are not selected.
- Two agents ran on the configured Portable Ollama endpoint: Logic
  Reviewer (`cr-debug-v3-3b`, partial) and Security Reviewer
  (`cr-qwen-coder-7b`, failed on a 600s timeout). Verification calls used
  `cr-qwen-coder-14b`. The audit recorded 38,919 prompt tokens and 41,220
  completion tokens across 28 attempts (2 timeouts, 2 failures) in 3,264s.
  Peak service RSS was about 110 MB.
- Static recall on the four seeded defects was 1.0. AI output added
  suspected findings, including false positives on `clean.py`, the
  parameterized query, and a shell finding filed against `store.py`.
  The seeded pricing sign error was not identified. No finding was
  promoted to `verified_defect`. Deterministic checks did confirm
  location and source evidence for the Bandit shell finding.
- Reports downloaded in Markdown, HTML, JSON, CSV, SARIF, and PDF.
- The deterministic v1 benchmark scored recall 0.3 (3 of 10) with 111
  unmatched findings. Its three clean-control full scans had 0 false
  positives.
- Patch proposals for the SQL and shell findings were rejected because
  the hunks had no file headers. Nothing was applied, and the fixture
  was unchanged.
- Cancellation of a running audit succeeded. Recovery of the completed
  audit (9 remaining work items) resumed it, and a second cancel stopped
  that resume.

Automated upgrade scripts remain unqualified. This Station upgrade was
manual. Pending specialist security assessment was not part of this
installation and has not passed.

## Requirements

- Python 3.12 or later
- Git (optional: for git-based import and patch application)
- An inference endpoint for AI features (Ollama is the easiest:
  <https://ollama.com>). Without one, CodeRaven still runs full
  deterministic audits and reports AI stages as skipped.
- Optional analyzer CLIs are detected at runtime; the dashboard shows exact
  install hints for each missing tool.

## Install

### Linux / macOS

```bash
./scripts/install.sh          # creates a venv, installs deps, installs CLI
coderaven                     # serves http://127.0.0.1:8420
```

### Windows (PowerShell)

```powershell
.\scripts\install.ps1
coderaven
```

### From source

```bash
python -m venv .venv
source .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python -m coderaven.main      # or: uvicorn coderaven.main:app --port 8420
```

Uninstall: `scripts/uninstall.sh` / `scripts/uninstall.ps1` (removes the
command and optionally data directories; nothing is written outside the
project folder except the optional launcher).

## Quick start

1. Open <http://127.0.0.1:8420>.
2. **Repositories** → import a local directory, a ZIP, or a public git URL.
3. *(Optional)* **Model Management** → point CodeRaven at your inference
   endpoint and press *Test connectivity*.
4. **New Audit** → pick a mode → Launch. Watch it live under
   **Active Audits** (SSE), then browse **Findings** and **Reports**.

### Configuring AI

`coderaven.yaml` (see `config.sample.yaml`):

```yaml
providers:
  - name: ollama-local
    type: ollama                 # ollama | llamacpp | lmstudio | openai_compatible
    base_url: http://127.0.0.1:11434
    default_model: qwen2.5-coder:7b
    context_length: 32768
```

API keys are read **only** from environment variables you name
(`api_key_env: OPENAI_API_KEY`). CodeRaven never acquires, stores, or
transmits credentials on its own.

## Repository layout

```
coderaven/            application package (75 modules)
  api/                FastAPI routes + SSE
  audit/              engine, modes, findings, qualification, repair
  agents/             roles, context builder, orchestrator, verifier
  ai/                 providers (Ollama, OpenAI-compatible, LM Studio, llama.cpp)
  analyzers/          plugin registry + tool integrations
  benchmarks/         seeded-defect corpus + runners
  core/               config, events (SSE), jobs, cache, security, logging
  db/                 SQLite + migrations
  github/             read-first GitHub client with consent gates
  reports/            MD/HTML/PDF/JSON/CSV/SARIF builders
  repo/               ingestion, indexing, snapshots, language detection
  testing/            sandboxed test runners
web/                  dashboard (vanilla JS, no build step)
tests/                pytest suite (628+ tests incl. phase suites)
docs/                 architecture, user manual, API, security, plugins
benchmarks/corpus/    generated benchmark repositories with ground truth
```

## Documentation

- docs/ARCHITECTURE.md — components and data flow
- docs/USER_MANUAL.md — workflows, qualification decision table
- docs/API.md — REST + SSE reference
- docs/SECURITY.md — threat model, sandbox, accepted findings
- docs/ANALYZER_PLUGINS.md — write your own analyzer
- docs/GITHUB_INTEGRATION.md — auth, least privilege, write consent
- docs/SELF_AUDIT.md — the independent pre-release audit of this codebase
- CONTINUE-FROM-HERE.md — exact project state and continuation steps

## Known limitations

- Live inference was verified only against protocol-conformant local fixture
  servers in this build environment (no Ollama/LM Studio endpoint was
  available here); run a real smoke audit with your endpoint first. Cloud
  (non-loopback) endpoints additionally require `allow_external_inference`
  consent on the audit (CR-012).
- Repository test sandboxing is tiered and fail-closed (CR-001): with
  bubblewrap installed you get strong isolation; without it, tests refuse
  unless the weak network-only tier is explicitly enabled or you authorize
  `sandbox: host` (trusted code only).
- Analyzer output parsers target current tool JSON formats; exotic
  third-party versions may need parser updates.
- Windows test sandboxing: network namespaces are Linux-only; on Windows the
  sandbox refuses to run repository tests unless the operator explicitly
  sets `testing.sandbox: host` (documented risk).
- AI verification requires a configured model; without one, findings stay
  `suspected` / `requires_human_review` by design.
- The dashboard binds to 127.0.0.1 and has no authentication — do not expose
  it to a network without reading docs/SECURITY.md.

## License

Apache-2.0 for CodeRaven's original code (see LICENSE); bundled third-party
tools and grammars keep their own licenses (see docs/ANALYZER_PLUGINS.md for
attribution notes).
