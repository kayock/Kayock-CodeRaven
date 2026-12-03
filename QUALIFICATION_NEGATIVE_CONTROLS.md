# Qualification Negative Controls — 1.1.14

Prove the qualification FAILS when an essential operation fails. Each control was executed against the corrected 1.1.14 source and asserts the refusal/disclosure, never silent success.

| # | Control | Mechanism | Expected | Evidence |
|---|---|---|---|---|
| 1 | Corrupted snapshot refuses audit | tamper a DISPOSABLE snapshot's file, dispatch through AuditEngine | job fails, no examination runs | test_v1112_regressions (retained, passing) |
| 2 | Tampered manifest refuses reuse + audit | delete file+row / rewrite row hash (CR-180 reproductions) | manifest identity mismatch, refused | harness results + TestManifestIdentityEnforcement |
| 3 | Unregistered staged content aborts publication | extra file in staging tree | publication raises, no snapshot row | TestManifestDrivenMaterialization::test_staged_extra_content_refused_before_publication |
| 4 | Large-binary same-size swap | rewrite binary bytes, same length | content mismatch, refused | TestLargeBinaryHashing::test_same_size_binary_swap_detected |
| 5 | Unhashable binary never registered | chmod 000 binary at index time | excluded/unhashable or hashed; never active+NULL | TestSnapshotAdversarialBoundaries::test_interrupted_binary_hash_never_registered |
| 6 | Mandatory runner failure gates completeness | failed work item in the work state | completeness != complete, failed count disclosed | CR-173 suite (retained) + terminal-state matrix |
| 7 | Pending mandatory work blocks complete | required item without terminal state | pending count disclosed, verdict partial | TestPendingWorkCompleteness |
| 8 | Partial acknowledgement is not completion | recording agent acks partially | item pending, retries, never credited | TestPartialAcknowledgementRecoverable::test_partial_acknowledgement_keeps_item_pending |
| 9 | Explicit test refusal is final | run_tests=false with a mode that mandates tests | stage not_authorized, runner 0 calls, insufficient-evidence disclosure | TestExplicitTestAuthorization + harness |
| 10 | Escaping symlink never published | symlink escaping the repo root | excluded + never materialized | CR-171 suite (retained, passing) |

All ten controls run inside the regression suite (shuffled seeds included), so a future change that silences any of them fails the suite.
