# CROSS_CONSUMER_VALIDATION_MATRIX.md (1.1.4)

Identical underlying experiment records MUST produce identical decisions at
every consumer. Test classes: tests/test_cr124_131.py (TestCR126SingleAuthority,
TestCR124EveryTrialQualified, TestCR125TwoValidationBoundaries) and
tests/test_cr132_138.py (TestCR132CompleteConfigValidation,
TestCR133ActivationEvidence, TestCR137ExecutionTiers).

## 1.1.4 additions (CR-132/133/137/138 semantics at every consumer)

| Scenario | compare_runs | compare_trials | equivalence_matrix | ablation runner | API guard | Verdict consistency |
|---|---|---|---|---|---|---|
| Experimental switch drift inside a group (any of the 9 supported switches) | refused ("effective experimental configuration") | drifting trial excluded with the named switch | pair refused, same reason | trial rejected; group statistically_insufficient when minimums fail | improvement stripped for non-qualified | consistent (CR-132) |
| Absent switch vs explicit non-default value | refused via production-default normalization | refused | refused | refused | — | consistent |
| Newly introduced config field differing on both records | refused ("future_switch") | refused | refused | refused | — | consistent |
| Both arms execute the capability ZERO times | — | groups qualified but experiment refused | — | completed_incompatible ("activation evidence does not establish…") | improvement stripped | consistent (CR-133) |
| Identical observed capability behavior (no contract) | — | experiment refused ("identical") | — | completed_incompatible | improvement stripped | consistent |
| Activation evidence bound to an unrelated job | — | trial rejected ("unrelated execution") | — | trial rejected | — | consistent |
| Unknown execution tier (either record) | refused ("execution tier unknown…") | trial rejected | refused | trial rejected → incomplete | improvement stripped | consistent (CR-137) |
| Fixture vs genuine tier mismatch | refused | refused | refused | refused | — | consistent |
| Valid fixture functional / deterministic-only / genuine comparisons | accepted within their tier | qualified | comparable | completed_comparable | improvement preserved | consistent |
| Containment from unrelated historical executions | excluded by construction (run-bound query) | — | — | — | — | impossible to contaminate (CR-138) |

## 1.1.3 matrix (unchanged semantics)

| Scenario | compare_runs | compare_trials | equivalence_matrix | ablation runner | API guard | Verdict consistency |
|---|---|---|---|---|---|---|
| Undeclared temperature difference | refused ("temperature") | refused via within-group exclusion | pair not comparable, reason names temperature | completed_incompatible | improvement stripped for non-qualified | consistent |
| Corpus identity difference | refused ("corpus hash") | between-group refusal | pair refused | completed_incompatible | — | consistent |
| Model digest difference | refused ("digest") | refused | refused | completed_incompatible | — | consistent |
| Incompatible secondary trial | — | excluded with reasons; qualified mean from accepted only | — | statistically_insufficient; invalid trial in excluded_trials | — | consistent |
| Within-group config drift | — | drifting trial excluded ("temperature") | — | excluded with reasons | — | consistent |
| Identical experimental arms | equivalent (declared variable) | — | comparable | completed_incompatible ("identical experimental arms") | — | capability claim refused at E boundary |
| Missing activation evidence | — | (policy-gated) | — | trial rejected | — | consistent |
| Missing required measurements | — | trial excluded | — | incomplete; improvement None | — | consistent |
| Interrupted trial | — | rejected trial | — | rejected with reason | — | consistent |
| Mixed execution tiers | refused | trial rejected | refused | trial rejected | — | consistent |
| Legitimate declared difference | accepted | qualified groups + verified difference | comparable pair | completed_comparable + improvement | improvement preserved | consistent |
| Repeated-seed design | — | permitted via policy | — | — | — | supported |
| Insufficient accepted trials | — | qualified=False | — | statistically_insufficient (diagnostic only) | — | no delta published |

The API additionally strips any improvement whose authoritative status is
not completed_comparable (defense in depth against stale files).
