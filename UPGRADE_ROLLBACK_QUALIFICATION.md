# UPGRADE_ROLLBACK_QUALIFICATION.md — upgrade_to_1_1_8.sh

Every failure branch and rollback operation of the 1.1.8 upgrade script
was exercised on disposable installations. Harness:
`scripts/cr_drills.sh` (kept in the release tree); raw logs under
`/tmp/cr-drills/` during qualification; summary artifact embedded below.

## Fixture disclosure (honest scope)

- The service-manager scenarios use a **systemctl FIXTURE** — a shim
  implementing list-unit-files / is-active / stop / start with persistent
  state — because this environment has no systemd. Real systemd user-unit
  qualification on the Station is part of the live drill list (LQ-4).
- Database-writer exclusion uses the REAL `fuser` present in this
  environment (and a deliberate always-busy fixture for the E1 drill, and
  a utility-free PATH fixture for G5). The "multiple active services"
  fixture runs two units through the same shim.
- Application health legs run a REAL application process
  (`python -m coderaven.main`) with a supervised restart loop standing in
  for the service manager.

## Drills (all against disposable installs; `--skip-tests` only where the
qualification gate is not the subject)

[DRILL] E1: writer-shutdown failure BEFORE backup -> no restoration, install unchanged
[PASS] E1 exit code 1
[PASS] E1 failed at service_shutdown
[PASS] E1 no destructive restoration
[PASS] E1 no backup directory created
[PASS] E1 install unchanged (marker)
[PASS] E1 install unchanged (version)
[PASS] E1 previously active services restarted
[DRILL] G5: missing writer-detection utilities -> fail closed, nothing stopped
[PASS] G5 exit nonzero
[PASS] G5 names the missing precondition
[PASS] G5 failed closed before backup
[PASS] G5 install untouched
[DRILL] G3: backup failure -> abort before modification, no restoration
[PASS] G3 exit 1
[PASS] G3 reports backup failure
[PASS] G3 no restoration performed
[PASS] G3 install unchanged
[DRILL] G2: migration validation failure (corrupt DB copy) -> abort before modification
[PASS] G2 exit 1
[PASS] G2 reports migration failure
[PASS] G2 no restoration performed
[PASS] G2 install unchanged
[DRILL] G1: dependency installation failure (isolated staging) -> working venv untouched
[PASS] G1 exit 1
[PASS] G1 reports dependency staging failure
[PASS] G1 working venv NOT modified
[PASS] G1 install unchanged
[DRILL] G6: multiple active services (fixture) -> all stopped and all restarted
[PASS] G6 both services stopped
[PASS] G6 both services restarted on failure
[PASS] G6 full restore ran (health failure)
[PASS] G6 exit nonzero
[DRILL] G4: restoration failure -> manual recovery instructions, never claims success
[PASS] G4 exit 2 (restoration failed)
[PASS] G4 manual recovery printed
[PASS] G4 never claims verified restore
[DRILL] F1: health failure AFTER upgraded app starts -> verified restore + recovery
[PASS] F1 exit nonzero (2: restoration verified, app restart manual)
[PASS] F1 restoration verified by manifest
[PASS] F1 script reports installation restored (verified)
[PASS] F1 manual recovery instructions printed
[PASS] F1 restored version matches original
[PASS] F1 operator state intact
[PASS] F1 .git preserved
[PASS] F1 successful recovery: health OK from restored tree
[PASS] F1 no database corruption
[DRILL] S1: successful upgrade (full suite) -> committed, state preserved
[PASS] S1 exit 0
[PASS] S1 committed state
[PASS] S1 version 1.1.8
[PASS] S1 operator state preserved
[PASS] S1 .git preserved
[PASS] S1 db intact

## Interpretation

- CR-E acceptance (E1): writer shutdown deliberately fails before backup
  creation — installation unchanged, no restoration from a nonexistent
  backup attempted, previously active services restarted, exit 1.
- CR-F acceptance (F1): a health-check failure after the upgraded
  application starts triggers safe shutdown, verified restoration and
  successful recovery with the database intact (repository row preserved;
  manifest diff verified).
- CR-G acceptance: dependency failure (G1) leaves the working venv
  untouched; migration failure (G2) aborts before modification; backup
  failure (G3) aborts before modification; restoration failure (G4)
  prints manual recovery instructions and never claims success; missing
  writer utilities (G5) fail closed before anything is stopped; multiple
  active services (G6) are all stopped and all restarted; startup
  failure and health-check failure (F1/G6) restore and recover.
- Successful upgrade (S1) and successful rollback (F1) both demonstrated.

## Remaining for live qualification

- Repeat S1 and F1 on the Station with the REAL systemd user unit
  (LQ-4b), including a kill -9 of the service mid-upgrade.
