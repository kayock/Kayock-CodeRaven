# CONTINUE-FROM-HERE.md

**Project:** Kayock CodeRaven **v1.0.10**
**State:** 2026-11-30 — tenth independent audit repair (qualification
harness correction CR-092/CR-093) plus Station operational repairs
complete. CR-001…CR-093 repaired with adversarial regression tests;
cumulative matrix in REPAIR_REPORT_v110.md. Live inference and strong
Bubblewrap containment PASSED on Ubuntu Station against authorized local
Ollama endpoints. Deterministic contained benchmark executed (recall
0.40). Packaging excludes runtime artifacts (CR-085 + 1.0.10 ZIP filter).

## Verified state (re-run to confirm)

| Area | Verify with | Expect |
|---|---|---|
| Full regression suite | `PATH="$PWD/.venv/bin:$PATH" .venv/bin/pytest tests/` | all passed + platform-skipped only |
| Lint baseline | `ruff check coderaven/ tests/ scripts/` | clean |
| Security scan | `bandit -r coderaven/` | LOW only / 0 MEDIUM/HIGH |
| Packaging checksums | `python scripts/package_release.py . 1.0.10` then extract + `sha256sum -c` | ZERO failures |
| Local qualification | `python scripts/qualification/local_checks.py` | exit 0 (5/5) |
| Live inference | `python scripts/qualification/live_checks.py inference --endpoint http://127.0.0.1:11434 --provider-type ollama --model qwen2.5:3b` | exit 0, exact QUALIFICATION-OK |
| Strong containment | `python scripts/qualification/live_checks.py containment` | exit 0, tier=bwrap |

## 1.0.10 invariants (enforced in code)

- CR-092: containment probe final JSON only after all checks; exit status +
  snapshot immutability + temp cleanup validated.
- CR-093: exact `QUALIFICATION-OK` (trimmed); identity checks preserved;
  wrong response ≠ unavailable endpoint.
- Trusted LAN endpoints honored for RFC1918 hosts listed in
  `audit.trusted_lan_endpoints` without broadly enabling external inference.
- Verifier uses the audit job's provider/model from `jobs.config_json`.
- Vulture exit code 3 (dead code found) is `completed`, not `failed`.
- Release ZIP includes only `_included()` sources + `SHA256SUMS.sources`.
- Dashboard resolves kebab-case routes to camelCase view functions.

## Open gates (environment-bound)

1. **Live GitHub writes** — DB-level consent/replay verified; no external
   writes performed in this cycle.
2. **Optional analyzers** — Semgrep/ESLint/tsc/Pyright/Gitleaks/Hadolint/
   OSV-Scanner/npm-audit remain unavailable unless installed by the
   operator; audits disclose them honestly.
3. **Small-model structured output** — `phi4-mini` frequently fails
   BatchReport JSON validation on full multi-agent audits; prefer
   instruction-following / coder models for full_repository mode.
4. **Machine self-audit verdict** — not overridden when negative.

## Install on this Station

- Path: `/home/kayock/Applications/Kayock-CodeRaven`
- Services: `kayock-coderaven.service` (127.0.0.1:8420),
  `kayock-coderaven-lan.service` (10.0.0.202:8420 → loopback with LAN
  allowlist + Host/Origin guards)
- URLs: http://127.0.0.1:8420/ and http://10.0.0.202:8420/
