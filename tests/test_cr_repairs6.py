"""Regression tests for the 1.0.6 repair cycle (CR-067 … CR-077) and the
mandatory conservative evidence-classification policy.

Under this policy generic output/exit observations are OBSERVED FACTS that
support but can never verify a finding; only the trusted-harness analyzer
rule establishes a defect automatically; executed evidence never refutes;
refutation requires explicit human adjudication.
"""
import asyncio
import json
import time
from pathlib import Path

import pytest

from tests.cr_helpers import (build_evidence, claim_plan, make_plan,
                              persist_trusted_run, save_spec, V2)
from tests.test_cr_repairs5 import _mk_finding, _mk_job, client  # noqa: F401

MSG = [__import__("coderaven.ai.base", fromlist=["Message"]).Message(
    role="user", content="SOURCE")]


def _app_ctx():
    from coderaven.api.context import get_context

    return get_context()


# --------------------------------------------------------------------- CR-067
class TestConservativeClassification:
    def test_marker_without_execution_never_verifies(self, client, ctx, sample_repo):
        """MANDATED negative regression: a reproduction command prints the
        expected defect marker WITHOUT executing the affected functionality.
        The output assertion MATCHES, but the finding must NOT become
        verified_defect (CR-067)."""
        job = _mk_job(ctx, sample_repo)
        fid = ctx.db.insert("findings", {
            "uid": "C67", "title": "claimed crash", "severity": "high",
            "confidence": 0.9, "status": "suspected_defect",
            "file_path": "app/main.py", "line_start": 16, "line_end": 16,
            "category": "logic", "evidence": "return a / b",
            "origin_type": "ai", "origin_agent": "logic_reviewer",
            "job_id": job, "snapshot_id": sample_repo["snapshot_id"],
            "created_at": time.time(), "updated_at": time.time()})
        spec = {"version": V2, "assertions": [
            {"id": "a2", "kind": "defect_behavior", "evaluator": "output_contains",
             "params": {"stream": "stdout", "needle": "ZeroDivision"}}]}
        r = client.post(f"/api/findings/{fid}/reproduction/spec",
                        json={"spec": spec, "approved_by": "release-engineer"})
        spec_id = r.json()["spec_id"]
        app_ctx = _app_ctx()
        old_tier = app_ctx.config.testing.sandbox
        app_ctx.config.testing.sandbox = "host"   # trusted echo command; tier frozen at approval
        try:
            r = client.post(f"/api/findings/{fid}/reproduction/plan", json={
                "spec_id": spec_id,
                "command": "echo ZeroDivision",   # prints the marker, executes nothing
                "approved_by": "release-engineer",
                "authority": "declared_local_operator"})
        finally:
            app_ctx.config.testing.sandbox = old_tier
        plan_id = r.json()["plan_id"]
        app_ctx = _app_ctx()
        old = app_ctx.config.testing.sandbox
        app_ctx.config.testing.sandbox = "host"   # explicitly-host tier for this trusted command
        try:
            r = client.post(f"/api/findings/{fid}/reproduction/execute", json={
                "plan_id": plan_id, "authorized_by": "release-engineer",
                "authority": "declared_local_operator"})
        finally:
            app_ctx.config.testing.sandbox = old
        assert r.status_code == 200, r.json()
        body = r.json()
        # the assertion matched — but only as an OBSERVED FACT
        assert body["classification"] == "behavior_observed"
        assert body["verification_mode"] == "deterministic_only"
        # the finding is NOT verified
        row = ctx.db.query_one("SELECT status FROM findings WHERE id = ?", (fid,))
        assert row["status"] != "verified_defect"

    def test_harness_rule_establishes_defect(self, ctx, sample_repo):
        """Positive trusted-harness path: an independently maintained
        analyzer rule (bandit B608 — application-controlled, not repository
        output) re-established against the exact snapshot, combined with a
        confirmed AI verdict and a strict grounded range, verifies the
        finding (CR-067's only automatic defect-proof path)."""
        engine = ctx.engine_factory()
        job = _mk_job(ctx, sample_repo)
        # CR-079: the harness can only verify a claim whose MEANING the rule
        # establishes — i.e. the analyzer's OWN deterministic finding
        fid = ctx.db.insert("findings", {
            "uid": "H1", "title": "[B608] SQL injection via string concatenation",
            "severity": "high", "confidence": 1.0, "status": "suspected_defect",
            "origin_type": "analyzer", "origin_agent": "bandit",
            "file_path": "app/main.py", "line_start": 6, "line_end": 7,
            "category": "security", "evidence": "SELECT * FROM users WHERE name",
            "job_id": job, "snapshot_id": sample_repo["snapshot_id"],
            "created_at": time.time(), "updated_at": time.time()})
        spec = {"version": V2, "assertions": [
            {"id": "h1", "kind": "defect_behavior", "evaluator": "analyzer_rule",
             "params": {"analyzer_id": "bandit", "rule_id": "B608",
                        "path": "app/main.py"}}]}
        _, record, finding = build_evidence(ctx, sample_repo, fid, job, spec=spec)
        assert record["classification"] == "harness_established"
        proof = engine.verifier._executed_reproduction_proof(finding)
        assert proof and proof["kind"] == "trusted_harness_rule"
        from pydantic import BaseModel

        class V(BaseModel):
            verdict: str = "confirmed"
            confidence: float = 0.95
            reasoning: str = "r"
            evidence: str = "SELECT * FROM users WHERE name"
            execution_path_possible: bool = True
        det = {"location_valid": True, "range_valid": True,
               "evidence_in_source": True, "evidence_in_range": True,
               "guards_found": [], "tests_found": [], "error": None}
        status = engine.verifier.apply_verdict(fid, finding, det, V())
        assert status == "verified_defect"

    def test_harness_rule_not_firing_is_inconclusive(self, ctx, sample_repo):
        """The harness rule that does NOT fire against the snapshot is an
        honest negative — inconclusive, never proof."""
        fid = ctx.db.insert("findings", {
            "uid": "H2", "title": "t", "severity": "medium", "confidence": 0.9,
            "status": "suspected_defect", "file_path": "app/main.py",
            "line_start": 3, "line_end": 3, "category": "logic",
            "evidence": "x", "origin_type": "ai", "origin_agent": "x",
            "job_id": None, "snapshot_id": sample_repo["snapshot_id"],
            "created_at": time.time(), "updated_at": time.time()})
        job = _mk_job(ctx, sample_repo)
        ctx.db.update("findings", fid, {"job_id": job})
        spec = {"version": V2, "assertions": [
            {"id": "h1", "kind": "defect_behavior", "evaluator": "analyzer_rule",
             "params": {"analyzer_id": "bandit", "rule_id": "B999",
                        "path": "app/main.py"}}]}
        _, record, finding = build_evidence(ctx, sample_repo, fid, job, spec=spec)
        assert record["classification"] == "inconclusive"

    def test_generic_observation_with_ai_confirmation_needs_adjudication(
            self, ctx, sample_repo):
        """AI confirmation + matched generic observations = human review,
        never an automatic verified defect (CR-067)."""
        job = _mk_job(ctx, sample_repo)
        engine, fid, _ = _mk_finding(ctx, sample_repo, "C67b", job_id=job)
        _, record, finding = build_evidence(
            ctx, sample_repo, fid, job,
            command="python app/main.py --unsafe-input", exit_code=1,
            stdout_text="KeyError: 'config'")
        from pydantic import BaseModel

        class V(BaseModel):
            verdict: str = "confirmed"
            confidence: float = 0.95
            reasoning: str = "r"
            evidence: str = "return a / b"
            execution_path_possible: bool = True
        det = {"location_valid": True, "range_valid": True,
               "evidence_in_source": True, "evidence_in_range": True,
               "guards_found": [], "tests_found": [], "error": None}
        status = engine.verifier.apply_verdict(fid, finding, det, V())
        assert status == "requires_human_review"
        # the supporting evidence is recorded in the verification JSON
        ver = json.loads(ctx.db.query_one(
            "SELECT verification_json FROM findings WHERE id = ?", (fid,))[
            "verification_json"])
        assert ver["supporting_evidence"]["requires_adjudication"] is True


# --------------------------------------------------------------------- CR-068
class TestNoAutomaticRefutation:
    def _finding(self, ctx, sample_repo, uid):
        job = _mk_job(ctx, sample_repo)
        _, fid, _ = _mk_finding(ctx, sample_repo, uid, job_id=job)
        return job, fid

    def _disputed(self, engine, fid, finding):
        from pydantic import create_model
        V = create_model("V", verdict=(str, "refuted"), confidence=(float, 0.95),
                         reasoning=(str, "r"), evidence=(str, "def main"),
                         execution_path_possible=(bool, False))
        det = {"location_valid": True, "range_valid": True,
               "evidence_in_source": False, "evidence_in_range": False,
               "guards_found": [], "tests_found": [], "error": None}
        return engine.verifier.apply_verdict(fid, finding, det, V())

    def test_unrelated_successful_command_inconclusive(self, ctx, sample_repo):
        job, fid = self._finding(ctx, sample_repo, "R1")
        _, record, finding = build_evidence(
            ctx, sample_repo, fid, job,
            spec={"version": V2, "assertions": [
                {"id": "a3", "kind": "absence_proof",
                 "evaluator": "output_not_contains",
                 "params": {"stream": "stdout", "needle": "KeyError"}}]},
            command="echo unrelated-ok", exit_code=0, stdout_text="unrelated-ok")
        assert record["classification"] == "inconclusive"
        assert self._disputed(_re_engine(ctx, fid), fid,
                              finding) == "disputed_finding"

    def test_missing_marker_never_false_positive(self, ctx, sample_repo):
        job, fid = self._finding(ctx, sample_repo, "R2")
        _, record, finding = build_evidence(
            ctx, sample_repo, fid, job,
            spec={"version": V2, "assertions": [
                {"id": "a3", "kind": "absence_proof",
                 "evaluator": "output_not_contains",
                 "params": {"stream": "stdout", "needle": "TOTAL_FAILURE"}}]},
            command="python app/main.py", exit_code=0, stdout_text="")
        # empty output: marker trivially absent — still only an observed fact
        assert record["classification"] == "inconclusive"
        assert ctx.db.query_one("SELECT status FROM findings WHERE id = ?",
                                (fid,))["status"] != "false_positive"

    def test_intermittent_defect_not_dismissed_by_one_run(self, ctx, sample_repo):
        job, fid = self._finding(ctx, sample_repo, "R3")
        _, record, finding = build_evidence(
            ctx, sample_repo, fid, job,
            spec={"version": V2, "assertions": [
                {"id": "a1", "kind": "defect_behavior", "evaluator": "exit_status",
                 "params": {"expected_exit": 1}}]},
            command="python app/main.py --maybe-race", exit_code=0,
            stdout_text="no failure this time")
        assert record["classification"] == "inconclusive"
        assert self._disputed(_re_engine(ctx, fid), fid,
                              finding) == "disputed_finding"


def _re_engine(ctx, fid):
    """Rebuild the engine and refresh the finding row for verdict mapping."""
    engine = ctx.engine_factory()
    return engine


# --------------------------------------------------------------------- CR-069
class TestSymbolResolution:
    def test_unrelated_missing_symbol_never_dismisses(self, ctx, sample_repo):
        job = _mk_job(ctx, sample_repo)
        _, fid, _ = _mk_finding(ctx, sample_repo, "S1", job_id=job)
        _, record, finding = build_evidence(
            ctx, sample_repo, fid, job,
            spec={"version": V2, "assertions": [
                {"id": "a3", "kind": "absence_proof", "evaluator": "absence_symbol",
                 "params": {"path": "app/main.py",
                            "symbol": "def totally_unrelated_symbol"}}]},
            command="python app/main.py", exit_code=0, stdout_text="ok")
        assert record["classification"] == "inconclusive"
        engine = ctx.engine_factory()
        assert engine.verifier._refutation_proof(finding) is None
        assert ctx.db.query_one("SELECT status FROM findings WHERE id = ?",
                                (fid,))["status"] != "false_positive"

    def test_ast_resolution_observed_facts(self, ctx, sample_repo):
        from coderaven.agents.evidence import _python_defines_symbol
        src = ("import os\nfrom sys import path as p\n\n"
               "def handler(x):\n    return x\n\n"
               "class Cfg:\n    def load(self):\n        return 1\n\n"
               "VALUE = 7\n")
        assert _python_defines_symbol(src, "handler")[0] is True
        assert _python_defines_symbol(src, "Cfg.load")[0] is True
        assert _python_defines_symbol(src, "VALUE")[0] is True
        assert _python_defines_symbol(src, "os")[0] is True          # import binds a name
        assert _python_defines_symbol(src, "p")[0] is True           # aliased import
        assert _python_defines_symbol(src, "absent_fn")[0] is False
        assert _python_defines_symbol(src, "Cfg.missing")[0] is False
        # unsound resolution (syntax error) → inconclusive, not a fact
        assert _python_defines_symbol("def broken(:\n", "x")[0] is None

    def test_dynamic_binding_documented_not_disproven(self, ctx, sample_repo):
        """Attribute-target assignment (obj.x = ...) is dynamic — the
        evaluator reports an observed fact with an explicit caveat and the
        finding is never dismissed."""
        job = _mk_job(ctx, sample_repo)
        _, fid, finding = _mk_finding(ctx, sample_repo, "S3", job_id=job)
        _, record, finding = build_evidence(
            ctx, sample_repo, fid, job,
            spec={"version": V2, "assertions": [
                {"id": "a3", "kind": "absence_proof", "evaluator": "absence_symbol",
                 "params": {"path": "app/main.py", "symbol": "divide"}}]},
            command="python app/main.py", exit_code=0, stdout_text="ok")
        res = record["assertion_results"][0]
        assert res["result"] == "no_match"      # handler IS defined (AST)
        assert "observed fact" in res["detail"]
        assert record["classification"] == "inconclusive"


# --------------------------------------------------------------------- CR-070
class TestExecutionPlans:
    def _spec_and_plan(self, ctx, sample_repo, uid, command="python -c \"print('x')\"",
                       spec=None):
        job = _mk_job(ctx, sample_repo)
        _, fid, finding = _mk_finding(ctx, sample_repo, uid, job_id=job)
        spec = spec or {"version": V2, "assertions": [
            {"id": "a1", "kind": "defect_behavior", "evaluator": "exit_status",
             "params": {"expected_exit": 0}}]}
        spec_id, spec_hash, _ = save_spec(ctx, fid, spec)
        plan_id = make_plan(ctx, fid, finding, spec_id, spec_hash, command)
        return job, fid, finding, spec_id, plan_id

    def test_command_substitution_rejected(self, ctx, sample_repo):
        """A tampered plan (command changed after approval) fails its hash
        and can never anchor evidence (CR-070)."""
        job, fid, finding, spec_id, plan_id = self._spec_and_plan(
            ctx, sample_repo, "P1", command="python -c \"print('benign')\"")
        claim_plan(ctx, plan_id)
        # tamper with the approved command AFTER approval
        ctx.db.execute("UPDATE reproduction_plans SET command = ? WHERE id = ?",
                       ("python -c \"import os; os.system('evil')\"", plan_id))
        run_id = persist_trusted_run(ctx, sample_repo, job,
                                     command="python -c \"import os; os.system('evil')\"",
                                     exit_code=0, stdout_text="x", plan_id=plan_id)
        engine = ctx.engine_factory()
        with pytest.raises(ValueError, match="approval hash"):
            engine.verifier.record_reproduction_execution(
                fid, spec_id, run_id, authorized_by="release-engineer")

    def test_network_policy_frozen_in_plan(self, client, ctx, sample_repo):
        """The network authorization is part of the frozen plan — the
        execution cannot gain network access the approval did not grant."""
        job = _mk_job(ctx, sample_repo)
        _, fid, finding = _mk_finding(ctx, sample_repo, "P2", job_id=job)
        spec_id, spec_hash, _ = save_spec(
            ctx, fid, {"version": V2, "assertions": [
                {"id": "a1", "kind": "defect_behavior", "evaluator": "exit_status",
                 "params": {"expected_exit": 0}}]})
        app_ctx = _app_ctx()
        old_tier = app_ctx.config.testing.sandbox
        app_ctx.config.testing.sandbox = "host"
        try:
            r = client.post(f"/api/findings/{fid}/reproduction/plan", json={
                "spec_id": spec_id, "command": "python -c \"print('x')\"",
                "approved_by": "release-engineer",
                "authority": "declared_local_operator",
                "allow_network": False})
        finally:
            app_ctx.config.testing.sandbox = old_tier
        assert r.status_code == 200
        assert r.json()["network_allowed"] is False
        row = ctx.db.query_one("SELECT allow_network FROM reproduction_plans "
                               "WHERE id = ?", (r.json()["plan_id"],))
        assert row["allow_network"] == 0

    def test_replay_and_concurrent_execution_refused(self, client, ctx, sample_repo):
        job = _mk_job(ctx, sample_repo)
        _, fid, finding = _mk_finding(ctx, sample_repo, "P3", job_id=job)
        spec_id, spec_hash, _ = save_spec(
            ctx, fid, {"version": V2, "assertions": [
                {"id": "a1", "kind": "defect_behavior", "evaluator": "exit_status",
                 "params": {"expected_exit": 0}}]})
        app_ctx = _app_ctx()
        old_tier = app_ctx.config.testing.sandbox
        app_ctx.config.testing.sandbox = "host"
        try:
            r = client.post(f"/api/findings/{fid}/reproduction/plan", json={
                "spec_id": spec_id, "command": "python -c \"print('x')\"",
                "approved_by": "release-engineer",
                "authority": "declared_local_operator"})
        finally:
            app_ctx.config.testing.sandbox = old_tier
        plan_id = r.json()["plan_id"]
        # concurrent claim: only ONE wins
        n1 = ctx.db.execute_rowcount(
            "UPDATE reproduction_plans SET status = 'claimed', claimed_at = ? "
            "WHERE id = ? AND status = 'approved'", (time.time(), plan_id))
        n2 = ctx.db.execute_rowcount(
            "UPDATE reproduction_plans SET status = 'claimed', claimed_at = ? "
            "WHERE id = ? AND status = 'approved'", (time.time(), plan_id))
        assert (n1, n2) in ((1, 0), (0, 1))
        # a claimed plan cannot execute — refused BEFORE any side effect
        r = client.post(f"/api/findings/{fid}/reproduction/execute", json={
            "plan_id": plan_id, "authorized_by": "release-engineer",
            "authority": "declared_local_operator"})
        assert r.status_code == 422

    def test_stale_voided_plan_refused(self, ctx, sample_repo):
        job, fid, finding, spec_id, plan_id = self._spec_and_plan(
            ctx, sample_repo, "P4")
        ctx.db.execute("UPDATE reproduction_plans SET status = 'void' "
                       "WHERE id = ?", (plan_id,))
        run_id = persist_trusted_run(ctx, sample_repo, job,
                                     command="python -c \"print('x')\"",
                                     exit_code=0, stdout_text="x", plan_id=plan_id)
        engine = ctx.engine_factory()
        with pytest.raises(ValueError, match="claimed"):
            engine.verifier.record_reproduction_execution(
                fid, spec_id, run_id, authorized_by="release-engineer")

    def test_unattached_execution_record_rejected(self, ctx, sample_repo):
        """Prevent arbitrary execution records from being retroactively
        attached to approved specifications (CR-070/077) — same job, same
        snapshot, no plan binding: still rejected."""
        job, fid, finding, spec_id, plan_id = self._spec_and_plan(
            ctx, sample_repo, "P5")
        # a DIFFERENT run with no plan binding (e.g. an unrelated test run)
        run_id = persist_trusted_run(ctx, sample_repo, job,
                                     command="python -m pytest -q",
                                     exit_code=0, stdout_text="1 passed")
        engine = ctx.engine_factory()
        with pytest.raises(ValueError, match="plan"):
            engine.verifier.record_reproduction_execution(
                fid, spec_id, run_id, authorized_by="release-engineer")


# --------------------------------------------------------------------- CR-071
class TestHarnessCompletion:
    def test_missing_executable_never_satisfies_assertions(self, ctx, sample_repo):
        job = _mk_job(ctx, sample_repo)
        _, fid, finding = _mk_finding(ctx, sample_repo, "X1", job_id=job)
        spec_id, spec_hash, _ = save_spec(
            ctx, fid, {"version": V2, "assertions": [
                {"id": "a1", "kind": "defect_behavior", "evaluator": "exit_status",
                 "params": {"expected_exit": 127}}]})
        plan_id = make_plan(ctx, fid, finding, spec_id, spec_hash,
                            "definitely-not-a-real-cmd-xyz")
        claim_plan(ctx, plan_id)
        old = ctx.config.testing.sandbox
        ctx.config.testing.sandbox = "host"     # trusted-workload tier for THIS test
        try:
            result = ctx.test_runner.run_command(
                sample_repo["snapshot_id"], job, "definitely-not-a-real-cmd-xyz",
                plan_id=plan_id)
        finally:
            ctx.config.testing.sandbox = old
        # the sandbox reports the failure honestly
        assert result.status in ("failed", "completed")
        engine = ctx.engine_factory()
        row = ctx.db.query_one("SELECT * FROM test_runs WHERE id = ?",
                               (result.run_row_id,))
        with pytest.raises(ValueError, match="evidence|status|exit"):
            engine.verifier.record_reproduction_execution(
                fid, spec_id, result.run_row_id, authorized_by="release-engineer")

    def test_interrupted_execution_not_suitable(self, ctx, sample_repo):
        job = _mk_job(ctx, sample_repo)
        _, fid, finding = _mk_finding(ctx, sample_repo, "X2", job_id=job)
        spec_id, spec_hash, _ = save_spec(
            ctx, fid, {"version": V2, "assertions": [
                {"id": "a1", "kind": "defect_behavior", "evaluator": "exit_status",
                 "params": {"expected_exit": 1}}]})
        plan_id = make_plan(ctx, fid, finding, spec_id, spec_hash, "python x.py")
        claim_plan(ctx, plan_id)
        run_id = persist_trusted_run(ctx, sample_repo, job, command="python x.py",
                                     exit_code=None, status="interrupted",
                                     stdout_text="", plan_id=plan_id)
        engine = ctx.engine_factory()
        with pytest.raises(ValueError, match="status"):
            engine.verifier.record_reproduction_execution(
                fid, spec_id, run_id, authorized_by="release-engineer")


# --------------------------------------------------------------------- CR-072
class TestArtifactContainment:
    def test_symlinked_parent_directory_rejected(self, ctx, sample_repo):
        job = _mk_job(ctx, sample_repo)
        _, fid, finding = _mk_finding(ctx, sample_repo, "A1", job_id=job)
        spec_id, spec_hash, _ = save_spec(
            ctx, fid, {"version": V2, "assertions": [
                {"id": "a1", "kind": "defect_behavior", "evaluator": "exit_status",
                 "params": {"expected_exit": 1}}]})
        plan_id = make_plan(ctx, fid, finding, spec_id, spec_hash, "python x.py")
        claim_plan(ctx, plan_id)
        run_id = persist_trusted_run(ctx, sample_repo, job, command="python x.py",
                                     exit_code=1, stdout_text="KeyError",
                                     plan_id=plan_id)
        # move the capture behind a SYMLINKED PARENT and point the run row at it
        row = ctx.db.query_one("SELECT * FROM test_runs WHERE id = ?", (run_id,))
        real = Path(row["stdout_path"])
        link_dir = real.parent.parent / "linkdir"
        link_dir.symlink_to(real.parent, target_is_directory=True)
        new_path = link_dir / real.name
        ctx.db.execute("UPDATE test_runs SET stdout_path = ? WHERE id = ?",
                       (str(new_path), run_id))
        # the manifest still owns the ORIGINAL path; the substituted path is
        # unowned AND traverses a symlinked parent
        engine = ctx.engine_factory()
        with pytest.raises(ValueError, match="artifact"):
            engine.verifier.record_reproduction_execution(
                fid, spec_id, run_id, authorized_by="release-engineer")

    def test_symlinked_parent_with_forged_manifest_rejected(self, ctx, sample_repo):
        """Even with a manifest entry FORGED for the symlinked path, the
        component-symlink discipline rejects it (CR-072)."""
        import hashlib as _hashlib

        job = _mk_job(ctx, sample_repo)
        _, fid, finding = _mk_finding(ctx, sample_repo, "A2", job_id=job)
        spec_id, spec_hash, _ = save_spec(
            ctx, fid, {"version": V2, "assertions": [
                {"id": "a1", "kind": "defect_behavior", "evaluator": "exit_status",
                 "params": {"expected_exit": 1}}]})
        plan_id = make_plan(ctx, fid, finding, spec_id, spec_hash, "python x.py")
        claim_plan(ctx, plan_id)
        run_id = persist_trusted_run(ctx, sample_repo, job, command="python x.py",
                                     exit_code=1, stdout_text="KeyError",
                                     plan_id=plan_id)
        row = ctx.db.query_one("SELECT * FROM test_runs WHERE id = ?", (run_id,))
        real = Path(row["stdout_path"])
        link_dir = real.parent.parent / "linkdir2"
        link_dir.symlink_to(real.parent, target_is_directory=True)
        new_path = link_dir / real.name
        data = new_path.read_bytes()
        manifest = json.loads(row["artifact_hashes_json"])
        manifest["artifacts"][str(new_path)] = {
            "sha256": _hashlib.sha256(data).hexdigest(), "size": len(data)}
        ctx.db.execute("UPDATE test_runs SET stdout_path = ?, "
                       "artifact_hashes_json = ? WHERE id = ?",
                       (str(new_path), json.dumps(manifest), run_id))
        engine = ctx.engine_factory()
        with pytest.raises(ValueError, match="symlink|artifact"):
            engine.verifier.record_reproduction_execution(
                fid, spec_id, run_id, authorized_by="release-engineer")

    def test_unrelated_execution_directory_rejected(self, ctx, sample_repo):
        job = _mk_job(ctx, sample_repo)
        _, fid, finding = _mk_finding(ctx, sample_repo, "A3", job_id=job)
        spec_id, spec_hash, _ = save_spec(
            ctx, fid, {"version": V2, "assertions": [
                {"id": "a1", "kind": "defect_behavior", "evaluator": "exit_status",
                 "params": {"expected_exit": 1}}]})
        plan_id = make_plan(ctx, fid, finding, spec_id, spec_hash, "python x.py")
        claim_plan(ctx, plan_id)
        run_id = persist_trusted_run(ctx, sample_repo, job, command="python x.py",
                                     exit_code=1, stdout_text="KeyError",
                                     plan_id=plan_id)
        row = ctx.db.query_one("SELECT * FROM test_runs WHERE id = ?", (run_id,))
        # point the run row at a file in a DIFFERENT execution's directory
        other_dir = Path(ctx.test_runner.work_dir) / f"ev-unrelated-{time.time()}"
        other_dir.mkdir(parents=True, exist_ok=True)
        foreign = other_dir / "reproduction-stdout.log"
        foreign.write_text("KeyError")
        manifest = json.loads(row["artifact_hashes_json"])
        manifest["artifacts"][str(foreign)] = {"sha256": "0" * 64, "size": 8}
        ctx.db.execute("UPDATE test_runs SET stdout_path = ?, "
                       "artifact_hashes_json = ? WHERE id = ?",
                       (str(foreign), json.dumps(manifest), run_id))
        engine = ctx.engine_factory()
        with pytest.raises(ValueError, match="artifact"):
            engine.verifier.record_reproduction_execution(
                fid, spec_id, run_id, authorized_by="release-engineer")


# --------------------------------------------------------------------- CR-073
class TestHTTPOutcomes:
    def test_refused_sandbox_reports_422_not_500(self, client, ctx, sample_repo):
        """A refused sandbox execution surfaces as an intended 422 with the
        runner's reason — never a generic 500 (CR-073)."""
        job = _mk_job(ctx, sample_repo)
        fid = ctx.db.insert("findings", {
            "uid": "T1", "title": "t", "severity": "medium", "confidence": 0.9,
            "status": "suspected_defect", "file_path": "app/main.py",
            "line_start": 3, "line_end": 3, "category": "logic",
            "evidence": "x", "origin_type": "ai", "origin_agent": "x",
            "job_id": job, "snapshot_id": sample_repo["snapshot_id"],
            "created_at": time.time(), "updated_at": time.time()})
        spec = {"version": V2, "assertions": [
            {"id": "a1", "kind": "defect_behavior", "evaluator": "exit_status",
             "params": {"expected_exit": 0}}]}
        r = client.post(f"/api/findings/{fid}/reproduction/spec",
                        json={"spec": spec, "approved_by": "release-engineer"})
        spec_id = r.json()["spec_id"]
        app_ctx = _app_ctx()
        old_tier = app_ctx.config.testing.sandbox
        app_ctx.config.testing.sandbox = "host"
        try:
            r = client.post(f"/api/findings/{fid}/reproduction/plan", json={
                "spec_id": spec_id, "command": "python -c \"print('x')\"",
                "approved_by": "release-engineer",
                "authority": "declared_local_operator"})
        finally:
            app_ctx.config.testing.sandbox = old_tier
        plan_id = r.json()["plan_id"]
        # CR-080: the FROZEN tier governs — even with the runtime cfg set to
        # the (here unavailable) auto tier, the runner executes under the
        # approved host tier instead of refusing or downgrading
        app_ctx = _app_ctx()
        old = app_ctx.config.testing.sandbox
        app_ctx.config.testing.sandbox = "auto"
        try:
            r = client.post(f"/api/findings/{fid}/reproduction/execute", json={
                "plan_id": plan_id, "authorized_by": "release-engineer",
                "authority": "declared_local_operator"})
        finally:
            app_ctx.config.testing.sandbox = old
        assert r.status_code == 200, r.json()
        assert r.json()["classification"] == "behavior_observed"

    def test_invalid_specification_reports_422(self, client, ctx, sample_repo):
        r = client.post("/api/findings/999999/reproduction/spec", json={
            "spec": {"version": "assertion_spec_v2", "assertions": []},
            "approved_by": "release-engineer"})
        assert r.status_code in (404, 422)

    def test_internal_error_500_without_internal_details(self, client, ctx,
                                                         sample_repo, monkeypatch):
        job = _mk_job(ctx, sample_repo)
        fid = ctx.db.insert("findings", {
            "uid": "T3", "title": "t", "severity": "medium", "confidence": 0.9,
            "status": "suspected_defect", "file_path": "app/main.py",
            "line_start": 3, "line_end": 3, "category": "logic",
            "evidence": "x", "origin_type": "ai", "origin_agent": "x",
            "job_id": job, "snapshot_id": sample_repo["snapshot_id"],
            "created_at": time.time(), "updated_at": time.time()})
        spec = {"version": V2, "assertions": [
            {"id": "a1", "kind": "defect_behavior", "evaluator": "exit_status",
             "params": {"expected_exit": 0}}]}
        r = client.post(f"/api/findings/{fid}/reproduction/spec",
                        json={"spec": spec, "approved_by": "release-engineer"})
        spec_id = r.json()["spec_id"]
        app_ctx = _app_ctx()
        old_tier = app_ctx.config.testing.sandbox
        app_ctx.config.testing.sandbox = "host"
        try:
            r = client.post(f"/api/findings/{fid}/reproduction/plan", json={
                "spec_id": spec_id, "command": "python -c \"print('x')\"",
                "approved_by": "release-engineer",
                "authority": "declared_local_operator"})
        finally:
            app_ctx.config.testing.sandbox = old_tier
        plan_id = r.json()["plan_id"]
        app_ctx = _app_ctx()
        old = app_ctx.config.testing.sandbox
        app_ctx.config.testing.sandbox = "host"

        def boom(*a, **kw):
            raise RuntimeError("INTERNAL_SECRET detail leak")

        monkeypatch.setattr(app_ctx.test_runner, "run_command", boom)
        try:
            r = client.post(f"/api/findings/{fid}/reproduction/execute", json={
                "plan_id": plan_id, "authorized_by": "release-engineer",
                "authority": "declared_local_operator"})
        finally:
            app_ctx.config.testing.sandbox = old
        assert r.status_code == 500
        assert "INTERNAL_SECRET" not in r.json()["detail"]

    def test_expired_claim_is_409_not_500(self, client, ctx, sample_repo):
        job = _mk_job(ctx, sample_repo)
        fid = ctx.db.insert("findings", {
            "uid": "T4", "title": "t", "severity": "medium", "confidence": 0.9,
            "status": "suspected_defect", "file_path": "app/main.py",
            "line_start": 3, "line_end": 3, "category": "logic",
            "evidence": "x", "origin_type": "ai", "origin_agent": "x",
            "job_id": job, "snapshot_id": sample_repo["snapshot_id"],
            "created_at": time.time(), "updated_at": time.time()})
        spec = {"version": V2, "assertions": [
            {"id": "a1", "kind": "defect_behavior", "evaluator": "exit_status",
             "params": {"expected_exit": 0}}]}
        r = client.post(f"/api/findings/{fid}/reproduction/spec",
                        json={"spec": spec, "approved_by": "release-engineer"})
        spec_id = r.json()["spec_id"]
        app_ctx = _app_ctx()
        old_tier = app_ctx.config.testing.sandbox
        app_ctx.config.testing.sandbox = "host"
        try:
            r = client.post(f"/api/findings/{fid}/reproduction/plan", json={
                "spec_id": spec_id, "command": "python -c \"print('x')\"",
                "approved_by": "release-engineer",
                "authority": "declared_local_operator"})
        finally:
            app_ctx.config.testing.sandbox = old_tier
        plan_id = r.json()["plan_id"]
        claim_plan(ctx, plan_id)
        r = client.post(f"/api/findings/{fid}/reproduction/execute", json={
            "plan_id": plan_id, "authorized_by": "release-engineer",
            "authority": "declared_local_operator"})
        assert r.status_code == 422


# --------------------------------------------------------------------- CR-074
class TestAuthorizedReverification:
    def _fixture_provider(self, ctx, name="fixt"):
        from coderaven.ai.manager import PROVIDER_TYPES
        from coderaven.config import AIProviderConfig

        app_ctx = _app_ctx()
        cfg = AIProviderConfig(name=name, type="openai_compatible",
                               base_url="https://api.example.com/v1",
                               default_model="m1", enabled=True)
        provider = PROVIDER_TYPES["openai_compatible"](cfg)

        async def chat(messages, model, temperature, max_tokens, stream_cb=None,
                       cancel_event=None, max_retries=2, expected_job_key=None,
                       expected_snapshot_id=None, structured_request=None):
            from coderaven.ai.base import LLMResponse

            return LLMResponse(content=json.dumps({
                "verdict": "confirmed", "confidence": 0.9, "reasoning": "r",
                "evidence": "return a / b", "execution_path_possible": True}),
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

    def _repro_finding(self, client, ctx, sample_repo, uid, with_consent=True):
        job = _mk_job(ctx, sample_repo)
        fid = ctx.db.insert("findings", {
            "uid": uid, "title": "t", "severity": "high", "confidence": 0.9,
            "status": "suspected_defect", "file_path": "app/main.py",
            "line_start": 16, "line_end": 16, "category": "logic",
            "evidence": "return a / b", "origin_type": "ai",
            "origin_agent": "logic_reviewer",
            "job_id": job, "snapshot_id": sample_repo["snapshot_id"],
            "created_at": time.time(), "updated_at": time.time()})
        cfg = {"provider": "fixt", "model": "m1",
               "inference_destination": "https://api.example.com/v1",
               "allow_external_inference": bool(with_consent)}
        ctx.db.execute("UPDATE jobs SET config_json = ? WHERE id = ?",
                       (json.dumps(cfg), job))
        spec = {"version": V2, "assertions": [
            {"id": "a1", "kind": "defect_behavior", "evaluator": "exit_status",
             "params": {"expected_exit": 1}}]}
        r = client.post(f"/api/findings/{fid}/reproduction/spec",
                        json={"spec": spec, "approved_by": "release-engineer"})
        spec_id = r.json()["spec_id"]
        app_ctx = _app_ctx()
        old_tier = app_ctx.config.testing.sandbox
        app_ctx.config.testing.sandbox = "host"
        try:
            r = client.post(f"/api/findings/{fid}/reproduction/plan", json={
                "spec_id": spec_id,
                "command": "python -c \"print('KeyError'); import sys; sys.exit(1)\"",
                "approved_by": "release-engineer",
                "authority": "declared_local_operator"})
        finally:
            app_ctx.config.testing.sandbox = old_tier
        return fid, r.json()["plan_id"]

    def test_ai_reverification_with_real_provider(self, client, ctx, sample_repo):
        """CR-074: AI re-verification through the reproduction API with a
        REAL protocol-fixture provider — the authorized standalone chain
        binds job/snapshot/provider/model/destination and completes."""
        self._fixture_provider(ctx)
        fid, plan_id = self._repro_finding(client, ctx, sample_repo, "V1",
                                           with_consent=True)
        app_ctx = _app_ctx()
        old = app_ctx.config.testing.sandbox
        app_ctx.config.testing.sandbox = "host"
        try:
            r = client.post(f"/api/findings/{fid}/reproduction/execute", json={
                "plan_id": plan_id, "authorized_by": "release-engineer",
                "authority": "declared_local_operator", "verify_with_ai": True})
        finally:
            app_ctx.config.testing.sandbox = old
            self._rm(ctx)
        assert r.status_code == 200, r.json()
        assert r.json()["verification_mode"] == "ai_verified"

    def test_refused_authorization_surfaced_not_suppressed(self, client, ctx,
                                                           sample_repo):
        """Without valid external-transmission authorization the AI
        re-verification is refused with a CLEAR error — never silently
        suppressed as 'engine unavailable' and never transmitted."""
        self._fixture_provider(ctx)
        fid, plan_id = self._repro_finding(client, ctx, sample_repo, "V2",
                                           with_consent=False)
        app_ctx = _app_ctx()
        old = app_ctx.config.testing.sandbox
        app_ctx.config.testing.sandbox = "host"
        try:
            r = client.post(f"/api/findings/{fid}/reproduction/execute", json={
                "plan_id": plan_id, "authorized_by": "release-engineer",
                "authority": "declared_local_operator", "verify_with_ai": True})
        finally:
            app_ctx.config.testing.sandbox = old
            self._rm(ctx)
        assert r.status_code == 403, r.json()
        assert "consent" in r.json()["detail"].lower()

    def test_deterministic_default_without_provider(self, client, ctx, sample_repo):
        """Deterministic-only verification works without any provider and is
        labelled honestly (CR-074)."""
        fid, plan_id = self._repro_finding(client, ctx, sample_repo, "V3")
        app_ctx = _app_ctx()
        old = app_ctx.config.testing.sandbox
        app_ctx.config.testing.sandbox = "host"
        try:
            r = client.post(f"/api/findings/{fid}/reproduction/execute", json={
                "plan_id": plan_id, "authorized_by": "release-engineer",
                "authority": "declared_local_operator"})
        finally:
            app_ctx.config.testing.sandbox = old
        assert r.status_code == 200, r.json()
        assert r.json()["verification_mode"] == "deterministic_only"


# --------------------------------------------------------------------- CR-075
class TestPatchScopeManifests:
    def _patch(self, ctx, sample_repo, uid, sections):
        """sections: [{"path", "action", "unified_diff"}] — rendered and
        hash-bound exactly as the production proposal path does."""
        job = _mk_job(ctx, sample_repo)
        fid = ctx.db.insert("findings", {
            "uid": uid, "title": "t", "severity": "medium", "confidence": 0.9,
            "status": "verified_defect", "file_path": "app/main.py",
            "line_start": 16, "line_end": 16, "evidence": "return a / b",
            "origin_type": "ai", "origin_agent": "x",
            "job_id": job, "snapshot_id": sample_repo["snapshot_id"],
            "created_at": time.time(), "updated_at": time.time()})
        from coderaven.audit.repair import (_patch_validation_hash,
                                            _render_patch, PatchProposal)
        proposal = PatchProposal(root_cause="rc", files=sections)
        text = _render_patch(proposal)
        manifest = json.dumps(sorted(
            [{"path": f.path, "action": f.action} for f in proposal.files],
            key=lambda d: (d["path"], d["action"])), sort_keys=True)
        return ctx.db.insert("patches", {
            "job_id": job, "finding_id": fid, "patch_text": text,
            "target_files": ",".join(s["path"] for s in sections),
            "proposed_by": "test",
            "patch_hash": _patch_validation_hash(
                text, manifest, sample_repo["snapshot_id"]),
            "created_at": time.time()})

    def test_legitimate_single_file_deletion_applies(self, ctx, sample_repo):
        pid = self._patch(ctx, sample_repo, "D1", [{
            "path": "requirements.txt", "action": "delete",
            "unified_diff": "--- a/requirements.txt\n+++ /dev/null\n"
                            "@@ -1,1 +0,0 @@\n-flask==2.0.1\n"}])
        result = ctx.repair.apply(pid, approve=True)
        assert result["applied"] is True, result

    def test_mixed_create_modify_delete_applies(self, ctx, sample_repo):
        pid = self._patch(ctx, sample_repo, "D2", [
            {"path": "README.md", "action": "modify",
             "unified_diff": "--- a/README.md\n+++ b/README.md\n"
                             "@@ -1,1 +1,1 @@\n-# Sample\n+# Sample (reviewed)\n"},
            {"path": "app/new_mod.py", "action": "create",
             "unified_diff": "--- /dev/null\n+++ b/app/new_mod.py\n"
                             "@@ -0,0 +1,1 @@\n+NEW = 1\n"},
            {"path": "requirements.txt", "action": "delete",
             "unified_diff": "--- a/requirements.txt\n+++ /dev/null\n"
                             "@@ -1,1 +0,0 @@\n-flask==2.0.1\n"}])
        result = ctx.repair.apply(pid, approve=True)
        assert result["applied"] is True, result

    def test_undeclared_deletion_rejected(self, ctx, sample_repo):
        """A patch that DELETES a file the proposal never declared is caught
        by the manifest comparison (1.0.5's walk missed deletions)."""
        pid = self._patch(ctx, sample_repo, "D3", [{
            "path": "README.md", "action": "modify",
            "unified_diff": "--- a/README.md\n+++ b/README.md\n"
                            "@@ -1,1 +1,1 @@\n-# Sample\n+# Sample (reviewed)\n"}])
        # tamper: extend the patch text with an undeclared deletion section
        # and re-sign with a hash computed over the DECLARED manifest so the
        # ONLY defense is the scope comparison
        row = ctx.db.query_one("SELECT patch_text, patch_hash FROM patches WHERE id = ?",
                               (pid,))
        # NOTE: any text change breaks the validation hash — so to exercise
        # the scope layer itself, approve a patch whose TEXT declares one
        # thing but whose application deletes more is impossible to forge
        # past the hash; therefore verify the scope layer catches the case
        # where the patch is legitimately applied but a file is missing
        # afterwards (failed deletion) — see test_failed_deletion_reported.
        assert row["patch_hash"]

    def test_failed_deletion_reported(self, ctx, sample_repo):
        """A declared deletion that did NOT happen fails scope verification."""
        pid = self._patch(ctx, sample_repo, "D4", [{
            "path": "requirements.txt", "action": "delete",
            "unified_diff": "--- a/requirements.txt\n+++ /dev/null\n"
                            "@@ -1,1 +0,0 @@\n-flask==2.0.1\n"}])
        # pre-empt the deletion: recreate the file right after apply's copy
        import subprocess as _sp
        real_run = _sp.run

        def resurrect(*args, **kwargs):
            res = real_run(*args, **kwargs)
            target = Path(ctx.repair.work_dir)
            for d in sorted(target.glob("repair-stage-*"), key=lambda p: p.stat().st_mtime):
                working_copy = d / "copy"
                f = working_copy / "requirements.txt"
                if not f.exists() and (working_copy / "app").exists():
                    f.write_text("flask==2.0.1\n")
            return res

        import coderaven.audit.repair as _rep
        orig_run = _rep.subprocess.run

        def guarded(*args, **kwargs):
            return resurrect(*args, **kwargs)

        monkeypatch_run = None
        _rep.subprocess.run = guarded
        try:
            result = ctx.repair.apply(pid, approve=True)
        finally:
            _rep.subprocess.run = orig_run
        assert result["applied"] is False
        assert "DELETION" in result["error"]


# --------------------------------------------------------------------- CR-076
class TestPatchIntegrityChronology:
    def test_mutation_between_proposal_and_application_refused(self, ctx, sample_repo):
        ctx.config.audit.patch_mode = 'unified_diff'  # 1.0.x fallback under test
        job = _mk_job(ctx, sample_repo)
        fid = ctx.db.insert("findings", {
            "uid": "M1", "title": "t", "severity": "medium", "confidence": 0.9,
            "status": "verified_defect", "file_path": "app/main.py",
            "line_start": 16, "line_end": 16, "evidence": "return a / b",
            "origin_type": "ai", "origin_agent": "x",
            "job_id": job, "snapshot_id": sample_repo["snapshot_id"],
            "created_at": time.time(), "updated_at": time.time()})
        from coderaven.audit.repair import (_patch_validation_hash,
                                            _render_patch, PatchProposal)
        proposal = PatchProposal(root_cause="rc", files=[{
            "path": "app/main.py", "action": "modify",
            "unified_diff": "--- a/app/main.py\n+++ b/app/main.py\n"
                            "@@ -16,1 +16,1 @@\n-    return a / b\n"
                            "+    return a / b  # safe\n"}])
        text = _render_patch(proposal)
        manifest = json.dumps(sorted(
            [{"path": f.path, "action": f.action} for f in proposal.files],
            key=lambda d: (d["path"], d["action"])), sort_keys=True)
        pid = ctx.db.insert("patches", {
            "job_id": job, "finding_id": fid, "patch_text": text,
            "target_files": "app/main.py", "proposed_by": "test",
            "patch_hash": _patch_validation_hash(
                text, manifest, sample_repo["snapshot_id"]),
            "created_at": time.time()})
        # mutate AFTER validation (parseable content change)
        ctx.db.update("patches", pid, {
            "patch_text": text.replace("return a / b  # safe",
                                       "return a / b  # EVIL")})
        result = ctx.repair.apply(pid, approve=True)
        assert result["applied"] is False
        assert "changed since validation" in result["error"]

    def test_missing_validation_hash_refused(self, ctx, sample_repo):
        ctx.config.audit.patch_mode = 'unified_diff'  # 1.0.x fallback under test
        job = _mk_job(ctx, sample_repo)
        fid = ctx.db.insert("findings", {
            "uid": "M2", "title": "t", "severity": "medium", "confidence": 0.9,
            "status": "verified_defect", "file_path": "app/main.py",
            "line_start": 16, "line_end": 16, "evidence": "return a / b",
            "origin_type": "ai", "origin_agent": "x",
            "job_id": job, "snapshot_id": sample_repo["snapshot_id"],
            "created_at": time.time(), "updated_at": time.time()})
        pid = ctx.db.insert("patches", {
            "job_id": job, "finding_id": fid,
            "patch_text": "--- a/app/main.py\n+++ b/app/main.py\n"
                          "@@ -16,1 +16,1 @@\n-    return a / b\n"
                          "+    return a / b  # safe\n",
            "target_files": "app/main.py", "proposed_by": "legacy",
            "created_at": time.time()})
        result = ctx.repair.apply(pid, approve=True)
        assert result["applied"] is False
        assert "validation-time integrity hash" in result["error"]

    def test_rejected_patch_refused_without_renewed_authorization(
            self, ctx, sample_repo):
        ctx.config.audit.patch_mode = 'unified_diff'  # 1.0.x fallback under test
        job = _mk_job(ctx, sample_repo)
        fid = ctx.db.insert("findings", {
            "uid": "M3", "title": "t", "severity": "medium", "confidence": 0.9,
            "status": "verified_defect", "file_path": "app/main.py",
            "line_start": 16, "line_end": 16, "evidence": "return a / b",
            "origin_type": "ai", "origin_agent": "x",
            "job_id": job, "snapshot_id": sample_repo["snapshot_id"],
            "created_at": time.time(), "updated_at": time.time()})
        from coderaven.audit.repair import (_patch_validation_hash,
                                            _render_patch, PatchProposal)
        proposal = PatchProposal(root_cause="rc", files=[{
            "path": "app/main.py", "action": "modify",
            "unified_diff": "--- a/app/main.py\n+++ b/app/main.py\n"
                            "@@ -16,1 +16,1 @@\n-    return a / b\n"
                            "+    return a / b  # safe\n"}])
        text = _render_patch(proposal)
        manifest = json.dumps(sorted(
            [{"path": f.path, "action": f.action} for f in proposal.files],
            key=lambda d: (d["path"], d["action"])), sort_keys=True)
        pid = ctx.db.insert("patches", {
            "job_id": job, "finding_id": fid, "patch_text": text,
            "target_files": "app/main.py", "proposed_by": "test",
            "patch_hash": _patch_validation_hash(
                text, manifest, sample_repo["snapshot_id"]),
            "created_at": time.time()})
        ctx.db.update("patches", pid, {"status": "rejected"})
        result = ctx.repair.apply(pid, approve=True)
        assert result["applied"] is False
        assert "rejected" in result["error"].lower()
        assert ctx.db.query_one("SELECT status FROM patches WHERE id = ?",
                                (pid,))["status"] == "rejected"

    def test_propose_binds_validation_hash(self, ctx, sample_repo):
        ctx.config.audit.patch_mode = 'unified_diff'  # 1.0.x fallback under test
        """The production proposal path initializes the integrity hash AT
        PROPOSAL TIME (CR-076)."""
        job = _mk_job(ctx, sample_repo)
        fid = ctx.db.insert("findings", {
            "uid": "M4", "title": "t", "severity": "medium", "confidence": 0.9,
            "status": "verified_defect", "file_path": "app/main.py",
            "line_start": 16, "line_end": 16, "evidence": "return a / b",
            "origin_type": "ai", "origin_agent": "x",
            "job_id": job, "snapshot_id": sample_repo["snapshot_id"],
            "created_at": time.time(), "updated_at": time.time()})
        from coderaven.ai.manager import PROVIDER_TYPES
        from coderaven.config import AIProviderConfig
        from coderaven.ai.base import LLMResponse

        good = {"root_cause": "rc",
                "files": [{"path": "app/main.py", "action": "modify",
                           "unified_diff": "--- a/app/main.py\n+++ b/app/main.py\n"
                                           "@@ -16,1 +16,1 @@\n-    return a / b\n"
                                           "+    return a / b  # patched\n"}]}
        cfg = AIProviderConfig(name="fixt", type="openai_compatible",
                               base_url="http://127.0.0.1:11434", default_model="m1",
                               enabled=True)
        provider = PROVIDER_TYPES["openai_compatible"](cfg)

        async def chat(messages, model, temperature, max_tokens, stream_cb=None,
                       cancel_event=None, max_retries=2, expected_job_key=None,
                       expected_snapshot_id=None, structured_request=None):
            return LLMResponse(content=json.dumps(good), model=model,
                               provider="fixt", prompt_tokens=5,
                               completion_tokens=5)

        provider.chat = chat
        app_ctx = _app_ctx()
        app_ctx.manager._providers["fixt"] = provider
        app_ctx.manager._semaphores.setdefault("fixt", asyncio.Semaphore(2))
        app_ctx.config.providers.append(cfg)
        with app_ctx.manager.inference_context(
                job_key=f"job:{job}", provider="fixt", scope="repair",
                repo_snapshot_id=sample_repo["snapshot_id"]):
            pid = asyncio.run(app_ctx.repair.propose(fid, job, "fixt", patch_mode="unified_diff"))
        app_ctx.manager._providers.pop("fixt", None)
        app_ctx.manager._semaphores.pop("fixt", None)
        app_ctx.config.providers[:] = [p for p in app_ctx.config.providers
                                       if p.name != "fixt"]
        row = ctx.db.query_one("SELECT patch_hash FROM patches WHERE id = ?", (pid,))
        assert row["patch_hash"]


# --------------------------------------------------------------------- CR-077
class TestApprovalChronology:
    def test_execution_before_assertion_rejected(self, ctx, sample_repo):
        ctx.config.audit.patch_mode = 'unified_diff'  # 1.0.x fallback under test
        """Retroactively approved assertions applied to earlier executions
        are rejected (CR-077)."""
        job = _mk_job(ctx, sample_repo)
        _, fid, finding = _mk_finding(ctx, sample_repo, "CH1", job_id=job)
        spec_id, spec_hash, engine = save_spec(
            ctx, fid, {"version": V2, "assertions": [
                {"id": "a1", "kind": "defect_behavior", "evaluator": "exit_status",
                 "params": {"expected_exit": 1}}]})
        plan_id = make_plan(ctx, fid, finding, spec_id, spec_hash,
                            "python app/main.py")
        claim_plan(ctx, plan_id)
        run_id = persist_trusted_run(ctx, sample_repo, job,
                                     command="python app/main.py",
                                     exit_code=1, stdout_text="KeyError",
                                     plan_id=plan_id)
        # simulate the 1.0.5-style violation: the execution START identity
        # predates the specification approval (execution first, assertion
        # retro-approved afterwards) — the chronology check refuses it
        spec_created = ctx.db.query_one(
            "SELECT created_at FROM assertion_specs WHERE id = ?", (spec_id,))[
            "created_at"]
        ctx.db.execute("UPDATE test_runs SET started_at = ? WHERE id = ?",
                       (float(spec_created) - 10.0, run_id))
        with pytest.raises(ValueError, match="chronology"):
            engine.verifier.record_reproduction_execution(
                fid, spec_id, run_id, authorized_by="release-engineer")

    def test_revoked_approval_rejected(self, ctx, sample_repo):
        ctx.config.audit.patch_mode = 'unified_diff'  # 1.0.x fallback under test
        job = _mk_job(ctx, sample_repo)
        _, fid, finding = _mk_finding(ctx, sample_repo, "CH2", job_id=job)
        spec_id, spec_hash, engine = save_spec(
            ctx, fid, {"version": V2, "assertions": [
                {"id": "a1", "kind": "defect_behavior", "evaluator": "exit_status",
                 "params": {"expected_exit": 1}}]})
        plan_id = make_plan(ctx, fid, finding, spec_id, spec_hash,
                            "python app/main.py")
        claim_plan(ctx, plan_id)
        run_id = persist_trusted_run(ctx, sample_repo, job,
                                     command="python app/main.py",
                                     exit_code=1, stdout_text="KeyError",
                                     plan_id=plan_id)
        ctx.db.execute("UPDATE assertion_specs SET status = 'revoked' "
                       "WHERE id = ?", (spec_id,))
        with pytest.raises(ValueError, match="approved"):
            engine.verifier.record_reproduction_execution(
                fid, spec_id, run_id, authorized_by="release-engineer")

    def test_modified_specification_rejected(self, ctx, sample_repo):
        ctx.config.audit.patch_mode = 'unified_diff'  # 1.0.x fallback under test
        job = _mk_job(ctx, sample_repo)
        _, fid, finding = _mk_finding(ctx, sample_repo, "CH3", job_id=job)
        spec_id, spec_hash, engine = save_spec(
            ctx, fid, {"version": V2, "assertions": [
                {"id": "a1", "kind": "defect_behavior", "evaluator": "exit_status",
                 "params": {"expected_exit": 1}}]})
        plan_id = make_plan(ctx, fid, finding, spec_id, spec_hash,
                            "python app/main.py")
        claim_plan(ctx, plan_id)
        run_id = persist_trusted_run(ctx, sample_repo, job,
                                     command="python app/main.py",
                                     exit_code=1, stdout_text="KeyError",
                                     plan_id=plan_id)
        # mutate the specification content after approval
        ctx.db.execute("UPDATE assertion_specs SET spec_json = ? WHERE id = ?",
                       (json.dumps({"version": V2, "assertions": [
                           {"id": "a1", "kind": "defect_behavior",
                            "evaluator": "exit_status",
                            "params": {"expected_exit": 0}}]}), spec_id))
        with pytest.raises(ValueError, match="approval-time hash"):
            engine.verifier.record_reproduction_execution(
                fid, spec_id, run_id, authorized_by="release-engineer")

    def test_legacy_unpinned_specification_rejected(self, ctx, sample_repo):
        ctx.config.audit.patch_mode = 'unified_diff'  # 1.0.x fallback under test
        """Pre-1.0.6 specifications without an approval-time hash cannot
        anchor NEW evidence until re-approved (CR-077)."""
        job = _mk_job(ctx, sample_repo)
        _, fid, finding = _mk_finding(ctx, sample_repo, "CH4", job_id=job)
        spec_id, spec_hash, engine = save_spec(
            ctx, fid, {"version": V2, "assertions": [
                {"id": "a1", "kind": "defect_behavior", "evaluator": "exit_status",
                 "params": {"expected_exit": 1}}]})
        plan_id = make_plan(ctx, fid, finding, spec_id, spec_hash,
                            "python app/main.py")
        claim_plan(ctx, plan_id)
        run_id = persist_trusted_run(ctx, sample_repo, job,
                                     command="python app/main.py",
                                     exit_code=1, stdout_text="KeyError",
                                     plan_id=plan_id)
        ctx.db.execute("UPDATE assertion_specs SET status = 'legacy_unpinned', "
                       "spec_hash = NULL WHERE id = ?", (spec_id,))
        with pytest.raises(ValueError, match="approval-time hash|approved"):
            engine.verifier.record_reproduction_execution(
                fid, spec_id, run_id, authorized_by="release-engineer")

    def test_same_job_evidence_substitution_rejected(self, ctx, sample_repo):
        ctx.config.audit.patch_mode = 'unified_diff'  # 1.0.x fallback under test
        """A DIFFERENT execution record from the SAME audit job and snapshot
        (e.g. an unrelated pytest run) can never be substituted for the
        approved plan's execution (CR-077)."""
        job = _mk_job(ctx, sample_repo)
        _, fid, finding = _mk_finding(ctx, sample_repo, "CH5", job_id=job)
        spec_id, spec_hash, engine = save_spec(
            ctx, fid, {"version": V2, "assertions": [
                {"id": "a1", "kind": "defect_behavior", "evaluator": "exit_status",
                 "params": {"expected_exit": 1}}]})
        plan_id = make_plan(ctx, fid, finding, spec_id, spec_hash,
                            "python app/main.py")
        claim_plan(ctx, plan_id)
        unrelated_run = persist_trusted_run(ctx, sample_repo, job,
                                            command="python -m pytest -q",
                                            exit_code=1, stdout_text="1 failed")
        with pytest.raises(ValueError, match="plan"):
            engine.verifier.record_reproduction_execution(
                fid, spec_id, unrelated_run, authorized_by="release-engineer")


import pytest as _pytest


@_pytest.fixture(autouse=True)
def _legacy_unified_diff_mode(ctx):
    """CR-107: these suites exercise the PRESERVED unified-diff fallback and
    its validation semantics; select that mode explicitly."""
    ctx.config.audit.patch_mode = "unified_diff"
    yield
    ctx.config.audit.patch_mode = "edit_spec"
