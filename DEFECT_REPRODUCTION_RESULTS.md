# Defect Reproduction Results — 1.1.14

Harness: scripts/coderaven_1113_independent_checks.py (supplied independent reproduction code). Raw evidence: download/independent_checks_1113_reproduced.jsonl (1.1.13) and download/independent_checks_1114_final.jsonl (1.1.14).

## 1.1.13 (original source) — all six reproduced

| Check | Result on 1.1.13 |
|---|---|
| excluded_git_directory | integrity failure: unregistered .git/config |
| excluded_dependency_directory | integrity failure: unregistered node_modules/pkg/index.js |
| oversized_source | integrity failure: excluded path materialized |
| index_file_limit | invalid snapshot published: unregistered b.py |
| paired_index_and_file_loss | integrity PASSED (defect) |
| manifest_hash_not_checked | integrity PASSED (defect) |
| large_binary_has_no_hash | same-size swap PASSED (defect) |
| http_git_import_audit | FAILED before any inference request |
| http_partial_ack_recovery | recovery refused; remaining 0 |
| release_test_consent_override | persisted run_tests true; runner invoked |
| pending_mandatory_work_summary | completeness complete with pending work |

## 1.1.14 (corrected source) — all six resolved

| Check | Result on 1.1.14 |
|---|---|
| excluded_git_directory | snapshot valid (integrity null) |
| excluded_dependency_directory | snapshot valid |
| oversized_source | snapshot valid |
| index_file_limit | snapshot valid; no unregistered content |
| paired_index_and_file_loss | REFUSED: manifest identity mismatch |
| manifest_hash_not_checked | REFUSED: manifest identity mismatch |
| large_binary_has_no_hash | REFUSED: content mismatch |
| http_git_import_audit | completed; import 200; real provider requests captured |
| http_partial_ack_recovery | coverage partially_examined, remaining 1, recovery ACCEPTED |
| release_test_consent_override | persisted run_tests false; runner 0 calls; not_authorized provenance |
| pending_mandatory_work_summary | completeness partial; pending_work_count 1 |
