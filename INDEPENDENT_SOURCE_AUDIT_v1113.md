# Independent Source Audit — v1.1.13

Method: module-by-module reading with cross-module interaction checks (the
recurring pattern: isolated repairs breaking neighboring workflows), defect
reproduction before every fix, database/report inspection after each fix.

Key interaction findings beyond the ten reported defects:
1. Integrity gate x fresh-job lifecycle (CR-169): gate + staged verification
   were individually correct; prepare validated the snapshot BEFORE creating
   it. Fixed create-then-validate, fail-safe.
2. Verifier x excluded entries (CR-171): the verifier contradicted the
   index/materializer exclusion contract; fixed bidirectionally.
3. Binary hash field x manifest identity (CR-172): the hash lived in
   `language` — identity was bound but unverifiable; now content-bound and
   content-verified with explicit historical disclosure.
4. Coverage extent x summary verdict (CR-173): delivery-relative completion
   and coverage-only summaries could not see unfinished mandatory work; the
   obligations gate is additive (coverage + work state + role assignment +
   verification).
5. Retrieval truncation x section metadata (CR-174): delivered range now
   carried in metadata, manifest and header; source vs framing accounting
   explicit.
6. Test infrastructure x integrity gates: harnesses violated the product's
   evidence invariants; repaired honestly without weakening assertions.

Residual risks (documented, not defects): historical NULL binary hashes
(disclosed per snapshot); local-model performance unqualified until real
hardware; randomized-order seeds recorded per run.
