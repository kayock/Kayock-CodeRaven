"""Shared v6-contract helpers for reproduction-evidence tests.

Builds evidence through the TRUSTED chain only: approved hash-pinned
specification (v2) → approved execution plan → atomic plan claim →
TestRunner.persist (the runner's durable execution record with managed
artifacts + manifest + chronology) → the verifier's record_reproduction_
execution — never raw fabricated rows.
"""
import hashlib
import json
import time
from pathlib import Path

from coderaven.testing.runners import TestRunResult

V2 = "assertion_spec_v2"


def mk_job(ctx, sample_repo):
    return ctx.db.insert("jobs", {
        "repo_id": sample_repo["repo_id"], "snapshot_id": sample_repo["snapshot_id"],
        "mode": "quick_review", "status": "queued", "config_json": "{}",
        "checkpoint_json": "{}", "created_at": time.time()})


def save_spec(ctx, fid, spec, approver="release-engineer",
              authority="declared_local_operator"):
    engine = ctx.engine_factory()
    saved = engine.verifier.save_assertion_spec(fid, spec, approver, authority)
    return saved["spec_id"], saved["spec_hash"], engine


def plan_hash(plan: dict) -> str:
    """MUST mirror Verifier._plan_row_hash exactly (CR-081/083): the hash
    binds the frozen isolation policy (including the CR-080 resolved tier
    JSON) alongside the rest of the frozen plan."""
    return hashlib.sha256(json.dumps({
        "finding_uid": plan["finding_uid"], "snapshot_id": plan["snapshot_id"],
        "job_id": plan["job_id"], "spec_id": plan["spec_id"],
        "spec_hash": plan["spec_hash"], "command": plan["command"],
        "env_json": plan["env_json"], "isolation_policy": plan["isolation_policy"],
        "isolation_json": plan.get("isolation_json"),
        "resource_limits_json": plan["resource_limits_json"],
        "allow_network": plan["allow_network"]}, sort_keys=True).encode()
    ).hexdigest()


def make_plan(ctx, fid, finding, spec_id, spec_hash, command,
              allow_network=False, isolation_policy="subprocess-restricted"):
    """Persist an APPROVED execution plan exactly as the API does (CR-070)."""
    plan = {
        "finding_id": fid, "finding_uid": finding["uid"],
        "snapshot_id": finding["snapshot_id"], "job_id": finding["job_id"],
        "spec_id": spec_id, "spec_hash": spec_hash, "command": command,
        "env_json": "{}", "isolation_policy": isolation_policy,
        "resource_limits_json": "{}",
        "allow_network": 1 if allow_network else 0,
    }
    return ctx.db.insert("reproduction_plans", {
        **plan, "plan_hash": plan_hash(plan), "status": "approved",
        "approved_by": "release-engineer", "authority": "declared_local_operator",
        "created_at": time.time()})


def claim_plan(ctx, plan_id):
    """Atomically claim an approved plan (CR-070)."""
    n = ctx.db.execute_rowcount(
        "UPDATE reproduction_plans SET status = 'claimed', claimed_at = ? "
        "WHERE id = ? AND status = 'approved'", (time.time(), plan_id))
    assert n == 1, "plan claim lost the race"


def persist_trusted_run(ctx, sample_repo, job_id, *, command, exit_code,
                        status="completed", stdout_text="runner output",
                        stderr_text="", sandbox="subprocess-restricted",
                        snapshot_id=None, plan_id=None, runner_id="coderaven.sandbox"):
    """Persist a run row through the trusted recorder with the runner-
    managed artifact directory and manifest + chronology (CR-056..058/065/
    070/077 provenance)."""
    runner = ctx.test_runner
    run_dir = Path(runner.work_dir) / f"ev-{int(time.time() * 1e6)}-{job_id}"
    run_dir.mkdir(parents=True, exist_ok=True)
    out = run_dir / "reproduction-stdout.log"
    err = run_dir / "reproduction-stderr.log"
    out.write_text(stdout_text, encoding="utf-8")
    err.write_text(stderr_text, encoding="utf-8")
    result = TestRunResult(framework="reproduction", tier="reproduction",
                           command=command, exit_code=exit_code, status=status,
                           sandbox_mode=sandbox, stdout_path=str(out),
                           stderr_path=str(err))
    result.outcome = "executed"
    result.output_truncated = False
    result.snapshot_id = (snapshot_id if snapshot_id is not None
                          else sample_repo["snapshot_id"])
    result.runner_id = runner_id
    result.plan_id = plan_id
    result.started_at = time.time()
    result.completed_at = time.time()
    result.artifact_hashes_json = runner._record_artifacts(
        run_dir, [str(out), str(err)], False)
    return runner.persist(job_id, result, snapshot_id=result.snapshot_id)


def build_evidence(ctx, sample_repo, fid, job_id, *, spec=None,
                   command="python app/main.py --unsafe-input", exit_code=1,
                   status="completed", stdout_text="KeyError: 'config'",
                   stderr_text="", snapshot_id=None, approver="release-engineer",
                   plan_id=None):
    """Approve a specification, persist an approved plan, claim it, persist
    a trusted run bound to the plan, and record evaluated evidence through
    the production verifier chain. Returns (engine, record, finding)."""
    engine = ctx.engine_factory()
    if spec is None:
        spec = {"version": V2, "assertions": [
            {"id": "a1", "kind": "defect_behavior", "evaluator": "exit_status",
             "params": {"expected_exit": exit_code}},
            {"id": "a2", "kind": "defect_behavior", "evaluator": "output_contains",
             "params": {"stream": "stdout", "needle": stdout_text}}]}
    spec_id, spec_hash, engine = save_spec(ctx, fid, spec, approver)
    finding = dict(ctx.db.query_one("SELECT * FROM findings WHERE id = ?", (fid,)))
    if plan_id is None:
        plan_id = make_plan(ctx, fid, finding, spec_id, spec_hash, command)
    claim_plan(ctx, plan_id)
    run_id = persist_trusted_run(ctx, sample_repo, job_id, command=command,
                                 exit_code=exit_code, status=status,
                                 stdout_text=stdout_text, stderr_text=stderr_text,
                                 snapshot_id=snapshot_id, plan_id=plan_id)
    record = engine.verifier.record_reproduction_execution(
        fid, spec_id, run_id, authorized_by=approver,
        authority="declared_local_operator")
    finding = dict(ctx.db.query_one("SELECT * FROM findings WHERE id = ?", (fid,)))
    return engine, record, finding


# backward-compatible alias used by earlier suites
build_v3_evidence = build_evidence
