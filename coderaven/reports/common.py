"""Report data assembly shared by every export format."""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import time
from contextlib import ExitStack, contextmanager
from shutil import rmtree
from tempfile import mkdtemp
from uuid import uuid4
from pathlib import Path

from coderaven.core.file_lock import file_lease

SEVERITY_ORDER = ["critical", "high", "medium", "low", "info"]


def assemble_report(db, job_id: int) -> dict | None:
    job = db.query_one("SELECT * FROM jobs WHERE id = ?", (job_id,))
    if not job:
        return None
    job = dict(job)
    repo = dict(db.query_one("SELECT * FROM repositories WHERE id = ?", (job["repo_id"],)) or {})
    snapshot = dict(db.query_one("SELECT * FROM snapshots WHERE id = ?", (job["snapshot_id"],)) or {}) \
        if job["snapshot_id"] else {}
    findings = [dict(r) for r in db.query(
        "SELECT * FROM findings WHERE job_id = ? ORDER BY "
        "CASE severity WHEN 'critical' THEN 0 WHEN 'high' THEN 1 WHEN 'medium' THEN 2 "
        "WHEN 'low' THEN 3 ELSE 4 END, id", (job_id,))]
    for fnd in findings:
        if fnd.get("verification_json"):
            try:
                fnd["verification"] = json.loads(fnd["verification_json"])
            except ValueError:
                fnd["verification"] = None
    agent_runs = [dict(r) for r in db.query(
        "SELECT * FROM agent_runs WHERE job_id = ? ORDER BY id", (job_id,))]
    test_runs = [dict(r) for r in db.query(
        "SELECT * FROM test_runs WHERE job_id = ? ORDER BY id", (job_id,))]
    qualification = db.query_one(
        "SELECT * FROM qualifications WHERE job_id = ? ORDER BY id DESC LIMIT 1", (job_id,))
    qual = dict(qualification) if qualification else None
    if qual and qual.get("checks_json"):
        qual["checks"] = json.loads(qual["checks_json"])
    checkpoint = json.loads(job.get("checkpoint_json") or "{}") if isinstance(job, dict) else {}
    stage_data = checkpoint.get("stage_data", {})
    analyzer_results = stage_data.get("static_analysis", {}).get("results", [])
    coverage = stage_data.get("coverage_finalize") or {}
    summary = stage_data.get("summarize") or {}
    compare = stage_data.get("compare") or {}

    by_severity = {s: 0 for s in SEVERITY_ORDER}
    by_status = {}
    for fnd in findings:
        by_severity[(fnd.get("severity") or "info").lower()] = \
            by_severity.get((fnd.get("severity") or "info").lower(), 0) + 1
        by_status[fnd["status"]] = by_status.get(fnd["status"], 0) + 1

    ai_cov = coverage.get("ai", {})
    examined = ai_cov.get("fully_examined", 0) + ai_cov.get("partially_examined", 0)
    total_files = coverage.get("total_files", 0)

    return {
        "job": job, "repo": repo, "snapshot": snapshot,
        "findings": findings,
        "by_severity": by_severity, "by_status": by_status,
        "agent_runs": agent_runs, "test_runs": test_runs,
        "qualification": qual, "analyzer_results": analyzer_results,
        "coverage": coverage, "summary": summary, "compare": compare,
        "coverage_pct": round(100 * examined / total_files, 1) if total_files else 0.0,
        "mode": (stage_data.get("prepare") or {}).get("mode_name", job["mode"]),
        "mode_description": (stage_data.get("prepare") or {}).get("mode_description", ""),
        "targets": (stage_data.get("prepare") or {}).get("targets", []),
        "job_cfg": (stage_data.get("prepare") or {}).get("job_cfg", {}),
    }


@contextmanager
def _report_scratch(db, out_dir):
    with ExitStack() as lease:
        with db.transaction():
            scratch = Path(mkdtemp(prefix=".report-", dir=out_dir))
            lease.enter_context(file_lease(scratch / ".lease"))
        try:
            yield scratch
        finally:
            with db.transaction():
                lease.close()
                rmtree(scratch)


def recover_report_files(db, out_dir: Path) -> int:
    """Remove unpublished managed artifacts while excluding active writers."""
    removed = 0
    with db.transaction():
        registered = {Path(row["path"]).resolve() for row in db.query("SELECT path FROM reports")}
        for scratch in out_dir.glob(".report-*"):
            if (not re.fullmatch(r"\.report-[a-z0-9_]{8}", scratch.name)
                    or not scratch.is_dir() or scratch.is_symlink()
                    or any(path.is_relative_to(scratch.resolve()) for path in registered)):
                continue
            with file_lease(scratch / ".lease", blocking=False) as idle:
                pass
            if idle:
                rmtree(scratch)
        for path in out_dir.glob("audit-report.*"):
            if (re.fullmatch(r"audit-report\.[0-9a-f]{32}\.(?:md|html|json|csv|sarif|pdf)", path.name)
                    and path.is_file() and path.resolve() not in registered):
                path.unlink()
                removed += 1
    return removed


def write_report_files(db, job_id: int, report_dir: str) -> list[dict]:
    """Generate every supported format for one audit; returns metadata rows."""
    from coderaven.reports.builders import (
        export_csv,
        export_html,
        export_json,
        export_markdown,
        export_sarif,
    )
    from coderaven.reports.pdf_report import export_pdf

    data = assemble_report(db, job_id)
    if not data:
        raise ValueError(f"job {job_id} not found")
    out_dir = Path(report_dir) / f"audit-{job_id}"
    out_dir.mkdir(parents=True, exist_ok=True)
    recover_report_files(db, out_dir)
    made = []
    for name, fn in (
        ("markdown", export_markdown), ("html", export_html), ("json", export_json),
        ("csv", export_csv), ("sarif", export_sarif), ("pdf", export_pdf),
    ):
        fmt = name if name != "markdown" else "md"
        # A unique final name never replaces an earlier export. The writer
        # only sees a private temporary pathname on the same filesystem.
        final = out_dir / f"audit-report.{uuid4().hex}.{fmt}"
        published = False
        try:
            with _report_scratch(db, out_dir) as scratch:
                pending = scratch / final.name
                fn(data, pending)
                with pending.open("rb") as stream:
                    sha = hashlib.file_digest(stream, "sha256").hexdigest()
                    os.fsync(stream.fileno())
                with db.transaction():
                    os.replace(pending, final)
                    published = True
                    rid = db.insert("reports", {"job_id": job_id, "format": name, "path": str(final),
                                                "sha256": sha, "created_at": time.time()})
            made.append({"id": rid, "format": name, "path": str(final)})
        except Exception as exc:
            if published:
                final.unlink(missing_ok=True)
            logging.getLogger("coderaven.reports").exception(
                "report export %s failed for job %s", name, job_id)
            made.append({"format": name, "path": None, "error": f"{type(exc).__name__}: {exc}"})
    return made
