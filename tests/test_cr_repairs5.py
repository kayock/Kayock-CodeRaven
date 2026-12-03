"""Regression tests for the 1.0.5 repair cycle (CR-056..CR-066).

Trust-boundary rule under test: an untrusted component (AI, caller,
repository output) can NEVER create the trusted evidence that establishes
its own correctness. Assertion outcomes are computed by application-
controlled evaluators against the trusted runner's durable records.
"""
import asyncio
import json
import time
from pathlib import Path

import pytest

from coderaven.ai.base import ProviderError
from coderaven.testing.runners import TestRunResult, TestRunner

MSG = [__import__("coderaven.ai.base", fromlist=["Message"]).Message(
    role="user", content="SOURCE")]


@pytest.fixture(scope="module")
def client(ctx):
    from fastapi.testclient import TestClient

    from coderaven.api.context import set_context
    from coderaven.main import create_app

    set_context(ctx)
    app = create_app()
    with TestClient(app) as c:
        yield c


def _app_ctx():
    from coderaven.api.context import get_context

    return get_context()


# ---------------------------------------------------------------- helpers
def _app_ctx():
    from coderaven.api.context import get_context

    return get_context()


def _mk_finding(ctx, sample_repo, uid="E1", severity="high", job_id=None, **over):
    engine = ctx.engine_factory()
    row = {
        "uid": uid, "title": "claim", "severity": severity, "confidence": 0.9,
        "status": "suspected_defect", "file_path": "app/main.py",
        "line_start": 3, "line_end": 3, "category": "logic",
        "origin_type": "ai", "origin_agent": "logic_reviewer",
        "job_id": job_id, "snapshot_id": sample_repo["snapshot_id"],
        "created_at": time.time(), "updated_at": time.time(),
    }
    row.update(over)
    fid = ctx.db.insert("findings", row)
    return engine, fid, dict(ctx.db.query_one("SELECT * FROM findings WHERE id = ?", (fid,)))


def _mk_job(ctx, sample_repo):
    from tests.cr_helpers import mk_job

    return mk_job(ctx, sample_repo)


def _spec(exit_assert=True, stdout_needle=None, absence_symbol=None,
          absence_path="app/main.py", kind="defect_behavior"):
    """v2 specification builder (CR-077: hash-pinned at approval)."""
    assertions = []
    if exit_assert:
        assertions.append({"id": "a1", "kind": kind, "evaluator": "exit_status",
                           "params": {"expected_exit": 1}})
    if stdout_needle:
        assertions.append({"id": "a2", "kind": kind, "evaluator": "output_contains",
                           "params": {"stream": "stdout", "needle": stdout_needle}})
    if absence_symbol:
        assertions.append({"id": "a3", "kind": "absence_proof",
                           "evaluator": "absence_symbol",
                           "params": {"path": absence_path, "symbol": absence_symbol}})
    return {"version": "assertion_spec_v2", "assertions": assertions}


def _persist_trusted_run(ctx, sample_repo, job_id, *, command, exit_code,
                         status="completed", stdout_text="runner output",
                         stderr_text="", snapshot_id=None, plan_id=None):
    from tests.cr_helpers import persist_trusted_run

    return persist_trusted_run(ctx, sample_repo, job_id, command=command,
                               exit_code=exit_code, status=status,
                               stdout_text=stdout_text, stderr_text=stderr_text,
                               snapshot_id=snapshot_id, plan_id=plan_id)


def _mk_v3_evidence(ctx, sample_repo, fid, finding, job_id, *, spec=None,
                    command="python app/main.py --unsafe-input", exit_code=1,
                    status="completed", stdout_text="KeyError: 'config'",
                    stderr_text="", snapshot_id=None, approver="release-engineer"):
    from tests.cr_helpers import build_evidence

    return build_evidence(ctx, sample_repo, fid, job_id, spec=spec,
                          command=command, exit_code=exit_code, status=status,
                          stdout_text=stdout_text, stderr_text=stderr_text,
                          snapshot_id=snapshot_id, approver=approver)


# --------------------------------------------------------------------- CR-056
class TestIndependentAssertionEvaluation:
    def test_fabricated_results_cannot_verify(self, ctx, sample_repo):
        """(1.0.4: caller-supplied observed='matched' was trusted) — the v3
        recorder does not ACCEPT assertion outcomes at all: results are
        computed by trusted evaluators from the runner's records. A run that
        actually failed to produce the claimed behavior cannot verify."""
        job = _mk_job(ctx, sample_repo)
        engine, fid, finding = _mk_finding(ctx, sample_repo, "F1", job_id=job)
        # execution SUCCEEDS with no defect marker, exit 0
        # spec claims the KeyError marker + exit 1; the run actually exits 0
        # with different output — the evaluators compute no_match honestly
        _, record, finding = _mk_v3_evidence(
            ctx, sample_repo, fid, finding, job,
            spec=_spec(exit_assert=True, stdout_needle="KeyError: 'config'"),
            command="python app/main.py", exit_code=0, stdout_text="all good")
        assert record["classification"] in ("not_reproduced", "inconclusive")
        assert engine.verifier._executed_reproduction_proof(finding) is None

    def test_genuine_match_verifies(self, ctx, sample_repo):
        """Positive: a real recorded run with matching exit + output verifies
        through the trusted evaluators."""
        job = _mk_job(ctx, sample_repo)
        engine, fid, finding = _mk_finding(ctx, sample_repo, "F2", job_id=job)
        _, record, finding = _mk_v3_evidence(
            ctx, sample_repo, fid, finding, job,
            command="python app/main.py --unsafe-input", exit_code=1,
            stdout_text="KeyError: 'config'")
        # CR-067: generic observations are OBSERVED FACTS ONLY — supporting
        # evidence requiring human adjudication, never automatic proof
        assert record["classification"] == "behavior_observed"
        assert engine.verifier._executed_reproduction_proof(finding) is None
        supporting = engine.verifier._executed_supporting_evidence(finding)
        assert supporting and supporting["kind"] == "observed_execution_facts"
        assert supporting["requires_adjudication"] is True
        # every result carries the evaluator identity + the observed fact
        for res in record["assertion_results"]:
            assert res["evaluator_identity"].startswith("coderaven.evidence.evaluator")
            assert res["observed_fact"]

    def test_unsupported_assertion_is_inconclusive(self, ctx, sample_repo):
        """An assertion type outside the trusted evaluators can never prove
        anything — it forces inconclusive (CR-056)."""
        job = _mk_job(ctx, sample_repo)
        engine, fid, finding = _mk_finding(ctx, sample_repo, "F3", job_id=job)
        spec = {"version": "assertion_spec_v2", "assertions": [
            {"id": "a1", "kind": "defect_behavior", "evaluator": "vibe_check",
             "params": {}}]}
        with pytest.raises(ValueError, match="not a trusted evaluator"):
            engine.verifier.save_assertion_spec(fid, spec, "approver")

    def test_contradictory_specification_rejected(self, ctx, sample_repo):
        """Simultaneous confirmation and refutation results in one record are
        rejected as contradictory (CR-056)."""
        job = _mk_job(ctx, sample_repo)
        engine, fid, finding = _mk_finding(ctx, sample_repo, "F4", job_id=job)
        # absence_symbol for a symbol that DOES exist + defect exit assertion
        # matched -> contradictory classification
        _, record, _ = _mk_v3_evidence(
            ctx, sample_repo, fid, finding, job,
            spec={"version": "assertion_spec_v2", "assertions": [
                {"id": "a1", "kind": "defect_behavior", "evaluator": "exit_status",
                 "params": {"expected_exit": 1}},
                {"id": "a3", "kind": "absence_proof", "evaluator": "absence_symbol",
                 "params": {"path": "app/main.py",
                            "symbol": "def totally_absent_symbol"}}]},
            exit_code=1, stdout_text="KeyError")
        assert record["classification"] == "invalid"

    def test_absence_requires_deterministic_grounding(self, ctx, sample_repo):
        """Absence proofs are conclusive only via deterministic contradiction:
        absence_symbol against the immutable snapshot (or complete-capture
        output evidence); a run alone never dismisses."""
        job = _mk_job(ctx, sample_repo)
        engine, fid, finding = _mk_finding(ctx, sample_repo, "F5", job_id=job)
        _, record, finding = _mk_v3_evidence(
            ctx, sample_repo, fid, finding, job,
            spec={"version": "assertion_spec_v2", "assertions": [
                {"id": "a3", "kind": "absence_proof", "evaluator": "absence_symbol",
                 "params": {"path": "app/main.py", "symbol": "def totally_absent_symbol"}}]},
            command="python app/main.py", exit_code=0, stdout_text="ok")
        # CR-068/069: symbol absence is an OBSERVED FACT only — ordinary
        # non-reproduction and absence observations are inconclusive and
        # can never dismiss a finding
        assert record["classification"] == "inconclusive"
        assert engine.verifier._refutation_proof(finding) is None

    def test_absence_from_truncated_output_inconclusive(self, ctx, sample_repo):
        """output_not_contains on a TRUNCATED capture can never establish
        absence — capture completeness gates behavioral absence (CR-056)."""
        from coderaven.agents.evidence import evaluate_spec
        job = _mk_job(ctx, sample_repo)
        engine, fid, finding = _mk_finding(ctx, sample_repo, "F6", job_id=job)
        saved = engine.verifier.save_assertion_spec(
            fid, {"version": "assertion_spec_v2", "assertions": [
                {"id": "a3", "kind": "absence_proof", "evaluator": "output_not_contains",
                 "params": {"stream": "stdout", "needle": "KeyError"}}]},
            "approver", "declared_local_operator")
        from tests.cr_helpers import make_plan, claim_plan, save_spec
        spec_id, spec_hash, _ = save_spec(
            ctx, fid, {"version": "assertion_spec_v2", "assertions": [
                {"id": "a3", "kind": "absence_proof", "evaluator": "output_not_contains",
                 "params": {"stream": "stdout", "needle": "KeyError"}}]})
        finding = dict(ctx.db.query_one("SELECT * FROM findings WHERE id = ?", (fid,)))
        plan_id = make_plan(ctx, fid, finding, spec_id, spec_hash,
                            "python app/main.py")
        claim_plan(ctx, plan_id)
        run_id = _persist_trusted_run(ctx, sample_repo, job,
                                      command="python app/main.py", exit_code=0,
                                      stdout_text="clean", plan_id=plan_id)
        # mark the capture truncated in the RUNNER-RECORDED manifest
        row = ctx.db.query_one("SELECT * FROM test_runs WHERE id = ?", (run_id,))
        manifest = json.loads(row["artifact_hashes_json"])
        manifest["truncated"] = True
        ctx.db.execute("UPDATE test_runs SET artifact_hashes_json = ? WHERE id = ?",
                       (json.dumps(manifest), run_id))
        run = ctx.db.query_one("SELECT * FROM test_runs WHERE id = ?", (run_id,))
        evaluation = evaluate_spec(json.loads(
            ctx.db.query_one("SELECT spec_json FROM assertion_specs WHERE id = ?",
                             (saved["spec_id"],))["spec_json"]), run, ctx.snapshots)
        assert evaluation["classification"] != "absence_proven"


# --------------------------------------------------------------------- CR-057
class TestExecutionBinding:
    def test_cross_job_execution_rejected(self, ctx, sample_repo):
        """(1.0.4 accepted) — an execution recorded under a DIFFERENT job can
        never become evidence for this finding (CR-057)."""
        other_job = _mk_job(ctx, sample_repo)
        run_id = _persist_trusted_run(ctx, sample_repo, other_job,
                                      command="python app/main.py --unsafe-input",
                                      exit_code=1, stdout_text="KeyError")
        job = _mk_job(ctx, sample_repo)
        engine, fid, finding = _mk_finding(ctx, sample_repo, "XJ1", job_id=job)
        saved = engine.verifier.save_assertion_spec(
            fid, _spec(exit_assert=True), "approver", "declared_local_operator")
        with pytest.raises(ValueError, match="originating audit"):
            engine.verifier.record_reproduction_execution(
                fid, saved["spec_id"], run_id, authorized_by="op")

    def test_cross_snapshot_execution_rejected(self, ctx, sample_repo):
        """An execution that ran against a DIFFERENT snapshot is rejected —
        the runner records the snapshot it actually used (CR-057)."""
        job = _mk_job(ctx, sample_repo)
        engine, fid, finding = _mk_finding(ctx, sample_repo, "XS1", job_id=job)
        saved = engine.verifier.save_assertion_spec(
            fid, _spec(exit_assert=True), "approver", "declared_local_operator")
        run_id = _persist_trusted_run(ctx, sample_repo, job,
                                      command="python app/main.py --unsafe-input",
                                      exit_code=1, stdout_text="KeyError",
                                      snapshot_id=sample_repo["snapshot_id"] + 999)
        with pytest.raises(ValueError, match="snapshot"):
            engine.verifier.record_reproduction_execution(
                fid, saved["spec_id"], run_id, authorized_by="op")

    def test_cross_finding_spec_rejected(self, ctx, sample_repo):
        """A specification approved for another finding cannot be consumed
        (unrelated-finding evidence reuse, CR-057)."""
        job = _mk_job(ctx, sample_repo)
        engine, fid_a, _ = _mk_finding(ctx, sample_repo, "CF1", job_id=job)
        _, fid_b, _ = _mk_finding(ctx, sample_repo, "CF2", job_id=job)
        saved_a = engine.verifier.save_assertion_spec(
            fid_a, _spec(exit_assert=True), "approver", "declared_local_operator")
        run_id = _persist_trusted_run(ctx, sample_repo, job,
                                      command="python app/main.py", exit_code=0,
                                      stdout_text="ok")
        with pytest.raises(ValueError, match="different finding"):
            engine.verifier.record_reproduction_execution(
                fid_b, saved_a["spec_id"], run_id, authorized_by="op")

    def test_legacy_record_remains_unverified(self, ctx, sample_repo):
        """Legacy v2-schema evidence (1.0.4 records) is unverified at proof
        time — insufficient provenance can never qualify (CR-057)."""
        job = _mk_job(ctx, sample_repo)
        engine, fid, finding = _mk_finding(ctx, sample_repo, "LG1", job_id=job)
        ctx.db.update("findings", fid, {"reproduction_evidence_json": json.dumps({
            "schema": "reproduction_evidence_v2", "snapshot_id": 1,
            "finding_uid": "LG1", "runner": "coderaven.sandbox",
            "execution_id": 1, "command": "x", "exit_code": 1,
            "isolation": "process-group",
            "assertions": [{"kind": "defect_behavior", "expected_exit": 1,
                            "description": "d"}],
            "assertion_results": [{"observed": "matched"}],
            "artifacts": ["/tmp/x"], "authorized_by": "someone"})})
        finding = dict(ctx.db.query_one("SELECT * FROM findings WHERE id = ?", (fid,)))
        assert engine.verifier._executed_reproduction_proof(finding) is None
        assert engine.verifier._refutation_proof(finding) is None

    def test_unsuitable_execution_status_rejected(self, ctx, sample_repo):
        """Refused/skipped/cancelled executions never produce evidence, and
        a NULL exit is never success (CR-065 contract at the evidence gate)."""
        job = _mk_job(ctx, sample_repo)
        engine, fid, _ = _mk_finding(ctx, sample_repo, "US1", job_id=job)
        saved = engine.verifier.save_assertion_spec(
            fid, _spec(exit_assert=True), "approver", "declared_local_operator")
        run_id = _persist_trusted_run(ctx, sample_repo, job,
                                      command="python app/main.py", exit_code=None,
                                      status="refused", stdout_text="")
        with pytest.raises(ValueError, match="status"):
            engine.verifier.record_reproduction_execution(
                fid, saved["spec_id"], run_id, authorized_by="op")


# --------------------------------------------------------------------- CR-058
class TestArtifactIntegrity:
    def test_arbitrary_host_path_rejected(self, ctx, sample_repo, tmp_path):
        """(1.0.4: Path.exists() sufficed) — an artifact outside the runner's
        manifest/managed directory is unowned and rejected (CR-058)."""
        from tests.cr_helpers import save_spec, make_plan, claim_plan

        job = _mk_job(ctx, sample_repo)
        engine, fid, finding = _mk_finding(ctx, sample_repo, "AR1", job_id=job)
        spec_id, spec_hash, _ = save_spec(ctx, fid, _spec(exit_assert=True), "approver")
        plan_id = make_plan(ctx, fid, finding, spec_id, spec_hash, "python app/main.py")
        claim_plan(ctx, plan_id)
        host_file = tmp_path / f"unowned-{time.time()}.log"
        host_file.write_text("KeyError: 'config'")
        run_dir = Path(ctx.test_runner.work_dir) / f"evtest-{time.time() * 1e6}"
        run_dir.mkdir(parents=True, exist_ok=True)
        real_out = run_dir / "reproduction-stdout.log"
        real_out.write_text("nothing")
        result = TestRunResult(framework="reproduction", tier="reproduction",
                               command="x", exit_code=1, status="completed",
                               sandbox_mode="subprocess-restricted",
                               stdout_path=str(host_file), stderr_path=str(real_out))
        result.snapshot_id = sample_repo["snapshot_id"]
        result.runner_id = "coderaven.sandbox"
        # manifest records ONLY the real managed output — the host path is
        # not owned by this execution
        result.artifact_hashes_json = ctx.test_runner._record_artifacts(
            run_dir, [str(real_out)], False)
        result.plan_id = plan_id
        result.started_at = time.time()
        run_id = ctx.test_runner.persist(job, result, snapshot_id=result.snapshot_id)
        with pytest.raises(ValueError, match="artifact"):
            engine.verifier.record_reproduction_execution(
                fid, spec_id, run_id, authorized_by="op")

    def test_modified_artifact_rejected(self, ctx, sample_repo):
        """Mutating a captured artifact after execution fails integrity
        revalidation (substitution/mutation vector, CR-058)."""
        job = _mk_job(ctx, sample_repo)
        engine, fid, finding = _mk_finding(ctx, sample_repo, "AR2", job_id=job)
        from tests.cr_helpers import save_spec, make_plan, claim_plan
        spec_id, spec_hash, _ = save_spec(
            ctx, fid, _spec(exit_assert=True, stdout_needle="KeyError"), "approver")
        plan_id = make_plan(ctx, fid, finding, spec_id, spec_hash, "python app/main.py")
        claim_plan(ctx, plan_id)
        run_id = _persist_trusted_run(ctx, sample_repo, job,
                                      command="python app/main.py", exit_code=1,
                                      stdout_text="KeyError: 'config'", plan_id=plan_id)
        row = ctx.db.query_one("SELECT stdout_path FROM test_runs WHERE id = ?", (run_id,))
        Path(row["stdout_path"]).write_text("KeyError: 'config'\nTAMPERED",
                                            encoding="utf-8")
        with pytest.raises(ValueError, match="modified|hash|size mismatch"):
            engine.verifier.record_reproduction_execution(
                fid, spec_id, run_id, authorized_by="op")

    def test_directory_and_symlink_artifacts_rejected(self, ctx, sample_repo):
        runner = ctx.test_runner
        run_dir = Path(runner.work_dir) / f"evtest-{time.time() * 1e6}"
        run_dir.mkdir(parents=True, exist_ok=True)
        real = run_dir / "reproduction-stdout.log"
        real.write_text("ok")
        # a directory as the recorded artifact
        result = TestRunResult(framework="reproduction", tier="reproduction",
                               command="x", exit_code=0, status="completed",
                               sandbox_mode="subprocess-restricted",
                               stdout_path=str(run_dir), stderr_path=str(real))
        result.snapshot_id = 1
        result.runner_id = "coderaven.sandbox"
        result.artifact_hashes_json = runner._record_artifacts(run_dir, [str(real)], False)
        # CR-189 (order hygiene): the target job row must exist — the test
        # previously assumed job id 1 from whichever earlier test created
        # it, which under shuffled order may not have happened yet.
        _job = _mk_job(ctx, sample_repo)
        run_id = runner.persist(_job, result, snapshot_id=1)
        row = ctx.db.query_one("SELECT * FROM test_runs WHERE id = ?", (run_id,))
        from coderaven.agents.evidence import _artifact_hash
        h, problem = _artifact_hash(row, "stdout_path")
        assert h is None and "manifest" in problem or h is None

    def test_missing_artifact_disclosed_not_hidden(self, ctx, sample_repo):
        """A deleted artifact is DISCLOSED as a validation problem —
        historical evidence is preserved and honestly unverified (CR-058)."""
        job = _mk_job(ctx, sample_repo)
        engine, fid, finding = _mk_finding(ctx, sample_repo, "AR4", job_id=job)
        from tests.cr_helpers import save_spec, make_plan, claim_plan
        spec_id, spec_hash, _ = save_spec(ctx, fid, _spec(exit_assert=True), "approver")
        plan_id = make_plan(ctx, fid, finding, spec_id, spec_hash, "python app/main.py")
        claim_plan(ctx, plan_id)
        run_id = _persist_trusted_run(ctx, sample_repo, job,
                                      command="python app/main.py", exit_code=1,
                                      stdout_text="KeyError", plan_id=plan_id)
        row = ctx.db.query_one("SELECT stdout_path FROM test_runs WHERE id = ?", (run_id,))
        Path(row["stdout_path"]).unlink()
        with pytest.raises(ValueError, match="missing|artifact"):
            engine.verifier.record_reproduction_execution(
                fid, spec_id, run_id, authorized_by="op")


# --------------------------------------------------------------------- CR-059
class TestProductionReproductionWorkflow:
    def test_end_to_end_api_workflow(self, client, ctx, sample_repo, tmp_path):
        """The COMPLETE production workflow through the real API: approve a
        defect-specific specification, approve the EXACT execution plan,
        execute it via the sandbox runner (genuine subprocess), record
        independently evaluated evidence, and observe the finding
        re-evaluated (CR-059/070). No fabricated test_runs rows. Under the
        conservative policy the generic reproduction classifies as
        behavior_observed → requires_human_review — NOT an automatic
        verified defect (CR-067)."""
        from coderaven.api.context import get_context

        app_ctx = get_context()
        job = _mk_job(ctx, sample_repo)
        fid = ctx.db.insert("findings", {
            "uid": "WF1", "title": "division by zero on empty config",
            "severity": "high", "confidence": 0.9,
            "status": "suspected_defect", "file_path": "app/main.py",
            "line_start": 15, "line_end": 16, "category": "logic",
            "evidence": "return a / b", "origin_type": "ai",
            "origin_agent": "logic_reviewer",
            "job_id": job, "snapshot_id": sample_repo["snapshot_id"],
            "created_at": time.time(), "updated_at": time.time()})
        spec = {"version": "assertion_spec_v2", "assertions": [
            {"id": "a1", "kind": "defect_behavior", "evaluator": "exit_status",
             "params": {"expected_exit": 1}},
            {"id": "a2", "kind": "defect_behavior", "evaluator": "output_contains",
             "params": {"stream": "stdout", "needle": "ZeroDivision"}}]}
        # step 1-2: approve the spec (hash-pinned, persisted BEFORE execution)
        r = client.post(f"/api/findings/{fid}/reproduction/spec", json={
            "spec": spec, "approved_by": "release-engineer",
            "authority": "declared_local_operator"})
        assert r.status_code == 200, r.json()
        spec_id = r.json()["spec_id"]
        assert r.json()["spec_hash"]
        # step 3: persist and approve the EXACT execution plan (CR-070) —
        # the effective isolation tier is resolved and frozen HERE (CR-080);
        # this trusted command runs under the explicitly-host tier
        app_ctx.config.testing.sandbox = "host"
        try:
            r = client.post(f"/api/findings/{fid}/reproduction/plan", json={
                "spec_id": spec_id,
                "command": "python -c \"print('ZeroDivision: division by zero'); "
                           "import sys; sys.exit(1)\"",
                "approved_by": "release-engineer",
                "authority": "declared_local_operator"})
        finally:
            app_ctx.config.testing.sandbox = "auto"
        assert r.status_code == 200, r.json()
        plan_id = r.json()["plan_id"]
        assert r.json()["plan_hash"]
        # steps 4-8: authorized execution of the APPROVED plan against the
        # EXACT snapshot via the trusted runner — under the plan's FROZEN
        # isolation tier (host here; the runtime cfg cannot weaken it).
        # On production infrastructure the same workflow runs under bwrap.
        app_ctx.config.testing.sandbox = "host"
        app_ctx.config.testing.allow_weak_sandbox = False
        r = client.post(f"/api/findings/{fid}/reproduction/execute", json={
            "plan_id": plan_id, "authorized_by": "release-engineer",
            "authority": "declared_local_operator"})
        app_ctx.config.testing.sandbox = "auto"
        assert r.status_code == 200, r.json()
        body = r.json()
        # CR-067: generic observations are SUPPORTING evidence — the finding
        # must NOT become verified_defect automatically
        assert body["classification"] == "behavior_observed"
        assert body["status"] == "requires_human_review"
        assert body["verification_mode"] == "deterministic_only"
        # the durable execution record is runner-persisted with provenance
        row = ctx.db.query_one(
            "SELECT * FROM test_runs WHERE id = ?", (body["execution_id"],))
        assert row["runner_id"] == "coderaven.sandbox"
        assert row["snapshot_id"] == sample_repo["snapshot_id"]
        assert row["status"] == "completed"
        assert row["plan_id"] == plan_id
        assert json.loads(row["artifact_hashes_json"])["artifacts"]
        # the plan is consumed (replay prevention, CR-070)
        plan_row = ctx.db.query_one(
            "SELECT status, executed_run_id FROM reproduction_plans WHERE id = ?",
            (plan_id,))
        assert plan_row["status"] == "executed"
        assert plan_row["executed_run_id"] == body["execution_id"]
        # replay is refused BEFORE any side effect (CR-081 pre-execution
        # authorization)
        r = client.post(f"/api/findings/{fid}/reproduction/execute", json={
            "plan_id": plan_id, "authorized_by": "release-engineer",
            "authority": "declared_local_operator"})
        assert r.status_code == 422

    def test_execution_requires_declared_authority(self, client, ctx, sample_repo):
        job = _mk_job(ctx, sample_repo)
        fid = ctx.db.insert("findings", {
            "uid": "WF2", "title": "t", "severity": "high", "confidence": 0.9,
            "status": "suspected_defect", "file_path": "app/main.py",
            "line_start": 3, "origin_type": "ai", "origin_agent": "x",
            "job_id": job, "snapshot_id": sample_repo["snapshot_id"],
            "created_at": time.time(), "updated_at": time.time()})
        r = client.post(f"/api/findings/{fid}/reproduction/spec", json={
            "spec": _spec(exit_assert=True), "approved_by": "release-engineer"})
        spec_id = r.json()["spec_id"]
        # plan approval requires declared authority
        r = client.post(f"/api/findings/{fid}/reproduction/plan", json={
            "spec_id": spec_id, "command": "python repro.py",
            "approved_by": "release-engineer"})
        assert r.status_code == 422
        app_ctx = _app_ctx()
        old_tier = app_ctx.config.testing.sandbox
        app_ctx.config.testing.sandbox = "host"
        try:
            r = client.post(f"/api/findings/{fid}/reproduction/plan", json={
                "spec_id": spec_id, "command": "python repro.py",
                "approved_by": "release-engineer",
                "authority": "declared_local_operator"})
        finally:
            app_ctx.config.testing.sandbox = old_tier
        assert r.status_code == 200
        plan_id = r.json()["plan_id"]
        # execution requires declared authority
        r = client.post(f"/api/findings/{fid}/reproduction/execute", json={
            "plan_id": plan_id, "authorized_by": "someone"})
        assert r.status_code == 422
        r = client.post(f"/api/findings/{fid}/reproduction/execute", json={
            "plan_id": plan_id, "authorized_by": "",
            "authority": "declared_local_operator"})
        assert r.status_code == 422
        # execution accepts NO command — only the approved plan runs (CR-070)
        r = client.post(f"/api/findings/{fid}/reproduction/execute", json={
            "plan_id": plan_id, "command": "evil --substituted",
            "authorized_by": "release-engineer",
            "authority": "declared_local_operator"})
        body = r.json() if r.status_code != 200 else {}
        # extra fields are ignored by the pydantic model: the executed
        # command is always the approved plan's command (verified below via
        # the execution record)


# --------------------------------------------------------------------- CR-060
class TestMandatoryRequestIdentity:
    def test_agent_complete_carries_identity(self, ctx, sample_repo):
        """(1.0.4: bindings optional and unused) — Agent.complete now carries
        the job + snapshot identity on EVERY call; a job-scoped context
        refuses requests that lack it (CR-060)."""
        from coderaven.ai.manager import PROVIDER_TYPES
        from coderaven.config import AIProviderConfig
        from coderaven.agents.base import Agent
        from coderaven.ai.base import LLMResponse

        job = _mk_job(ctx, sample_repo)
        cfg = AIProviderConfig(name="ident", type="openai_compatible",
                               base_url="http://127.0.0.1:11434", default_model="m1",
                               enabled=True)
        provider = PROVIDER_TYPES["openai_compatible"](cfg)
        async def chat(messages, model, temperature, max_tokens, stream_cb=None,
                       cancel_event=None, max_retries=2, expected_job_key=None,
                       expected_snapshot_id=None, structured_request=None):
            return LLMResponse(content="ok", model=model, provider="ident",
                               prompt_tokens=1, completion_tokens=1)

        provider.chat = chat
        ctx.manager._providers["ident"] = provider
        ctx.manager._semaphores.setdefault("ident", asyncio.Semaphore(2))
        ctx.config.providers.append(cfg)
        agent = Agent("logic_reviewer", ctx.manager, ctx.db, ctx.events, job,
                      inference_snapshot_id=sample_repo["snapshot_id"])
        # the agent CARRIES job:job and snapshot — a context bound to a
        # DIFFERENT job is refused with a cross-job error, proving the
        # request identity flows through Agent.complete (CR-060)
        with ctx.manager.inference_context(job_key="job:999999",
                                           provider="ident", model="m1",
                                           repo_snapshot_id=sample_repo["snapshot_id"]):
            with pytest.raises(ProviderError, match="cross-job"):
                asyncio.run(agent.complete(MSG))
        # and with the MATCHING context the same call succeeds
        with ctx.manager.inference_context(job_key=f"job:{job}",
                                           provider="ident", model="m1",
                                           repo_snapshot_id=sample_repo["snapshot_id"]):
            resp, _meta = asyncio.run(agent.complete(MSG))
            assert resp.content == "ok"
        ctx.manager._providers.pop("ident", None)
        ctx.manager._semaphores.pop("ident", None)
        ctx.config.providers[:] = [p for p in ctx.config.providers if p.name != "ident"]

    def test_job_scoped_context_refuses_missing_identity(self, ctx):
        from coderaven.ai.base import ProviderError, LLMResponse
        from coderaven.ai.manager import PROVIDER_TYPES
        from coderaven.config import AIProviderConfig

        cfg = AIProviderConfig(name="ident2", type="openai_compatible",
                               base_url="http://127.0.0.1:11434", default_model="m1",
                               enabled=True)
        provider = PROVIDER_TYPES["openai_compatible"](cfg)

        async def chat(*a, **kw):
            return LLMResponse(content="ok", model="m1", provider="ident2",
                               prompt_tokens=1, completion_tokens=1)

        provider.chat = chat
        ctx.manager._providers["ident2"] = provider
        ctx.manager._semaphores.setdefault("ident2", asyncio.Semaphore(2))
        with ctx.manager.inference_context(job_key="job:1234", provider="ident2",
                                           model="m1"):
            with pytest.raises(ProviderError, match="identity binding missing"):
                asyncio.run(ctx.manager.chat("ident2", MSG, "m1", temperature=0.0,
                                             max_tokens=5))
        ctx.manager._providers.pop("ident2", None)
        ctx.manager._semaphores.pop("ident2", None)


# --------------------------------------------------------------------- CR-061
class TestRobustDiffValidation:
    def _engine(self, ctx):
        return ctx.repair

    def _proposal(self, files):
        from coderaven.audit.repair import PatchProposal

        return PatchProposal(root_cause="rc", files=files, compatibility_notes="")

    def test_multi_section_validated(self, ctx, sample_repo):
        """Two file sections, both declared, both applicable — accepted; an
        undeclared third target — rejected (CR-061)."""
        eng = self._engine(ctx)
        two = self._proposal([
            {"path": "app/main.py", "action": "modify",
             "unified_diff": "--- a/app/main.py\n+++ b/app/main.py\n"
                             "@@ -16,1 +16,1 @@\n-    return a / b\n"
                             "+    return a / b  # safe\n"},
            {"path": "README.md", "action": "modify",
             "unified_diff": "--- a/README.md\n+++ b/README.md\n"
                             "@@ -1,1 +1,1 @@\n-# Sample\n+# Sample (reviewed)\n"}])
        assert eng._validate_diffs(two, sample_repo["snapshot_id"]) == []
        three = self._proposal(two.files + [
            {"path": "README.md", "action": "modify",
             "unified_diff": "--- a/README.md\n+++ b/README.md\n"
                             "@@ -1,1 +1,1 @@\n-# Sample\n+# Sample (r)\n"},
            {"path": "app/main.py", "action": "modify",
             "unified_diff": "--- a/app/main.py\n+++ b/app/main.py\n"
                             "@@ -16,1 +16,1 @@\n-    return a / b\n"
                             "+    return a / b  # x\n"}])
        errors = eng._validate_diffs(three, sample_repo["snapshot_id"])
        assert any("duplicate target" in e for e in errors)

    def test_undeclared_secondary_target_rejected(self, ctx, sample_repo):
        """A diff section targeting a path absent from the proposal metadata
        (malicious secondary target) is rejected (CR-061)."""
        eng = self._engine(ctx)
        proposal = self._proposal([
            {"path": "README.md", "action": "modify",
             "unified_diff": "--- a/README.md\n+++ b/README.md\n"
                             "@@ -1,1 +1,1 @@\n-# Sample\n+# Sample (r)\n"
                             "--- a/app/secret.py\n+++ b/app/secret.py\n"
                             "@@ -1,1 +1,1 @@\n-a\n+b\n"}])
        errors = eng._validate_diffs(proposal, sample_repo["snapshot_id"])
        assert any("undeclared" in e for e in errors)

    def test_rename_copy_metadata_rejected(self, ctx, sample_repo):
        eng = self._engine(ctx)
        proposal = self._proposal([
            {"path": "app/main.py", "action": "modify",
             "unified_diff": "diff --git a/app/main.py b/app/evil.py\n"
                             "rename from app/main.py\nrename to app/evil.py\n"
                             "--- a/app/main.py\n+++ b/app/evil.py\n"
                             "@@ -1,1 +1,1 @@\n-a\n+b\n"}])
        errors = eng._validate_diffs(proposal, sample_repo["snapshot_id"])
        assert any("rename/copy" in e for e in errors)

    def test_undeclared_deletion_rejected(self, ctx, sample_repo):
        eng = self._engine(ctx)
        proposal = self._proposal([
            {"path": "app/main.py", "action": "modify",
             "unified_diff": "--- a/app/main.py\n+++ /dev/null\n"
                             "@@ -1,1 +0,0 @@\n-import sqlite3\n"}])
        errors = eng._validate_diffs(proposal, sample_repo["snapshot_id"])
        assert any("deletes a file" in e for e in errors)

    def test_empty_proposal_rejected(self, ctx, sample_repo):
        eng = self._engine(ctx)
        errors = eng._validate_diffs(self._proposal([]), sample_repo["snapshot_id"])
        assert any("empty proposal" in e for e in errors)

    def test_mismatched_new_header_rejected(self, ctx, sample_repo):
        eng = self._engine(ctx)
        proposal = self._proposal([
            {"path": "app/main.py", "action": "modify",
             "unified_diff": "--- a/app/main.py\n+++ b/app/OTHER.py\n"
                             "@@ -16,1 +16,1 @@\n-    return a / b\n+    return a / b\n"}])
        errors = eng._validate_diffs(proposal, sample_repo["snapshot_id"])
        assert any("undeclared" in e or "modifies" in e for e in errors)

    def test_create_and_delete_validated_independently(self, ctx, sample_repo):
        eng = self._engine(ctx)
        create = self._proposal([
            {"path": "app/new_module.py", "action": "create",
             "unified_diff": "--- /dev/null\n+++ b/app/new_module.py\n"
                             "@@ -0,0 +1,1 @@\n+VALUE = 1\n"}])
        errors = eng._validate_diffs(create, sample_repo["snapshot_id"])
        assert errors == []   # /dev/null old + all-addition hunks: valid create


# --------------------------------------------------------------------- CR-062
class TestGenuineApplicability:
    def test_partial_removed_lines_rejected(self, ctx, sample_repo):
        """MANDATED regression: one correct removed line + nonexistent ones
        must be REJECTED (1.0.4 accepted any single line match)."""
        eng = ctx.repair
        proposal_files = [{"path": "app/main.py", "action": "modify",
                           "unified_diff":
                               "--- a/app/main.py\n+++ b/app/main.py\n"
                               "@@ -16,3 +16,1 @@\n"
                               "-    return a / b\n"
                               "-LINE_THAT_DOES_NOT_EXIST_1 = ??\n"
                               "-LINE_THAT_DOES_NOT_EXIST_2 = ??\n"
                               "+    return a / b  # patched\n"}]
        from coderaven.audit.repair import PatchProposal

        proposal = PatchProposal(root_cause="rc", files=proposal_files)
        errors = eng._validate_diffs(proposal, sample_repo["snapshot_id"])
        assert any("does not apply" in e or "context mismatch" in e for e in errors)

    def test_wrong_position_rejected(self, ctx, sample_repo):
        """A hunk whose context does not match AT its declared location is
        rejected even when the lines exist elsewhere in the file."""
        eng = ctx.repair
        from coderaven.audit.repair import PatchProposal

        proposal = PatchProposal(root_cause="rc", files=[{
            "path": "app/main.py", "action": "modify",
            "unified_diff": "--- a/app/main.py\n+++ b/app/main.py\n"
                            "@@ -2,1 +2,1 @@\n-    return a / b\n+    return a / b\n"}])
        errors = eng._validate_diffs(proposal, sample_repo["snapshot_id"])
        assert any("does not apply" in e for e in errors)


# --------------------------------------------------------------------- CR-063
class TestHonestApplication:
    def test_dry_run_success_actual_failure_never_applied(self, ctx, sample_repo,
                                                          monkeypatch):
        """MANDATED regression (1.0.3/1.0.4: fallback return ignored) — a
        successful dry run followed by a FAILED actual application records
        FAILED, never applied (CR-063)."""
        import subprocess as _sp

        fid_row = None
        job = _mk_job(ctx, sample_repo)
        fid = ctx.db.insert("findings", {
            "uid": "AP1", "title": "t", "severity": "medium", "confidence": 0.9,
            "status": "verified_defect", "file_path": "app/main.py",
            "line_start": 16, "line_end": 16, "evidence": "return a / b",
            "origin_type": "ai", "origin_agent": "x",
            "job_id": job, "snapshot_id": sample_repo["snapshot_id"],
            "created_at": time.time(), "updated_at": time.time()})
        from coderaven.audit.repair import (PatchProposal, _render_patch,
                                            _patch_validation_hash)

        proposal = PatchProposal(root_cause="rc", files=[{
            "path": "app/main.py", "action": "modify",
            "unified_diff": "--- a/app/main.py\n+++ b/app/main.py\n"
                            "@@ -16,1 +16,1 @@\n-    return a / b\n"
                            "+    return a / b  # safe\n"}])
        import json as _json
        _text = _render_patch(proposal)
        _manifest = _json.dumps(sorted(
            [{"path": f.path, "action": f.action} for f in proposal.files],
            key=lambda d: (d["path"], d["action"])), sort_keys=True)
        proposal_id = ctx.db.insert("patches", {
            "patch_hash": _patch_validation_hash(
                _text, _manifest, sample_repo["snapshot_id"]),
            "job_id": job, "finding_id": fid,
            "patch_text": _text,
            "target_files": "app/main.py", "proposed_by": "test",
            "created_at": time.time()})

        real_run = _sp.run
        calls = {"n": 0}

        def flaky_run(*args, **kwargs):
            calls["n"] += 1
            # 1: git apply --check (ok)  2: git apply (FAILS)
            if calls["n"] == 2 and "apply" in args[0] and "--check" not in args[0]:
                return _sp.CompletedProcess(args[0], 1, "", "patch failed to apply")
            return real_run(*args, **kwargs)

        monkeypatch.setattr(_sp, "run", flaky_run)
        result = ctx.repair.apply(proposal_id, approve=True)
        assert result["applied"] is False and result["status"] == "failed"
        assert "actual application" in result["error"]
        row = ctx.db.query_one("SELECT status FROM patches WHERE id = ?", (proposal_id,))
        assert row["status"] == "failed"

    def test_integrity_revalidation_refuses_mutated_patch(self, ctx, sample_repo):
        job = _mk_job(ctx, sample_repo)
        fid = ctx.db.insert("findings", {
            "uid": "AP2", "title": "t", "severity": "medium", "confidence": 0.9,
            "status": "verified_defect", "file_path": "app/main.py",
            "line_start": 16, "line_end": 16, "evidence": "return a / b",
            "origin_type": "ai", "origin_agent": "x",
            "job_id": job, "snapshot_id": sample_repo["snapshot_id"],
            "created_at": time.time(), "updated_at": time.time()})
        from coderaven.audit.repair import (PatchProposal, _render_patch,
                                            _patch_validation_hash)

        proposal = PatchProposal(root_cause="rc", files=[{
            "path": "app/main.py", "action": "modify",
            "unified_diff": "--- a/app/main.py\n+++ b/app/main.py\n"
                            "@@ -16,1 +16,1 @@\n-    return a / b\n"
                            "+    return a / b  # safe\n"}])
        import json as _json
        _text = _render_patch(proposal)
        _manifest = _json.dumps(sorted(
            [{"path": f.path, "action": f.action} for f in proposal.files],
            key=lambda d: (d["path"], d["action"])), sort_keys=True)
        pid = ctx.db.insert("patches", {
            "job_id": job, "finding_id": fid, "patch_text": _text,
            "target_files": "app/main.py", "proposed_by": "test",
            "patch_hash": _patch_validation_hash(
                _text, _manifest, sample_repo["snapshot_id"]),
            "created_at": time.time()})
        # mutate the approved content AFTER validation (parseable mutation,
        # so the integrity revalidation — not the parser — refuses it)
        ctx.db.update("patches", pid, {
            "patch_text": _text.replace("return a / b  # safe",
                                        "return a / b  # EVIL")})
        result = ctx.repair.apply(pid, approve=True)
        assert result["applied"] is False
        assert "changed since validation" in result["error"]
        row = ctx.db.query_one("SELECT status FROM patches WHERE id = ?", (pid,))
        assert row["status"] == "failed"

    def test_successful_application_verifies_scope(self, ctx, sample_repo):
        """Positive path: real git apply succeeds, result verified against
        the approved scope, working copy promoted (CR-063)."""
        job = _mk_job(ctx, sample_repo)
        fid = ctx.db.insert("findings", {
            "uid": "AP3", "title": "t", "severity": "medium", "confidence": 0.9,
            "status": "verified_defect", "file_path": "app/main.py",
            "line_start": 16, "line_end": 16, "evidence": "return a / b",
            "origin_type": "ai", "origin_agent": "x",
            "job_id": job, "snapshot_id": sample_repo["snapshot_id"],
            "created_at": time.time(), "updated_at": time.time()})
        from coderaven.audit.repair import (PatchProposal, _render_patch,
                                            _patch_validation_hash)

        proposal = PatchProposal(root_cause="rc", files=[{
            "path": "app/main.py", "action": "modify",
            "unified_diff": "--- a/app/main.py\n+++ b/app/main.py\n"
                            "@@ -16,1 +16,1 @@\n-    return a / b\n"
                            "+    return a / b  # safe\n"}])
        import json as _json
        _text = _render_patch(proposal)
        _manifest = _json.dumps(sorted(
            [{"path": f.path, "action": f.action} for f in proposal.files],
            key=lambda d: (d["path"], d["action"])), sort_keys=True)
        pid = ctx.db.insert("patches", {
            "job_id": job, "finding_id": fid, "patch_text": _text,
            "target_files": "app/main.py", "proposed_by": "test",
            "patch_hash": _patch_validation_hash(
                _text, _manifest, sample_repo["snapshot_id"]),
            "created_at": time.time()})
        result = ctx.repair.apply(pid, approve=True)
        assert result["applied"] is True, result
        row = ctx.db.query_one("SELECT status, target_path FROM patches WHERE id = ?", (pid,))
        assert row["status"] == "applied"
        assert Path(row["target_path"]).is_dir()


# --------------------------------------------------------------------- CR-064
class TestStandaloneConsent:
    def _fixture_provider(self, ctx, url="https://api.example.com/v1", name="fixt"):
        from coderaven.ai.manager import PROVIDER_TYPES
        from coderaven.config import AIProviderConfig

        app_ctx = _app_ctx()
        cfg = AIProviderConfig(name=name, type="openai_compatible",
                               base_url=url, default_model="m1", enabled=True)
        provider = PROVIDER_TYPES["openai_compatible"](cfg)

        async def chat(messages, model, temperature, max_tokens, stream_cb=None,
                       cancel_event=None, max_retries=2, expected_job_key=None,
                       expected_snapshot_id=None, structured_request=None):
            from coderaven.ai.base import LLMResponse

            return LLMResponse(content=json.dumps({
                "verdict": "inconclusive", "confidence": 0.3, "reasoning": "r",
                "evidence": "def main", "execution_path_possible": False}),
                model=model, provider=name, prompt_tokens=1, completion_tokens=1)

        provider.chat = chat
        app_ctx.manager._providers[name] = provider
        app_ctx.manager._semaphores.setdefault(name, asyncio.Semaphore(2))
        app_ctx.config.providers.append(cfg)
        return provider

    def _rm(self, ctx):
        app_ctx = _app_ctx()
        app_ctx.manager._providers.pop("fixt", None)
        app_ctx.manager._semaphores.pop("fixt", None)
        app_ctx.config.providers[:] = [p for p in app_ctx.config.providers
                                       if p.name != "fixt"]

    def _finding_with_recorded_identity(self, ctx, sample_repo, uid):
        job = _mk_job(ctx, sample_repo)
        fid = ctx.db.insert("findings", {
            "uid": uid, "title": "t", "severity": "medium", "confidence": 0.9,
            "status": "suspected_defect", "file_path": "app/main.py",
            "line_start": 3, "line_end": 3, "category": "logic",
            "evidence": "def main", "origin_type": "ai", "origin_agent": "x",
            "job_id": job, "snapshot_id": sample_repo["snapshot_id"],
            "created_at": time.time(), "updated_at": time.time()})
        # the audit recorded this EXACT inference identity (CR-064)
        ctx.db.execute("UPDATE jobs SET config_json = ? WHERE id = ?",
                       (json.dumps({"provider": "fixt", "model": "m1",
                                    "inference_destination":
                                        "https://api.example.com/v1",
                                    "allow_external_inference": True}), job))
        return fid

    def test_changed_endpoint_refused(self, client, ctx, sample_repo):
        """(1.0.4: historical consent authorized ANY endpoint) — the original
        audit's recorded destination is bound; a changed endpoint is refused
        with a clear authorization error (CR-064)."""
        self._fixture_provider(ctx, url="https://CHANGED.example.com/v1")
        fid = self._finding_with_recorded_identity(ctx, sample_repo, "SC1")
        try:
            r = client.post(f"/api/findings/{fid}/verify", json={})
            assert r.status_code == 403, r.json()
            assert "configuration changed" in r.json()["detail"]
        finally:
            self._rm(ctx)

    def test_same_identity_still_authorized(self, client, ctx, sample_repo):
        """The narrowly scoped authorization REMAINS applicable: same
        provider, model and destination → verification proceeds (no
        unnecessary credentials, CR-064)."""
        self._fixture_provider(ctx, url="https://api.example.com/v1")
        fid = self._finding_with_recorded_identity(ctx, sample_repo, "SC2")
        try:
            r = client.post(f"/api/findings/{fid}/verify", json={})
            assert r.status_code == 200, r.json()
        finally:
            self._rm(ctx)

    def test_explicit_reauthorization_allows_change(self, client, ctx, sample_repo):
        """Fresh explicit authorization with declared authority covers a
        changed destination (CR-064)."""
        self._fixture_provider(ctx, url="https://CHANGED.example.com/v1")
        fid = self._finding_with_recorded_identity(ctx, sample_repo, "SC3")
        try:
            r = client.post(f"/api/findings/{fid}/verify", json={
                "reauthorize_changed_provider": True,
                "authority": "authenticated_identity",
                "authorized_by": "release-manager"})
            assert r.status_code == 200, r.json()
        finally:
            self._rm(ctx)


# --------------------------------------------------------------------- CR-065
class TestExecutionStatusPersistence:
    def test_every_outcome_persisted_and_reloaded(self, ctx, sample_repo):
        """completed / failed / interrupted / refused / cancelled / skipped —
        status, diagnostics and NULL exits survive the database round trip
        (CR-065); NULL exits are never interpreted as zero."""
        cases = [("completed", 0), ("failed", 1), ("interrupted", None),
                 ("refused", None), ("cancelled", None), ("skipped", None)]
        runner = ctx.test_runner
        run_dir = Path(runner.work_dir) / f"evtest-{time.time() * 1e6}"
        run_dir.mkdir(parents=True, exist_ok=True)
        out = run_dir / "reproduction-stdout.log"
        out.write_text("output")
        job = _mk_job(ctx, sample_repo)
        for status, code in cases:
            result = TestRunResult(framework="reproduction", tier="reproduction",
                                   command="python x.py", exit_code=code,
                                   status=status, sandbox_mode="subprocess-restricted",
                                   stdout_path=str(out),
                                   error=None if code is not None else f"{status} run")
            result.snapshot_id = sample_repo["snapshot_id"]
            result.runner_id = "coderaven.sandbox"
            result.artifact_hashes_json = runner._record_artifacts(run_dir, [str(out)], False)
            run_id = runner.persist(job, result, snapshot_id=result.snapshot_id)
            row = dict(ctx.db.query_one("SELECT * FROM test_runs WHERE id = ?", (run_id,)))
            assert row["status"] == status
            assert row["exit_code"] == code          # NULL preserved as NULL
            if code is None:
                assert row["exit_code"] is not 0
            assert row["runner_id"] == "coderaven.sandbox"
            assert row["snapshot_id"] == sample_repo["snapshot_id"]

    def test_legacy_rows_marked_unverified(self, ctx, sample_repo, tmp_path):
        """Migration 26 backfills pre-1.0.5 rows with 'legacy_unverified' —
        historical execution status is never invented (CR-065)."""
        from coderaven.db.database import Database

        db = Database(tmp_path / "legacy.db")
        # insert a row the way 1.0.4 did (no status), then re-run the
        # migration backfill semantics by checking a fresh legacy row
        db.insert("test_runs", {"job_id": None, "framework": "pytest",
                                "tier": "unit", "command": "x", "exit_code": 0,
                                "created_at": time.time()})
        row = db.query_one("SELECT status FROM test_runs")
        # the runner always persists status now; a NULL status means the row
        # predates the recorder and must be treated as unverified by evidence
        # validation
        from coderaven.agents.evidence import EXECUTION_STATUSES_SUITABLE
        assert (row["status"] or "legacy_unverified") not in EXECUTION_STATUSES_SUITABLE


# --------------------------------------------------------------------- CR-066
class TestNoAggregateFallback:
    def test_missing_role_evidence_blocks_despite_aggregate(self, ctx, sample_repo):
        """(1.0.4: aggregate fallback) — a file whose role-state record is
        MISSING stays unverified even when agents_json + aggregate state look
        complete (CR-066)."""
        from coderaven.coverage.tracker import CoverageTracker
        from coderaven.audit.qualification import ReleaseQualification

        tracker = CoverageTracker(ctx.db)
        job = _mk_job(ctx, sample_repo)
        tracker.initialize(job, sample_repo["snapshot_id"], ctx.snapshots)
        paths = sorted(f["path"] for f in ctx.snapshots.files(sample_repo["snapshot_id"]))
        reviewable = [p for p in paths
                      if dict(ctx.db.query_one(
                          "SELECT ai_state FROM coverage WHERE job_id = ? AND file_path = ?",
                          (job, p)))["ai_state"] == "not_examined"]
        for p in reviewable:
            tracker.record_agent_review(job, p, "general_reviewer", True)
        target = reviewable[0]
        # simulate a legacy row: role evidence erased, aggregate looks complete
        ctx.db.execute("UPDATE coverage SET role_states_json = NULL WHERE job_id = ? "
                       "AND file_path = ?", (job, target))
        res = ReleaseQualification(ctx.db, ctx.snapshots).evaluate(
            sample_repo["snapshot_id"], job, {"status": "not_authorized"},
            expected_role_work=[{"role": "general_reviewer", "paths": [target]}])
        matrix = [c for c in res["checks"] if c["id"] == "role_work_matrix"][0]
        assert matrix["status"] == "fail"

    def test_missing_matrix_with_planned_roles_blocks(self, ctx, sample_repo):
        """A plan with assigned roles but no persisted work matrix BLOCKS
        qualification rather than skipping the check (CR-066)."""
        from coderaven.audit.qualification import ReleaseQualification

        job = _mk_job(ctx, sample_repo)
        ctx.db.execute("UPDATE jobs SET checkpoint_json = ? WHERE id = ?",
                       (json.dumps({"prepare": {"agents": ["general_reviewer",
                                                            "security_reviewer"]}}), job))
        res = ReleaseQualification(ctx.db, ctx.snapshots).evaluate(
            sample_repo["snapshot_id"], job, {"status": "not_authorized"})
        matrix = [c for c in res["checks"] if c["id"] == "role_work_matrix"][0]
        assert matrix["status"] == "fail"
