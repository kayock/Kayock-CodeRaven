# REPAIR_REPORT_v119.md — Kayock CodeRaven 1.1.9 (Core Application Qualification)

Scope: the CodeRaven application itself. Automated upgrade development is
discontinued this cycle; `scripts/upgrade_to_1_1_8.sh` is documented as
UNQUALIFIED and excluded from the recommended installation (see
MANUAL_INSTALLATION.md). No new features, no architectural rewrites, no
changes to the 32768 context capacity, 600-second request timeout or 4096
generation budget; all security, containment, authorization and evidence
safeguards preserved.

An independent source audit (INDEPENDENT_SOURCE_AUDIT_v119.md) confirmed
eight functional defects across the priority areas; four were reproduced
by executing the code. All are repaired here, each with a production-path
regression test in `tests/test_v119_repairs.py`.

## CA-Q1 — qualification stage crashed on unrun mandatory runners
`coderaven/audit/qualification.py` — a botched edit leaked a duplicated
classification block outside the runner loop: `r`/`outcome` (loop
variables) were referenced after the loop. With zero test runs and a
detected mandatory framework (any repo with `pyproject.toml`/`setup.py`/
`package.json`), `evaluate` raised `UnboundLocalError` and failed the whole
qualification stage; with runs present, the LAST run was classified twice
(duplicated evidence/hard-failure lines). Repaired by removing the leaked
block. Test: unrun mandatory runner now yields the honest "no genuine
passing evidence" check instead of a crash.

## CA-Q2 — bounded retry of unacknowledged work never retried
`coderaven/agents/orchestrator.py` — the CR-053 retry of items whose files
the model failed to acknowledge appended to `pending`, which had already
been consumed by `group_items` before the batch loop — dead code. A batch
that acknowledged nothing got exactly one attempt while stats and events
claimed a retry. Repaired: retried items re-enter the batch queue as fresh
groups. Test: a first report acknowledging nothing is followed by a real
second attempt that completes the item; `retried_items` is disclosed.

## CA-Q3 — focused evidence presented truncated files as complete
`coderaven/agents/context.py focused_evidence` — every section's content
was emitted only as a 4000-char excerpt while the header carried the
retriever's `complete` flag, and sections the retrieval manifest marked
"budget exhausted — not delivered" were emitted anyway. The model could
ground claims in text it never saw. Repaired: the manifest is
authoritative (undelivered sections are not emitted), excerpts are
explicitly marked `[PARTIAL — excerpt; the full range was NOT delivered]`,
and the token line reports what was ACTUALLY emitted. Test: an oversized
section is PARTIAL-marked and its never-delivered tail line does not
appear.

## CA-Q4 — symbol-aware batch splitting was dead code
`coderaven/agents/orchestrator.py _symbol_aware_split` queried
`WHERE path = ?` but the symbols table column is `file_path`; the query
always raised and the silent handler emptied the boundary list, so every
oversized item fell back to line-proportional splitting that cuts through
function bodies. Repaired (`file_path = ?`). Test: six 20-line functions
split exactly at symbol starts, coverage preserved with no gaps.

## CA-Q5 — investigation tool reported capped reads as complete; search missed matches
`coderaven/repo/investigate.py` — `_file_ctx` capped reads at 12KB and
derived `total_lines` and the `complete` verdict from the truncated text:
files beyond the cap were presented as fully read, and `search_text`
scanned only the same cap, silently missing matches deeper in the file.
Repaired: the TRUE line count (with a trailing-newline off-by-one the new
regression test itself caught) is reported, `complete` requires the real
file end AND an unclipped window, and search scans the full file. Tests:
a 900-line file reads back `total_lines=900, complete=False`; a needle at
line 1201 is found.

## CA-Q6 — disclosed limitations never reached any report
`coderaven/audit/engine.py _stage_summarize` — the report builders read
`summary["limitations"]`, which nothing ever wrote; the orchestrator's
per-role disclosed limitations (truncated files, unexamined scope) were
silently dropped from the Markdown/HTML/PDF reports. Repaired: limitations
are aggregated from the persisted role data into the summarize record
(deduplicated, capped at 10, length-limited as before). Test: a role
limitation reaches the summary the builders consume.

## CA-Q7 — specialist routing ignored the adaptive_routing gate
`coderaven/agents/profiles.py overlay_specialist_model` routed to
configured specialist models even with `audit.adaptive_routing: false`,
while the engine's authorization context only declares allowed models when
routing is ON — the documented-off configuration failed closed with every
request refused ("refusing silent model switch") and zero findings.
Repaired: routing respects the gate (no override when disabled; routing
still real when enabled). Tests: both gate states verified, including that
the guard reads the real manager attribute (`config`).

## CA-Q8 — tier-filtered findings listing reported a page-sized total
`coderaven/api/routes_findings.py` — the presentation tier is computed in
Python AFTER the SQL limit/offset, so a tier filter reported `total` =
matching rows on the current page and filtered views could not page
correctly. Repaired: the tier-matched total is computed over ALL matching
rows before pagination. Test: 3 tier matches with `limit=1` report
`total=3` and offset pagination covers the whole tier set.

## Also verified this cycle

- All previous repairs re-verified: `test_v118_repairs.py`,
  `test_v117_repairs.py`, `test_cr_repairs.py` pass unchanged; the CR-H
  choke, fragment segmentation, CR-053 acknowledgements, CR-C recovery and
  the audit-stage repairs are all covered by the final suite.
- Static analysis: ruff clean; bandit (high severity) clean; vulture
  (confidence >= 90) findings reviewed — none of the flagged names are
  reachable defects (callback/protocol shims).
- Final suite (machine-generated): 872 collected,
  862 passed, 0 failed, 0 errors,
  10 skipped — see REGRESSION_RESULTS_1_1_9.md.
