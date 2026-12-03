"""Audit engine end-to-end, coverage tracking, verification gating, dedup."""
import json
import time

from coderaven.coverage.tracker import CoverageTracker
from tests.conftest import run_job_sync


def _make_job(ctx, sample_repo, mode="quick_review", **cfg_over):
    return ctx.db.insert("jobs", {
        "repo_id": sample_repo["repo_id"], "snapshot_id": sample_repo["snapshot_id"],
        "mode": mode, "status": "queued",
        "config_json": json.dumps(cfg_over or {"analyzers": ["ruff", "bandit", "debug-statements"]}),
        "checkpoint_json": "{}", "created_at": time.time()})


def test_full_audit_static_only(ctx, sample_repo):
    job_id = _make_job(ctx, sample_repo)
    job = run_job_sync(ctx, job_id)
    assert job["status"] == "completed"
    assert job["progress"] == 1.0
    checkpoint = json.loads(job["checkpoint_json"])
    stages = checkpoint["completed_stages"]
    assert all(s in stages for s in ("prepare", "static_analysis", "ai_analysis",
                                     "verification", "dedup", "coverage_finalize", "summarize"))
    summary = checkpoint["stage_data"]["summarize"]
    assert summary["total_findings"] >= 3, "sample repo has known defects"
    assert summary["by_severity"]["high"] >= 1
    # no provider configured => AI skipped honestly, verifier marked unavailable
    assert summary["verifier_available"] is False
    findings = ctx.db.query("SELECT * FROM findings WHERE job_id = ?", (job_id,))
    assert any("shell=True" in f["title"] or "B602" in f["title"] for f in findings)
    # high severity without verification => requires_human_review (never silently verified)
    high = [f for f in findings if f["severity"] == "high"]
    assert high and high[0]["status"] == "requires_human_review"


def test_analyzer_results_recorded(ctx, sample_repo):
    job_id = _make_job(ctx, sample_repo, analyzers=["ruff", "bandit", "shellcheck"])
    job = run_job_sync(ctx, job_id)
    static = json.loads(job["checkpoint_json"])["stage_data"]["static_analysis"]["results"]
    by_id = {r["analyzer_id"]: r for r in static}
    assert by_id["ruff"]["status"] == "completed"
    assert by_id["bandit"]["status"] == "completed"
    # shellcheck has no shell scripts in the sample => skipped, not failed
    assert by_id["shellcheck"]["status"] == "skipped"


def test_unavailable_analyzer_reported_not_faked(ctx, sample_repo):
    job_id = _make_job(ctx, sample_repo, analyzers=["hadolint", "gitleaks"])
    run_job_sync(ctx, job_id)
    events = ctx.events.replay(job_id, 0, 500)
    results = [e["data"]["result"] for e in events
               if e["data"].get("analyzer") in ("hadolint", "gitleaks")
               and e["data"].get("result")]
    assert len(results) == 2
    for result in results:
        # neither ran: hadolint has no Dockerfiles (skipped), gitleaks missing (unavailable)
        assert result["status"] in ("unavailable", "skipped"), result
        if result["status"] == "unavailable":
            assert "Install" in (result["error"] or "")
        else:
            assert result["skipped_reason"]


def test_coverage_states_after_audit(ctx, sample_repo):
    job_id = _make_job(ctx, sample_repo)
    run_job_sync(ctx, job_id)
    cov = CoverageTracker(ctx.db).summary(job_id)
    # main.py, __init__.py, requirements.txt, README.md — 1.1.12 (audit):
    # unknown-extension TEXT files are AI-inspectable (agents receive them
    # and acknowledge examining them), so they are no longer marked
    # "unsupported"; only binary content is not AI-inspectable
    assert cov["total_files"] == 4
    assert cov["static"]["fully_examined"] >= 1
    assert cov["ai"].get("unsupported", 0) == 0
    assert cov["ai"].get("not_examined", 0) + cov["ai"].get("partially_examined", 0) \
        + cov["ai"].get("fully_examined", 0) == 4


def test_verification_of_finding_without_model(ctx, sample_repo):
    """Deterministic verification runs even without AI; evidence-in-source checked."""
    job_id = _make_job(ctx, sample_repo)
    run_job_sync(ctx, job_id)
    finding = ctx.db.query_one(
        "SELECT * FROM findings WHERE job_id = ? AND file_path LIKE '%main.py' "
        "ORDER BY id LIMIT 1", (job_id,))
    engine = ctx.engine_factory()
    status = engine.verifier.apply_verdict(
        finding["id"], dict(finding), engine.verifier.deterministic_checks(
            sample_repo["snapshot_id"], dict(finding)), None)
    assert status in ("requires_human_review", "suspected_defect")
    row = ctx.db.query_one("SELECT verification_json FROM findings WHERE id = ?", (finding["id"],))
    ver = json.loads(row["verification_json"])
    assert ver["verification_available"] is False
    assert ver["deterministic"]["location_valid"] is True


def test_location_validation_rejects_bogus(ctx, sample_repo):
    from coderaven.audit.findings import validate_location
    from coderaven.analyzers.base import Finding

    files = {f["path"] for f in ctx.snapshots.files(sample_repo["snapshot_id"])}
    f = Finding(uid="x-1", title="bogus", severity="high", confidence=0.9,
                file_path="no/such/file.py", line_start=999)
    assert validate_location(f.to_dict(), files) is not None
    f2 = Finding(uid="x-2", title="valid", severity="low", confidence=0.9,
                 file_path="app/main.py", line_start=3)
    assert validate_location(f2.to_dict(), files) is None


def test_dedup_merges_duplicates(ctx, sample_repo):
    from coderaven.audit.engine import AuditEngine
    from coderaven.analyzers.base import Finding
    from coderaven.audit.findings import finding_row

    job_id = _make_job(ctx, sample_repo)
    run_job_sync(ctx, job_id)
    # inject an exact duplicate of an existing finding
    original = ctx.db.query_one("SELECT * FROM findings WHERE job_id = ? LIMIT 1", (job_id,))
    count_before = ctx.db.query_one(
        "SELECT COUNT(*) AS n FROM findings WHERE job_id = ?", (job_id,))["n"]
    dup = finding_row(Finding(
        uid=original["uid"] + "-dup", title=original["title"], severity=original["severity"],
        confidence=original["confidence"], category=original["category"],
        file_path=original["file_path"], line_start=original["line_start"],
        line_end=original["line_end"], origin_type=original["origin_type"]))
    ctx.db.insert("findings", {**dup, "job_id": job_id, "snapshot_id": original["snapshot_id"],
                               "created_at": time.time(), "updated_at": time.time()})
    engine = ctx.engine_factory()
    import asyncio

    checkpoint = {}
    asyncio.run(engine._stage_dedup(job_id, checkpoint, None))
    merged = checkpoint["stage_data"]["dedup"]["merged"]
    assert merged == 1, "exact duplicate merged exactly once"
    count = ctx.db.query_one("SELECT COUNT(*) AS n FROM findings WHERE job_id = ?", (job_id,))["n"]
    assert count == count_before, "duplicate removed, originals retained"


def test_pause_resume_roundtrip(ctx, sample_repo):
    job_id = _make_job(ctx, sample_repo, analyzers=["debug-statements"])
    ctx.db.update("jobs", job_id, {"pause_requested": 1})
    job = run_job_sync(ctx, job_id)
    assert job["status"] == "paused"
    completed = json.loads(job["checkpoint_json"]).get("completed_stages", [])
    assert len(completed) < 12, "should stop before all stages"
    ctx.db.update("jobs", job_id, {"pause_requested": 0})
    job2 = run_job_sync(ctx, job_id)
    assert job2["status"] == "completed"
    stages2 = json.loads(job2["checkpoint_json"])["completed_stages"]
    assert len(stages2) == 12 and stages2[:len(completed)] == completed


def test_cancel_job(ctx, sample_repo):
    job_id = _make_job(ctx, sample_repo)
    ctx.db.update("jobs", job_id, {"cancel_requested": 1})
    import asyncio

    async def _run():
        engine = ctx.engine_factory()
        import pytest as _pytest
        with _pytest.raises(asyncio.CancelledError):
            await engine.run_job(job_id)

    asyncio.run(_run())
    row = ctx.db.query_one("SELECT status FROM jobs WHERE id = ?", (job_id,))
    assert row["status"] == "cancelled"  # engine marks cancellation before propagating


def test_language_filter_matches_python_case_insensitively():
    from types import SimpleNamespace

    from coderaven.audit.engine import AuditEngine

    engine = object.__new__(AuditEngine)
    mode = SimpleNamespace(scope="all")
    files = [{"path": "sql_vuln.py", "language": "Python"},
             {"path": "README.md", "language": "Markdown"}]
    paths = AuditEngine._select_targets(
        engine, {}, mode, {"languages": ["python"], "max_files": 10}, files)
    assert paths == ["sql_vuln.py"]
    paths_md = AuditEngine._select_targets(
        engine, {}, mode, {"languages": ["markdown"], "max_files": 10}, files)
    assert paths_md == ["README.md"]


def test_max_files_truncation_prefers_source_over_dotfiles():
    from types import SimpleNamespace

    from coderaven.audit.engine import AuditEngine

    engine = object.__new__(AuditEngine)
    mode = SimpleNamespace(scope="all")
    files = [
        {"path": ".github/workflows/ci.yml", "language": "YAML"},
        {"path": ".gitignore", "language": None},
        {"path": "ARCHITECTURE.md", "language": "Markdown"},
        {"path": "black_arena/storage/db.py", "language": "Python"},
        {"path": "black_arena/server/api.py", "language": "Python"},
    ]
    paths = AuditEngine._select_targets(
        engine, {}, mode, {"max_files": 2}, files)
    assert paths == ["black_arena/server/api.py", "black_arena/storage/db.py"]


def test_regression_compare(ctx, sample_repo):
    job1 = _make_job(ctx, sample_repo)
    run_job_sync(ctx, job1)
    engine = ctx.engine_factory()
    comp = engine.compare_findings(job1, job1)
    assert comp["new_findings"] == [] and comp["resolved_findings"] == []
