# Snapshot Manifest Qualification — 1.1.14

Scope: CR-179 (one authoritative manifest, manifest-driven materialization), CR-180 (canonical manifest identity enforcement), CR-181 (large-binary hashing policy).

## Method

The independent reproduction harness (11 scenario checks, raw JSONL in `download/independent_checks_1114_final.jsonl`) was executed against the ORIGINAL 1.1.13 source (all seven snapshot scenarios failed there) and again against the corrected source. Every check inspects the actual database rows, the stored manifest hash, the recomputed manifest hash, the materialized filesystem and the integrity verdicts — never just a function's return value.

## Results (corrected implementation)

| Scenario | Initial integrity | Tamper result |
|---|---|---|
| Repository with retained .git metadata | OK | — |
| node_modules dependency directory | OK | — |
| Oversized source file | OK | — |
| Indexing file limit exceeded | OK (no unregistered content published) | — |
| Paired file+index-row deletion | — | REFUSED: manifest identity mismatch |
| Row-hash rewrite with manifest unchanged | — | REFUSED: manifest identity mismatch |
| Large-binary same-size swap | OK at creation | REFUSED: content mismatch (asset.bin) |

## Assertions established

- Materialized tree == manifest's permitted entries exactly (bidirectional staged verification aborts publication on any extra/missing content).
- The stored manifest hash equals the canonical recomputation for every honest snapshot; tampering with rows, files or both is refused WITHOUT modifying historical evidence.
- No newly created snapshot can contain a registered-but-unverifiable entry (oversized binaries excluded, hash failures excluded, empty binaries hash-bound).
- Exclusion and completeness disclosures are preserved (status=too_large / unhashable, CR-171 appearance checks, historical limitation disclosure for pre-CR-172 snapshots).
- The integrity checker was not weakened: all CR-170/171/172 semantics survive (existing repair suites pass, including shuffled-order runs).

## Adversarial boundary (recorded, disclosed)

A total rewrite of filesystem + index + stored manifest hash makes the snapshot a DIFFERENT content identity; the recorded boundary test demonstrates the state can no longer silently pass as the ORIGINAL evidence set and documents that external-ledger comparison would be required beyond this scope (disclosed limitation, not hidden).
