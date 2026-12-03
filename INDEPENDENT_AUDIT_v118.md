# INDEPENDENT_AUDIT_v118.md — source-level audit of Kayock CodeRaven 1.1.8

Independent Z.ai audit of the five 1.1.7 review findings and their
repairs, plus a full failure-branch audit of the new upgrade script. The
1.1.6/1.1.7 audits remain valid for unchanged subsystems.

## 1. Findings re-validated before repair

| ID | Finding | Verdict |
|---|---|---|
| CR-E | on_failure restores before the backup exists | CONFIRMED (writer-failure path pre-backup) |
| CR-F | rollback can overwrite a running app/DB; unchecked; unverified | CONFIRMED |
| CR-G | working venv modified early; .venv excluded from backup; .git deletable; writer tools silently optional; service restoration partial | CONFIRMED (all five sub-defects present) |
| CR-H | "line granularity floor — submitting as-is" bypasses the mandatory budget | CONFIRMED |
| CR-I | 1.1.7 regression totals inconsistent (854+10 > 856); six tests claimed vs five present | CONFIRMED |

## 2. Upgrade script failure-branch audit (every branch inspected)

- preflight `fail()` exits 1 before any change — no restoration path.
- writer-tool absence → `require_writer_tool` returns 1 → `on_failure` at
  service_shutdown → restart previously active units, exit 1, no restore.
- writer persistence → same (drill E1).
- backup rsync/manifest failure → on_failure at backup_completed → no
  restore (drill G3).
- isolated dependency staging failure → on_failure at
  staging_qualification → no restore, working venv untouched (drill G1).
- staged qualification failure → same (drill T3 lineage from 1.1.7
  still applies; G2 exercises the migration gate).
- apply/stale-file removal excludes `.git`, `data/`, `coderaven.yaml`,
  `.venv` (verified in drills S1/F1).
- pip install into the working venv failing → on_failure at
  installation_modification → full CR-F restoration.
- health failure at service_restart/health_qualification → restoration
  with verification (drills F1/G6/G7-class).
- restoration failure itself → manual recovery instructions, exit 2,
  success never claimed (drill G4).
- success path → committed only after health, version, dashboard and live
  schema checks (drill S1).

## 3. Regression sweep

Full suite + lint + security scan re-run after all repairs (see
REGRESSION_RESULTS_1_1_8.md — machine-generated counts). The 1.1.7
repair tests (CR-A/CR-C) and the 1.1.6 modules pass unchanged; no
previous repair regressed. The 1.1.7 gate floor branch is replaced, so
the 1.1.7-era `budget_floor_limited` behavior is intentionally gone.

## 4. Qualification that could NOT be genuinely performed here

- Real systemd user-unit control: this sandbox has no systemd. Drills use
  a faithful systemctl FIXTURE (list-unit-files/is-active/stop/start).
  Real-unit qualification on the Station remains in the live drill list.
- Live local-model qualification: no inference hardware. Fixture-level
  qualification only; nothing live is claimed.
- The post-restart health leg of the upgrade runs against a real app
  process in the drills (F1/S1), but through the fixture service manager
  plus a supervised restart loop rather than systemd itself.

## 5. Safeguards

Containment, analyzer consent, ingest defenses, inference authorization,
token budgets, adjudication authority, evidence discipline (CR-016
honesty extended to fragments), benchmark integrity: unchanged and
re-verified by the suite. The choke makes the budget STRONGER, not
weaker. No new dependencies; no Windows paths; no paid APIs.
