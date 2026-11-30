# GitHub Integration

CodeRaven integrates with GitHub read-first. This document describes
authentication, least-privilege scopes, the consent model for writes, and
CI (GitHub Actions) usage.

## 1. What works without any authentication

- Repository metadata lookup (`GET /repos/{owner}/{repo}`)
- Pull request listing, changed-file inspection, head-contents ingestion
- Commit inspection and diffs between refs

Public repositories require no token at all. CodeRaven's PR ingestion
creates a managed local repository from the PR head contents, which can
then be audited like any other import — useful for reviewing PRs before
approval.

## 2. Authentication (optional, user-provided)

Set the config value:

```yaml
github:
  token_env: GITHUB_TOKEN          # NAME of the env var, never the token
  require_explicit_write_consent: true
```

Then export the variable in your shell before starting CodeRaven:

```bash
export GITHUB_TOKEN=github_pat_xxxx   # your secret; CodeRaven only reads it
```

CodeRaven **never** creates tokens, never stores them (DB, logs, reports
all redact), and never transmits them anywhere except `api.github.com`.

### Least-privilege token guidance

| Capability | Recommended token type | Minimal scope |
|---|---|---|
| Public repo reading | none needed | — |
| Private repo reading | fine-grained PAT | `Contents: read-only` on selected repos |
| Inline review comments / PR summaries | fine-grained PAT | `Pull requests: read & write` on selected repos |
| Check-run reporting | GitHub App | `checks: write` on the repo, contents read |

### GitHub App option

For organization use, create a GitHub App with:
- Repository permissions: Contents (read), Pull requests (read/write),
  Checks (read/write) — nothing else.
- Generate installation access tokens yourself (e.g. with `gh` CLI or a
  small helper) and expose only the short-lived installation token through
  the environment variable. CodeRaven accepts any bearer token; keeping
  token minting outside CodeRaven preserves the least-privilege boundary
  and avoids storing long-lived secrets.

## 3. Write actions and consent

Every write (inline review comment, PR summary comment, check-run) is
**two-phase**:

1. **Preview.** `POST /api/github/preview-action` stores the exact payload
   that would be sent, with status `preview`. Nothing touches GitHub.
2. **Execute.** `POST /api/github/actions/{id}/execute?authorized=true`
   requires an explicit `authorized=true` flag AND `require_explicit_write_consent`
   in config (default true) AND a token. Without the flag the action is
   recorded as `declined` and nothing is sent.

The dashboard's GitHub view lists every preview/execution with its status,
and the API reference documents the payloads. CodeRaven never creates
branches, commits, pushes, or merges — those operations are intentionally
not implemented.

## 4. CI usage (GitHub Actions)

Example workflow that audits a pull request head with CodeRaven and posts
the SARIF results as a check (the check-run action is previewed by the
operator before execution, or executed by a separate authorized step):

```yaml
name: coderaven-audit
on: pull_request
jobs:
  audit:
    runs-on: [self-hosted, linux]   # needs access to your model endpoint
    steps:
      - uses: actions/checkout@v4
      - run: pip install -e /opt/Kayock-CodeRaven
      - name: Ingest + audit the PR
        env:
          GITHUB_TOKEN: ${{ secrets.GITHUB_TOKEN }}
        run: |
          python - <<'PY'
          import asyncio, json
          from coderaven.api.context import build_context
          ctx = build_context()
          # 1) ingest PR head contents
          # 2) POST /api/audits {mode: quick_review, ...}
          # 3) export SARIF via /api/audits/{id}/reports
          PY
      - name: Upload SARIF artifact
        uses: actions/upload-artifact@v4
        with:
          name: coderaven-sarif
          path: data/reports/**/audit-report.sarif
```

SARIF 2.1.0 output is compatible with GitHub's code-scanning upload
(`github/codeql-action/upload-sarif`) when you choose to publish results
through that route instead of the check-run API — the `properties.status`
field distinguishes verified vs suspected findings.

## 5. Rate limits and etiquette

Unauthenticated requests share GitHub's 60 req/hour per IP limit; PR
ingestion batches contents fetching and stops after 200 files. With a
token, 5000 req/hour apply. Long audits should target snapshots, not
repeated API fetches.
