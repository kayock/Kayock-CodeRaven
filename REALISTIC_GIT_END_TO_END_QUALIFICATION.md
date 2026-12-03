# Realistic Git End-to-End Qualification — 1.1.14

Scope: the ordinary-user workflow over a REAL Git repository, not a minimal two-file directory.

## Workflow exercised (independent harness `http_git_import_audit`, corrected implementation)

Git repository import → snapshot creation → HTTP audit launch → integrity validation → specialist planning → provider adapter → recording HTTP fixture → structured-output validation → investigation → verification → coverage → report export.

Fixture repository: genuine `git init` clone retained (.git/HEAD, .git/config, .git/objects), nested source package (app/), documentation (README.md), manifest (requirements.txt), a seeded SQL-injection defect and an escaping-symlink hazard.

## Results

| Requirement | Evidence |
|---|---|
| Ordinary Git repository imports | HTTP 200, repository + snapshot rows created |
| Valid snapshot publication | stored manifest == recomputed manifest; integrity OK |
| Required specialist inspection | agent_runs completed through the provider adapter |
| Actual HTTP provider requests | recording fixture captured 2 model requests |
| Structured output validation | batch report schema-validated before crediting |
| Coverage / acknowledgements | range-bound crediting (CR-182) recorded |
| Mandatory work accounting | CR-184 pending-aware obligations in the summary |
| Expected finding detection | seeded injection detected by the static stage |
| Verification association | verification stage associated with the finding |
| Report generation | report export completed |
| Recovery | recovery flow exercised (RECOVERY_COMPLETENESS_QUALIFICATION.md) |
| Authorization enforcement | explicit refusal matrix (AUTHORIZATION_QUALIFICATION.md) |

The full Bryce ALS fixture investigation lifecycle remains part of the station qualification suite (12/12, including negative controls); no report-generation-only substitution was made.

## Negative controls

QUALIFICATION_NEGATIVE_CONTROLS.md documents the failure-injection controls: a corrupted snapshot refuses the audit; a failed mandatory runner gates completeness; an unauthorized test stage discloses insufficient evidence; tampered manifests refuse reuse.
