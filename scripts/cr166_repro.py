"""CR-166 reproduction: does the delivered 1.1.11 E2E actually inspect anything?

Runs the SAME station E2E flow as tests/test_e2e_station.py and dumps the
authoritative records: agent_runs status/finish notes, coverage states,
batch-validation events. Observation, not assertion.
"""
from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, "/home/z/my-project/repo")

from tests.e2e_fixture_server import start_fixture


async def main() -> None:
    import os
    import shutil
    import tempfile

    from coderaven.config import AIProviderConfig
    from coderaven.ai.manager import ProviderManager
    from coderaven.api.context import build_context, set_context

    server, state, port = start_fixture()
    ws = Path(tempfile.mkdtemp(prefix="cr166-"))
    (ws / "data").mkdir(); (ws / "repos").mkdir(); (ws / "work").mkdir()
    empty_cfg = ws / "coderaven.yaml"
    empty_cfg.write_text(
        'server:\n  host: "127.0.0.1"\n  port: 18993\nproviders: []\n'
        'testing:\n  sandbox: "host"\n  allow_weak_sandbox: true\n',
        encoding="utf-8")
    for k, v in (("CODERAVEN_CONFIG", str(empty_cfg)),
                 ("CODERAVEN_DATABASE__PATH", str(ws / "data" / "s.db")),
                 ("CODERAVEN_WORK_DIR", str(ws / "work")),
                 ("CODERAVEN_REPOS_DIR", str(ws / "repos"))):
        os.environ[k] = v
    ctx = build_context()
    set_context(ctx)
    cfg = ctx.config
    cfg.providers.append(AIProviderConfig(
        name="fixture", type="openai_compatible",
        base_url=f"http://127.0.0.1:{port}/v1",
        default_model="fixture-model", enabled=True,
        context_length=32768, timeout=600.0))
    cfg.audit.max_concurrent_agents = 1
    cfg.audit.max_concurrent_jobs = 1
    cfg.audit.enable_verification = True
    cfg.audit.context_token_reserve = 0.5
    cfg.audit.agent_output_max_tokens = 4096
    cfg.audit.response_mode = "batch"
    cfg.manager = ProviderManager(cfg, ctx.db, ctx.events)
    ctx.manager = cfg.manager

    from coderaven.core.jobs import JobManager
    from coderaven.repo import ingest

    src = ws / "src"
    (src / "app").mkdir(parents=True)
    (src / "app" / "auth.py").write_text(
        "import subprocess\n\n\ndef run_tool(cmd):\n"
        "    return subprocess.run(cmd, shell=True)\n")
    local = ingest.ingest_local(str(src), Path(ctx.config.repos_dir), "cr166")
    rid = ctx.db.insert("repositories", {
        "name": "cr166", "source_type": "local", "local_path": str(local),
        "created_at": time.time(), "updated_at": time.time()})
    sid = ctx.snapshots.create(rid, label="cr166")
    job_id = ctx.db.insert("jobs", {
        "repo_id": rid, "snapshot_id": sid, "mode": "full_repository",
        "status": "queued",
        "config_json": json.dumps({"review_profile": "exhaustive_audit",
                                   "run_tests": False}),
        "checkpoint_json": "{}", "created_at": time.time()})
    mgr = JobManager(ctx.db, ctx.events, ctx.engine_factory, max_concurrent=1)

    async def scenario():
        await mgr.start()
        t0 = time.monotonic()
        row = None
        while time.monotonic() - t0 < 600:
            await asyncio.sleep(0.5)
            row = ctx.db.query_one(
                "SELECT status, error, progress FROM jobs WHERE id = ?",
                (job_id,))
            if row["status"] in ("completed", "failed", "cancelled"):
                break
        mgr._shutdown = True
        await mgr.shutdown()
        return row

    row = await scenario()
    print("JOB:", dict(row), flush=True)

    runs = ctx.db.query(
        "SELECT agent_role, status, calls, prompt_tokens, completion_tokens "
        "FROM agent_runs WHERE job_id = ?", (job_id,))
    print("AGENT_RUNS:", json.dumps([dict(r) for r in runs], indent=1),
          flush=True)
    cov = ctx.db.query(
        "SELECT file_path, ai_state, agents_json FROM coverage "
        "WHERE job_id = ?", (job_id,))
    print("COVERAGE:", json.dumps([dict(r) for r in cov], indent=1)[:3000],
          flush=True)
    fails = ctx.db.query(
        "SELECT stage, level, message FROM job_events WHERE job_id = ? AND "
        "(level = 'error' OR message LIKE '%validation%' OR message LIKE "
        "'%failed%') ORDER BY id LIMIT 20", (job_id,))
    print("FAILURE_EVENTS:", flush=True)
    for e in fails:
        print(f"  [{e['stage']}] {e['message'][:220]}", flush=True)
    ck = json.loads(ctx.db.query_one(
        "SELECT checkpoint_json FROM jobs WHERE id = ?",
        (job_id,))["checkpoint_json"])
    summary = (ck.get("stage_data") or {}).get("summarize") or {}
    print("SUMMARY:", json.dumps(summary)[:600], flush=True)
    findings = ctx.db.query(
        "SELECT COUNT(*) AS n, origin_type FROM findings WHERE job_id = ? "
        "GROUP BY origin_type", (job_id,))
    print("FINDINGS:", [dict(f) for f in findings], flush=True)
    se = ctx.db.query(
        "SELECT * FROM structured_events WHERE job_id = ? ORDER BY id LIMIT 6",
        (job_id,))
    for r in se:
        d = dict(r)
        payload = d.get("payload_json") or d.get("data_json") or ""
        print("STRUCTURED_EVENT:", str(d)[:200], "||",
              str(payload)[:800], flush=True)
    print("HTTP_REQUESTS:", len(state.requests), flush=True)
    kinds = {}
    for r in state.requests:
        kinds[r.get("response_kind")] = kinds.get(r.get("response_kind"), 0) + 1
    print("REQUEST_KINDS:", kinds, flush=True)
    try:
        ctx.db.close()
    except Exception:
        pass
    shutil.rmtree(ws, ignore_errors=True)
    server.shutdown()


if __name__ == "__main__":
    asyncio.run(main())
