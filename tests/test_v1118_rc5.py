import asyncio
import hashlib
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from types import SimpleNamespace

import pytest

from coderaven.agents.base import Agent
from coderaven.ai.base import LLMResponse, Message, ProviderUnavailableError
from coderaven.ai.manager import ProviderManager
from coderaven.api.context import get_context, read_audit_settings, set_context
from coderaven.api.routes_system import SettingsUpdate, get_settings, put_settings
from coderaven.config import AIProviderConfig, Config
from coderaven.db.database import Database
from coderaven.reports import builders
from coderaven.reports.common import write_report_files


def fixture_jobs(db):
    repo = db.insert("repositories", {"name": "rc5", "source_type": "local",
                     "local_path": ".", "created_at": 1, "updated_at": 1})
    return [db.insert("jobs", {"repo_id": repo, "mode": "quick_review",
                              "status": "completed", "created_at": 1}) for _ in range(2)]


def test_settings_follow_committed_values_and_commit_failure(tmp_path):
    db = Database(tmp_path / "settings.db")
    ctx = SimpleNamespace(db=db, config=Config())
    original = get_context()
    set_context(ctx)
    peer = Database(db.path)
    try:
        peer.executemany("INSERT OR REPLACE INTO settings VALUES (?, ?)", [
            ("audit.enable_verification", "False"), ("audit.max_concurrent_jobs", "8")])
        assert get_settings()["audit"]["enable_verification"] is False
        assert get_settings()["audit"]["max_concurrent_jobs"] == 8
        assert get_settings()["effective_audit_concurrency"]["max_concurrent_jobs"] != 8
        assert "max_concurrent_jobs" in get_settings()["restart_required"]
        peer.execute("CREATE TABLE rc5_parent (id INTEGER PRIMARY KEY)")
        peer.execute("CREATE TABLE rc5_child (id INTEGER REFERENCES rc5_parent(id) "
                     "DEFERRABLE INITIALLY DEFERRED)")
        with pytest.raises(sqlite3.IntegrityError):
            with peer.transaction():
                peer.execute("UPDATE settings SET value='True' WHERE key='audit.enable_verification'")
                peer.execute("INSERT INTO rc5_child VALUES (99)")
        assert not peer.query("SELECT * FROM rc5_child")
        assert read_audit_settings(ctx.config, peer)["enable_verification"] is False
        result = put_settings(SettingsUpdate(enable_verification=True, max_concurrent_jobs=9))
        assert result["restart_required"] == ["max_concurrent_jobs"]
        assert read_audit_settings(ctx.config, peer)["enable_verification"] is True
    finally:
        set_context(original)
        peer.close()
        db.close()


@pytest.mark.asyncio
async def test_provider_role_and_attempt_ledgers_reconcile(ctx, monkeypatch):
    from coderaven.ai import manager as manager_module

    jobs = fixture_jobs(ctx.db)
    monkeypatch.setattr(ctx.config, "providers", [
        AIProviderConfig(name="rc5", enabled=True, default_model="m", daily_token_budget=1000)])
    manager = ProviderManager(ctx.config, ctx.db, ctx.events)
    monkeypatch.setattr(manager, "_authorize_inference", lambda *args, **kwargs: None)

    async def no_backoff(*args):
        await asyncio.sleep(0)

    monkeypatch.setattr(manager_module, "_backoff_sleep", no_backoff)
    calls = {}

    async def reply(messages, *args, **kwargs):
        key = messages[-1].content
        calls[key] = calls.get(key, 0) + 1
        await asyncio.sleep(0)
        if key == "retry" and calls[key] == 1:
            raise ProviderUnavailableError("fixture")
        if key == "interrupted":
            kwargs["stream_cb"]("part")
            raise asyncio.CancelledError
        counts = {"retry": (None, None), "partial": (5, None), "zero": (0, 0)}
        return LLMResponse("answer", "m", "rc5", *counts[key])

    monkeypatch.setattr(manager.get("rc5"), "chat", reply)

    async def run(job, keys):
        agent = Agent("logic_reviewer", manager, ctx.db, ctx.events, job,
                      provider_name="rc5", model="m", max_output_tokens=7)
        agent.start_run()
        for key in keys:
            if key == "interrupted":
                streamed = []
                with pytest.raises(asyncio.CancelledError):
                    await agent.complete([Message("user", key)], stream_cb=streamed.append)
                assert streamed == ["part"]
            else:
                response, _ = await agent.complete([Message("user", key)])
                assert response.raw_meta["usage_kind"] == {
                    "retry": "estimated", "partial": "partial", "zero": "reported"}[key]
        agent.finish_run("completed")
        return agent.run_id

    runs = await asyncio.gather(run(jobs[0], ["retry", "zero"]), run(jobs[1], ["partial", "interrupted"]))
    for job, run in zip(jobs, runs, strict=True):
        rows = ctx.db.query("SELECT * FROM token_usage_log WHERE job_id=? ORDER BY id", (job,))
        assert len({row["reservation_id"] for row in rows}) == len(rows)
        assert {r["kind"] for r in rows} == ({"failed", "estimated", "reported"} if job == jobs[0]
                                            else {"partial", "unknown"})
        assert tuple(ctx.db.query_one(
            "SELECT prompt_tokens,completion_tokens FROM agent_runs WHERE id=?", (run,))) == (
                sum(row["prompt_tokens"] for row in rows), sum(row["completion_tokens"] for row in rows))
        if job == jobs[0]:
            zero = rows[-1]
            assert (zero["prompt_tokens"], zero["completion_tokens"]) == (0, 0)
    assert ctx.db.query_one("SELECT count(*) FROM token_reservations WHERE state='open'")[0] == 0


def test_concurrent_reports_independent_and_partial_write_invisible(ctx, tmp_path, monkeypatch):
    job, _ = fixture_jobs(ctx.db)
    barrier = Barrier(2)

    def concurrent(data, path):
        barrier_index = barrier.wait(timeout=10)
        path.write_text(f"distinct export {barrier_index}", encoding="utf-8")
        return path

    original = builders.export_markdown
    monkeypatch.setattr(builders, "export_markdown", concurrent)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _index: write_report_files(ctx.db, job, str(tmp_path)), range(2)))
    rows = ctx.db.query("SELECT path,sha256 FROM reports WHERE job_id=?", (job,))
    assert len(rows) == len({row["path"] for row in rows}) == 12
    for row in rows:
        assert hashlib.sha256(Path(row["path"]).read_bytes()).hexdigest() == row["sha256"]

    def interrupted(data, path):
        path.write_text("partial", encoding="utf-8")
        raise OSError("fixture write interruption")

    monkeypatch.setattr(builders, "export_markdown", interrupted)
    failed = write_report_files(ctx.db, job, str(tmp_path))
    assert failed[0]["path"] is None
    assert not list(tmp_path.rglob(".report-*"))
    assert len(list(tmp_path.rglob("*.md"))) == 2
    monkeypatch.setattr(builders, "export_markdown", original)
    repeated = write_report_files(ctx.db, job, str(tmp_path))
    assert repeated[0]["path"] not in {r[0]["path"] for r in results}
    for row in ctx.db.query("SELECT path,sha256 FROM reports WHERE job_id=?", (job,)):
        assert hashlib.sha256(Path(row["path"]).read_bytes()).hexdigest() == row["sha256"]
