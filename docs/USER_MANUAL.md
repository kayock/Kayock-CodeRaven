# User Manual

## 1. First run

Start the server (`coderaven` or `python -m coderaven.main`) and open
<http://127.0.0.1:8420>. The **System Health** view shows versions, disk,
memory, running jobs and total token consumption. The server binds to
127.0.0.1 by default; see docs/SECURITY.md before changing that.

## 2. Importing repositories

**Repositories → Import.** Three sources:

- *Local directory* — copied into `data/repos/<name>`; the original is
  never modified.
- *ZIP archive* — extracted with zip-slip/symlink/bomb protection; a single
  common top-level folder is flattened automatically.
- *Git URL* — `https://` or `git@` only. Credentials come from your own git
  credential helper or SSH agent; CodeRaven never prompts for or stores
  them. Branch, tag or specific commit can be selected at import time.

Import immediately creates the first **snapshot** (immutable, manifest-
hashed). Re-snapshot any time with the *Snapshot* button; unchanged content
reuses the existing snapshot.

## 3. Running audits

**New Audit** lists the ten modes with their scope and defaults:

| Mode | Scope | Typical use |
|---|---|---|
| Quick Review | changed files + dependencies | pre-commit sanity pass |
| Full Repository Audit | all files | thorough periodic audit |
| Security Audit | all files, security agents/analyzers | auth, injection, secrets, deps |
| Logic Audit | all files | behavior, edge cases, error handling |
| Architecture Audit | structural view | coupling, boundaries |
| Regression Audit | diff vs baseline audit/snapshot | after fixes or upgrades |
| Test Coverage Audit | test files + related source | missing/weak tests |
| Release Qualification | all files + checks (+ optional tests) | go/no-go evidence |
| Adversarial Audit | files from a previous audit's findings | challenge conclusions |
| Custom Audit | your agents/analyzers/objectives | focused reviews |

Options on the launch form: agent override, analyzer override, custom
objectives (fed to agents as goals), max files in AI scope, provider/model
override, **authorize test execution** (off by default), and verification
on/off.

While an audit runs, **Active Audits** shows live progress with a real-time
event log (SSE). Controls: **Pause** (stops at the next stage boundary and
checkpoints), **Resume**, **Cancel** (cooperative; inference calls abort),
**Retry** (failed/cancelled jobs re-queue and skip completed stages). If
the server restarts mid-audit, the job is detected at startup, re-queued,
and resumes from its checkpoint automatically.

## 4. Reading findings

Every finding carries: unique ID, severity (critical/high/medium/low/info),
confidence (0-1), status, snapshot reference, exact location, verbatim code
evidence, technical explanation, impact, reproduction where applicable,
recommended repair, suggested regression test, and origin (agent or
analyzer).

**Status meanings** (also used for filtering):

| Status | Meaning |
|---|---|
| Suspected defect | reported but not yet independently verified |
| Verified defect | passed independent verification against actual source |
| Disputed finding | verifier disagreed with partial support on both sides |
| False positive | verifier refuted the claim with evidence |
| Verified repair | applied repair re-verified as fixed |
| Unverified repair | repair applied but not yet re-verified |
| Accepted risk | human adjudication: known and accepted |
| Inconclusive | verification could not decide; reasoning states what's missing |
| Requires human review | cannot be verified automatically (e.g., no model, invalid location on a high-severity claim) |

Use the drawer's **Set status** to adjudicate (your decision is recorded as
a user event), **Re-run independent verification** to re-check, and
**Propose repair patch (AI)** to generate a validated unified diff. Patches
export as `.patch`/`.diff` files; applying one requires an explicit
confirmation and operates on an isolated working copy — never your original
import.

## 5. Coverage — what the numbers mean

The **Coverage Matrix** shows, per file, which agents examined it and the
state in each dimension:

- **AI state** — did agents receive the file and acknowledge examining it?
  `fully_examined` requires the whole file to have been included; excerpts
  count only as `partially_examined`.
- **Static state** — did an applicable deterministic analyzer cover the
  file?
- **Test state** — only set from an executed test run WITH a coverage
  artifact; passing tests alone never count.

States: not examined, partially examined, fully examined, excluded,
unsupported, analysis failed, awaiting verification, verification completed.

These metrics measure **inspection performed, not defect absence**. An
audit whose summary says `completeness: incomplete` is explicitly partial.

## 6. Verification Center

Lists AI-origin findings and their verification records: deterministic
checks (location valid, evidence found in source, guards found near the
site) always display; AI verdicts (confirmed / refuted / inconclusive with
confidence and reasoning) appear when a model is configured. A high-severity
finding without verification capability is deliberately flagged for human
review rather than silently accepted.

## 7. Regression testing

Launch a **Regression Audit** with a baseline audit selected. The engine
compares file manifests (what changed) and finding sets (new vs resolved)
and reports both. Combined with the test runners, this is the workflow for
validating repairs: fix → re-audit → confirm the finding moves to
`verified_repair` territory via re-verification and tests.

## 8. Release qualification

The **Release Qualification** mode evaluates a published checklist (version
consistency, dependency manifests, packaging metadata, documentation,
migrations, entry point, executed tests, findings gate, coverage honesty)
and produces one verdict:

| Verdict | Rule |
|---|---|
| QUALIFIED | all checks pass |
| QUALIFIED WITH DOCUMENTED LIMITATIONS | passes with warnings (e.g., partial coverage) |
| NOT QUALIFIED | any check fails (open critical/high findings, failing tests, missing manifests) |
| INSUFFICIENT EVIDENCE | test execution was not authorized, so functional verification is impossible |

No numeric quality score is produced — the rule table above is the entire
scoring system. Passing tests are reported as evidence the suite ran, never
as proof of full functionality.

## 9. Models and analyzers

**Model Management** lists configured providers with connectivity tests,
model discovery (Ollama `tags`, OpenAI-compatible `/v1/models`), and
lifetime token consumption per model and per day. Configure providers in
`coderaven.yaml`; keys only via env vars.

**Analyzer Management** detects installed tools with versions, shows install
hints for missing ones, and offers probe runs against a snapshot without a
full audit. A tool that is not installed is always reported `unavailable`
in audits — with its install hint in the event log.

## 10. Reports

Generate all six formats from the audit detail view or **Reports**.
Downloads include SHA256 metadata. The Markdown/HTML/PDF reports contain:
executive summary, repository identity and snapshot hashes, scope,
exclusions/limitations, methodology, agents and analyzers actually used,
verified defects, unverified findings, severity/status distributions,
coverage with definitions, test results, verification evidence, historical
comparisons, repair recommendations, and the release readiness assessment.

## 11. Benchmarks

**Platform → benchmarks** (API): the deterministic track runs the corpus
with analyzers only — no model needed — and reports recall/precision
against ground truth, including honest false-positive counts on clean
controls. The AI track requires a configured model and audits every corpus
case; ground truth is never included in agent prompts, and held-out cases
are marked in the manifests.

## 12. Settings

Runtime-adjustable: max concurrent agents (1 = strictly sequential),
max concurrent jobs, verification toggle, verify-min-severity. Everything
else lives in `coderaven.yaml` (providers, indexing exclusions, testing
limits, GitHub token env var name) and requires a restart.
