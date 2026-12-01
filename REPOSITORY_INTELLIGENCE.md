# REPOSITORY_INTELLIGENCE.md (Phase 6)

## Relationship graph (`coderaven/repo/graph.py`, migration 32)
Extracted at snapshot time, incrementally (per-file content-hash keyed).
Edge kinds: call, inherit, test, route, model. Edge certainty: exact
(AST/import-resolved), inferred (single name candidate), ambiguous (several
candidates — recorded, never picked), unresolved (not in index). Python
extraction is AST-based; JS/TS and Go use bounded pattern resolution.
Honesty rule: this is a retrieval aid with certainty labels, never complete
program understanding; dynamic dispatch and reflection are unresolved.

## Local retrieval (`coderaven/repo/retrieval.py`)
Channels: FTS5 BM25 (with LIKE fallback when FTS5 is unavailable), exact
symbol lookup, dependency-graph neighbors, path relevance; combined by
Reciprocal Rank Fusion (k=60). No vector DB, embedding service or extra
model server is required.

## Budgeted context (6.3)
`build_focused_context` orders: exact affected functions → direct graph
callers → retrieval hits → manifests → tests, under an explicit token
budget; every delivered range is recorded with completeness; retrieval is
never represented as completed inspection. Exposed to reviewers via
`ContextBuilder.focused_evidence` and to the dashboard via
`POST /api/snapshots/{id}/retrieve`.

## Investigative follow-ups (6.4)
`coderaven/repo/investigate.py` — read-only allowlist (find_symbol,
find_references, read_range, search_text, find_callers, find_tests,
inspect_config, inspect_dependencies), snapshot-validated paths, request +
token budgets, auditable history; repository content is untrusted data.

## API (Phase 9)
`GET /api/snapshots/{id}/graph`, `POST /api/snapshots/{id}/retrieve`,
`POST /api/snapshots/{id}/investigate`, `GET /api/jobs/{id}/agent-contribution`,
`GET /api/snapshots/{id}/callers`.
