"""Engineering continuation regression tests using only disposable fixtures."""
import asyncio
import json

import pytest

from coderaven.ai.base import Message
from coderaven.ai.manager import ProviderManager
from coderaven.audit.engine import AuditEngine, STAGES
from coderaven.config import AIProviderConfig, Config
from coderaven.core.events import EventBus
from coderaven.core.jobs import JobManager
from coderaven.db.database import Database
from coderaven.repo.index import Indexer


@pytest.mark.parametrize(("grammar", "filename", "source", "expected"), [
    ("javascript", "a.js", "import {x}\n from './tail.js';\n", "./tail.js"),
    ("typescript", "a.ts", "import './tail.js';\n", "./tail.js"),
    ("go", "a.go", 'import (\n alias "example.org/tail" // note\n)\n', "example.org/tail"),
    ("rust", "a.rs", "use crate::tail;\n", "crate::tail"),
])
def test_dependency_after_previous_prefix(tmp_path, grammar, filename, source, expected):
    indexer = Indexer([], 2_000_000, 10, str(tmp_path))
    source = ("// padded source line\n" * 26_000) + source
    dependencies = indexer.extract_dependencies(filename, grammar, source)
    assert expected in {item["module"] for item in dependencies}
    assert indexer.extract_dependencies(filename, grammar, source) == dependencies


@pytest.mark.asyncio
async def test_final_stage_pause_has_no_pending_state(tmp_path):
    db = Database(tmp_path / "pause.db")
    try:
        db.migrate()
        repo_id = db.insert("repositories", {
            "name": "fixture", "source_type": "local", "local_path": ".",
            "created_at": 1, "updated_at": 1,
        })
        job_id = db.insert("jobs", {
            "repo_id": repo_id, "mode": "quick_scan", "status": "queued",
            "created_at": 1, "checkpoint_json": json.dumps({"completed_stages": STAGES[:-1]}),
        })
        events = EventBus(db)
        engine = AuditEngine(db, Config(), events, None, None, None, None)
        manager = JobManager(db, events, lambda: engine)

        async def summarize(job_id, checkpoint, cancel):
            assert manager.pause(job_id)

        engine._stage_summarize = summarize
        await engine.run_job(job_id)
        row = db.query_one("SELECT status, pause_requested FROM jobs WHERE id=?", (job_id,))
        assert tuple(row) == ("completed", 0)
        assert not manager.pause(job_id)
    finally:
        db.close()


@pytest.mark.parametrize("dispatched", [False, True])
@pytest.mark.asyncio
async def test_cancelled_reservation_charges_only_dispatched_requests(tmp_path, monkeypatch, dispatched):
    db = Database(tmp_path / "ledger.db")
    try:
        db.migrate()
        cfg = Config()
        cfg.providers = [AIProviderConfig(
            name="fixture", enabled=True, type="ollama", base_url="http://127.0.0.1:1",
            default_model="m", daily_token_budget=1000,
        )]
        manager = ProviderManager(cfg, db)
        provider = manager.get("fixture")
        sem = manager._semaphores["fixture"] = asyncio.Semaphore(1)
        if not dispatched:
            await sem.acquire()
        started = asyncio.Event()

        async def simulate(*args, **kwargs):
            started.set()
            await asyncio.Future()

        monkeypatch.setattr(provider, "chat", simulate)
        with manager.inference_context(job_key="job:1", provider="fixture", model="m"):
            task = asyncio.create_task(manager.chat(
                "fixture", [Message("user", "fixture")], "m", temperature=0, max_tokens=10, expected_job_key="job:1",
            ))
            if dispatched:
                await asyncio.wait_for(started.wait(), 2)
            else:
                await asyncio.sleep(0)
                assert not started.is_set()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        assert db.query_one("SELECT state FROM token_reservations")[0] == "reconciled"
        rows = db.query("SELECT kind FROM token_usage_log")
        assert [row["kind"] for row in rows] == (["unknown"] if dispatched else [])
    finally:
        db.close()


@pytest.mark.parametrize(("module", "source", "target"), [
    ("./tail.js", "main.js", "tail.js"),
    ("../tail.js", "dir/main.js", "tail.js"),
    ("..tools", "pkg/a/main.py", "pkg/tools.py"),
    (".tools.inner", "pkg/main.py", "pkg/tools/inner.py"),
])
def test_relative_dependencies_resolve_to_indexed_files(module, source, target):
    assert Indexer.resolve_internal(module, source, {target}) == target
