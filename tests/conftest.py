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


@pytest.fixture(autouse=True)
def _scrub_proxy_env(monkeypatch):
    """CR-189: environmental proxy contamination. The provider clients
    honor ambient proxy variables, so a test result depended on the shell
    the suite was launched from (a session-level HTTPS_PROXY/NO_PROXY
    difference flips recording-fixture routing). Tests must be independent
    of the launcher environment: ambient proxy variables are scrubbed for
    every test."""
    for var in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "FTP_PROXY",
                "http_proxy", "https_proxy", "all_proxy", "ftp_proxy",
                "NO_PROXY", "no_proxy"):
        monkeypatch.delenv(var, raising=False)


@pytest.fixture(autouse=True)
def _isolate_session_config(ctx):
    """1.1.12 suite hygiene (CR-166 follow-up): the session context is
    SHARED. Tests that append providers, mutate audit fields or inject
    registry entries must not leak into later suites — the 1.1.11 release
    shipped order-dependent failures from exactly this class (a leaked
    'qual-live' provider made unrelated suites resolve the default
    provider to a dead endpoint). Snapshot + restore around every test."""
    import copy as _copy

    old_cfg_obj = ctx.config
    old_manager_obj = ctx.manager
    old_providers_list = list(ctx.config.providers)
    old_audit = _copy.copy(ctx.config.audit)
    old_registry = dict(getattr(ctx.manager, "_providers", {}) or {})
    old_repair_manager = getattr(ctx.repair, "manager", None)
    yield
    try:
        # restore ONLY in-place mutations of the session objects: module-
        # scoped fixtures may legitimately SWAP ctx.config/ctx.manager for
        # their whole module (test_cr104_115's harness) — clobbering those
        # swaps broke the module for its remaining tests
        if ctx.config is old_cfg_obj:
            ctx.config.providers[:] = old_providers_list
            for f in vars(old_audit):
                setattr(ctx.config.audit, f, getattr(old_audit, f))
        if ctx.manager is old_manager_obj and \
                getattr(ctx.manager, "_providers", None) is not None:
            # restore the registry ONLY on the session manager — module-
            # scoped harnesses swap in their own manager for the module
            ctx.manager._providers = old_registry
        if old_repair_manager is not None:
            ctx.repair.manager = old_repair_manager
    except Exception:
        pass


@pytest.fixture(scope="session")
def ctx(workspace):
    from coderaven.api.context import build_context, set_context

    context = build_context()
    set_context(context)
    yield context
    # CR-189 (order hygiene): no non-terminal job rows may survive a test
    # — a later test's job-manager start() recovers (dispatches) them,
    # running a stale audit concurrently with that test's own work.
    try:
        context.db.execute("UPDATE jobs SET status='failed', "
                           "error='test isolation: finalized residue' "
                           "WHERE status IN ('queued', 'running', 'paused', "
                           "'cancelling')")
    except Exception:
        pass
    context.db.close()




def disposable_snapshot(ctx, sample_repo, label="disposable"):
    """1.1.13: scenarios that need WRITTEN snapshot content use an
    independent disposable snapshot (private tree copy + own repository row
    + a fresh snapshot). The session sample snapshot is shared integrity-
    gated evidence — forged rows written into it contaminated every later
    audit under shuffled order (root cause of the 'snapshot 1 integrity
    check failed' failure cluster)."""
    from tests.conftest import private_source_copy

    rid, _priv = private_source_copy(ctx, sample_repo)
    return ctx.snapshots.create(rid, label=label)


def register_real_row(ctx, snap_id, rel, body, language="Python"):
    """Register a snapshot file row carrying the REAL content hash so the
    disposable snapshot stays integrity-valid (no manufactured hashes)."""
    import hashlib as _h

    data = body.encode("utf-8")
    ctx.db.execute(
        "INSERT OR REPLACE INTO files (snapshot_id, path, content_hash, size, "
        "language, excluded, binary, status) VALUES (?, ?, ?, ?, ?, 0, 0, 'active')",
        (snap_id, rel, _h.sha256(data).hexdigest(), len(data), language))


_PRIVATE_COPIES: dict = {}


def private_source_copy(ctx, sample_repo, reuse: bool = True):
    """1.1.13 (CR-169 follow-up): the session sample working copy is SHARED
    evidence. Tests that need extended content copy the tree into a PRIVATE
    directory with its OWN repository row — the session tree is never
    mutated, so any later snapshot creation reproduces the original
    manifest (this was the root cause of the shuffled-order failure storm:
    tests wrote into the shared tree and every later snapshot inherited
    the mutation).

    With ``reuse=True`` (default) the private copy is created ONCE PER TEST
    and reused by further calls within the same test — multiple extended
    files accumulate into ONE snapshot, like the shared tree used to, while
    the autouse isolation fixture clears the cache between tests."""
    import shutil
    import time as _t

    key = str(sample_repo["path"])
    if reuse and key in _PRIVATE_COPIES:
        return _PRIVATE_COPIES[key]
    tag = f"priv-src-{int(_t.time() * 1e6)}"
    priv = Path(ctx.config.repos_dir).parent / tag
    shutil.copytree(sample_repo["path"], priv, dirs_exist_ok=True)
    rid = ctx.db.insert("repositories", dict(
        name=tag, source_type="local", local_path=str(priv),
        created_at=_t.time(), updated_at=_t.time()))
    pair = (rid, priv)
    if reuse:
        _PRIVATE_COPIES[key] = pair
    return pair


@pytest.fixture(autouse=True)
def _sample_repo_view_isolation(sample_repo):
    """Function-scoped isolation of the SESSION sample_repo dict: a test
    that repoints snapshot_id gets its private view for the test's
    duration; the session view is restored afterwards (repointing was the
    second half of the shuffled-order pollution)."""
    saved = dict(sample_repo)
    _PRIVATE_COPIES.clear()  # per-test accumulation starts fresh
    yield sample_repo
    _PRIVATE_COPIES.clear()
    sample_repo.clear()
    sample_repo.update(saved)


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
    """Run one audit job to completion synchronously via the job manager.

    1.1.11 (CR-144): startup recovery dispatches queued jobs itself, so
    the helper must NOT also call engine.run_job directly — that
    double-executed every queued audit (duplicate analyzer results, doubled
    findings). The manager is the single runner; this helper waits."""
    import asyncio
    import time as _time

    async def _run():
        # IR-076 (1.1.17): startup recovery dispatches QUEUED jobs — a job
        # left queued by an EARLIER test would be swept up here and run
        # CONCURRENTLY with this test's audit (its constrained requests
        # landing in this test's fixture window — the CR-116 disabled-arm
        # false positive). Leftovers are cancelled before the manager
        # starts; each test's own job is enqueued explicitly.
        stale = ctx.db.query(
            "SELECT id FROM jobs WHERE status IN ('queued','running',"
            "'paused','cancelling') AND id != ?", (job_id,))
        for s in stale:
            ctx.db.update("jobs", s["id"], {
                "status": "cancelled", "cancel_requested": 1,
                "error": "harness: stale job cancelled before the next "
                         "audit window", "finished_at": _time.time()})
        await ctx.job_manager.start()
        # paused/queued jobs that recovery did not schedule are enqueued
        # here (the manager is the single runner)
        row0 = ctx.db.query_one(
            "SELECT status FROM jobs WHERE id = ?", (job_id,))
        if row0 is not None and row0["status"] in ("queued", "paused"):
            ctx.job_manager.enqueue(job_id)
        t0 = _time.monotonic()
        while _time.monotonic() - t0 < timeout:
            await asyncio.sleep(0.05)
            row = ctx.db.query_one(
                "SELECT status FROM jobs WHERE id = ?", (job_id,))
            if row is None or row["status"] in (
                    "completed", "failed", "cancelled", "paused"):
                break
        ctx.job_manager._shutdown = True
        await ctx.job_manager.shutdown()

    asyncio.run(_run())
    row = ctx.db.query_one("SELECT * FROM jobs WHERE id = ?", (job_id,))
    assert row is not None
    return dict(row)

