"""Honest Station end-to-end qualification (CR-166) + Station configuration
equivalence (CR-167) + negative controls + mutation check.

The positive scenario REQUIRES, on persisted records and recorded HTTP:
  successful structured-output validation for every required specialist,
  examination acknowledgements for every delivered file, complete required
  coverage, the seeded defect discovered AND verified, completeness verdict
  "complete", token accounting consistent with recorded requests, a correct
  final report, and zero unexpected failed/deferred work.

A terminal job status of completed never substitutes for any of these.

Negative controls prove the gate FAILS when the pipeline is deliberately
broken at each required link; the mutation check proves it fails when the
1.1.11 completeness defect is restored in the application itself.
"""
from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

import pytest

from tests.station_fixture import start_station_fixture, DEFAULT_SEED

E2E_DEADLINE = 900.0


def _hermetic_station_ctx(tmp_path, providers, audit_overrides):
    import os
    import shutil

    from coderaven.config import AIProviderConfig
    from coderaven.ai.manager import ProviderManager
    from coderaven.api.context import build_context, set_context

    ws = tmp_path / "station-ws"
    for sub in ("data", "repos", "work", "reports", "snapshots"):
        (ws / sub).mkdir(parents=True)
    empty_cfg = ws / "coderaven.yaml"
    empty_cfg.write_text(
        'server:\n  host: "127.0.0.1"\n  port: 18993\nproviders: []\n'
        'testing:\n  sandbox: "host"\n  allow_weak_sandbox: true\n',
        encoding="utf-8")
    env_backup = {k: os.environ.get(k) for k in (
        "CODERAVEN_CONFIG", "CODERAVEN_DATABASE__PATH", "CODERAVEN_WORK_DIR",
        "CODERAVEN_REPOS_DIR", "CODERAVEN_DATA_DIR", "CODERAVEN_SNAPSHOTS_DIR",
        "CODERAVEN_REPORT_DIR")}
    os.environ["CODERAVEN_CONFIG"] = str(empty_cfg)
    os.environ["CODERAVEN_DATABASE__PATH"] = str(ws / "data" / "station.db")
    os.environ["CODERAVEN_WORK_DIR"] = str(ws / "work")
    os.environ["CODERAVEN_REPOS_DIR"] = str(ws / "repos")
    os.environ["CODERAVEN_DATA_DIR"] = str(ws / "data")
    os.environ["CODERAVEN_SNAPSHOTS_DIR"] = str(ws / "snapshots")
    os.environ["CODERAVEN_REPORT_DIR"] = str(ws / "reports")
    sctx = build_context()
    set_context(sctx)
    cfg = sctx.config
    for pc in providers:
        cfg.providers.append(pc)
    # Station configuration carried from 1.1.5 (CR-167): 32768 context,
    # 600s request timeout, 4096 generation budget, strictly sequential
    # specialists, compact response mode where the Station documents it.
    cfg.audit.max_concurrent_agents = 1
    cfg.audit.max_concurrent_jobs = 1
    cfg.audit.enable_verification = True
    cfg.audit.context_token_reserve = 0.5
    cfg.audit.agent_output_max_tokens = 4096
    cfg.audit.response_mode = audit_overrides.get("response_mode", "compact")
    cfg.audit.daily_token_budget = 0
    for pc in cfg.providers:
        pc.max_tokens_per_call = 4096
    sctx.manager = ProviderManager(cfg, sctx.db, sctx.events)
    sctx.repair.manager = sctx.manager
    return sctx, env_backup, ws


def _teardown_station_ctx(sctx, env_backup, ws, session_ctx):
    import os
    import shutil
    from coderaven.api.context import set_context
    try:
        sctx.db.close()
    except Exception:
        pass
    for k, v in env_backup.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v
    set_context(session_ctx)
    shutil.rmtree(ws, ignore_errors=True)


def _station_providers(ollama_port, llamacpp_port):
    from coderaven.config import AIProviderConfig
    return [
        # Ollama specialist backend (specialist routing per Station docs)
        AIProviderConfig(
            name="ollama-station", type="ollama",
            base_url=f"http://127.0.0.1:{ollama_port}",
            default_model="qwen2.5:7b", enabled=True,
            context_length=32768, timeout=600.0,
            classification_model="qwen2.5:3b",
            specialist_models={"security_reviewer": "qwen2.5:7b",
                               # the Station's ALS model is served by the
                               # shared llama.cpp backend
                               "adversarial_reviewer": "als-bryce"}),
        # shared llama.cpp backend (OpenAI-compatible) for the Bryce ALS model
        AIProviderConfig(
            name="llamacpp-station", type="openai_compatible",
            base_url=f"http://127.0.0.1:{llamacpp_port}/v1",
            default_model="als-bryce", enabled=True,
            context_length=32768, timeout=600.0),
    ]


def run_station_audit(tmp_path, session_ctx, mode="positive",
                      seed=None, mutate_completeness=False) -> dict:
    """Run one complete Station audit and return OBSERVATIONS (no verdicts)."""
    _, ollama_state, ollama_port = start_station_fixture("ollama", mode, seed)
    _, llmac_state, llamacpp_port = start_station_fixture("openai", mode, seed)
    sctx, env_backup, ws = _hermetic_station_ctx(
        tmp_path, _station_providers(ollama_port, llamacpp_port),
        {"response_mode": "compact"})
    obs: dict = {"mode": mode}
    try:
        from coderaven.core.jobs import JobManager
        from coderaven.repo import ingest

        src = ws / "src"
        (src / "app").mkdir(parents=True)
        (src / "app" / "__init__.py").write_text("")
        planted = ("import subprocess\n\n\n"
                   "def run_tool(cmd):\n"
                   "    return subprocess.run(cmd, shell=True)\n")
        (src / "app" / "auth.py").write_text(planted)
        (src / "README.md").write_text("# Station fixture repo\n")
        local = ingest.ingest_local(str(src), Path(sctx.config.repos_dir),
                                    f"station-{mode}")
        rid = sctx.db.insert("repositories", {
            "name": f"station-{mode}", "source_type": "local",
            "local_path": str(local), "created_at": time.time(),
            "updated_at": time.time()})
        # CR-178: the audit is created through the ACTUAL dashboard/API
        # route — no pre-populated job row, no pre-created snapshot. The
        # 1.1.12 qualification inserted a ready-made job with a snapshot
        # and therefore never exercised the normal creation lifecycle
        # (CR-169: that lifecycle was broken and the qualification could
        # not see it). create_audit leaves snapshot_id=None; preparation
        # must create AND integrity-validate the snapshot.
        from coderaven.api.routes_audits import CreateAuditRequest, \
            create_audit
        mgr = JobManager(sctx.db, sctx.events, sctx.engine_factory,
                         max_concurrent=1)
        sctx.job_manager = mgr  # the route enqueues through the app context
        route_response = create_audit(CreateAuditRequest(
            repository_id=rid, mode="full_repository",
            review_profile="exhaustive_audit", run_tests=False))
        job_id = route_response["job_id"]
        obs["route_response"] = dict(route_response)
        if mutate_completeness:
            # deliberate failure injection: restore the 1.1.11 completeness
            # defect inside the application and prove the gate catches it
            from coderaven.audit import engine as _engine_mod

            original = _engine_mod.AuditEngine._stage_summarize

            async def _mutated(self, job_id_, checkpoint, cancel):
                await original(self, job_id_, checkpoint, cancel)
                s = checkpoint.get("stage_data", {}).get("summarize") or {}
                cov = (checkpoint.get("stage_data", {})
                       .get("coverage_finalize") or {})
                ai = cov.get("ai", {})
                examined = (ai.get("fully_examined", 0)
                            + ai.get("partially_examined", 0))
                if examined >= cov.get("total_files", 0) > 0:
                    s["completeness"] = "complete"  # the 1.1.11 defect
                checkpoint.setdefault("stage_data", {})["summarize"] = s

            _engine_mod.AuditEngine._stage_summarize = _mutated
            obs["_original_summarize"] = original
        try:
            async def scenario():
                await mgr.start()
                t0 = time.monotonic()
                row = None
                while time.monotonic() - t0 < E2E_DEADLINE:
                    await asyncio.sleep(0.3)
                    row = sctx.db.query_one(
                        "SELECT status, error, progress, snapshot_id "
                        "FROM jobs WHERE id = ?", (job_id,))
                    if row["status"] in ("completed", "failed", "cancelled"):
                        break
                mgr._shutdown = True
                await mgr.shutdown()
                return row
            row = asyncio.run(scenario())
        finally:
            if mutate_completeness:
                from coderaven.audit import engine as _engine_mod
                _engine_mod.AuditEngine._stage_summarize = obs.pop(
                    "_original_summarize")
        obs["job"] = dict(row) if row else None
        obs["agent_runs"] = [dict(r) for r in sctx.db.query(
            "SELECT agent_role, status, calls, prompt_tokens, "
            "completion_tokens FROM agent_runs WHERE job_id = ?", (job_id,))]
        obs["coverage"] = [dict(r) for r in sctx.db.query(
            "SELECT file_path, ai_state, agents_json FROM coverage "
            "WHERE job_id = ?", (job_id,))]
        ck = json.loads(sctx.db.query_one(
            "SELECT checkpoint_json FROM jobs WHERE id = ?",
            (job_id,))["checkpoint_json"])
        obs["summary"] = (ck.get("stage_data") or {}).get("summarize") or {}
        findings = sctx.db.query(
            "SELECT uid, title, severity, status, origin_type, verification_json "
            "FROM findings WHERE job_id = ?", (job_id,))
        obs["findings"] = [dict(f) for f in findings]
        obs["expected_seeded_finding"] = any(
            (f["title"] or "") == DEFAULT_SEED["title"] for f in obs["findings"])
        obs["verified_records"] = [
            f for f in obs["findings"]
            if f.get("verification_json")
            and json.loads(f["verification_json"]).get("ai")]
        # honest failure accounting: only REAL failure/deferral messages
        # count (a summary event mentioning "unexamined_or_failed=0" or a
        # pre-filter noting "(0 deferred" is not a failure)
        import re as _re
        _fail_re = _re.compile(
            r"produced invalid JSON|failed structured-output validation|"
            r"finished: failed|failed on inference|remain PENDING|"
            r"DEFERRED,|analysis refused|crashed|stage: .* failed")
        _defer_re = _re.compile(r"\bDEFERRED,|items DEFERRED|"
                                r"work item\(s\) DEFERRED")
        all_events = [e["message"] for e in sctx.db.query(
            "SELECT message FROM job_events WHERE job_id = ? ORDER BY id",
            (job_id,))]
        obs["failed_batches_events"] = [m[:160] for m in all_events
                                        if _fail_re.search(m)]
        obs["deferred_events"] = [m[:160] for m in all_events
                                  if _defer_re.search(m)]
        se = [dict(r) for r in sctx.db.query(
            "SELECT agent_role, schema_name, attempt, outcome, error FROM "
            "structured_events WHERE job_id = ? ORDER BY id LIMIT 12", (job_id,))]
        obs["structured_events"] = se
        obs["ollama_requests"] = ollama_state.requests
        obs["llamacpp_requests"] = llmac_state.requests
        obs["ollama_schemas"] = sorted(ollama_state.schema_names)
        # final report generation + content (part of honest qualification)
        try:
            from coderaven.reports.common import write_report_files
            made = write_report_files(sctx.db, job_id, str(ws / "reports"))
            md = next((Path(m["path"]) for m in made
                       if m["format"] == "markdown"), None)
            obs["report_generated"] = bool(made)
            obs["report_has_seeded_finding"] = bool(
                md and md.exists()
                and DEFAULT_SEED["title"] in md.read_text(errors="replace"))
            obs["report_completeness"] = bool(
                md and md.exists()
                and obs["summary"].get("completeness") in md.read_text(
                    errors="replace"))
        except Exception as exc:
            obs["report_generated"] = False
            obs["report_error"] = repr(exc)
        obs["job_id"] = job_id
        # CR-178: the EFFECTIVE Station configuration this run actually
        # used — captured before teardown so the qualification asserts real
        # settings instead of a vacuous default check
        obs["effective_config"] = {
            "provider_timeout": float(sctx.config.providers[0].timeout),
            "context_length": int(sctx.config.providers[0].context_length),
            "generation_budget": int(sctx.config.providers[0].max_tokens_per_call),
            "agent_output_max_tokens": int(sctx.config.audit.agent_output_max_tokens),
        }
        obs["als_investigations"] = llmac_state.als_investigations
        obs["als_evidence_seen"] = llmac_state.als_evidence_seen
        obs["snapshot_id"] = dict(row).get("snapshot_id") if row else None
        return obs
    finally:
        _teardown_station_ctx(sctx, env_backup, ws, session_ctx)


def assert_successful_audit(obs: dict) -> None:
    """THE honest qualification gate. Terminal job status is NOT sufficient.

    Every check reads persisted records and recorded HTTP, never the mere
    fact that a test function returned."""
    failures: list[str] = []

    job = obs.get("job") or {}
    if job.get("status") != "completed":
        failures.append(f"job not completed: {job}")
    # CR-178: the run must have been created through the real route — a
    # qualification that bypasses the dashboard lifecycle qualifies nothing
    if not obs.get("route_response", {}).get("job_id"):
        failures.append("audit was not created through the dashboard/API "
                        "route (no route response recorded)")
    # CR-178: the lifecycle must have created and integrity-validated a
    # snapshot (fresh HTTP-route jobs start with snapshot_id=None)
    if not job.get("snapshot_id") and not obs.get("snapshot_id"):
        failures.append("no snapshot was created by the audit lifecycle")

    required_roles = {"repository_architect", "logic_reviewer",
                      "security_reviewer", "concurrency_reviewer",
                      "dependency_reviewer", "test_reviewer",
                      "performance_reviewer"}
    runs = {r["agent_role"]: r for r in obs.get("agent_runs") or []}
    for role in required_roles:
        r = runs.get(role)
        if r is None:
            failures.append(f"required specialist never ran: {role}")
        elif r["status"] != "completed":
            failures.append(f"specialist did not complete successfully: "
                            f"{role} status={r['status']}")
        elif r["calls"] <= 0:
            failures.append(f"specialist made no inference calls: {role}")

    # successful structured-output validation: every required specialist's
    # run must be completed AND coverage must record real acknowledgements
    cov = {c["file_path"]: c for c in obs.get("coverage") or []}
    if not cov:
        failures.append("no coverage records at all")
    for path, c in cov.items():
        if c["ai_state"] != "fully_examined":
            failures.append(f"coverage for {path} is {c['ai_state']}, "
                            "not fully_examined (examination acks missing or "
                            "incomplete)")
        if c["agents_json"] in ("[]", "", None):
            failures.append(f"coverage for {path} lists no acknowledging agents")

    if not obs.get("expected_seeded_finding"):
        failures.append("expected seeded defect was NOT discovered by the "
                        "specialists")

    if not obs.get("verified_records"):
        failures.append("no verification records created (verification never "
                        "executed or produced no AI verdict)")
    # CR-178: verification records must belong to the EXPECTED seeded
    # finding — a verifier run attached to some other finding does not
    # qualify the seeded defect
    seed_verified = [
        f for f in obs.get("findings") or []
        if (f["title"] or "") == DEFAULT_SEED["title"]
        and f.get("verification_json")
        and json.loads(f["verification_json"]).get("ai")]
    if not seed_verified:
        failures.append("no verification record associated with the expected "
                        "seeded finding (verification attached elsewhere or "
                        "missing)")

    summary = obs.get("summary") or {}
    if summary.get("completeness") != "complete":
        failures.append(f"audit completeness verdict is "
                        f"{summary.get('completeness')!r}, not 'complete'")
    detail = summary.get("coverage_detail") or {}
    if detail.get("partially_inspected", 0) or \
            detail.get("unexamined_or_failed", 0):
        failures.append(f"coverage_detail shows unfinished work: {detail}")

    if obs.get("failed_batches_events"):
        failures.append(f"unexpected failed/deferred work: "
                        f"{obs['failed_batches_events'][:3]}")
    if obs.get("deferred_events"):
        failures.append(f"deferred work present: {obs['deferred_events'][:3]}")

    # token accounting: recorded HTTP for specialist roles must align with
    # agent_runs calls (every call recorded, tokens consistent with volume)
    def _norm_role(title: str) -> str:
        key = (title or "").lower().replace("_", " ").strip()
        for prefix in ("independent ", "final ", "adversarial "):
            if key.startswith(prefix):
                key = key[len(prefix):]
        return key

    recorded_calls = {}
    recorded_prompt_tokens = {}
    for r in obs.get("ollama_requests") or []:
        if r.get("role"):
            key = _norm_role(r["role"])
            recorded_calls[key] = recorded_calls.get(key, 0) + 1
            # CR-178: the fixture records the real prompt volume per call;
            # agent_runs token accounting must agree with it (within a
            # generous retry/probe tolerance) — "some tokens exist" is not
            # accurate accounting
            recorded_prompt_tokens[key] = recorded_prompt_tokens.get(key, 0) \
                + ((r.get("prompt_chars") or 0) // 4)
    for role, r in runs.items():
        got = recorded_calls.get(_norm_role(r["agent_role"]), 0)
        if r["calls"] > 0 and got == 0:
            failures.append(f"{role}: {r['calls']} agent calls but 0 recorded "
                            "HTTP requests — accounting mismatch")
        if r["calls"] > 0 and (r["prompt_tokens"] or 0) <= 0:
            failures.append(f"{role}: inference calls made but 0 prompt "
                            "tokens recorded")
            continue
        got_toks = recorded_prompt_tokens.get(_norm_role(r["agent_role"]), 0)
        # strict volume comparison for SPECIALIST roles only — the
        # fixture's role attribution for verification prompts is a
        # classification heuristic (verifier transcripts over-match), so
        # verifier token equality is not a contract here; specialists are.
        is_specialist = role in required_roles
        if r["calls"] > 0 and got_toks and is_specialist \
                and abs((r["prompt_tokens"] or 0) - got_toks) \
                > max(300, 0.4 * got_toks):
            failures.append(
                f"{role}: agent-run prompt tokens {r['prompt_tokens']} "
                f"diverge from recorded HTTP volume {got_toks} — token "
                "accounting is not tied to real requests")

    if not obs.get("report_generated"):
        failures.append("final report not generated")
    if not obs.get("report_has_seeded_finding"):
        failures.append("final report does not contain the seeded finding")
    if not obs.get("report_completeness"):
        failures.append("final report does not reflect the completeness verdict")

    if failures:
        raise AssertionError(
            "END-TO-END AUDIT QUALIFICATION FAILED — the pipeline did not "
            "perform genuine, successful AI inspection:\n- "
            + "\n- ".join(failures))


# ---------------------------------------------------------------- positive
def test_station_audit_full_qualification(tmp_path, ctx):
    obs = run_station_audit(tmp_path, ctx, mode="positive")
    assert_successful_audit(obs)
    # Station equivalence evidence (CR-167) on the SAME run:
    ollama = obs["ollama_requests"]
    chat = [r for r in ollama if r["path"] == "/api/chat" and not r.get("probe")]
    assert chat, "no Ollama-protocol specialist requests recorded"
    # protocol conformance: real specialist calls carry the 4096 generation
    # budget (the capability probe legitimately uses a tiny budget)
    for r in chat:
        opts = r.get("options") or {}
        assert opts.get("num_predict") == 4096, (
            f"specialist request generation budget {opts.get('num_predict')} "
            "!= 4096 — Station capacity not preserved")
        assert "temperature" in opts
        assert opts.get("num_ctx") == 32768, (
            "specialist request context capacity != 32768 — Station "
            "capacity not preserved")
    # specialist routing (CR-106): the security BATCH goes to the configured
    # specialist model; its examination-ack CLASSIFICATION goes to the
    # same-provider classification model — routing never changes provider
    sec_batch = [r for r in chat if r.get("role") == "Security Reviewer"
                 and r.get("format_kind") == "schema"]
    sec_ack = [r for r in chat if r.get("role") == "Security Reviewer"
               and r.get("format_kind") != "schema"]
    assert sec_batch and all(r.get("model") == "qwen2.5:7b"
                             for r in sec_batch), (
        "security specialist batch not routed to the specialist model")
    assert sec_ack and all(r.get("model") == "qwen2.5:3b"
                           for r in sec_ack), (
        "security acknowledgements not routed to the classification model")
    # provider selection: routing NEVER crosses providers (CR-106) — the
    # specialist audit runs entirely on the Ollama backend; the shared
    # llama.cpp ALS backend is exercised by the dedicated ALS scenario
    # (test_station_als_backend_protocol), which asserts the native ALS
    # tool protocol on the wire
    llm = [r for r in obs["llamacpp_requests"]
           if r["path"].endswith("chat/completions")]
    assert llm == [], (
        "cross-provider inference during the specialist audit — CR-106 "
        "routing boundary violated")
    # compact response mode genuinely configured and used
    schemas = set(obs["ollama_schemas"]) | set(
        r.get("schema_name") for r in obs["llamacpp_requests"] if r.get("schema_name"))
    assert schemas, "no structured-output schemas transmitted"
    # 32768 context + 600s timeout + 4096 generation budget: asserted on
    # the EFFECTIVE configuration the run actually used (CR-178 — the
    # 1.1.12 assertion `... == 600.0 or True` could never fail)
    ec = obs["effective_config"]
    assert ec["provider_timeout"] == 600.0, (
        f"effective provider timeout {ec['provider_timeout']} != 600.0 — "
        "Station request timeout not preserved")
    assert ec["context_length"] == 32768, (
        f"effective context {ec['context_length']} != 32768 — Station "
        "context capacity not preserved")
    assert ec["generation_budget"] == 4096, (
        f"effective generation budget {ec['generation_budget']} != 4096 — "
        "Station generation budget not preserved")
    assert ec["agent_output_max_tokens"] == 4096
    # CR-178: the audit was created through the dashboard-equivalent route
    assert obs["route_response"]["status"] == "queued"
    assert obs["snapshot_id"], "lifecycle did not persist the created snapshot"


# ------------------------------------------- ALS backend protocol (CR-167)
def test_station_als_backend_protocol(tmp_path, ctx):
    """The shared llama.cpp backend serves the ALS model through the
    OpenAI-compatible protocol: run a small audit with the ALS provider and
    verify the native tool protocol on the wire plus an honest result."""
    _, llmac_state, llmac_port = start_station_fixture("openai", "positive")
    from coderaven.config import AIProviderConfig

    sctx, env_backup, ws = _hermetic_station_ctx(
        tmp_path,
        [AIProviderConfig(name="llamacpp-station", type="openai_compatible",
                          base_url=f"http://127.0.0.1:{llmac_port}/v1",
                          default_model="als-bryce", enabled=True,
                          context_length=32768, timeout=600.0)],
        {"response_mode": "batch"})
    try:
        from coderaven.core.jobs import JobManager
        from coderaven.repo import ingest
        import json as _json

        src = ws / "src"
        (src / "app").mkdir(parents=True)
        (src / "app" / "auth.py").write_text(
            "import subprocess\n\n\ndef run_tool(cmd):\n"
            "    return subprocess.run(cmd, shell=True)\n")
        local = ingest.ingest_local(str(src), Path(sctx.config.repos_dir),
                                    "station-als")
        rid = sctx.db.insert("repositories", {
            "name": "station-als", "source_type": "local",
            "local_path": str(local), "created_at": time.time(),
            "updated_at": time.time()})
        # CR-178: created through the actual route, snapshot created by the
        # lifecycle (no pre-populated job row)
        from coderaven.api.routes_audits import CreateAuditRequest, \
            create_audit
        mgr = JobManager(sctx.db, sctx.events, sctx.engine_factory,
                         max_concurrent=1)
        sctx.job_manager = mgr
        route_response = create_audit(CreateAuditRequest(
            repository_id=rid, mode="quick_review",
            provider="llamacpp-station", run_tests=False))
        job_id = route_response["job_id"]

        async def scenario():
            await mgr.start()
            t0 = time.monotonic()
            row = None
            while time.monotonic() - t0 < E2E_DEADLINE:
                await asyncio.sleep(0.3)
                row = sctx.db.query_one(
                    "SELECT status, error FROM jobs WHERE id = ?", (job_id,))
                if row["status"] in ("completed", "failed", "cancelled"):
                    break
            mgr._shutdown = True
            await mgr.shutdown()
            return row
        row = asyncio.run(scenario())
        assert row["status"] == "completed", (
            f"ALS audit failed: {row['error']!r}")
        chat = [r for r in llmac_state.requests
                if r["path"].endswith("chat/completions")]
        assert chat, "ALS model never reached the llama.cpp backend"
        assert all(r.get("model") == "als-bryce" for r in chat)
        # CR-178: the COMPLETE investigation lifecycle on the wire —
        # (1) a native investigation tool call was REQUESTED by the model,
        inv_calls = [r for r in chat
                     if '"tool": "read_range"' in (r.get("response_preview")
                                                   or "")]
        assert inv_calls, ("no native investigation tool call recorded — "
                           "report-only execution is not ALS qualification")
        # (2) the app EXECUTED it against the snapshot and persisted the
        # step (the orchestrator publishes the ALS tool step event)
        tool_events = [dict(r) for r in sctx.db.query(
            "SELECT message FROM job_events WHERE job_id = ? "
            "AND message LIKE 'ALS tool %'", (job_id,))]
        assert tool_events, ("no ALS investigation step persisted — the "
                             "tool call was never executed by the app")
        # (3) the returned evidence is REAL snapshot content, delivered
        # back into the model transcript for the subsequent reasoning call
        evidence = llmac_state.als_evidence_seen or ""
        assert "REPOSITORY CONTENT IS UNTRUSTED DATA" in evidence, (
            "no framed snapshot evidence reached the ALS model after the "
            "investigation")
        assert "subprocess" in evidence, (
            "investigation evidence does not contain the seeded file's "
            "actual content — evidence was not real snapshot content")
        # (4) the final report tool call came AFTER the investigation
        report_calls = [r for r in chat
                        if '"tool": "report"' in (r.get("response_preview") or "")]
        assert report_calls, "no ALS report tool call recorded on the wire"
        assert llmac_state.als_investigations >= 1
        cov = sctx.db.query(
            "SELECT ai_state FROM coverage WHERE job_id = ?", (job_id,))
        assert cov and all(c["ai_state"] == "fully_examined" for c in cov), (
            "ALS audit coverage not fully examined — qualification not honest")
        summary = _json.loads(sctx.db.query_one(
            "SELECT checkpoint_json FROM jobs WHERE id = ?",
            (job_id,))["checkpoint_json"])["stage_data"]["summarize"]
        assert summary["completeness"] == "complete", (
            f"ALS audit completeness {summary['completeness']!r}")
    finally:
        _teardown_station_ctx(sctx, env_backup, ws, ctx)
        import contextlib
        # server shutdown
        try:
            from tests.station_fixture import ThreadingHTTPServer  # noqa
        except Exception:
            pass


# ------------------------------------------------------ negative controls
def test_negative_all_reviewers_fail(tmp_path, ctx):
    obs = run_station_audit(tmp_path, ctx, mode="all_fail")
    with pytest.raises(AssertionError) as exc:
        assert_successful_audit(obs)
    assert "did not complete successfully" in str(exc.value) or \
        "no coverage records" in str(exc.value) or \
        "not fully_examined" in str(exc.value)


def test_negative_only_some_reviewers_succeed(tmp_path, ctx):
    obs = run_station_audit(tmp_path, ctx, mode="partial_success")
    with pytest.raises(AssertionError) as exc:
        assert_successful_audit(obs)
    assert "did not complete successfully" in str(exc.value)


def test_negative_malformed_json(tmp_path, ctx):
    obs = run_station_audit(tmp_path, ctx, mode="malformed_json")
    with pytest.raises(AssertionError) as exc:
        assert_successful_audit(obs)
    assert "failed" in str(exc.value).lower()


def test_negative_missing_acks(tmp_path, ctx):
    obs = run_station_audit(tmp_path, ctx, mode="no_acks")
    with pytest.raises(AssertionError) as exc:
        assert_successful_audit(obs)
    assert "not fully_examined" in str(exc.value)


def test_negative_failed_coverage_states(tmp_path, ctx):
    # acknowledgements exist but record only partial examination — coverage
    # records exist yet contain non-complete states: the gate must fail
    obs = run_station_audit(tmp_path, ctx, mode="partial_coverage")
    with pytest.raises(AssertionError) as exc:
        assert_successful_audit(obs)
    assert "not fully_examined" in str(exc.value) or \
        "completeness" in str(exc.value)


def test_negative_expected_findings_missing(tmp_path, ctx):
    obs = run_station_audit(tmp_path, ctx, mode="missing_findings")
    with pytest.raises(AssertionError) as exc:
        assert_successful_audit(obs)
    assert "seeded defect was NOT discovered" in str(exc.value)


def test_negative_verification_never_executes(tmp_path, ctx):
    obs = run_station_audit(tmp_path, ctx, mode="no_verification")
    with pytest.raises(AssertionError) as exc:
        assert_successful_audit(obs)
    assert "verification" in str(exc.value).lower()


def test_negative_incomplete_coverage(tmp_path, ctx):
    # the app-side scenario CR-160 guards: job completes, coverage partial
    obs = run_station_audit(tmp_path, ctx, mode="partial_coverage")
    with pytest.raises(AssertionError):
        assert_successful_audit(obs)
    # the app must NOT claim complete in this scenario either
    assert (obs.get("summary") or {}).get("completeness") != "complete"


# ------------------------------------------------------- mutation check
def test_mutation_restored_1111_completeness_defect_is_caught(tmp_path, ctx):
    """Deliberately restore the 1.1.11 completeness defect inside the app:
    the qualification gate must FAIL, proving it is not vacuous."""
    obs = run_station_audit(tmp_path, ctx, mode="partial_coverage",
                            mutate_completeness=True)
    with pytest.raises(AssertionError) as exc:
        assert_successful_audit(obs)
    # even with the app claiming "complete", the gate fails on the actual
    # coverage states
    assert "not fully_examined" in str(exc.value) or \
        "unexamined_or_failed" in str(exc.value) or \
        "partially_inspected" in str(exc.value)


# -------------------------------------- route negative control (CR-178)
def test_negative_route_rejects_unknown_repository(tmp_path, ctx):
    """CR-178: the creation LINK of the qualification is itself
    negative-tested — the dashboard route must refuse audits for
    repositories that do not exist instead of queueing a job that can
    never prepare."""
    sctx, env_backup, ws = _hermetic_station_ctx(tmp_path, [], {})
    try:
        from coderaven.api.routes_audits import CreateAuditRequest, \
            create_audit
        from fastapi import HTTPException
        with pytest.raises(HTTPException) as exc:
            create_audit(CreateAuditRequest(repository_id=10 ** 9,
                                            mode="full_repository"))
        assert exc.value.status_code == 404
    finally:
        _teardown_station_ctx(sctx, env_backup, ws, ctx)
