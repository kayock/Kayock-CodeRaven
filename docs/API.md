# REST + SSE API Reference

Base URL: `http://127.0.0.1:8420`. Interactive docs: `/api/docs`
(OpenAPI at `/api/openapi.json`). All responses JSON unless noted.
Errors return `{"detail": "<message>"}` with appropriate 4xx/5xx codes.

## System

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/health` | liveness, version, entity counts |
| GET | `/api/system/status` | platform, disk/memory, jobs, tokens |
| GET | `/api/settings` | current configuration (no secrets) |
| PUT | `/api/settings` | runtime updates (concurrency, verification) |
| GET | `/api/audit-modes` | 10 modes + 16 agent role definitions |
| GET | `/api/meta/finding-vocab` | valid severities and statuses |

## Repositories

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/repositories` | list with snapshot/audit counts |
| POST | `/api/repositories` | import `{name, source_type: local\|git\|zip, path?, url?, branch?, tag?, commit?}` |
| GET | `/api/repositories/{id}` | details |
| DELETE | `/api/repositories/{id}?delete_files=` | remove (files optional) |
| GET | `/api/repositories/{id}/snapshots` | snapshot list with file counts |
| POST | `/api/repositories/{id}/snapshots` | create snapshot (`label`, `branch`, `tag`, `commit`) |
| GET | `/api/repositories/{id}/architecture` | component graph + edges |
| GET | `/api/repositories/{id}/files?q=&language=&limit=` | indexed file list |
| GET | `/api/repositories/{id}/file?path=` | read a file from the snapshot (containment-checked) |
| GET | `/api/repositories/{id}/knowledge` | repository intelligence |
| POST | `/api/repositories/{id}/knowledge` | add standards / review instructions |

## Audits

| Method | Path | Purpose |
|---|---|---|
| POST | `/api/audits` | create + enqueue; body: `{repository_id, mode, agents?, analyzers?, objectives?, max_files?, provider?, model?, run_tests?, verification?, previous_job_id?, baseline_snapshot_id?}` |
| GET | `/api/audits?repository_id=&status=&limit=` | history with finding counts |
| GET | `/api/audits/active` | queued/running/paused/cancelling |
| GET | `/api/audits/{id}` | job detail + checkpoint summary |
| POST | `/api/audits/{id}/pause` · `/resume` · `/cancel` · `/retry` | lifecycle controls |
| GET | `/api/audits/{id}/events` | **SSE** stream (see below) |
| GET | `/api/audits/{id}/events/recent?after=&limit=` | replayed JSON events |
| GET | `/api/audits/{id}/coverage` | per-dimension state counts + definitions |
| GET | `/api/audits/{id}/coverage/matrix` | files × agents grid |
| GET | `/api/audits/{id}/agents` | agent run records (tokens, calls, status) |
| GET | `/api/audits/{id}/tests` | test-run records |
| GET | `/api/audits/{id}/summary` | engine summary, qualification, compare |

## SSE stream

`GET /api/audits/{id}/events?last_event_id=N` streams
`text/event-stream` frames:

```
id: 42
event: audit
data: {"id":42,"job_id":7,"ts":1764000000.0,"level":"warning",
       "stage":"ai_analysis","agent":"security_reviewer",
       "message":"Finding [high] ...","data":{"finding_id":12,...}}
```

Replay: events with `id > last_event_id` are replayed from the database
before live events. Keep-alive comments every 15 s. Terminal stages
(`done`, `failed`, `cancelled`, `paused`) close the stream.

## Findings & patches

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/findings?job_id=&severity=&status=&agent=&origin_type=&file=&q=&sort=` | filtered search |
| GET | `/api/findings/{id}` | full record + snapshot source excerpt |
| POST | `/api/findings/{id}/status` | human adjudication `{status, reason?}` |
| POST | `/api/findings/{id}/verify` | re-run independent verification |
| POST | `/api/findings/{id}/repair` | AI patch proposal `{provider?}` |
| GET | `/api/patches/{id}` · `/api/patches/{id}/raw` | patch record / text/x-diff |
| POST | `/api/patches/{id}/export` | write `.patch` file |
| POST | `/api/patches/{id}/apply?approve=` | apply to isolated copy (requires `approve=true`) |

## Models & analyzers

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/models/providers` | configured providers (no secrets) |
| POST | `/api/models/providers/{name}/test` | connectivity probe (latency, models) |
| GET | `/api/models/providers/{name}/models` | discovery |
| GET | `/api/models/usage` | token usage by model and by day |
| GET | `/api/analyzers` | detection with versions + install hints |
| POST | `/api/analyzers/probe` | run analyzers on a snapshot without an audit |

## GitHub

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/github/status` | token env configured? present? |
| POST | `/api/github/repo` | public metadata `{owner, repo}` |
| POST | `/api/github/pr/ingest` | ingest PR head contents as a repository |
| POST | `/api/github/preview-action` | stage a write payload (nothing sent) |
| POST | `/api/github/actions/{id}/execute?authorized=` | execute previewed action (requires `authorized=true` + token) |
| GET | `/api/github/actions` | preview/execution ledger |

## Benchmarks

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/benchmarks` | previous runs with results |
| POST | `/api/benchmarks/run` | `{kind: deterministic\|ai_inference, provider?, model?, regenerate_corpus?, holdout?}` |

## Reports

| Method | Path | Purpose |
|---|---|---|
| POST | `/api/audits/{id}/reports` | generate all six formats |
| GET | `/api/audits/{id}/reports` | list with SHA256 |
| GET | `/api/reports/{id}/download` | file download with proper media type |
