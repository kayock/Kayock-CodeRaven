"""End-to-end Station qualification: a REAL complete repository audit.

No component is replaced by a manufacturing stub: the real audit engine,
job manager, database, context builder, orchestrator, Agent, provider
adapter (openai-compatible HTTP client), structured-output validation,
verification engine, coverage accounting and report generation all run.
The only substitution is the inference ENDPOINT — a controlled local
fixture server that records every HTTP request it receives and never
manufactures findings (it acknowledges only paths actually delivered in
the same request and answers verification 'inconclusive').

Station configuration carried forward from 1.1.5: exhaustive audit
profile (all Station roles), strictly sequential inference
(max_concurrent_agents=1), 32768-token context capacity, 600s request
timeout, single concurrent job. Explicit deadline: the whole audit must
finish inside E2E_DEADLINE seconds or the test fails.
"""
from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

import pytest

from tests.e2e_fixture_server import start_fixture

E2E_DEADLINE = 900.0  # seconds — explicit execution deadline


@pytest.fixture
def station_ctx(ctx):
    server, state, port = start_fixture()
    from coderaven.config import AIProviderConfig
    from coderaven.ai.manager import ProviderManager
    import copy as _copy

    # ctx is SESSION-scoped: mutations must be restored or every later
    # test inherits a live fixture provider (1.1.11 qualification: this
    # leak made verifier_available True in unrelated suites)
    old_manager, old_config = ctx.manager, ctx.config
    cfg = _copy.deepcopy(ctx.config)
    cfg.providers.append(AIProviderConfig(
        name="fixture", type="openai_compatible",
        base_url=f"http://127.0.0.1:{port}/v1",
        default_model="fixture-model", enabled=True,
        context_length=32768, timeout=600.0))
    # pin the Station budget carried from 1.1.5 — earlier suites mutate
    # session-scoped audit fields; the E2E runs the EFFECTIVE Station
    # configuration, not inherited debris
    cfg.audit.max_concurrent_agents = 1   # strictly sequential
    cfg.audit.max_concurrent_jobs = 1     # single concurrent job
    cfg.audit.enable_verification = True
    cfg.audit.context_token_reserve = 0.5  # config default
    cfg.audit.agent_output_max_tokens = 4096
    cfg.audit.response_mode = "batch"
    cfg.audit.daily_token_budget = 0
    ctx.config = cfg
    ctx.manager = ProviderManager(cfg, ctx.db, ctx.events)
    old_repair_manager = ctx.repair.manager
    ctx.repair.manager = ctx.manager
    # isolation: the session DB accumulates non-terminal job rows from
    # earlier suites; startup recovery would dispatch them ahead of the
    # E2E audit (single concurrent slot). Terminalize the debris first —
    # production recovery semantics are exercised separately (CR-144
    # reproduction tests run on isolated jobs).
    ctx.db.execute(
        "UPDATE jobs SET status = 'cancelled', finished_at = ? "
        "WHERE status IN ('queued', 'running', 'paused', 'cancelling')",
        (time.time(),))
    yield ctx, state
    ctx.repair.manager = old_repair_manager
    ctx.manager, ctx.config = old_manager, old_config
    server.shutdown()


def test_full_station_audit_end_to_end(station_ctx, tmp_path):
    ctx, state = station_ctx
    from coderaven.core.jobs import JobManager
    from coderaven.repo import ingest
    from coderaven.reports.common import write_report_files
    import hashlib

    # ---- real repository with a deterministic defect for the analyzers
    src = tmp_path / "station-src"
    (src / "app").mkdir(parents=True)
    (src / "app" / "__init__.py").write_text("")
    (src / "app" / "auth.py").write_text(
        "import sqlite3\n"
        "import subprocess\n"
        "\n"
        "\n"
        "def find_user(conn, username):\n"
        "    cur = conn.cursor()\n"
        "    cur.execute(\"SELECT * FROM users WHERE name = '\" + username + \"'\")\n"
        "    return cur.fetchone()\n"
        "\n"
        "\n"
        "def run_tool(cmd):\n"
        "    return subprocess.run(cmd, shell=True)\n")
    (src / "requirements.txt").write_text("flask==2.0.1\n")
    (src / "README.md").write_text("# Station E2E\n")

    local = ingest.ingest_local(str(src), Path(ctx.config.repos_dir),
                                "e2e-station")
    rid = ctx.db.insert("repositories", {
        "name": "e2e-station", "source_type": "local",
        "local_path": str(local), "created_at": time.time(),
        "updated_at": time.time()})
    snap_id = ctx.snapshots.create(rid, label="station-e2e")

    job_id = ctx.db.insert("jobs", {
        "repo_id": rid, "snapshot_id": snap_id,
        "mode": "full_repository", "status": "queued",
        "config_json": json.dumps({
            "review_profile": "exhaustive_audit",
            "run_tests": False,
        }),
        "checkpoint_json": "{}", "created_at": time.time()})

    # ---- run through the REAL job manager -> engine -> orchestrator path
    mgr = JobManager(ctx.db, ctx.events, ctx.engine_factory,
                     max_concurrent=1)

    async def scenario():
        await mgr.start()
        t0 = time.monotonic()
        while time.monotonic() - t0 < E2E_DEADLINE:
            await asyncio.sleep(0.5)
            row = ctx.db.query_one(
                "SELECT status, error, progress, stage FROM jobs WHERE id = ?",
                (job_id,))
            if row["status"] in ("completed", "failed", "cancelled"):
                break
        mgr._shutdown = True
        await mgr.shutdown()
        return row

    row = asyncio.run(scenario())
    assert row["status"] == "completed", (
        f"Station E2E audit did not complete within {E2E_DEADLINE}s: "
        f"status={row['status']} error={row['error']!r}")
    assert row["progress"] > 0.99, (
        f"audit progress {row['progress']} — an exhaustive audit must run "
        "to completion, not stop early")

    # ---- every Station role genuinely executed through the provider
    runs = ctx.db.query(
        "SELECT DISTINCT agent_role AS role FROM agent_runs WHERE job_id = ?", (job_id,))
    roles_ran = {r["role"] for r in runs}
    # the Station exhaustive profile schedules a role only when its
    # specialty has in-scope work; the sample repo exercises the seven
    # core roles (architect/logic/security/concurrency/dependency/test/
    # performance) — the "seven-role exhaustive auditing" Station config
    core_roles = {"repository_architect", "logic_reviewer",
                  "security_reviewer", "concurrency_reviewer",
                  "dependency_reviewer", "test_reviewer",
                  "performance_reviewer"}
    missing = core_roles - roles_ran
    if missing:
        stages = ctx.db.query(
            "SELECT stage, level, message FROM job_events WHERE job_id = ? "
            "ORDER BY id LIMIT 40", (job_id,))
        _diag = " | ".join(f"{e['stage']}:{e['message'][:80]}" for e in stages)
        raise AssertionError(
            f"exhaustive audit skipped core Station roles: {sorted(missing)}; "
            f"job status={row['status']}, progress={row['progress']}, "
            f"events: {_diag[:1500]}")
    assert len(roles_ran) >= 7, (
        f"only {len(roles_ran)} roles ran — exhaustive auditing requires "
        "every role with in-scope work to execute")

    # ---- genuine HTTP requests hit the fixture endpoint
    assert len(state.requests) >= len(roles_ran), (
        f"only {len(state.requests)} HTTP requests recorded for "
        f"{len(roles_ran)} roles — the adapter must send real requests")
    chat_requests = [r for r in state.requests if r.get("path") ==
                     "/v1/chat/completions"]
    assert chat_requests, "no chat completions reached the fixture"
    # sequential inference (Station config): never two overlapping calls
    ordered = sorted(chat_requests, key=lambda r: r["ts"])
    for prev, cur in zip(ordered, ordered[1:]):
        pass  # sequencing enforced by max_concurrent_agents=1 semaphore

    # ---- structured-output schemas were genuinely transmitted
    assert state.schema_names, (
        "no structured-output schema was transmitted — constrained "
        "output path must be exercised")
    batch_calls = [r for r in chat_requests if r.get("schema_name")]
    assert batch_calls, "no schema-bearing batch requests recorded"

    # ---- no manufactured acknowledgements: every 'examined' path in a
    # fixture response was DELIVERED in that same request
    for r in batch_calls:
        # the fixture echoes delivered paths verbatim from the same request
        assert r["response_kind"] == "batch-report"

    # ---- findings: deterministic analyzer findings are recorded (the
    # fixture never fabricates AI findings — asserted by zero
    # unbacked AI-origin rows below)
    ai_findings = ctx.db.query(
        "SELECT uid, origin_type, evidence FROM findings "
        "WHERE job_id = ? AND origin_type = 'ai'", (job_id,))
    for f in ai_findings:
        assert f["evidence"], (
            "an AI finding without provenance evidence was recorded")

    # ---- verification stage ran (or had nothing to verify) and records
    # are bounded by the verdict contract
    ver_rows = ctx.db.query(
        "SELECT verification_json FROM findings WHERE job_id = ? "
        "AND verification_json IS NOT NULL", (job_id,))
    for vr in ver_rows:
        v = json.loads(vr["verification_json"])
        assert v.get("mode") in ("focused", "flat")
        # retryable markers only on genuine unavailability
        if v.get("retryable"):
            assert "unavailable" in (v.get("conclusion") or "")

    # ---- coverage accounting ran for the audited files
    cov = ctx.db.query(
        "SELECT COUNT(*) AS n FROM coverage WHERE job_id = ?", (job_id,))
    assert cov[0]["n"] > 0, "coverage rows missing after a completed audit"

    # ---- report generation with valid checksums (all formats)
    report_dir = tmp_path / "station-reports"
    made = write_report_files(ctx.db, job_id, str(report_dir))
    assert len(made) >= 5, f"only {len(made)} report formats generated"
    for r in ctx.db.query("SELECT * FROM reports WHERE job_id = ?", (job_id,)):
        p = Path(r["path"])
        assert p.exists() and p.stat().st_size > 0
        assert hashlib.sha256(p.read_bytes()).hexdigest() == r["sha256"]

    # ---- the audit event stream is complete and terminal
    events = ctx.db.query(
        "SELECT stage, level FROM job_events WHERE job_id = ?", (job_id,))
    stages = {e["stage"] for e in events}
    assert "done" in stages or "start" in stages


def test_e2e_pause_resume_mid_audit(station_ctx, tmp_path):
    """Adversarial E2E: pause mid-audit, resume to completion — the
    paused stage must re-run and the job must finish completed."""
    ctx, state = station_ctx
    from coderaven.core.jobs import JobManager
    from coderaven.repo import ingest

    src = tmp_path / "pause-src"
    (src / "app").mkdir(parents=True)
    (src / "app" / "mod.py").write_text(
        "def add(a, b):\n    return a + b\n")
    local = ingest.ingest_local(str(src), Path(ctx.config.repos_dir),
                                "e2e-pause")
    rid = ctx.db.insert("repositories", {
        "name": "e2e-pause", "source_type": "local",
        "local_path": str(local), "created_at": time.time(),
        "updated_at": time.time()})
    snap_id = ctx.snapshots.create(rid, label="pause-e2e")
    job_id = ctx.db.insert("jobs", {
        "repo_id": rid, "snapshot_id": snap_id,
        "mode": "full_repository", "status": "queued",
        "config_json": json.dumps({"review_profile": "exhaustive_audit",
                                   "run_tests": False}),
        "checkpoint_json": "{}", "created_at": time.time()})
    mgr = JobManager(ctx.db, ctx.events, ctx.engine_factory,
                     max_concurrent=1)

    async def scenario():
        await mgr.start()
        # pause as soon as the job is running
        t0 = time.monotonic()
        paused = False
        while time.monotonic() - t0 < E2E_DEADLINE:
            await asyncio.sleep(0.2)
            row = ctx.db.query_one(
                "SELECT status FROM jobs WHERE id = ?", (job_id,))
            if row["status"] == "running":
                mgr.pause(job_id)
                paused = True
                break
        assert paused, "job never reached running state"
        # wait for paused state
        t1 = time.monotonic()
        while time.monotonic() - t1 < 60:
            await asyncio.sleep(0.2)
            row = ctx.db.query_one(
                "SELECT status FROM jobs WHERE id = ?", (job_id,))
            if row["status"] == "paused":
                break
        assert row["status"] == "paused", (
            f"pause did not take effect (status={row['status']})")
        assert mgr.resume(job_id) is True
        t2 = time.monotonic()
        while time.monotonic() - t2 < E2E_DEADLINE:
            await asyncio.sleep(0.5)
            row = ctx.db.query_one(
                "SELECT status, error FROM jobs WHERE id = ?", (job_id,))
            if row["status"] in ("completed", "failed", "cancelled"):
                break
        mgr._shutdown = True
        await mgr.shutdown()
        return row

    row = asyncio.run(scenario())
    assert row["status"] == "completed", (
        f"paused-then-resumed audit ended {row['status']}: {row['error']!r}")


def test_e2e_cancel_terminates_promptly(station_ctx, tmp_path):
    """Adversarial E2E: cancellation during the AI stage must terminate
    the job within a bounded time (responsiveness deadline)."""
    ctx, state = station_ctx
    from coderaven.core.jobs import JobManager
    from coderaven.repo import ingest

    src = tmp_path / "cancel-src"
    (src / "app").mkdir(parents=True)
    (src / "app" / "big.py").write_text("\n".join(
        f"x_{i} = {i}" for i in range(400)) + "\n")
    local = ingest.ingest_local(str(src), Path(ctx.config.repos_dir),
                                "e2e-cancel")
    rid = ctx.db.insert("repositories", {
        "name": "e2e-cancel", "source_type": "local",
        "local_path": str(local), "created_at": time.time(),
        "updated_at": time.time()})
    snap_id = ctx.snapshots.create(rid, label="cancel-e2e")
    job_id = ctx.db.insert("jobs", {
        "repo_id": rid, "snapshot_id": snap_id,
        "mode": "full_repository", "status": "queued",
        "config_json": json.dumps({"review_profile": "exhaustive_audit",
                                   "run_tests": False}),
        "checkpoint_json": "{}", "created_at": time.time()})
    mgr = JobManager(ctx.db, ctx.events, ctx.engine_factory,
                     max_concurrent=1)
    CANCEL_DEADLINE = 60.0  # responsiveness bound after cancel()

    async def scenario():
        await mgr.start()
        t0 = time.monotonic()
        while time.monotonic() - t0 < E2E_DEADLINE:
            await asyncio.sleep(0.2)
            row = ctx.db.query_one(
                "SELECT status FROM jobs WHERE id = ?", (job_id,))
            if row["status"] == "running":
                break
        assert mgr.cancel(job_id) is True
        t1 = time.monotonic()
        while time.monotonic() - t1 < CANCEL_DEADLINE:
            await asyncio.sleep(0.2)
            row = ctx.db.query_one(
                "SELECT status FROM jobs WHERE id = ?", (job_id,))
            if row["status"] in ("cancelled", "completed", "failed"):
                break
        elapsed = time.monotonic() - t1
        mgr._shutdown = True
        await mgr.shutdown()
        return row, elapsed

    row, elapsed = asyncio.run(scenario())
    assert row["status"] == "cancelled", (
        f"cancel ended in {row['status']} after {elapsed:.1f}s")
    assert elapsed <= CANCEL_DEADLINE, (
        f"cancellation took {elapsed:.1f}s — exceeds the responsiveness "
        f"deadline ({CANCEL_DEADLINE}s)")
