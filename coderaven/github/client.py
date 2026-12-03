"""GitHub integration (product spec §12) — read-only by default.

Read operations (repository discovery, PR ingestion, commits, diffs) work on
public repositories without any authentication. Write operations (inline
review comments, PR summaries, check-runs, SARIF upload) are two-phase:
  1. preview_action() — stores the exact payload that WOULD be sent (status=preview)
  2. execute_action() — requires an explicit authorization flag AND a token in
     the configured environment variable. Nothing is auto-created; tokens are
     never written to the database or logs.

Authentication: a fine-grained personal access token (or GitHub App
installation token) provided via the environment; see docs/GITHUB_INTEGRATION.md
for the least-privilege scopes required.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time

import httpx

from coderaven.db.database import Database

log = logging.getLogger("coderaven.github")


class GitHubError(Exception):
    pass


class GitHubClient:
    def __init__(self, db: Database, cfg_github):
        self.db = db
        self.cfg = cfg_github
        self.base = (cfg_github.api_base or "https://api.github.com").rstrip("/")

    def _token(self) -> str | None:
        env_name = getattr(self.cfg, "token_env", None)
        if not env_name:
            return None
        return os.environ.get(env_name) or None

    def _headers(self, accept: str = "application/vnd.github+json") -> dict:
        headers = {"Accept": accept, "X-GitHub-Api-Version": "2022-11-28",
                   "User-Agent": "Kayock-CodeRaven/1.0"}
        token = self._token()
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return headers

    async def _request(self, method: str, path: str, *,
                       json_body: dict | None = None,
                       accept: str = "application/vnd.github+json") -> httpx.Response:
        url = f"{self.base}{path}"
        async with httpx.AsyncClient(timeout=60.0) as client:
            resp = await client.request(method, url, headers=self._headers(accept),
                                        json=json_body)
        if resp.status_code in (401, 403):
            detail = resp.text[:300]
            raise GitHubError(f"GitHub auth/permission failed (HTTP {resp.status_code}): {detail}")
        if resp.status_code == 404:
            raise GitHubError(f"GitHub resource not found: {path}")
        resp.raise_for_status()
        return resp

    # --------------------------------------------------------------- reads
    async def get_repository(self, owner: str, repo: str) -> dict:
        resp = await self._request("GET", f"/repos/{owner}/{repo}")
        data = resp.json()
        return {"full_name": data.get("full_name"), "default_branch": data.get("default_branch"),
                "clone_url": data.get("clone_url"), "private": data.get("private"),
                "description": data.get("description"), "stars": data.get("stargazers_count"),
                "language": data.get("language"), "pushed_at": data.get("pushed_at")}

    async def list_pull_requests(self, owner: str, repo: str, state: str = "open",
                                 per_page: int = 20) -> list[dict]:
        resp = await self._request("GET", f"/repos/{owner}/{repo}/pulls?state={state}&per_page={per_page}")
        return [{"number": p["number"], "title": p["title"], "user": (p.get("user") or {}).get("login"),
                 "head_sha": p["head"]["sha"], "base_sha": p["base"]["sha"],
                 "draft": p.get("draft"), "url": p["html_url"]} for p in resp.json()]

    async def get_pull_request_files(self, owner: str, repo: str, pr_number: int,
                                     max_pages: int = 20,
                                     out_meta: dict | None = None) -> list[dict]:
        """CR-011: complete pagination — a PR with >100 changed files is fully
        enumerated; the fetch count is capped only as a runaway guard.
        1.1.12 audit: when the guard fires, the total CANNOT be established —
        ``out_meta["total_established"] = False`` discloses it (1.1.12
        evidence: a >2,000-file PR was enumerated as 2,000 with no flag and
        callers could claim false completeness)."""
        out: list[dict] = []
        page = 1
        cap_hit = False
        while page <= max_pages:
            resp = await self._request(
                "GET", f"/repos/{owner}/{repo}/pulls/{pr_number}/files"
                       f"?per_page=100&page={page}")
            batch = resp.json()
            if not isinstance(batch, list):
                raise GitHubError("unexpected GitHub response for PR files")
            out.extend(batch)
            if len(batch) < 100:
                break
            page += 1
        else:
            cap_hit = True
        if cap_hit and out_meta is not None:
            out_meta["total_established"] = False
        return [{"path": f["filename"], "status": f["status"], "additions": f.get("additions"),
                 "deletions": f.get("deletions"), "patch": f.get("patch"),
                 "previous_filename": f.get("previous_filename")} for f in out]

    async def get_pull_request_head_contents(self, owner: str, repo: str, pr_number: int,
                                             max_files: int = 500) -> dict:
        """CR-011/CR-024: fetch head contents for a PR with full pagination,
        explicit base/head identity, rename handling, and transparent failures.

        Returns {contents, head_sha, base_sha, fetched, requested, errors,
        removed, incomplete} — callers must treat incomplete ingestions as
        partial input, never a complete repository.
        """
        import urllib.parse

        _files_meta: dict = {"total_established": True}
        files = await self.get_pull_request_files(
            owner, repo, pr_number, out_meta=_files_meta)
        head = await self._request("GET", f"/repos/{owner}/{repo}/pulls/{pr_number}")
        head_sha = head.json()["head"]["sha"]
        base_sha = head.json()["base"]["sha"]
        contents: dict[str, str] = {}
        errors: list[dict] = []
        removed: list[str] = []
        # CR-157: the 1.1.11 code silently truncated at max_files and
        # reported incomplete=false — a 501-file PR ingested 500 files and
        # claimed completeness. The ingestion limit is kept but must be
        # DISCLOSED: every omitted file is recorded and incomplete=True.
        total_changed = len(files)
        if max_files and max_files > 0:
            selected = files[:max_files]
            omitted = [e["path"] for e in files[max_files:]]
        else:
            selected = files
            omitted = []
        requested = 0
        for entry in selected:
            if entry["status"] == "removed":
                removed.append(entry["path"])
                continue
            requested += 1
            try:
                encoded = urllib.parse.quote(entry["path"], safe="/")
                resp = await self._request(
                    "GET", f"/repos/{owner}/{repo}/contents/{encoded}?ref={head_sha}",
                    accept="application/vnd.github.raw")
                contents[entry["path"]] = resp.text
            except (GitHubError, httpx.HTTPError) as exc:
                # CR-011: failures are NEVER silently dropped
                log.warning("could not fetch %s@%s: %s", entry["path"], head_sha, exc)
                errors.append({"path": entry["path"], "error": str(exc)[:300]})
        # CR-157: completeness accounting includes the ingestion cap. If
        # pagination could not establish the total (API truncation), the
        # caller must also treat that as incomplete — get_pull_request_files
        # pages until exhaustion, so a short page ends the loop and
        # changed_total is authoritative; if GitHub ever paginates beyond
        # what we could read, omitted is non-empty and incomplete is True.
        incomplete = (bool(errors) or bool(omitted)
                      or requested > len(contents)
                      or not _files_meta.get("total_established", True))
        return {
            "contents": contents, "head_sha": head_sha, "base_sha": base_sha,
            "fetched": len(contents), "requested": requested, "errors": errors,
            "removed": removed, "changed_total": total_changed,
            "omitted": omitted, "incomplete": incomplete,
            "limitations": ([f"ingestion limit {max_files}: "
                             f"{len(omitted)} changed file(s) NOT ingested "
                             f"(listed in 'omitted')"] if omitted else [])
            + (["pagination runaway guard reached: the total number of "
                "changed files cannot be established — treat this ingest "
                "as incomplete"] if not _files_meta.get(
                    "total_established", True) else []),
        }

    async def get_commit(self, owner: str, repo: str, sha: str) -> dict:
        resp = await self._request("GET", f"/repos/{owner}/{repo}/commits/{sha}")
        data = resp.json()
        return {"sha": data.get("sha"), "message": (data.get("commit") or {}).get("message"),
                "author": ((data.get("commit") or {}).get("author") or {}).get("name"),
                "files": [{"path": f["filename"], "status": f["status"]}
                          for f in data.get("files", [])]}

    async def get_diff(self, owner: str, repo: str, base: str, head: str) -> str:
        resp = await self._request("GET", f"/repos/{owner}/{repo}/compare/{base}...{head}",
                                   accept="application/vnd.github.diff")
        return resp.text

    # ------------------------------------------------------- write actions
    async def preview_action(self, job_id: int | None, kind: str, target: str,
                             payload: dict) -> int:
        """Record the exact external action that would be performed. Nothing is
        sent. CR-010: the payload hash is stored at preview time and verified
        at execution — a mutated or substituted payload is rejected."""
        import hashlib

        payload_json = json.dumps(payload, sort_keys=True, default=str)
        return self.db.insert("github_actions", {
            "job_id": job_id, "kind": kind, "target": target,
            "payload_json": payload_json,
            "payload_hash": hashlib.sha256(payload_json.encode()).hexdigest(),
            "status": "preview", "created_at": time.time(),
        })

    def recover_interrupted_actions(self) -> None:
        """Reconcile abandoned claims while application startup owns the scheduler."""
        self.db.execute(
            "UPDATE github_actions SET status='uncertain', outcome_certainty='unknown_outcome', "
            "result_json=? WHERE status='executing'",
            ("Process interrupted after claim. Verify remote state before another action.",),
        )

    async def execute_action(self, action_id: int, authorized: bool) -> dict:
        """Execute a previewed action — CR-010 hardening.

        - Atomic state transition: execution is claimed with a conditional
          UPDATE (preview → executing); replays and concurrent calls lose the
          race and are rejected without ever sending a second request.
        - Authorization binding: the explicit authorized flag AND configured
          write consent AND a present token are all required; declined/failed
          actions cannot be resurrected (a fresh preview is required).
        - Payload integrity: the stored payload hash is re-verified before
          anything is transmitted.
        """
        import hashlib

        if self.cfg.require_explicit_write_consent and not authorized:
            row0 = self.db.query_one("SELECT status FROM github_actions WHERE id = ?", (action_id,))
            if row0 and row0["status"] == "preview":
                self.db.execute_rowcount(
                    "UPDATE github_actions SET status = 'declined' "
                    "WHERE id = ? AND status = 'preview'", (action_id,))
            return {"executed": False, "status": "declined",
                    "reason": "explicit authorization flag not set; payload NOT sent"}
        # atomic claim: only a row still in 'preview' may transition (CR-010).
        # The claim happens BEFORE runtime preconditions so a failed attempt
        # consumes the preview — replay is impossible even after an error.
        # CR-156: the claim MUST test the AFFECTED-ROW COUNT of the
        # conditional update. db.execute() returns the last inserted row id,
        # which is always non-zero here — the 1.1.11 code therefore never
        # detected a lost race and the same authorized action could be
        # submitted twice (reproduced: two HTTP submissions).
        claimed = self.db.execute_rowcount(
            "UPDATE github_actions AS candidate SET status = 'executing' "
            "WHERE id = ? AND status = 'preview' AND NOT EXISTS ("
            "SELECT 1 FROM github_actions AS prior "
            "WHERE prior.id != candidate.id AND prior.target = candidate.target "
            "AND prior.kind = candidate.kind AND prior.payload_json = candidate.payload_json "
            "AND prior.status IN ('executing', 'uncertain'))", (action_id,))
        row = self.db.query_one("SELECT * FROM github_actions WHERE id = ?", (action_id,))
        if not row:
            raise GitHubError("action not found")
        if claimed == 0:
            raise GitHubError(
                f"action {action_id} is not executable (status={row['status']}); "
                "replay and concurrent duplicate execution are blocked")
        payload_json = row["payload_json"]
        expected_hash = row["payload_hash"]
        if expected_hash and hashlib.sha256(payload_json.encode()).hexdigest() != expected_hash:
            self.db.execute(
                "UPDATE github_actions SET status = 'failed', result_json = ? "
                "WHERE id = ? AND status = 'executing'",
                ("payload integrity check failed", action_id))
            raise GitHubError("payload integrity check failed — stored payload mutated")
        if not self._token():
            self.db.execute(
                "UPDATE github_actions SET status = 'failed', result_json = ? "
                "WHERE id = ? AND status = 'executing'",
                ("no token configured", action_id))
            raise GitHubError("no GitHub token configured (set the configured token_env variable)")
        payload = json.loads(payload_json)
        try:
            if row["kind"] == "review_comment":
                resp = await self._request(
                    "POST", f"/repos/{row['target']}/pulls/{payload['pull_number']}/comments",
                    json_body={"body": payload["body"], "commit_id": payload["commit_id"],
                               "path": payload["path"], "line": payload.get("line"),
                               "side": "RIGHT"})
            elif row["kind"] == "pr_summary":
                resp = await self._request(
                    "POST", f"/repos/{row['target']}/issues/{payload['pull_number']}/comments",
                    json_body={"body": payload["body"]})
            elif row["kind"] == "check_run":
                resp = await self._request(
                    "POST", f"/repos/{row['target']}/check-runs",
                    json_body=payload["check"])
            else:
                raise GitHubError(f"unsupported action kind: {row['kind']}")
        except asyncio.CancelledError:
            self.db.execute(
                "UPDATE github_actions SET status='uncertain', outcome_certainty='unknown_outcome', "
                "result_json=? WHERE id=? AND status='executing'",
                ("Request cancelled in flight. Verify remote state before another action.", action_id),
            )
            raise
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            # CR-175: failure BEFORE transmission — the connection never
            # carried the request, so the external write was definitely
            # NOT applied. A fresh preview is still required (the claim
            # was consumed), but the outcome is provable.
            self.db.execute(
                "UPDATE github_actions SET status = 'failed', outcome_certainty = 'definitely_not_applied', "
                "result_json = ? WHERE id = ? AND status = 'executing'",
                (f"transmission never started: {exc}"[:500], action_id))
            raise GitHubError(
                "action NOT applied: the connection failed before the "
                "request was transmitted (nothing reached the server).") from exc
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            # CR-175: mid-flight transport failure (read/write/protocol/
            # response timeout). The request MAY have reached the server
            # and been applied — an ambiguous outcome must never be
            # recorded as a clean failure (operators could retry and
            # double-post) and never as a success. Automatic replay is
            # impossible (the preview claim was consumed); the disclosed
            # guidance is to VERIFY the external state first.
            self.db.execute(
                "UPDATE github_actions SET status = 'uncertain', outcome_certainty = 'unknown_outcome', "
                "result_json = ? WHERE id = ? AND status = 'executing'",
                (f"request outcome unknown after transmission: {exc}; the action "
                 "MAY have been applied — verify on GitHub before any retry"[:500],
                 action_id))
            raise GitHubError(
                "action outcome UNCERTAIN: the connection failed after "
                "transmission; the external write MAY have been applied. "
                "Check GitHub before retrying — do not resubmit blindly."
                ) from exc
        except GitHubError as exc:
            # CR-175: definitive server REJECTION (auth/permission/404/
            # raised 4xx semantics) — the server processed the request and
            # refused it; nothing was applied.
            self.db.execute(
                "UPDATE github_actions SET status = 'failed', outcome_certainty = 'definitely_not_applied', "
                "result_json = ? WHERE id = ? AND status = 'executing'", (str(exc)[:500], action_id))
            raise
        except httpx.HTTPError as exc:
            # CR-175: residual httpx failure with unknown transmission
            # state — treated as ambiguous like the mid-flight group.
            self.db.execute(
                "UPDATE github_actions SET status = 'uncertain', outcome_certainty = 'unknown_outcome', "
                "result_json = ? WHERE id = ? AND status = 'executing'",
                (f"request outcome unknown: {exc}; the action MAY have been "
                 "applied — verify on GitHub before any retry"[:500], action_id))
            raise GitHubError(
                "action outcome UNCERTAIN: transport failure with unknown "
                "transmission state. Check GitHub before retrying.") from exc
        self.db.execute(
            "UPDATE github_actions SET status = 'executed', executed_at = ?, "
            "result_json = ? WHERE id = ? AND status = 'executing'",
            (time.time(), json.dumps({"status_code": resp.status_code}), action_id))
        return {"executed": True, "status": "executed", "http_status": resp.status_code}
