"""RC8 regression boundaries using disposable local state."""
import asyncio
import sqlite3

import pytest

from coderaven.benchmarks.runner import _aggregate_ai
from coderaven.config import GitHubConfig
from coderaven.db import database
from coderaven.github.client import GitHubClient, GitHubError
from coderaven.repo.index import Indexer


def test_migration_statements_rollback_and_retry(tmp_path, monkeypatch):
    db = database.Database(tmp_path / "db")
    base = db.query_one("SELECT MAX(version) FROM schema_version")[0]
    monkeypatch.setattr(database, "MIGRATIONS", [(base + 1, "CREATE TABLE fixture (id INTEGER); INVALID;")])
    with pytest.raises(sqlite3.OperationalError):
        db.migrate()
    assert db.query_one("SELECT name FROM sqlite_master WHERE name='fixture'") is None
    assert db.query_one("SELECT MAX(version) FROM schema_version")[0] == base
    monkeypatch.setattr(database, "MIGRATIONS", [(base + 1, "CREATE TABLE fixture (id INTEGER);")])
    db.migrate()
    db.migrate()
    assert db.query_one("SELECT COUNT(*) FROM schema_version WHERE version=?", (base + 1,))[0] == 1
    db.close()


@pytest.mark.parametrize("value,expected", [(None, None), (0, 0), (4, 4)])
def test_aggregate_false_positive_unknown_and_zero(value, expected):
    cases = {"a": {"status": "completed", "ai": {"false_positives": value},
                   "analyzer": {"false_positives": 0}}}
    totals = _aggregate_ai(cases, {"a": []}, {"intended": 1})
    assert totals["false_positives"] == expected
    assert totals["false_positive_cases_measured"] == int(value is not None)
    assert _aggregate_ai(cases, {"a": [], "b": []}, {"intended": 2})["false_positives"] is None
    assert _aggregate_ai({}, {}, {"intended": 0})["false_positives"] is None


def test_namespace_import_alias_and_relative_resolution():
    paths = {"svc/inner/worker.py", "svc/inner/jobs.py"}
    imports = Indexer._python_deps("entry.py", "from svc.inner import worker as w")
    assert Indexer.dependency_targets(imports[0], paths) == {"svc/inner/worker.py"}
    imports = Indexer._python_deps("svc/inner/jobs.py", "from . import worker")
    assert Indexer.dependency_targets(imports[0], paths) == {"svc/inner/worker.py"}
    imports = Indexer._python_deps("entry.py", "from svc.inner import missing")
    assert not Indexer.dependency_targets(imports[0], paths)


@pytest.mark.asyncio
async def test_cancelled_action_and_recovery_block_local_duplicate(tmp_path, monkeypatch):
    db = database.Database(tmp_path / "db")
    client = GitHubClient(db, GitHubConfig())
    waiting = asyncio.Event()

    async def mock_request(*args, **kwargs):
        waiting.set()
        await asyncio.Future()

    monkeypatch.setattr(client, "_request", mock_request)
    monkeypatch.setattr(client, "_token", lambda: "fixture")
    first = await client.preview_action(None, "pr_summary", "fixture/local", {"pull_number": 1, "body": "local"})
    task = asyncio.create_task(client.execute_action(first, True))
    await asyncio.wait_for(waiting.wait(), 2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert db.query_one("SELECT status FROM github_actions WHERE id=?", (first,))[0] == "uncertain"
    db.execute("UPDATE github_actions SET status='executing' WHERE id=?", (first,))
    client.recover_interrupted_actions()
    duplicate = await client.preview_action(None, "pr_summary", "fixture/local", {"pull_number": 1, "body": "local"})
    with pytest.raises(GitHubError, match="not executable"):
        await client.execute_action(duplicate, True)
    assert db.query_one("SELECT status FROM github_actions WHERE id=?", (first,))[0] == "uncertain"
    db.close()


def test_deterministic_resume_preserves_missing_false_positive_count(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from coderaven.benchmarks import runner

    corpus = tmp_path / "corpus"
    corpus.mkdir()
    ctx = SimpleNamespace(config=SimpleNamespace(work_dir=str(tmp_path / "work")))
    stored = {"case": {"status": "completed", "scan_state": "full", "score": {}}}
    monkeypatch.setattr(runner, "_load_case_results", lambda *_: stored)
    result = runner._run_deterministic(ctx, corpus, {"case": []}, "fixture")
    assert result["aggregate"]["false_positives"] is None
    assert result["clean_controls"]["false_positives_on_full_scans"] is None
    assert result["clean_controls"]["full_scans_with_false_positive_count"] == 0
    stored["case"]["score"]["false_positives"] = 0
    totals = runner._run_deterministic(ctx, corpus, {"case": []}, "fixture")["aggregate"]
    assert totals["false_positives"] == 0


def test_invalid_scoring_has_no_false_positive_measurement():
    from coderaven.benchmarks.runner import _case_score

    result = _case_score([], [{"id": "incomplete"}], clean_case=False)
    assert result["invalid_scoring"]
    assert result["false_positives"] is None
