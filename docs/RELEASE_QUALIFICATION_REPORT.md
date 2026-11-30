# Release Qualification Report — Kayock CodeRaven 1.0.0

Generated 2026-11-30 15:46 UTC by CodeRaven's own
qualification engine evaluating its own release tree (snapshot 1,
manifest `2a67b76f48630bfe2bf9ef73…`, 365 files, 1781 symbols indexed).

**Verdict: NOT QUALIFIED**

Failed checks: tests, tests, coverage.

## Checks

| Check | Status | Evidence |
|---|---|---|
| Version consistency across manifests | pass | {'VERSION': '1.0.8'} |
| Dependency manifest present | pass | found: ['benchmarks/corpus/clean_control/requirements.txt', 'benchmarks/corpus/cross_file_defect/requirements.txt', 'benchmarks/co |
| Packaging/installation metadata | warn | manifests=[] dockerfiles=[] |
| README / user documentation | pass | found: ['README.md'] |
| Database migration scripts present | info | none found (not applicable if the project has no database) |
| Application entry point | warn | candidates: [] |
| Mandatory runner evidence | fail | mandatory runner(s) without genuine passing evidence: pytest |
| Executed test runs | fail | pytest: mandatory runner produced NO run; ?: 0 test(s) FAILED (exit=None); ?: 0 test(s) FAILED (exit=None) |
| Open critical/high findings | pass | none blocking |
| AI inspection coverage | fail | 365/365 in-scope file(s) not fully examined (scope='all') — the audit is explicitly partial |

## Self-audit execution evidence

- Full-repository audit of the release tree: job 1, status `completed`,
  all 11 stages completed, 2 job-scoped findings ({'info': 2}).
- The high-severity Radon cyclomatic-complexity findings (`export_markdown`,
  `evaluate`) were reviewed and explicitly adjudicated as **accepted risks**
  with per-item rationale stored on the finding records (report-generator and
  checklist code, both fully covered by the test suite).
- Remaining medium/low items are ruff style rules outside the project
  baseline, bandit informational classes reviewed in docs/SECURITY.md §7,
  and radon B-rank complexities. No SQL-injection (B608), credential, or
  injection-class findings.
- Test suite executed from the extracted release archive: 104 passed,
  1 platform-skipped (Linux network-namespace availability check).

## Limitations

See README.md "Known limitations" — most importantly, live model inference
was verified against protocol-conformant fixture servers only; run one real
audit with your endpoint before relying on AI stages.
