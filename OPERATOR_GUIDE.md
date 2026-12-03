# Kayock CodeRaven — Ordinary-User Operating Guide (1.1.6)

This guide is for running an audit with NO model configuration work. All
model wiring lives in `coderaven.yaml` (see INSTALL_AND_UPGRADE.md); after
a working install you only use the web UI.

## 1. Start and open

```bash
python -m coderaven.main     # serves http://127.0.0.1:8420
```

Open http://127.0.0.1:8420 in a browser. The header shows the installed
version; every page is usable from a laptop or a phone.

## 2. Import a repository

Repositories → New Repository. Two ways:

- **Git URL** — paste an `https://` or `ssh://` URL. Leave the branch
  field EMPTY to audit the remote's default branch (normal case). Fill it
  only when you want a specific branch or tag.
- **Local folder or zip** — give a path on the machine running CodeRaven.

CodeRaven never modifies the repository; it works on an isolated copy.

## 3. Launch an audit (New Audit)

1. Pick the repository.
2. Pick ONE mode — the plain-language choices:
   - **Quick Review** — fast pass over recent changes. NOT a full audit.
   - **Full Repository Audit** — the complete codebase, all specialists.
   - **Security Audit** — every file, security-focused specialists.
   - Logic / Architecture / Test Coverage / Regression — narrower focuses.
3. Leave "Specialist selection" on **Mode default** unless you know you
   want risk-targeting; choosing "Risk-targeted" applies to THIS audit
   only and never silently shrinks a default run.
4. Launch. You will see the audit on the Active page within seconds.

You never need to pick models. If your `coderaven.yaml` routes specialist
roles, the audit card and agent table show which model ran each role.

## 4. Watch it run (and know when to intervene)

The Active page updates live. A healthy audit shows:

- a **stage line that moves** (prepare → static analysis → ai analysis →
  verification → dedup → summary) with a progress bar that moves during
  AI analysis (batch 1/10, 2/10 ...);
- events like "analyzing batch 2/10" and "batch budget" in the log.

Intervention is needed only if:

- the audit card turns **error** with an inference problem — open the
  audit detail; the **Inference diagnostics** panel names it (a
  **timeout** row means one request hit the 600 s deadline and was NOT
  retried; failed batches leave the rest of the work PENDING). Fix the
  underlying cause (model too slow for the batch size, endpoint down),
  then press **Resume** — pending batches are retried, finished ones are
  not repeated.
- an analyzer shows **not installed** (honest `unavailable`) — the audit
  still completes with the remaining analyzers; install the named tool
  if you want that coverage.

Pause/Resume/Cancel act at stage boundaries; inference requests stop
cooperatively.

## 5. Read the report

Audit detail page, top to bottom:

- **Status / stage / completeness** — an audit reports itself *partial*
  honestly when not everything was examined.
- **Severity distribution** and **Total/Verified findings**.
- **Findings** list, ordered with gate-relevant and review-worthy claims
  first. Statuses you will see:
  - `verified_defect` — proven with independent evidence (rare; this is
    the only "certain" status);
  - `suspected_defect` — plausible defect, needs a human decision;
  - `disputed_finding` / `requires_human_review` / `inconclusive` — the
    verifier argued but could not decide; treat as "look here";
  - `informational` / `tool_warning` — style/hygiene/lint observations
    from analyzers (import sorting, complexity, asserts). NOT defect
    claims; they never consumed AI verification. Fix them as cleanup.
- **Inference diagnostics** — request-level transparency if anything
  failed.
- **Coverage summary** — which files were examined by AI, analyzers, tests.

## 6. Export

Audit detail → Reports → JSON / Markdown / CSV / SARIF. Exports include
statuses, evidence, verification records and coverage.

## 7. Rules of thumb

- AI agreement is not proof: only `verified_defect` carries independent
  evidence; everything else needs your judgment.
- `informational` rows are cleanup, not alarms — do not panic at 800
  import-sort notes; they are labeled, visible, and excluded from AI
  verification on purpose.
- If a run failed mid-way, Resume beats Restart: the durable work queue
  knows what was completed.
