# PATCH_GENERATION.md (Phase 8)

## Structured edit specs (`coderaven/audit/patch_edits.py`)
Small models produce malformed unified diffs; CodeRaven 1.1.0 accepts
search-and-replace EDIT SPECTIONS instead: canonical file path, exact
original source, replacement, explanation, expected behavior change,
optional symbol. The unified diff is generated deterministically INSIDE
CodeRaven from actual snapshot content.

## Safe matching
- model paths are never trusted: target must exist in the authorized
  snapshot; unsafe paths rejected
- UNAMBIGUOUS matching required: exactly one verbatim occurrence; zero
  matches → rejection (with a diagnostic note when only whitespace differs —
  diagnostic only, never applied); multiple matches → rejection with
  positions
- empty changes, stale snapshots, unsupported operations rejected
- validation binds an integrity hash over (snapshot manifest hash, file
  content, original, replacement) consumed by the existing approval gate

## Preserved safety boundary
Approval gates, disposable staging, before/after manifests, created/
modified/deleted accounting, actual application exit validation and
concurrency protections are UNCHANGED from 1.0.x. A syntactically valid
patch is still not a behaviorally correct repair — behavioral claims need
the evidence pipeline (Phase 5) or human adjudication.
