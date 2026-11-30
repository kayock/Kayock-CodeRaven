# Independent Audit — Kayock CodeRaven 1.0.4

**Date:** 2026-11-30 · **Auditor role:** independent post-repair inspection
of the complete source tree after the CR-044…055 cycle, including the
mandated integrated re-audit of all 55 findings as production workflows.

## 1. Tooling (executed on the release tree)

| Tool | Result |
|---|---|
| pytest | **314 passed, 2 skipped** |
| ruff (project baseline) | All checks passed |
| bandit | 21 findings, all LOW; 0 MEDIUM / 0 HIGH |
| vulture (90 %+ confidence) | 0 |

## 2. The fourth inspection's claims — confirmed

All twelve findings were reproduced against the 1.0.3 code before repair.
The most consequential:

- CR-044/045: reproduction "evidence" could prove a defect from a
  correct-behavior run, and the word "ok" could refute one — the v4 tests
  demonstrate both failure modes on 1.0.3.
- CR-048: authorization carried no destination/snapshot binding and no
  per-request job identity; the v4 tests demonstrate cross-job, cross-
  snapshot, endpoint-mutation, proxy-change and foreign-manager refusals.
- CR-054: `ask_json(self, …)` made patch proposals structurally unreachable
  — the API regression drives the real inference chain end to end.
- CR-051: the mandatory regression scenario (A fully examines; B examines an
  excerpt; both required) blocked qualification on 1.0.3's aggregate signal
  and now blocks correctly per role.

## 3. Integrated re-audit — additional genuine defects found and repaired

1. The findings gate mis-accounted the repair lifecycle (verified_repair
   resolved unconditionally; unverified_repair never blocked).
2. Stale duplicate method definitions shadowed new implementations in
   module scope (found by whole-file inspection, exactly the audit's
   concern about isolated unit evidence).
3. The 1.0.3 standalone verify route was doubly broken (wiped prior
   adjudication evidence up front; `engine_factory()()` double call).
4. Test-order dependence in the new suite (hardcoded snapshot id) — fixed.

## 4. Test-quality findings

- Every security-sensitive repair now has adversarial negatives that FAILED
  against 1.0.3: evidence-free dismissal, anonymous authority, history-less
  status changes, cross-job/cross-snapshot/proxy/endpoint mutations, "ok"
  refutations, excerpt-concealing role coverage, parse-equals-completion,
  unvalidated patch persistence.
- Mocks are confined to the provider HTTP/LLM boundary; the components under
  qualification (authorization gate, structured repair, verifier, repair
  engine, tracker, qualification) run for real in every workflow test.
- The 1.0.2-era resume test asserted the parse-equals-completion defect; it
  was rewritten to the honest CR-053 contract.

## 5. Environment-bound limitations (honest disclosure)

1. **No genuine AI endpoint** — the CR-044/045 validator, CR-048 bindings
   and CR-049/054 flows are verified against protocol-conformant fixtures at
   the provider boundary; a live end-to-end inference run remains UNVERIFIED.
2. **No bwrap/unshare** — strong-tier containment demonstrated only as
   fail-closed refusal; patch application in an isolated working copy is
   content-pre-checked but exact application remains sandbox-gated.
3. **No live GitHub integration** — logic verified at the DB/unit level.

## 6. Qualification

Tiers reported separately in docs/RELEASE_QUALIFICATION_REPORT.md: package
readiness PASS; static qualification PASS; functional qualification PARTIAL
(environment-bound gates unverified); production qualification NOT CLAIMED.
The machine self-audit verdict remains NOT QUALIFIED and is never overridden.
