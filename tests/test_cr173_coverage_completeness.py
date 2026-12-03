"""CR-173 coverage/completeness qualification.

Completeness accounting must use AUTHORITATIVE inspection obligations:
real source extents (not delivery-relative acknowledgement), required
specialist work, failed/deferred mandatory items and verification state.
Mixed outcomes, segmented files, partial acknowledgements, deferred work,
incomplete verification and successful recovery are all covered.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from coderaven.db.database import Database
from coderaven.repo.snapshot import SnapshotService
from coderaven.coverage.tracker import CoverageTracker


def _setup(tmp_path: Path, files: dict):
    db = Database(tmp_path / "cov.db")
    snap = SnapshotService(db, str(tmp_path / "repos"), str(tmp_path / "work"),
                           ['.git'], 2_000_000, 4000, str(tmp_path / "cache"))
    src = tmp_path / "src"
    src.mkdir(exist_ok=True)
    for rel, content in files.items():
        (src / rel).write_text(content, encoding="utf-8")
    rid = db.insert("repositories", dict(name="cov", source_type="local",
                                         local_path=str(src), created_at=time.time(),
                                         updated_at=time.time()))
    sid = snap.create(rid)
    return db, snap, sid


def _job(db, rid, sid):
    return db.insert("jobs", dict(repo_id=rid, snapshot_id=sid,
                                  mode="full_repository", status="running",
                                  created_at=time.time()))


def test_partial_acknowledgement_never_fully_examines(tmp_path):
    """The 1.1.12 reproduction: acking ONE delivered line of a 100-line
    file must keep the file partially_examined."""
    db, snap, sid = _setup(tmp_path, {"a.py": "".join(f"x{i} = {i}\n" for i in range(100))})
    rid = db.query_one("SELECT repo_id FROM snapshots WHERE id = ?", (sid,))["repo_id"]
    jid = _job(db, rid, sid)
    cov = CoverageTracker(db)
    cov.initialize(jid, sid, snap)
    cov.record_agent_review(jid, "a.py", "security_reviewer", True,
                            ranges=[(1, 1, True)])
    row = db.query_one("SELECT ai_state, total_lines FROM coverage "
                       "WHERE job_id = ? AND file_path = 'a.py'", (jid,))
    assert row["total_lines"] == 100
    assert row["ai_state"] == "partially_examined"


def test_full_extent_acknowledgement_qualifies(tmp_path):
    db, snap, sid = _setup(tmp_path, {"a.py": "x = 1\ny = 2\nz = 3\n"})
    rid = db.query_one("SELECT repo_id FROM snapshots WHERE id = ?", (sid,))["repo_id"]
    jid = _job(db, rid, sid)
    cov = CoverageTracker(db)
    cov.initialize(jid, sid, snap)
    cov.record_agent_review(jid, "a.py", "security_reviewer", True,
                            ranges=[(1, 3, True)])
    row = db.query_one("SELECT ai_state FROM coverage "
                       "WHERE job_id = ? AND file_path = 'a.py'", (jid,))
    assert row["ai_state"] == "fully_examined"


def test_segmented_file_needs_all_segments(tmp_path):
    """Acknowledging segment 1 of 3 of a 90-line segmented file stays partial
    until every delivered segment is acknowledged."""
    body = "".join(f"v{i} = {i}\n" for i in range(90))
    db, snap, sid = _setup(tmp_path, {"big.py": body})
    rid = db.query_one("SELECT repo_id FROM snapshots WHERE id = ?", (sid,))["repo_id"]
    jid = _job(db, rid, sid)
    cov = CoverageTracker(db)
    cov.initialize(jid, sid, snap)
    cov.record_agent_review(jid, "big.py", "logic_reviewer", True,
                            ranges=[(1, 30, True)])
    row = db.query_one("SELECT ai_state FROM coverage "
                       "WHERE job_id = ? AND file_path = 'big.py'", (jid,))
    assert row["ai_state"] == "partially_examined"
    # second and third segments acknowledged → now complete
    cov.record_agent_review(jid, "big.py", "logic_reviewer", True,
                            ranges=[(31, 60, True), (61, 90, True)])
    row = db.query_one("SELECT ai_state FROM coverage "
                       "WHERE job_id = ? AND file_path = 'big.py'", (jid,))
    assert row["ai_state"] == "fully_examined"


def test_one_role_partial_keeps_file_partial(tmp_path):
    """A completed file label from one role must not override another
    role's partial pass (CR-051 semantics preserved under CR-173)."""
    db, snap, sid = _setup(tmp_path, {"a.py": "x = 1\ny = 2\n"})
    rid = db.query_one("SELECT repo_id FROM snapshots WHERE id = ?", (sid,))["repo_id"]
    jid = _job(db, rid, sid)
    cov = CoverageTracker(db)
    cov.initialize(jid, sid, snap)
    cov.record_agent_review(jid, "a.py", "security_reviewer", True,
                            ranges=[(1, 2, True)])
    cov.record_agent_review(jid, "a.py", "logic_reviewer", True,
                            ranges=[(1, 1, True)])
    row = db.query_one("SELECT ai_state, role_states_json FROM coverage "
                       "WHERE job_id = ? AND file_path = 'a.py'", (jid,))
    assert row["ai_state"] == "partially_examined"


def test_recovery_improves_current_coverage(tmp_path):
    """CR-159/CR-173: a failed analysis then a successful full pass leaves
    the CURRENT state complete; the failure stays historical (notes)."""
    db, snap, sid = _setup(tmp_path, {"a.py": "x = 1\n"})
    rid = db.query_one("SELECT repo_id FROM snapshots WHERE id = ?", (sid,))["repo_id"]
    jid = _job(db, rid, sid)
    cov = CoverageTracker(db)
    cov.initialize(jid, sid, snap)
    cov.record_analysis_failed(jid, "a.py", "ai", "inference failed")
    row = db.query_one("SELECT ai_state, notes FROM coverage "
                       "WHERE job_id = ? AND file_path = 'a.py'", (jid,))
    assert row["ai_state"] == "analysis_failed"
    cov.record_agent_review(jid, "a.py", "security_reviewer", True,
                            ranges=[(1, 1, True)])
    row = db.query_one("SELECT ai_state, notes FROM coverage "
                       "WHERE job_id = ? AND file_path = 'a.py'", (jid,))
    assert row["ai_state"] == "fully_examined"
    assert "inference failed" in (row["notes"] or "")


def test_summary_completeness_gates_on_obligations(tmp_path):
    """The engine's summary must not report complete while mandatory
    specialist work failed/deferred — even when aggregate coverage is full."""
    import asyncio
    from coderaven.audit.engine import AuditEngine
    from coderaven.config import Config
    from coderaven.ai.manager import ProviderManager
    from coderaven.core.events import EventBus
    from coderaven.repo.ingest import ingest_local
    from coderaven.api.context import AppContext
    from coderaven.core.cache import ResultCache

    db, snap, sid = _setup(tmp_path, {"a.py": "x = 1\n"})
    rid = db.query_one("SELECT repo_id FROM snapshots WHERE id = ?", (sid,))["repo_id"]
    jid = _job(db, rid, sid)
    cfg = Config()
    cfg.providers = []
    events = EventBus(db)
    ctx = AppContext(cfg, db, events, snap, ResultCache(str(tmp_path / "cache")))
    ctx.manager = ProviderManager(cfg, db, events)
    engine = ctx.engine_factory()
    cov = CoverageTracker(db)
    cov.initialize(jid, sid, snap)
    cov.record_agent_review(jid, "a.py", "security_reviewer", True,
                            ranges=[(1, 1, True)])
    checkpoint = {"stage_data": {
        "coverage_finalize": cov.summary(jid),
        "ai_analysis": {"roles": {
            "security_reviewer": {"status": "completed"},
            "logic_reviewer": {"status": "failed"}},
            "work_state": {
                "security_reviewer": {"completed": 1, "total": 1,
                                      "failed": [], "deferred": 0},
                "logic_reviewer": {"completed": 0, "total": 1,
                                   "failed": ["work1"], "deferred": 1}}},
        "ai_work": {"security_reviewer": {
            "items": [{"id": "w1", "path": "a.py"}],
            "completed": ["w1"], "failed": [], "deferred": []},
            "logic_reviewer": {
                "items": [{"id": "work1", "path": "a.py"}],
                "completed": [], "failed": ["work1"],
                "deferred": ["work1"]}},
        "verification": {"stage_status": "completed"},
    }}
    asyncio.run(engine._stage_summarize(jid, checkpoint, asyncio.Event()))
    s = checkpoint["stage_data"]["summarize"]
    assert s["completeness"] != "complete"
    obl = s["obligations"]
    assert obl["failed_work_count"] == 1 and obl["deferred_work_count"] == 1
    assert obl["failed_work_items"][0]["role"] == "logic_reviewer"


def test_summary_complete_when_all_obligations_satisfied(tmp_path):
    import asyncio
    from coderaven.audit.engine import AuditEngine
    from coderaven.config import Config
    from coderaven.ai.manager import ProviderManager
    from coderaven.core.events import EventBus
    from coderaven.api.context import AppContext
    from coderaven.core.cache import ResultCache

    db, snap, sid = _setup(tmp_path, {"a.py": "x = 1\n"})
    rid = db.query_one("SELECT repo_id FROM snapshots WHERE id = ?", (sid,))["repo_id"]
    jid = _job(db, rid, sid)
    cfg = Config()
    cfg.providers = []
    events = EventBus(db)
    ctx = AppContext(cfg, db, events, snap, ResultCache(str(tmp_path / "cache")))
    ctx.manager = ProviderManager(cfg, db, events)
    engine = ctx.engine_factory()
    cov = CoverageTracker(db)
    cov.initialize(jid, sid, snap)
    cov.record_agent_review(jid, "a.py", "security_reviewer", True,
                            ranges=[(1, 1, True)])
    cov.record_agent_review(jid, "a.py", "logic_reviewer", True,
                            ranges=[(1, 1, True)])
    checkpoint = {"stage_data": {
        "coverage_finalize": cov.summary(jid),
        "ai_analysis": {"roles": {
            "security_reviewer": {"status": "completed"},
            "logic_reviewer": {"status": "completed"}},
            "work_state": {
                "security_reviewer": {"completed": 1, "total": 1,
                                      "failed": [], "deferred": 0},
                "logic_reviewer": {"completed": 1, "total": 1,
                                   "failed": [], "deferred": 0}}},
        "ai_work": {"security_reviewer": {
            "items": [{"id": "w1", "path": "a.py"}],
            "completed": ["w1"], "failed": [], "deferred": []},
            "logic_reviewer": {
                "items": [{"id": "w2", "path": "a.py"}],
                "completed": ["w2"], "failed": [], "deferred": []}},
        "verification": {"stage_status": "completed"},
        "prepare": {"expected_role_work": [
            {"role": "security_reviewer", "paths": ["a.py"]},
            {"role": "logic_reviewer", "paths": ["a.py"]}]},
    }}
    asyncio.run(engine._stage_summarize(jid, checkpoint, asyncio.Event()))
    s = checkpoint["stage_data"]["summarize"]
    assert s["completeness"] == "complete"
    assert s["obligations"]["failed_work_count"] == 0
    assert s["obligations"]["verification"]["stage_status"] == "completed"


def test_summary_incomplete_when_verification_partial(tmp_path):
    import asyncio
    from coderaven.audit.engine import AuditEngine
    from coderaven.config import Config
    from coderaven.ai.manager import ProviderManager
    from coderaven.core.events import EventBus
    from coderaven.api.context import AppContext
    from coderaven.core.cache import ResultCache

    db, snap, sid = _setup(tmp_path, {"a.py": "x = 1\n"})
    rid = db.query_one("SELECT repo_id FROM snapshots WHERE id = ?", (sid,))["repo_id"]
    jid = _job(db, rid, sid)
    cfg = Config()
    cfg.providers = []
    events = EventBus(db)
    ctx = AppContext(cfg, db, events, snap, ResultCache(str(tmp_path / "cache")))
    ctx.manager = ProviderManager(cfg, db, events)
    engine = ctx.engine_factory()
    cov = CoverageTracker(db)
    cov.initialize(jid, sid, snap)
    cov.record_agent_review(jid, "a.py", "security_reviewer", True,
                            ranges=[(1, 1, True)])
    checkpoint = {"stage_data": {
        "coverage_finalize": cov.summary(jid),
        "ai_analysis": {"roles": {
            "security_reviewer": {"status": "completed"}},
            "work_state": {"security_reviewer": {
                "completed": 1, "total": 1, "failed": [], "deferred": 0}}},
        "ai_work": {"security_reviewer": {
            "items": [{"id": "w1", "path": "a.py"}],
            "completed": ["w1"], "failed": [], "deferred": []}},
        "verification": {"stage_status": "partial", "pending": 1},
        "prepare": {"expected_role_work": [
            {"role": "security_reviewer", "paths": ["a.py"]}]},
    }}
    asyncio.run(engine._stage_summarize(jid, checkpoint, asyncio.Event()))
    s = checkpoint["stage_data"]["summarize"]
    assert s["completeness"] != "complete"
    assert "verification stage partial" in s["note"]
