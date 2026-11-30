"""Shared fixtures: isolated app context per test session, sample repositories."""
import json
import os
import sys
from pathlib import Path

import pytest

PROJ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJ))


# ---------------------------------------------------------------------
# CR-086 test-environment containment stub: this sandbox has no bubblewrap
# and no user namespaces. The suite therefore installs a stub `bwrap` on
# PATH that exercises the REAL containment code path (argument
# construction, read-only snapshot binds, network unshare flags, scrubbed
# environment, execution-owned writable binds) by re-executing the wrapped
# command. ACTUAL kernel-level enforcement of those flags remains
# UNVERIFIED here — exactly as disclosed in the qualification report and
# LIVE_QUALIFICATION.md §6.
# ---------------------------------------------------------------------
from scripts.qualification._stub_bwrap import installed as _stub_installed


@pytest.fixture(scope="session", autouse=True)
def _stub_bwrap_containment():
    """CR-086: install the containment stub for the whole session (the
    production path runs; kernel enforcement is separately unverified)."""
    # reset the cached capability probe so it re-probes against the stub
    with _stub_installed():
        yield


@pytest.fixture(scope="session")
def workspace(tmp_path_factory):
    ws = tmp_path_factory.mktemp("coderaven-ws")
    # Never fall through to a live ./coderaven.yaml in the project tree —
    # an empty CODERAVEN_CONFIG still allows load_config() to pick up the
    # operator's Station runtime config and hit real inference endpoints.
    empty_cfg = ws / "empty-coderaven.yaml"
    empty_cfg.write_text(
        "server:\n  host: \"127.0.0.1\"\n  port: 18999\n"
        "providers: []\n"
        "testing:\n  sandbox: \"host\"\n  allow_weak_sandbox: true\n",
        encoding="utf-8")
    os.environ["CODERAVEN_CONFIG"] = str(empty_cfg)
    os.environ["CODERAVEN_DATA_DIR"] = str(ws / "data")
    os.environ["CODERAVEN_REPOS_DIR"] = str(ws / "repos")
    os.environ["CODERAVEN_WORK_DIR"] = str(ws / "work")
    os.environ["CODERAVEN_DATABASE__PATH"] = str(ws / "data" / "test.db")
    return ws


@pytest.fixture(scope="session")
def ctx(workspace):
    from coderaven.api.context import build_context, set_context

    context = build_context()
    set_context(context)
    yield context
    context.db.close()


@pytest.fixture(scope="session")
def sample_repo(ctx):
    """A sample repository with known defects, imported once per session."""
    from coderaven.repo import ingest

    src = Path(ctx.config.repos_dir).parent / "sample-src"
    (src / "app").mkdir(parents=True, exist_ok=True)
    (src / "app" / "__init__.py").write_text("")
    (src / "app" / "main.py").write_text(
        "import sqlite3\nimport subprocess\n\n\n"
        "def find_user(conn, username):\n"
        "    cur = conn.cursor()\n"
        "    cur.execute(\"SELECT * FROM users WHERE name = '\" + username + \"'\")\n"
        "    return cur.fetchone()\n\n\n"
        "def run(cmd):\n"
        "    return subprocess.run(cmd, shell=True)\n\n\n"
        "def divide(a, b):\n"
        "    return a / b\n")
    (src / "requirements.txt").write_text("flask==2.0.1\n")
    (src / "README.md").write_text("# Sample\n")
    local = ingest.ingest_local(str(src), Path(ctx.config.repos_dir), "pytest-sample")
    import time

    rid = ctx.db.insert("repositories", {
        "name": "pytest-sample", "source_type": "local", "local_path": str(local),
        "created_at": time.time(), "updated_at": time.time()})
    snap_id = ctx.snapshots.create(rid, label="pytest")
    return {"repo_id": rid, "snapshot_id": snap_id, "path": local}


def run_job_sync(ctx, job_id, timeout=120):
    """Run one audit job to completion synchronously."""
    import asyncio

    async def _run():
        await ctx.job_manager.start()
        engine = ctx.engine_factory()
        await engine.run_job(job_id)
        await ctx.job_manager.shutdown()

    asyncio.run(_run())
    row = ctx.db.query_one("SELECT * FROM jobs WHERE id = ?", (job_id,))
    assert row is not None
    return dict(row)
