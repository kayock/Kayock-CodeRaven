"""Repository routes: import, snapshots, explorer, architecture, knowledge."""
from __future__ import annotations

import shutil
from pathlib import Path

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from coderaven.api.context import get_context

router = APIRouter(prefix="/api/repositories", tags=["repositories"])


class ImportRequest(BaseModel):
    name: str
    source_type: str                    # local | git | zip
    path: str | None = None          # local dir or zip file
    url: str | None = None           # git URL
    branch: str | None = None
    tag: str | None = None
    commit: str | None = None
    default_branch: str | None = None
    notes: str | None = None


@router.get("")
def list_repositories():
    ctx = get_context()
    rows = ctx.db.query(
        "SELECT r.*, (SELECT COUNT(*) FROM snapshots s WHERE s.repo_id = r.id) AS snapshot_count, "
        "(SELECT COUNT(*) FROM jobs j WHERE j.repo_id = r.id) AS audit_count "
        "FROM repositories r ORDER BY r.id DESC")
    return [{"id": r["id"], "name": r["name"], "source_type": r["source_type"],
             "source_url": r["source_url"], "local_path": r["local_path"],
             "default_branch": r["default_branch"], "notes": r["notes"],
             "snapshot_count": r["snapshot_count"], "audit_count": r["audit_count"],
             "created_at": r["created_at"]} for r in rows]


@router.post("")
def import_repository(req: ImportRequest):
    ctx = get_context()
    from coderaven.repo import ingest

    if not req.name or "/" in req.name or "\\" in req.name or req.name in (".", ".."):
        raise HTTPException(400, "invalid repository name")
    dest = Path(ctx.config.repos_dir)
    try:
        if req.source_type == "local":
            local_path = ingest.ingest_local(req.path, dest, req.name)
            source_url = None
        elif req.source_type == "git":
            local_path = ingest.ingest_git(req.url, dest, req.name, branch=req.branch,
                                           tag=req.tag, commit=req.commit)
            source_url = req.url
        elif req.source_type == "zip":
            local_path = ingest.ingest_local(req.path, dest, req.name)
            source_url = req.path
        else:
            raise HTTPException(400, f"unsupported source_type: {req.source_type}")
    except (ingest.IngestError, Exception) as exc:
        raise HTTPException(400, f"import failed: {exc}") from None
    import time as _time

    rid, snap_id = ctx.snapshots.publish_import({
        "name": req.name, "source_type": req.source_type, "source_url": source_url,
        "local_path": str(local_path), "default_branch": req.default_branch,
        "notes": req.notes, "created_at": _time.time(), "updated_at": _time.time(),
    }, label="initial")
    return {"repository_id": rid, "snapshot_id": snap_id, "local_path": str(local_path)}


@router.delete("/{repo_id}")
def delete_repository(repo_id: int, delete_files: bool = False):
    ctx = get_context()
    repo = ctx.db.query_one("SELECT * FROM repositories WHERE id = ?", (repo_id,))
    if not repo:
        raise HTTPException(404, "repository not found")
    # CR-165: refuse deletion while relevant jobs are active — deletion is
    # a destructive act against records live work depends on
    active = ctx.db.query_one(
        "SELECT COUNT(*) AS n FROM jobs WHERE repo_id = ? AND status IN "
        "('queued', 'running', 'paused', 'cancelling')", (repo_id,))["n"]
    if active:
        raise HTTPException(
            409,
            f"repository has {active} active job(s) — pause or cancel them "
            "before deletion")
    # 1.1.11 audit: the bare repository DELETE violated FK constraints
    # (snapshots references repositories, no CASCADE) and failed 500 for
    # every imported repo. Ordered child cleanup inside one transaction;
    # history rows that must survive (reports) keep their job rows.
    with ctx.db.transaction():
        # dynamic child cleanup: every table carrying job_id or snapshot_id
        # is cleared for this repository's rows (schema evolution safe)
        tables = ctx.db.query(
            "SELECT name FROM sqlite_master WHERE type = 'table'")
        # Table names come from sqlite_master. Reject anything that is not
        # a bare identifier before it is interpolated; values stay bound.
        names = [t["name"] for t in tables or []
                 if t["name"] and t["name"].replace("_", "a").isalnum()
                 and not t["name"][0].isdigit()]
        job_ids = [r["id"] for r in ctx.db.query(
            "SELECT id FROM jobs WHERE repo_id = ?", (repo_id,))]
        snap_ids = [r["id"] for r in ctx.db.query(
            "SELECT id FROM snapshots WHERE repo_id = ?", (repo_id,))]
        # CR-165: FK ordering — jobs REFERENCE snapshots, so jobs (and their
        # children) MUST be deleted BEFORE snapshot-scoped rows. The 1.1.11
        # ordering deleted snapshots first and failed with FOREIGN KEY
        # constraint failed for every repository with audit history.
        # CR-176: the FK graph has a THIRD reference class — tables whose
        # rows reference FINDINGS without carrying job_id/snapshot_id
        # (repairs, and any future finding-scoped history). The 1.1.12
        # cleanup missed those, the findings DELETE then violated the FK
        # (reproduced: repository with a finding-linked repair record
        # failed deletion with FOREIGN KEY constraint failed and left the
        # repair orphaned). Finding-referencing rows are removed BEFORE
        # the findings themselves, inside the same transaction.
        counts = {"jobs": len(job_ids), "snapshots": len(snap_ids)}
        finding_ids = [r["id"] for r in ctx.db.query(
            "SELECT id FROM findings WHERE job_id IN "
            "(SELECT id FROM jobs WHERE repo_id = ?)", (repo_id,))]
        if finding_ids:
            fmarks = ",".join("?" for _ in finding_ids)
            for t in names:
                if t == "findings":
                    continue  # findings removed with their jobs below
                cols = {c["name"] for c in ctx.db.query(
                    f"PRAGMA table_info({t})")}
                if "finding_id" in cols and "job_id" not in cols:
                    cur = ctx.db.execute_rowcount(
                        f"DELETE FROM {t} WHERE finding_id IN ({fmarks})",  # nosec B608 - t is a checked sqlite_master identifier; values are bound
                        finding_ids)
                    if cur:
                        counts[t] = counts.get(t, 0) + cur
        for t in names:
            if t in ("repositories", "snapshots", "jobs", "files"):
                continue  # parents deleted explicitly below
            cols = {c["name"] for c in ctx.db.query(
                f"PRAGMA table_info({t})")}
            # each table is processed ONCE (a row never belongs to two
            # scopes here) and counts ACCUMULATE — the 1.1.12 first cut
            # let the snapshot_id branch overwrite the job_id count with 0
            if "job_id" in cols and job_ids:
                marks = ",".join("?" for _ in job_ids)
                cur = ctx.db.execute_rowcount(
                    f"DELETE FROM {t} WHERE job_id IN ({marks})", job_ids)  # nosec B608 - t is a checked sqlite_master identifier; values are bound
                counts[t] = counts.get(t, 0) + cur
                continue
            if "snapshot_id" in cols and snap_ids:
                marks = ",".join("?" for _ in snap_ids)
                cur = ctx.db.execute_rowcount(
                    f"DELETE FROM {t} WHERE snapshot_id IN ({marks})", snap_ids)  # nosec B608 - t is a checked sqlite_master identifier; values are bound
                counts[t] = counts.get(t, 0) + cur
        files_removed = 0
        for sid in snap_ids:
            files_removed += ctx.db.execute_rowcount(
                "DELETE FROM files WHERE snapshot_id = ?", (sid,))
        counts["files"] = files_removed
        ctx.db.execute("DELETE FROM jobs WHERE repo_id = ?", (repo_id,))
        ctx.db.execute("DELETE FROM snapshots WHERE repo_id = ?", (repo_id,))
        for t in names:
            if t in ("repositories", "snapshots", "jobs"):
                continue
            cols = {c["name"] for c in ctx.db.query(
                f"PRAGMA table_info({t})")}
            if "repo_id" in cols and "job_id" not in cols \
                    and "snapshot_id" not in cols:
                ctx.db.execute(f"DELETE FROM {t} WHERE repo_id = ?", (repo_id,))  # nosec B608 - t is a checked sqlite_master identifier; the repo id is bound
        ctx.db.execute("DELETE FROM repositories WHERE id = ?", (repo_id,))
        _delete_counts = counts
    if delete_files:
        shutil.rmtree(repo["local_path"], ignore_errors=True)
    # CR-165: the operator gets explicit confirmation of what was removed
    return {"deleted": repo_id, "files_deleted": delete_files,
            "removed": _delete_counts}


@router.get("/{repo_id}")
def get_repository(repo_id: int):
    ctx = get_context()
    repo = ctx.db.query_one("SELECT * FROM repositories WHERE id = ?", (repo_id,))
    if not repo:
        raise HTTPException(404, "repository not found")
    return dict(repo)


@router.get("/{repo_id}/snapshots")
def list_snapshots(repo_id: int):
    ctx = get_context()
    rows = ctx.db.query(
        "SELECT s.*, (SELECT COUNT(*) FROM files f WHERE f.snapshot_id = s.id) AS file_count "
        "FROM snapshots s WHERE s.repo_id = ? ORDER BY s.id DESC", (repo_id,))
    return [dict(r) for r in rows]


@router.post("/{repo_id}/snapshots")
def create_snapshot(repo_id: int, label: str | None = None,
                    branch: str | None = None, tag: str | None = None,
                    commit: str | None = None):
    ctx = get_context()
    try:
        snap_id = ctx.snapshots.create(repo_id, label=label, branch=branch, tag=tag, commit=commit)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(400, f"snapshot failed: {exc}") from exc
    return {"snapshot_id": snap_id}


@router.get("/{repo_id}/architecture")
def architecture(repo_id: int, snapshot_id: int | None = None):
    ctx = get_context()
    if snapshot_id is None:
        row = ctx.db.query_one(
            "SELECT id FROM snapshots WHERE repo_id = ? ORDER BY id DESC LIMIT 1", (repo_id,))
        if not row:
            raise HTTPException(404, "no snapshots for this repository")
        snapshot_id = row["id"]
    return ctx.snapshots.architecture(snapshot_id)


@router.get("/{repo_id}/files")
def list_files(repo_id: int, snapshot_id: int | None = None, q: str | None = None,
               language: str | None = None, limit: int = 500):
    ctx = get_context()
    if snapshot_id is None:
        row = ctx.db.query_one(
            "SELECT id FROM snapshots WHERE repo_id = ? ORDER BY id DESC LIMIT 1", (repo_id,))
        if not row:
            raise HTTPException(404, "no snapshots for this repository")
        snapshot_id = row["id"]
    clauses, params = ["snapshot_id = ?"], [snapshot_id]
    if q:
        clauses.append("path LIKE ?")
        params.append(f"%{q}%")
    if language:
        clauses.append("language = ?")
        params.append(language)
    rows = ctx.db.query(
        # security-audit justification: only internal identifiers interpolated; user values always bound via '?' params
        f"SELECT path, size, language, excluded, binary, status FROM files WHERE {' AND '.join(clauses)} "  # nosec
        "ORDER BY path LIMIT ?", [*params, limit])
    return {"snapshot_id": snapshot_id, "files": [dict(r) for r in rows]}


@router.get("/{repo_id}/file")
def read_file(repo_id: int, path: str, snapshot_id: int | None = None):
    """Read a file from a snapshot with containment validation (read-only)."""
    ctx = get_context()
    if snapshot_id is None:
        row = ctx.db.query_one(
            "SELECT id FROM snapshots WHERE repo_id = ? ORDER BY id DESC LIMIT 1", (repo_id,))
        if not row:
            raise HTTPException(404, "no snapshots")
        snapshot_id = row["id"]
    try:
        content = ctx.snapshots.file_content(snapshot_id, path, max_bytes=300_000)
        symbols = ctx.snapshots.symbols_for_file(snapshot_id, path)
    except FileNotFoundError:
        raise HTTPException(404, f"file not in snapshot: {path}") from None
    except Exception as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"path": path, "snapshot_id": snapshot_id, "content": content, "symbols": symbols}


@router.get("/{repo_id}/knowledge")
def knowledge(repo_id: int, include_invalid: bool = False):
    ctx = get_context()
    clause = "" if include_invalid else " AND invalidated_at IS NULL"
    rows = ctx.db.query(
        f"SELECT * FROM knowledge WHERE repo_id = ?{clause} ORDER BY id DESC LIMIT 200", (repo_id,))  # nosec S608 - only internal identifiers interpolated; user values always bound via '?' params
    return [dict(r) for r in rows]


class KnowledgeRequest(BaseModel):
    kind: str              # standards | review_instructions
    content: str


@router.post("/{repo_id}/knowledge")
def add_knowledge(repo_id: int, req: KnowledgeRequest):
    """User-defined coding standards / review instructions, injected into agent context."""
    ctx = get_context()
    if req.kind not in ("standards", "review_instructions", "pattern", "accepted_risk"):
        raise HTTPException(400, "kind must be standards|review_instructions|pattern|accepted_risk")
    import time as _time

    snapshot = ctx.db.query_one(
        "SELECT manifest_hash FROM snapshots WHERE repo_id = ? ORDER BY id DESC LIMIT 1", (repo_id,))
    kid = ctx.db.insert("knowledge", {
        "repo_id": repo_id, "kind": req.kind, "subject": "user-defined",
        "content": req.content[:4000],
        "snapshot_hash": snapshot["manifest_hash"] if snapshot else None,
        "created_at": _time.time(),
    })
    return {"id": kid}
