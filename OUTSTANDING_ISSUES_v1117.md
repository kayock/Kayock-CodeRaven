# Outstanding — 1.1.17 (second session)
1. Unnumbered concerns still UNVERIFIED (10): cache-write atomicity,
   nested-function symbols, dependency-extraction boundary lengths,
   dedicated repeated-parsing repro, late-pause semantics, byte-for-byte
   patch round-trip harness, agent-run token ledger repro, scalability
   benchmark, full browser matrix, integration negative-controls.
2. Live-model inference + kernel containment: UNAVAILABLE in this sandbox.
3. IR-046 dedicated re-retrieval counter repro (contract fix shipped via
   IR-055/IR-052).
4. Matrix per-order logs recorded under v1117_evidence/m17_*; any order
   with failures must be reproduced individually before closing the
   release (failures are triaged in m17_chain.log counts).

## Matrix (final tree c4db2b80…) — reproduced order-dependent defect
- NORMAL ORDER: full suite PASS (0 failures) — /tmp/m17_normal.log.
- Seeds 5678 and 2026: exactly ONE failure each, the SAME test:
  test_cr116_123.py::TestCR116ConstrainedSwitch::test_disabled_arm_sends_no_schema.
  REPRODUCED FINDING: the CR-116 `constrained_output: False` arm still
  transmits a structured-output schema through the test_reviewer role
  ("You are Test Reviewer…" request with constrained=True) when that role
  spawns under certain orders — the disable flag does not cover every
  agent path. This is a genuine engine/config-scope defect (new register
  candidate IR-076) scheduled first in CONTINUE-FROM-HERE.md.
- FINAL COUNTS (all seven orders complete): normal PASS, 1234 PASS,
  42 PASS, station PASS; 5678/2026/9999 each fail ONLY the IR-076 test
  above (9999's second 'bad' line is a logged job-failure ERROR line, not
  a failed test). The release must NOT be declared installation-ready
  until the IR-076 repair makes every order green.
