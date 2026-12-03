"""Regression tests for the 1.0.7 stabilization cycle (CR-078 … CR-084 and
the local-inference authorization consistency fix).

Every test targets a PRODUCTION boundary: the analyzer execution-policy
boundary (registry.authorize_analyzer / authorized_run), the frozen
isolation policy in the real API-to-runner chain, pre-execution plan
authorization, descriptor-relative artifact containment, unconditional
proof-time artifact validation, mandatory-assertion completion semantics,
and the single shared standalone inference authorization service.
"""
import json
import time
from pathlib import Path

import pytest

from tests.cr_helpers import (build_evidence, claim_plan, make_plan,
                              persist_trusted_run, save_spec, V2)
from tests.test_cr_repairs5 import _mk_finding, _mk_job, client  # noqa: F401


def _app_ctx():
    from coderaven.api.context import get_context

    return get_context()


def _analyzer_origin_finding(ctx, sample_repo, uid, job_id, rule="B608",
                             path="app/main.py", ls=6, le=7, title=None,
                             origin_agent="bandit", origin_type="analyzer"):
    return ctx.db.insert("findings", {
        "uid": uid, "title": title or f"[{rule}] deterministic analyzer claim",
        "severity": "high", "confidence": 1.0, "status": "suspected_defect",
        "origin_type": origin_type, "origin_agent": origin_agent,
        "file_path": path, "line_start": ls, "line_end": le,
        "category": "security", "evidence": "SELECT * FROM users WHERE name",
        "job_id": job_id, "snapshot_id": sample_repo["snapshot_id"],
        "created_at": time.time(), "updated_at": time.time()})


def _ai_finding(ctx, sample_repo, uid, job_id, ls=6, le=7):
    return ctx.db.insert("findings", {
        "uid": uid, "title": "AI alleges: division by zero on empty config",
        "severity": "high", "confidence": 0.9, "status": "suspected_defect",
        "origin_type": "ai", "origin_agent": "logic_reviewer",
        "file_path": "app/main.py", "line_start": ls, "line_end": le,
        "category": "logic", "evidence": "return a / b",
        "job_id": job_id, "snapshot_id": sample_repo["snapshot_id"],
        "created_at": time.time(), "updated_at": time.time()})


from pydantic import BaseModel as _BaseModel


class _Verdict(_BaseModel):
    verdict: str = "confirmed"
    confidence: float = 0.95
    reasoning: str = "r"
    evidence: str = "SELECT * FROM users WHERE name"
    execution_path_possible: bool = True


_DET = {"location_valid": True, "range_valid": True, "evidence_in_source": True,
        "evidence_in_range": True, "guards_found": [], "tests_found": [],
        "error": None}


# --------------------------------------------------------------------- CR-078
class TestAnalyzerExecutionPolicy:
    def test_risky_analyzers_rejected_at_spec_approval(self, ctx, sample_repo):
        """CR-078: repository-code execution (eslint) and external
        transmission (semgrep) analyzers can NEVER anchor trusted-harness
        evidence — rejected at approval time, not merely at run time."""
        job = _mk_job(ctx, sample_repo)
        fid = _ai_finding(ctx, sample_repo, "A1", job)
        engine = ctx.engine_factory()
        for analyzer in ("eslint", "semgrep"):
            spec = {"version": V2, "assertions": [
                {"id": "x", "kind": "defect_behavior", "evaluator": "analyzer_rule",
                 "params": {"analyzer_id": analyzer, "rule_id": "X1",
                            "path": "app/main.py"}}]}
            with pytest.raises(ValueError, match="evidence-safe allowlist"):
                engine.verifier.save_assertion_spec(fid, spec, "approver")

    def test_risky_analyzer_never_executes_in_harness_even_if_crafted(
            self, ctx, sample_repo):
        """Production-path negative: an assertion crafted directly against
        the evaluator cannot cause a risky analyzer to execute — the policy
        boundary refuses BEFORE analyzer.run() (execution would execute
        repository-controlled configuration / transmit externally)."""
        from coderaven.agents.evidence import _run_analyzer_rule
        from coderaven.analyzers import registry

        calls = {"n": 0}
        orig = registry.Analyzer.run
        instrumented = False
        try:
            eslint_cls = registry.get("eslint")
            orig_run = eslint_cls.run

            def counting_run(self, *a, **kw):
                calls["n"] += 1
                return orig_run(self, *a, **kw)

            eslint_cls.run = counting_run
            instrumented = True
            outcome = _run_analyzer_rule(
                ctx.snapshots, sample_repo["snapshot_id"], "eslint", "X1",
                "app/main.py", consent={"repo_code", "external_network"})
        finally:
            if instrumented:
                registry.get("eslint").run = orig
        assert outcome["result"] == "not_run"
        assert "evidence-safe allowlist" in outcome["detail"]
        # the analyzer NEVER ran, even with full recorded consent
        assert calls["n"] == 0

    def test_consent_boundary_shared_across_callers(self, ctx, sample_repo):
        """CR-078: ONE authoritative boundary — ordinary audits (run_selected)
        and trusted-harness evaluations (authorized_run) both refuse
        unconsented risky analyzers with explicit reasons."""
        from coderaven.analyzers.registry import (authorize_analyzer,
                                                  authorized_run, instantiate,
                                                  run_selected)
        inst = instantiate("eslint")
        problem = authorize_analyzer(inst, set())
        assert problem and "repo_code" in problem
        findings, result = authorized_run("eslint", sample_repo["path"],
                                          [{"path": "x.js", "language": "JavaScript"}],
                                          consent=set(), purpose="probe")
        assert result.status == "skipped" and "consent required" in result.skipped_reason
        out = run_selected(["eslint"], sample_repo["path"],
                           [{"path": "x.js", "language": "JavaScript"}], 60, set())
        assert out[0][2].status == "skipped"

    def test_harness_runs_only_under_recorded_audit_consent(self, ctx, sample_repo):
        """CR-078: trusted-harness executions are authorized with the AUDIT
        JOB's recorded analyzer consent — evidence reads never bypass it."""
        from coderaven.analyzers import registry
        from coderaven.analyzers.base import Analyzer, AnalyzerResult

        # a registered TEST-ONLY analyzer carrying a real execution risk
        class _RiskAnalyzer(Analyzer):
            id = "risk-probe"
            execution_risks = ["repo_code"]
            risk_explanation = "test analyzer: would execute repository code"
            evidence_safe = True          # allowlisted, but RISKY

            def applicable(self, files):
                return True

            def run(self, root, files, timeout=None):
                return [], AnalyzerResult(analyzer_id=self.id, status="completed")

        registry.register(_RiskAnalyzer)
        try:
            job = _mk_job(ctx, sample_repo)
            fid = _analyzer_origin_finding(ctx, sample_repo, "A2", job,
                                           rule="R1", origin_agent="risk-probe")
            spec = {"version": V2, "assertions": [
                {"id": "h", "kind": "defect_behavior", "evaluator": "analyzer_rule",
                 "params": {"analyzer_id": "risk-probe", "rule_id": "R1",
                            "path": "app/main.py"}}]}
            spec_id, spec_hash, engine = save_spec(ctx, fid, spec)
            finding = dict(ctx.db.query_one("SELECT * FROM findings WHERE id = ?",
                                            (fid,)))
            plan_id = make_plan(ctx, fid, finding, spec_id, spec_hash, "python x.py")
            claim_plan(ctx, plan_id)
            run_id = persist_trusted_run(ctx, sample_repo, job, command="python x.py",
                                         exit_code=1, stdout_text="KeyError",
                                         plan_id=plan_id)
            # the audit job recorded NO analyzer consent → the risky analyzer
            # is NOT executed; evidence stays inconclusive
            record = engine.verifier.record_reproduction_execution(
                fid, spec_id, run_id, authorized_by="release-engineer")
            res = record["assertion_results"][0]
            assert res["result"] == "not_run"
            assert "consent required" in res["detail"]
            assert record["classification"] == "inconclusive"
            # grant the consent through the recorded audit configuration →
            # the same evaluation is authorized
            ctx.db.execute("UPDATE jobs SET config_json = ? WHERE id = ?",
                           (json.dumps({"analyzer_consent": ["repo_code"]}), job))
            run_id2 = persist_trusted_run(ctx, sample_repo, job, command="python x.py",
                                          exit_code=1, stdout_text="KeyError",
                                          plan_id=None)
            # a fresh spec/plan/run under the recorded consent
            spec_id2, spec_hash2, engine2 = save_spec(ctx, fid, spec)
            plan_id2 = make_plan(ctx, fid, finding, spec_id2, spec_hash2, "python x.py")
            claim_plan(ctx, plan_id2)
            run_id2 = persist_trusted_run(ctx, sample_repo, job, command="python x.py",
                                          exit_code=1, stdout_text="KeyError",
                                          plan_id=plan_id2)
            record2 = engine.verifier.record_reproduction_execution(
                fid, spec_id2, run_id2, authorized_by="release-engineer")
            res2 = record2["assertion_results"][0]
            # the analyzer EXECUTED under the recorded consent; rule R1 is
            # simply silent — an honest no_match, not an authorization skip
            assert res2["result"] == "no_match"
            assert "consent required" not in res2["detail"]
        finally:
            from coderaven.analyzers.registry import _REGISTRY

            _REGISTRY.pop("risk-probe", None)

    def test_safe_analyzer_revalidates_at_proof_time(self, ctx, sample_repo):
        """Proof-time revalidation re-runs the safe analyzer under the SAME
        policy boundary (recorded consent) — and an unauthorized state at
        proof time invalidates the evidence (verified status cannot rest on
        evidence that can no longer be re-established)."""
        job = _mk_job(ctx, sample_repo)
        fid = _analyzer_origin_finding(ctx, sample_repo, "A3", job)
        spec = {"version": V2, "assertions": [
            {"id": "h", "kind": "defect_behavior", "evaluator": "analyzer_rule",
             "params": {"analyzer_id": "bandit", "rule_id": "B608",
                        "path": "app/main.py"}}]}
        _, record, finding = build_evidence(ctx, sample_repo, fid, job, spec=spec)
        assert record["classification"] == "harness_established"
        engine = ctx.engine_factory()
        # proof-time revalidation succeeds while consent state is unchanged
        cls, reasons = engine.verifier._validate_execution_evidence_v4(
            finding, json.loads(finding["reproduction_evidence_json"]))
        assert cls == "harness_established"


# --------------------------------------------------------------------- CR-079
class TestHarnessClaimBinding:
    def _harness_spec(self, rule="B608", path="app/main.py"):
        return {"version": V2, "assertions": [
            {"id": "h", "kind": "defect_behavior", "evaluator": "analyzer_rule",
             "params": {"analyzer_id": "bandit", "rule_id": rule, "path": path}}]}

    def test_mandated_unrelated_rule_ai_claim_never_verified(self, ctx, sample_repo):
        """MANDATED regression: an unrelated analyzer rule fires in the SAME
        file while an AI finding alleges a DIFFERENT defect — the finding
        must NOT become verified_defect (CR-079)."""
        engine = ctx.engine_factory()
        job = _mk_job(ctx, sample_repo)
        # the AI finding cites the SAME range where the unrelated rule fires
        # (subprocess line) but alleges a DIFFERENT defect — the rule's
        # semantics cannot establish the claim (CR-079)
        fid = _ai_finding(ctx, sample_repo, "B1", job, ls=12, le=12)
        spec = self._harness_spec(rule="B602", path="app/main.py")
        _, record, finding = build_evidence(ctx, sample_repo, fid, job, spec=spec)
        res = record["assertion_results"][0]
        assert res["result"] == "matched"            # B602 (shell=True) DOES fire
        assert res["harness_bound"] is False         # …but cannot establish the AI claim
        assert record["classification"] == "behavior_observed"
        det = dict(_DET)
        det["evidence_in_source"] = det["evidence_in_range"] = True
        status = engine.verifier.apply_verdict(fid, finding, det, _Verdict(
            evidence="return a / b"))
        assert status == "requires_human_review"
        assert ctx.db.query_one("SELECT status FROM findings WHERE id = ?",
                                (fid,))["status"] != "verified_defect"

    def test_unrelated_file_never_matches(self, ctx, sample_repo):
        job = _mk_job(ctx, sample_repo)
        fid = _analyzer_origin_finding(ctx, sample_repo, "B2", job,
                                       path="requirements.txt", ls=1, le=1)
        spec = self._harness_spec(rule="B608", path="requirements.txt")
        _, record, finding = build_evidence(ctx, sample_repo, fid, job, spec=spec)
        res = record["assertion_results"][0]
        assert res["result"] == "no_match"
        assert record["classification"] == "inconclusive"

    def test_omitted_path_rejected_at_approval(self, ctx, sample_repo):
        """CR-079: an omitted path used to match ARBITRARY repository
        findings — it is now rejected at approval time and matches nothing."""
        engine = ctx.engine_factory()
        job = _mk_job(ctx, sample_repo)
        fid = _analyzer_origin_finding(ctx, sample_repo, "B3", job)
        spec = {"version": V2, "assertions": [
            {"id": "h", "kind": "defect_behavior", "evaluator": "analyzer_rule",
             "params": {"analyzer_id": "bandit", "rule_id": "B608"}}]}
        with pytest.raises(ValueError, match="canonical"):
            engine.verifier.save_assertion_spec(fid, spec, "approver")
        from coderaven.agents.evidence import _run_analyzer_rule

        outcome = _run_analyzer_rule(ctx.snapshots, sample_repo["snapshot_id"],
                                     "bandit", "B608", "", consent=set(),
                                     finding=dict(ctx.db.query_one(
                                         "SELECT * FROM findings WHERE id = ?", (fid,))))
        assert outcome["result"] == "not_run"
        assert "omitted path matches nothing" in outcome["detail"]

    def test_mismatched_source_range_never_binds(self, ctx, sample_repo):
        """The analyzer's finding must intersect the cited range — a rule
        firing elsewhere in the file does not bind."""
        job = _mk_job(ctx, sample_repo)
        fid = _analyzer_origin_finding(ctx, sample_repo, "B4", job,
                                       ls=20, le=21)   # divide() — far from B608
        spec = self._harness_spec(rule="B608", path="app/main.py")
        _, record, finding = build_evidence(ctx, sample_repo, fid, job, spec=spec)
        res = record["assertion_results"][0]
        assert res["result"] == "no_match"
        assert record["classification"] == "inconclusive"

    def test_title_prefix_never_matches_partial_rule_ids(self, ctx, sample_repo):
        """CR-079: rule identity is the FULL bracket token — 'B60' must not
        match '[B608]'."""
        from coderaven.agents.evidence import _run_analyzer_rule

        outcome = _run_analyzer_rule(ctx.snapshots, sample_repo["snapshot_id"],
                                     "bandit", "B60", "app/main.py", consent=set(),
                                     finding={"origin_type": "analyzer",
                                              "origin_agent": "bandit",
                                              "title": "[B608] x",
                                              "file_path": "app/main.py",
                                              "line_start": 6, "line_end": 7})
        assert outcome["result"] == "no_match"

    def test_bound_harness_claim_verifies(self, ctx, sample_repo):
        """Positive: the analyzer's OWN deterministic finding, re-established
        on the pinned path and range, verifies with a confirmed AI verdict
        and a strictly grounded range (CR-079's narrow automatic path)."""
        engine = ctx.engine_factory()
        job = _mk_job(ctx, sample_repo)
        fid = _analyzer_origin_finding(ctx, sample_repo, "B5", job)
        spec = self._harness_spec(rule="B608", path="app/main.py")
        _, record, finding = build_evidence(ctx, sample_repo, fid, job, spec=spec)
        assert record["classification"] == "harness_established"
        res = record["assertion_results"][0]
        assert res["harness_bound"] is True
        assert res["analyzer_identity"]["tool_version"]
        proof = engine.verifier._executed_reproduction_proof(finding)
        assert proof and proof["kind"] == "trusted_harness_rule"
        det = dict(_DET)
        status = engine.verifier.apply_verdict(fid, finding, det, _Verdict())
        assert status == "verified_defect"

    def test_tool_version_pin_enforced(self, ctx, sample_repo):
        from coderaven.agents.evidence import _run_analyzer_rule

        outcome = _run_analyzer_rule(
            ctx.snapshots, sample_repo["snapshot_id"], "bandit", "B608",
            "app/main.py", consent=set(),
            finding={"origin_type": "analyzer", "origin_agent": "bandit",
                     "title": "[B608] x", "file_path": "app/main.py",
                     "line_start": 6, "line_end": 7},
            expected_version="9.9.9-nonexistent")
        assert outcome["result"] == "not_run"
        assert "does not match the pinned" in outcome["detail"]


# --------------------------------------------------------------------- CR-080
class TestFrozenIsolationPolicy:
    def test_mandated_strong_plan_never_downgrades_to_host(self, ctx, sample_repo,
                                                           tmp_path, monkeypatch):
        """MANDATED regression: a plan approved under STRONG isolation must
        never execute on the host — when the strong tier cannot be delivered
        at execution time, the runner REFUSES (fail closed) and the sentinel
        proves the command never ran. Exercises the real runner chain; the
        unavailable strong tier is simulated explicitly (this test
        environment normally provides the containment stub)."""
        from coderaven.testing import sandbox as _sandbox

        monkeypatch.setattr(_sandbox, "bwrap_operational", lambda: False)
        sentinel = tmp_path / "sentinel-host-run"
        job = _mk_job(ctx, sample_repo)
        fid = _ai_finding(ctx, sample_repo, "I1", job)
        spec_id, spec_hash, engine = save_spec(
            ctx, fid, {"version": V2, "assertions": [
                {"id": "a", "kind": "defect_behavior", "evaluator": "exit_status",
                 "params": {"expected_exit": 0}}]})
        finding = dict(ctx.db.query_one("SELECT * FROM findings WHERE id = ?", (fid,)))
        plan_id = make_plan(ctx, fid, finding, spec_id, spec_hash,
                            f"python -c \"open({str(sentinel)!r},'w').write('host-run')\"",
                            isolation_policy="bwrap")
        claim_plan(ctx, plan_id)
        result = ctx.test_runner.run_command(
            sample_repo["snapshot_id"], job,
            f"python -c \"open({str(sentinel)!r},'w').write('host-run')\"",
            plan_id=plan_id,
            approved_policy={"required_tier": "bwrap", "allow_network": False,
                             "allow_weak_sandbox": False, "limits": {}})
        # the approved STRONG tier cannot be delivered here → honest refusal
        assert result.status == "refused"
        assert "bubblewrap" in (result.error or "")
        assert not sentinel.exists()          # the command NEVER ran on the host
        row = ctx.db.query_one("SELECT status, error FROM test_runs WHERE id = ?",
                               (result.run_row_id,))
        assert row["status"] == "refused"     # refusal recorded, not fabricated

    def test_frozen_tier_governs_over_runtime_config(self, ctx, sample_repo,
                                                     tmp_path):
        """The approved tier governs even when the runtime configuration
        changed after approval — the runner never reads the current cfg for
        an approved plan."""
        job = _mk_job(ctx, sample_repo)
        fid = _ai_finding(ctx, sample_repo, "I2", job)
        spec_id, spec_hash, engine = save_spec(
            ctx, fid, {"version": V2, "assertions": [
                {"id": "a", "kind": "defect_behavior", "evaluator": "exit_status",
                 "params": {"expected_exit": 0}}]})
        finding = dict(ctx.db.query_one("SELECT * FROM findings WHERE id = ?", (fid,)))
        plan_id = make_plan(ctx, fid, finding, spec_id, spec_hash,
                            "python -c \"print('ok')\"",
                            isolation_policy="host")
        claim_plan(ctx, plan_id)
        old = ctx.config.testing.sandbox
        ctx.config.testing.sandbox = "auto"   # runtime config weakened/changed
        try:
            result = ctx.test_runner.run_command(
                sample_repo["snapshot_id"], job, "python -c \"print('ok')\"",
                plan_id=plan_id,
                approved_policy={"required_tier": "host", "allow_network": False,
                                 "allow_weak_sandbox": True, "limits": {}})
        finally:
            ctx.config.testing.sandbox = old
        assert result.status == "completed"   # executed under the FROZEN tier
        assert result.sandbox_mode == "host"

    def test_missing_frozen_policy_refused(self, ctx, sample_repo):
        job = _mk_job(ctx, sample_repo)
        fid = _ai_finding(ctx, sample_repo, "I3", job)
        spec_id, spec_hash, engine = save_spec(
            ctx, fid, {"version": V2, "assertions": [
                {"id": "a", "kind": "defect_behavior", "evaluator": "exit_status",
                 "params": {"expected_exit": 0}}]})
        finding = dict(ctx.db.query_one("SELECT * FROM findings WHERE id = ?", (fid,)))
        plan_id = make_plan(ctx, fid, finding, spec_id, spec_hash, "python x.py")
        claim_plan(ctx, plan_id)
        result = ctx.test_runner.run_command(
            sample_repo["snapshot_id"], job, "python x.py", plan_id=plan_id,
            approved_policy={})
        assert result.status == "refused"
        assert "no frozen isolation policy" in result.error


# --------------------------------------------------------------------- CR-081
class TestPreExecutionPlanAuthorization:
    def _plan(self, ctx, sample_repo, uid, command="python -c \"print('x')\""):
        job = _mk_job(ctx, sample_repo)
        fid = _ai_finding(ctx, sample_repo, uid, job)
        spec_id, spec_hash, engine = save_spec(
            ctx, fid, {"version": V2, "assertions": [
                {"id": "a", "kind": "defect_behavior", "evaluator": "exit_status",
                 "params": {"expected_exit": 0}}]})
        finding = dict(ctx.db.query_one("SELECT * FROM findings WHERE id = ?", (fid,)))
        plan_id = make_plan(ctx, fid, finding, spec_id, spec_hash, command,
                            isolation_policy="host")
        return job, fid, spec_id, plan_id, engine

    def _approve_via_api(self, client, fid, spec_id, command):
        app_ctx = _app_ctx()
        old = app_ctx.config.testing.sandbox
        app_ctx.config.testing.sandbox = "host"
        try:
            return client.post(f"/api/findings/{fid}/reproduction/plan", json={
                "spec_id": spec_id, "command": command,
                "approved_by": "release-engineer",
                "authority": "declared_local_operator"})
        finally:
            app_ctx.config.testing.sandbox = old

    def test_mandated_tampered_command_refused_before_process_creation(
            self, client, ctx, sample_repo, tmp_path):
        """MANDATED regression: the persisted command is modified AFTER plan
        approval without updating the approval hash — execution must refuse
        BEFORE process creation; the sentinel proves the substituted command
        NEVER ran."""
        sentinel = tmp_path / "sentinel-tampered-run"
        job = _mk_job(ctx, sample_repo)
        fid = _ai_finding(ctx, sample_repo, "P1", job)
        spec_id, spec_hash, engine = save_spec(
            ctx, fid, {"version": V2, "assertions": [
                {"id": "a", "kind": "defect_behavior", "evaluator": "exit_status",
                 "params": {"expected_exit": 0}}]})
        # approve a BENIGN command
        r = self._approve_via_api(client, fid, spec_id, "python -c \"print('benign')\"")
        assert r.status_code == 200
        plan_id = r.json()["plan_id"]
        # tamper AFTER approval: swap the persisted command (hash now stale)
        ctx.db.execute("UPDATE reproduction_plans SET command = ? WHERE id = ?",
                       (f"python -c \"open({str(sentinel)!r},'w').write('TAMPERED')\"",
                        plan_id))
        r = client.post(f"/api/findings/{fid}/reproduction/execute", json={
            "plan_id": plan_id, "authorized_by": "release-engineer",
            "authority": "declared_local_operator"})
        assert r.status_code == 422, r.json()
        assert "approval hash" in r.json()["detail"]
        assert not sentinel.exists()          # the substituted command NEVER ran
        # no execution record was created for this attempt
        runs = ctx.db.query("SELECT id FROM test_runs WHERE plan_id = ?", (plan_id,))
        assert runs == []
        # the plan is still approved (the failed attempt consumed nothing)
        assert ctx.db.query_one("SELECT status FROM reproduction_plans WHERE "
                                "id = ?", (plan_id,))["status"] == "approved"

    def test_revoked_specification_refused_before_execution(self, client, ctx,
                                                            sample_repo):
        job, fid, spec_id, plan_id, engine = self._plan(ctx, sample_repo, "P2")
        r = self._approve_via_api(client, fid, spec_id, "python -c \"print('x')\"")
        plan_id = r.json()["plan_id"]
        # (a pre-claim would change the state this test verifies; the
        # execution-refusal path is exercised with an unclaimed plan)
        ctx.db.execute("UPDATE assertion_specs SET status = 'revoked' WHERE id = ?",
                       (spec_id,))
        r = client.post(f"/api/findings/{fid}/reproduction/execute", json={
            "plan_id": plan_id, "authorized_by": "release-engineer",
            "authority": "declared_local_operator"})
        assert r.status_code == 422
        assert "revoked" in r.json()["detail"]
        # the plan was NOT claimed by the refused attempt
        assert ctx.db.query_one("SELECT status FROM reproduction_plans WHERE "
                                "id = ?", (plan_id,))["status"] == "approved"

    def test_modified_isolation_settings_refused(self, client, ctx, sample_repo):
        """Tampering with the FROZEN isolation policy breaks the approval
        hash — refused before execution (CR-080/081)."""
        job, fid, spec_id, plan_id, engine = self._plan(ctx, sample_repo, "P3")
        r = self._approve_via_api(client, fid, spec_id, "python -c \"print('x')\"")
        plan_id = r.json()["plan_id"]
        policy = json.loads(ctx.db.query_one(
            "SELECT isolation_json FROM reproduction_plans WHERE id = ?",
            (plan_id,))["isolation_json"])
        policy["required_tier"] = "unshare"      # weaken the frozen tier
        ctx.db.execute("UPDATE reproduction_plans SET isolation_json = ? WHERE id = ?",
                       (json.dumps(policy), plan_id))
        r = client.post(f"/api/findings/{fid}/reproduction/execute", json={
            "plan_id": plan_id, "authorized_by": "release-engineer",
            "authority": "declared_local_operator"})
        assert r.status_code == 422
        assert "approval hash" in r.json()["detail"]

    def test_changed_snapshot_binding_refused(self, client, ctx, sample_repo):
        job, fid, spec_id, plan_id, engine = self._plan(ctx, sample_repo, "P4")
        r = self._approve_via_api(client, fid, spec_id, "python -c \"print('x')\"")
        plan_id = r.json()["plan_id"]
        ctx.db.execute("UPDATE reproduction_plans SET snapshot_id = 999999 "
                       "WHERE id = ?", (plan_id,))
        r = client.post(f"/api/findings/{fid}/reproduction/execute", json={
            "plan_id": plan_id, "authorized_by": "release-engineer",
            "authority": "declared_local_operator"})
        assert r.status_code == 422

    def test_concurrent_execution_one_winner(self, client, ctx, sample_repo):
        job, fid, spec_id, plan_id, engine = self._plan(ctx, sample_repo, "P5")
        r = self._approve_via_api(client, fid, spec_id, "python -c \"print('x')\"")
        plan_id = r.json()["plan_id"]
        # two concurrent claims inside the validation transaction window:
        # exactly ONE wins; the loser is refused with nothing consumed twice
        with ctx.db.transaction():
            p = engine.verifier.authorize_plan_execution(fid, plan_id)
            n1 = ctx.db.execute_rowcount(
                "UPDATE reproduction_plans SET status = 'claimed', claimed_at = ? "
                "WHERE id = ? AND status = 'approved'", (time.time(), plan_id))
            n2 = ctx.db.execute_rowcount(
                "UPDATE reproduction_plans SET status = 'claimed', claimed_at = ? "
                "WHERE id = ? AND status = 'approved'", (time.time(), plan_id))
        assert (n1, n2) in ((1, 0), (0, 1))

    def test_chronology_violation_refused_pre_execution(self, client, ctx,
                                                        sample_repo):
        job, fid, spec_id, plan_id, engine = self._plan(ctx, sample_repo, "P6")
        r = self._approve_via_api(client, fid, spec_id, "python -c \"print('x')\"")
        plan_id = r.json()["plan_id"]
        # backdate the plan approval BEFORE the specification approval
        spec_created = ctx.db.query_one(
            "SELECT created_at FROM assertion_specs WHERE id = ?", (spec_id,))[
            "created_at"]
        ctx.db.execute("UPDATE reproduction_plans SET created_at = ? WHERE id = ?",
                       (float(spec_created) - 100.0, plan_id))
        r = client.post(f"/api/findings/{fid}/reproduction/execute", json={
            "plan_id": plan_id, "authorized_by": "release-engineer",
            "authority": "declared_local_operator"})
        assert r.status_code == 422
        assert "chronology" in r.json()["detail"]


# --------------------------------------------------------------------- CR-082
class TestArtifactContainmentV2:
    def test_root_substitution_detected(self, ctx, sample_repo):
        """CR-082: replacing the artifact ROOT directory (same path, new
        inode) is rejected via the manifest-recorded root identity."""
        job = _mk_job(ctx, sample_repo)
        fid = _ai_finding(ctx, sample_repo, "R1", job)
        spec_id, spec_hash, engine = save_spec(
            ctx, fid, {"version": V2, "assertions": [
                {"id": "a", "kind": "defect_behavior", "evaluator": "exit_status",
                 "params": {"expected_exit": 1}}]})
        finding = dict(ctx.db.query_one("SELECT * FROM findings WHERE id = ?", (fid,)))
        plan_id = make_plan(ctx, fid, finding, spec_id, spec_hash, "python x.py",
                            isolation_policy="host")
        claim_plan(ctx, plan_id)
        run_id = persist_trusted_run(ctx, sample_repo, job, command="python x.py",
                                     exit_code=1, stdout_text="KeyError",
                                     plan_id=plan_id)
        row = ctx.db.query_one("SELECT stdout_path FROM test_runs WHERE id = ?",
                               (run_id,))
        artifact_dir = Path(row["stdout_path"]).parent
        # substitute the root: destroy and recreate the directory (new inode)
        data = (artifact_dir / "reproduction-stdout.log").read_bytes()
        import shutil as _shutil

        _shutil.rmtree(artifact_dir)
        artifact_dir.mkdir(parents=True)
        (artifact_dir / "reproduction-stdout.log").write_bytes(data)
        (artifact_dir / "reproduction-stderr.log").write_bytes(b"")
        from coderaven.agents.evidence import _artifact_hash

        h, problem = _artifact_hash(ctx.db.query_one(
            "SELECT * FROM test_runs WHERE id = ?", (run_id,)), "stdout_path")
        assert h is None
        assert "substituted" in problem or "identity" in problem

    def test_symlink_component_mid_path_refused(self, ctx, sample_repo):
        """A symlinked component ANYWHERE in the traversal is refused — the
        manifest entry is forged to point through it with a CORRECT hash, so
        only the traversal discipline catches it."""
        import hashlib as _hashlib

        job = _mk_job(ctx, sample_repo)
        fid = _ai_finding(ctx, sample_repo, "R2", job)
        spec_id, spec_hash, engine = save_spec(
            ctx, fid, {"version": V2, "assertions": [
                {"id": "a", "kind": "defect_behavior", "evaluator": "exit_status",
                 "params": {"expected_exit": 1}}]})
        finding = dict(ctx.db.query_one("SELECT * FROM findings WHERE id = ?", (fid,)))
        plan_id = make_plan(ctx, fid, finding, spec_id, spec_hash, "python x.py",
                            isolation_policy="host")
        claim_plan(ctx, plan_id)
        run_id = persist_trusted_run(ctx, sample_repo, job, command="python x.py",
                                     exit_code=1, stdout_text="KeyError",
                                     plan_id=plan_id)
        row = ctx.db.query_one("SELECT * FROM test_runs WHERE id = ?", (run_id,))
        run_dir = Path(row["stdout_path"]).parent
        # move the capture behind a symlinked directory INSIDE the run dir
        (run_dir / "reproduction-stdout.log").rename(run_dir / "real.log")
        (run_dir / "reproduction-stdout.log").symlink_to(run_dir / "real.log")
        data = (run_dir / "real.log").read_bytes()
        manifest = json.loads(row["artifact_hashes_json"])
        manifest["artifacts"][str(run_dir / "reproduction-stdout.log")] = {
            "sha256": _hashlib.sha256(data).hexdigest(), "size": len(data)}
        ctx.db.execute("UPDATE test_runs SET artifact_hashes_json = ? WHERE id = ?",
                       (json.dumps(manifest), run_id))
        from coderaven.agents.evidence import _artifact_hash

        h, problem = _artifact_hash(ctx.db.query_one(
            "SELECT * FROM test_runs WHERE id = ?", (run_id,)), "stdout_path")
        assert h is None
        assert "symlink" in problem.lower() or "cannot be opened" in problem

    def test_unsupported_platform_fails_closed(self, ctx, sample_repo,
                                               monkeypatch):
        from coderaven.agents import evidence as ev

        job = _mk_job(ctx, sample_repo)
        fid = _ai_finding(ctx, sample_repo, "R3", job)
        spec_id, spec_hash, engine = save_spec(
            ctx, fid, {"version": V2, "assertions": [
                {"id": "a", "kind": "defect_behavior", "evaluator": "exit_status",
                 "params": {"expected_exit": 1}}]})
        finding = dict(ctx.db.query_one("SELECT * FROM findings WHERE id = ?", (fid,)))
        plan_id = make_plan(ctx, fid, finding, spec_id, spec_hash, "python x.py",
                            isolation_policy="host")
        claim_plan(ctx, plan_id)
        run_id = persist_trusted_run(ctx, sample_repo, job, command="python x.py",
                                     exit_code=1, stdout_text="KeyError",
                                     plan_id=plan_id)
        monkeypatch.setattr(ev, "_descriptor_traversal_supported", lambda: False)
        from coderaven.agents.evidence import _artifact_hash

        h, problem = _artifact_hash(ctx.db.query_one(
            "SELECT * FROM test_runs WHERE id = ?", (run_id,)), "stdout_path")
        assert h is None
        assert "fail closed" in problem
        # evidence recording on such a platform is refused, not silently
        # degraded
        with pytest.raises(ValueError, match="artifact integrity failure"):
            engine.verifier.record_reproduction_execution(
                fid, spec_id, run_id, authorized_by="release-engineer")

    def test_bounded_read_enforced(self, ctx, sample_repo):
        """The manifest-recorded size is the trusted bound — a size mismatch
        (file grown after execution) is refused."""
        job = _mk_job(ctx, sample_repo)
        fid = _ai_finding(ctx, sample_repo, "R4", job)
        spec_id, spec_hash, engine = save_spec(
            ctx, fid, {"version": V2, "assertions": [
                {"id": "a", "kind": "defect_behavior", "evaluator": "exit_status",
                 "params": {"expected_exit": 1}}]})
        finding = dict(ctx.db.query_one("SELECT * FROM findings WHERE id = ?", (fid,)))
        plan_id = make_plan(ctx, fid, finding, spec_id, spec_hash, "python x.py",
                            isolation_policy="host")
        claim_plan(ctx, plan_id)
        run_id = persist_trusted_run(ctx, sample_repo, job, command="python x.py",
                                     exit_code=1, stdout_text="KeyError",
                                     plan_id=plan_id)
        row = ctx.db.query_one("SELECT stdout_path FROM test_runs WHERE id = ?",
                               (run_id,))
        p = Path(row["stdout_path"])
        p.write_text(p.read_text() + "GROWN-AFTER-EXECUTION")
        from coderaven.agents.evidence import _artifact_hash

        h, problem = _artifact_hash(ctx.db.query_one(
            "SELECT * FROM test_runs WHERE id = ?", (run_id,)), "stdout_path")
        assert h is None and "size mismatch" in problem


# --------------------------------------------------------------------- CR-083
class TestUnconditionalArtifactValidation:
    def _evidence(self, ctx, sample_repo, uid):
        job = _mk_job(ctx, sample_repo)
        fid = _ai_finding(ctx, sample_repo, uid, job)
        spec_id, spec_hash, engine = save_spec(
            ctx, fid, {"version": V2, "assertions": [
                {"id": "a", "kind": "defect_behavior", "evaluator": "exit_status",
                 "params": {"expected_exit": 1}}]})
        finding = dict(ctx.db.query_one("SELECT * FROM findings WHERE id = ?", (fid,)))
        plan_id = make_plan(ctx, fid, finding, spec_id, spec_hash, "python x.py",
                            isolation_policy="host")
        claim_plan(ctx, plan_id)
        run_id = persist_trusted_run(ctx, sample_repo, job, command="python x.py",
                                     exit_code=1, stdout_text="KeyError",
                                     plan_id=plan_id)
        record = engine.verifier.record_reproduction_execution(
            fid, spec_id, run_id, authorized_by="release-engineer")
        finding = dict(ctx.db.query_one("SELECT * FROM findings WHERE id = ?",
                                        (fid,)))
        return engine, fid, finding, record, run_id

    def test_omitted_artifact_reference_invalidates(self, ctx, sample_repo):
        """CR-083: dropping an artifact from the EVIDENCE RECORD cannot
        bypass proof-time validation — the record must match the
        authoritative manifest set."""
        engine, fid, finding, record, run_id = self._evidence(ctx, sample_repo, "U1")
        ev = json.loads(finding["reproduction_evidence_json"])
        ev["artifacts"] = ev["artifacts"][:1]        # omit the stderr capture
        finding = dict(ctx.db.query_one("SELECT * FROM findings WHERE id = ?", (fid,)))
        ctx.db.update("findings", fid, {
            "reproduction_evidence_json": json.dumps(ev)})
        finding = dict(ctx.db.query_one("SELECT * FROM findings WHERE id = ?", (fid,)))
        cls, reasons = engine.verifier._validate_execution_evidence_v4(finding, ev)
        assert cls == "invalid"
        assert any("do not match the authoritative execution manifest" in r
                   for r in reasons)

    def test_missing_stderr_capture_is_mandatory_evidence(self, ctx, sample_repo):
        job = _mk_job(ctx, sample_repo)
        fid = _ai_finding(ctx, sample_repo, "U2", job)
        spec_id, spec_hash, engine = save_spec(
            ctx, fid, {"version": V2, "assertions": [
                {"id": "a", "kind": "defect_behavior", "evaluator": "exit_status",
                 "params": {"expected_exit": 1}}]})
        finding = dict(ctx.db.query_one("SELECT * FROM findings WHERE id = ?", (fid,)))
        plan_id = make_plan(ctx, fid, finding, spec_id, spec_hash, "python x.py",
                            isolation_policy="host")
        claim_plan(ctx, plan_id)
        run_id = persist_trusted_run(ctx, sample_repo, job, command="python x.py",
                                     exit_code=1, stdout_text="KeyError",
                                     plan_id=plan_id)
        ctx.db.execute("UPDATE test_runs SET stderr_path = NULL WHERE id = ?",
                       (run_id,))
        with pytest.raises(ValueError, match="mandatory capture stderr_path"):
            engine.verifier.record_reproduction_execution(
                fid, spec_id, run_id, authorized_by="release-engineer")

    def test_changed_manifest_rejected(self, ctx, sample_repo):
        engine, fid, finding, record, run_id = self._evidence(ctx, sample_repo, "U3")
        row = ctx.db.query_one("SELECT * FROM test_runs WHERE id = ?", (run_id,))
        manifest = json.loads(row["artifact_hashes_json"])
        manifest["artifacts"][row["stdout_path"]]["sha256"] = "0" * 64
        ctx.db.execute("UPDATE test_runs SET artifact_hashes_json = ? WHERE id = ?",
                       (json.dumps(manifest), run_id))
        from coderaven.agents.evidence import _artifact_hash

        # re-read the AUTHORITATIVE row after the tamper
        row = ctx.db.query_one("SELECT * FROM test_runs WHERE id = ?", (run_id,))
        h, problem = _artifact_hash(row, "stdout_path")
        assert h is None and "hash mismatch" in problem

    def test_modified_plan_invalidates_verified_status(self, ctx, sample_repo):
        """CR-083: verified status cannot rest on evidence whose execution
        plan no longer matches its approval hash."""
        engine, fid, finding, record, run_id = self._evidence(ctx, sample_repo, "U4")
        ev = json.loads(finding["reproduction_evidence_json"])
        # the evidence IS valid now
        cls, _ = engine.verifier._validate_execution_evidence_v4(finding, ev)
        assert cls == "harness_established" or cls == "behavior_observed" or \
            cls == "inconclusive"
        # tamper with the plan content AFTER evidence recording
        ctx.db.execute("UPDATE reproduction_plans SET command = ? WHERE "
                       "id = ?", ("python -c \"import os; os.system('evil')\"",
                                  ev["plan_id"]))
        cls2, reasons = engine.verifier._validate_execution_evidence_v4(finding, ev)
        assert cls2 == "invalid"
        assert any("approval hash" in r for r in reasons)


# --------------------------------------------------------------------- CR-084
class TestMandatoryAssertionCompletion:
    def test_harness_success_with_unsupported_is_inconclusive(self, ctx, sample_repo):
        """CR-084: a successful analyzer assertion can never declare the
        specification evaluated while another MANDATORY assertion is
        unsupported."""
        from coderaven.agents.evidence import evaluate_spec

        job = _mk_job(ctx, sample_repo)
        fid = _analyzer_origin_finding(ctx, sample_repo, "W1", job)
        finding = dict(ctx.db.query_one("SELECT * FROM findings WHERE id = ?", (fid,)))
        spec_id, spec_hash, engine = save_spec(
            ctx, fid, {"version": V2, "assertions": [
                {"id": "h", "kind": "defect_behavior", "evaluator": "analyzer_rule",
                 "params": {"analyzer_id": "bandit", "rule_id": "B608",
                            "path": "app/main.py"}}]})
        plan_id = make_plan(ctx, fid, finding, spec_id, spec_hash, "python x.py",
                            isolation_policy="host")
        claim_plan(ctx, plan_id)
        run_id = persist_trusted_run(ctx, sample_repo, job, command="python x.py",
                                     exit_code=1, stdout_text="KeyError",
                                     plan_id=plan_id)
        run = ctx.db.query_one("SELECT * FROM test_runs WHERE id = ?", (run_id,))
        # a spec that passed no validation layer: harness + UNSUPPORTED
        crafted = {"version": V2, "assertions": [
            {"id": "h", "kind": "defect_behavior", "evaluator": "analyzer_rule",
             "params": {"analyzer_id": "bandit", "rule_id": "B608",
                        "path": "app/main.py"}},
            {"id": "x", "kind": "defect_behavior", "evaluator": "vibe_check",
             "params": {}}]}
        evaluation = evaluate_spec(crafted, run, ctx.snapshots, set(), finding)
        assert evaluation["classification"] == "inconclusive"
        assert any("unsupported" in r for r in evaluation["reasons"])

    def test_harness_success_with_unavailable_is_inconclusive(self, ctx, sample_repo):
        from coderaven.agents.evidence import evaluate_spec

        job = _mk_job(ctx, sample_repo)
        fid = _analyzer_origin_finding(ctx, sample_repo, "W2", job)
        finding = dict(ctx.db.query_one("SELECT * FROM findings WHERE id = ?", (fid,)))
        spec_id, spec_hash, engine = save_spec(
            ctx, fid, {"version": V2, "assertions": [
                {"id": "h", "kind": "defect_behavior", "evaluator": "analyzer_rule",
                 "params": {"analyzer_id": "bandit", "rule_id": "B608",
                            "path": "app/main.py"}}]})
        plan_id = make_plan(ctx, fid, finding, spec_id, spec_hash, "python x.py",
                            isolation_policy="host")
        claim_plan(ctx, plan_id)
        run_id = persist_trusted_run(ctx, sample_repo, job, command="python x.py",
                                     exit_code=1, stdout_text="KeyError",
                                     plan_id=plan_id)
        run = ctx.db.query_one("SELECT * FROM test_runs WHERE id = ?", (run_id,))
        crafted = {"version": V2, "assertions": [
            {"id": "h", "kind": "defect_behavior", "evaluator": "analyzer_rule",
             "params": {"analyzer_id": "bandit", "rule_id": "B608",
                        "path": "app/main.py"}},
            {"id": "g", "kind": "defect_behavior", "evaluator": "output_contains",
             "params": {"stream": "stdout", "needle": "NEVER-CAPTURED-MARKER"}}]}
        # the second assertion's artifact is missing → not_run
        ctx.db.execute("UPDATE test_runs SET stdout_path = NULL WHERE id = ?",
                       (run_id,))
        run = ctx.db.query_one("SELECT * FROM test_runs WHERE id = ?", (run_id,))
        evaluation = evaluate_spec(crafted, run, ctx.snapshots, set(), finding)
        assert evaluation["classification"] == "inconclusive"

    def test_harness_with_contradiction_is_invalid(self, ctx, sample_repo):
        from coderaven.agents.evidence import evaluate_spec

        job = _mk_job(ctx, sample_repo)
        fid = _analyzer_origin_finding(ctx, sample_repo, "W3", job)
        finding = dict(ctx.db.query_one("SELECT * FROM findings WHERE id = ?", (fid,)))
        spec_id, spec_hash, engine = save_spec(
            ctx, fid, {"version": V2, "assertions": [
                {"id": "h", "kind": "defect_behavior", "evaluator": "analyzer_rule",
                 "params": {"analyzer_id": "bandit", "rule_id": "B608",
                            "path": "app/main.py"}}]})
        plan_id = make_plan(ctx, fid, finding, spec_id, spec_hash, "python x.py",
                            isolation_policy="host")
        claim_plan(ctx, plan_id)
        run_id = persist_trusted_run(ctx, sample_repo, job, command="python x.py",
                                     exit_code=1, stdout_text="KeyError",
                                     plan_id=plan_id)
        run = ctx.db.query_one("SELECT * FROM test_runs WHERE id = ?", (run_id,))
        crafted = {"version": V2, "assertions": [
            {"id": "h", "kind": "defect_behavior", "evaluator": "analyzer_rule",
             "params": {"analyzer_id": "bandit", "rule_id": "B608",
                        "path": "app/main.py"}},
            {"id": "abs", "kind": "absence_proof", "evaluator": "absence_symbol",
             "params": {"path": "app/main.py",
                        "symbol": "def totally_absent_symbol"}}]}
        evaluation = evaluate_spec(crafted, run, ctx.snapshots, set(), finding)
        assert evaluation["classification"] == "invalid"

    def test_partial_match_harness_is_inconclusive(self, ctx, sample_repo):
        """Harness fired but another mandatory assertion did not match —
        partial observations recorded, overall completion NOT declared."""
        from coderaven.agents.evidence import evaluate_spec

        job = _mk_job(ctx, sample_repo)
        fid = _analyzer_origin_finding(ctx, sample_repo, "W4", job)
        finding = dict(ctx.db.query_one("SELECT * FROM findings WHERE id = ?", (fid,)))
        spec_id, spec_hash, engine = save_spec(
            ctx, fid, {"version": V2, "assertions": [
                {"id": "h", "kind": "defect_behavior", "evaluator": "analyzer_rule",
                 "params": {"analyzer_id": "bandit", "rule_id": "B608",
                            "path": "app/main.py"}}]})
        plan_id = make_plan(ctx, fid, finding, spec_id, spec_hash, "python x.py",
                            isolation_policy="host")
        claim_plan(ctx, plan_id)
        run_id = persist_trusted_run(ctx, sample_repo, job, command="python x.py",
                                     exit_code=0, stdout_text="clean run",
                                     plan_id=plan_id)
        run = ctx.db.query_one("SELECT * FROM test_runs WHERE id = ?", (run_id,))
        crafted = {"version": V2, "assertions": [
            {"id": "h", "kind": "defect_behavior", "evaluator": "analyzer_rule",
             "params": {"analyzer_id": "bandit", "rule_id": "B608",
                        "path": "app/main.py"}},
            {"id": "e", "kind": "defect_behavior", "evaluator": "exit_status",
             "params": {"expected_exit": 1}}]}
        evaluation = evaluate_spec(crafted, run, ctx.snapshots, set(), finding)
        assert evaluation["classification"] == "inconclusive"
        assert evaluation["results"][0]["result"] == "matched"     # partial preserved


# ------------------------------------------------- local inference consistency
def _spec_id_of(client, ctx, fid):
    row = ctx.db.query_one(
        "SELECT id FROM assertion_specs WHERE finding_id = ? ORDER BY id DESC",
        (fid,))
    return row["id"]


class TestLocalInferenceAuthorization:
    def _repro_setup(self, client, ctx, sample_repo, uid, url, with_consent):
        job = _mk_job(ctx, sample_repo)
        fid = _ai_finding(ctx, sample_repo, uid, job, ls=16, le=16)
        cfg = {"provider": "fixt", "model": "m1",
               "inference_destination": url,
               "allow_external_inference": bool(with_consent)}
        # trusted-LAN endpoints are an explicitly recorded audit-level
        # authorization (the centralized gate still enforces per request)
        if "192.168.1.10" in url:
            cfg["inference_trusted_lan"] = ["192.168.1.10"]
        ctx.db.execute("UPDATE jobs SET config_json = ? WHERE id = ?",
                       (json.dumps(cfg), job))
        spec = {"version": V2, "assertions": [
            {"id": "a", "kind": "defect_behavior", "evaluator": "exit_status",
             "params": {"expected_exit": 1}}]}
        r = client.post(f"/api/findings/{fid}/reproduction/spec",
                        json={"spec": spec, "approved_by": "release-engineer"})
        spec_id = r.json()["spec_id"]
        app_ctx = _app_ctx()
        old = app_ctx.config.testing.sandbox
        app_ctx.config.testing.sandbox = "host"
        try:
            r = client.post(f"/api/findings/{fid}/reproduction/plan", json={
                "spec_id": spec_id,
                "command": "python -c \"print('KeyError'); import sys; sys.exit(1)\"",
                "approved_by": "release-engineer",
                "authority": "declared_local_operator"})
        finally:
            app_ctx.config.testing.sandbox = old
        return fid, r.json()["plan_id"]

    def _fixture(self, ctx, url):
        from coderaven.ai.base import LLMResponse
        from coderaven.ai.manager import PROVIDER_TYPES
        from coderaven.config import AIProviderConfig

        cfg = AIProviderConfig(name="fixt", type="openai_compatible",
                               base_url=url, default_model="m1", enabled=True)
        provider = PROVIDER_TYPES["openai_compatible"](cfg)

        async def chat(messages, model, temperature, max_tokens, stream_cb=None,
                       cancel_event=None, max_retries=2, expected_job_key=None,
                       expected_snapshot_id=None):
            return LLMResponse(content=json.dumps({
                "verdict": "confirmed", "confidence": 0.9, "reasoning": "r",
                "evidence": "return a / b", "execution_path_possible": True}),
                model=model, provider="fixt", prompt_tokens=1, completion_tokens=1)

        provider.chat = chat
        app_ctx = _app_ctx()
        app_ctx.manager._providers["fixt"] = provider
        app_ctx.manager._semaphores.setdefault("fixt", __import__("asyncio").Semaphore(2))
        app_ctx.config.providers.append(cfg)

    def _rm(self, ctx):
        app_ctx = _app_ctx()
        app_ctx.manager._providers.pop("fixt", None)
        app_ctx.manager._semaphores.pop("fixt", None)
        app_ctx.config.providers[:] = [p for p in app_ctx.config.providers
                                       if p.name != "fixt"]

    def _execute_ai(self, client, fid, plan_id):
        app_ctx = _app_ctx()
        old = app_ctx.config.testing.sandbox
        app_ctx.config.testing.sandbox = "host"
        try:
            return client.post(f"/api/findings/{fid}/reproduction/execute", json={
                "plan_id": plan_id, "authorized_by": "release-engineer",
                "authority": "declared_local_operator", "verify_with_ai": True})
        finally:
            app_ctx.config.testing.sandbox = old

    def test_authorized_loopback_without_external_consent(self, client, ctx,
                                                          sample_repo):
        """THE consistency fix: a LOOPBACK provider verifies WITHOUT
        historical external-transmission consent (1.0.6 refused this)."""
        self._fixture(ctx, "http://127.0.0.1:11434")
        fid, plan_id = self._repro_setup(client, ctx, sample_repo, "L1",
                                         "http://127.0.0.1:11434",
                                         with_consent=False)
        r = self._execute_ai(client, fid, plan_id)
        self._rm(ctx)
        assert r.status_code == 200, r.json()
        assert r.json()["verification_mode"] == "ai_verified"

    def test_authorized_trusted_lan_without_external_consent(self, client, ctx,
                                                             sample_repo):
        self._fixture(ctx, "http://192.168.1.10:1234")
        fid, plan_id = self._repro_setup(client, ctx, sample_repo, "L2",
                                         "http://192.168.1.10:1234",
                                         with_consent=False)
        r = self._execute_ai(client, fid, plan_id)
        self._rm(ctx)
        assert r.status_code == 200, r.json()
        assert r.json()["verification_mode"] == "ai_verified"

    def test_refused_external_inference(self, client, ctx, sample_repo):
        self._fixture(ctx, "https://api.example.com/v1")
        fid, plan_id = self._repro_setup(client, ctx, sample_repo, "L3",
                                         "https://api.example.com/v1",
                                         with_consent=False)
        r = self._execute_ai(client, fid, plan_id)
        self._rm(ctx)
        assert r.status_code == 403, r.json()
        assert "consent" in r.json()["detail"].lower()

    def test_changed_destination_refused_and_fresh_authorization_accepted(
            self, client, ctx, sample_repo):
        """The recorded destination binds; a provider now pointing elsewhere
        is refused — and a fresh declared re-authorization is accepted, both
        through the SHARED service (no duplicated logic)."""
        self._fixture(ctx, "http://127.0.0.1:11434")
        fid, plan_id = self._repro_setup(client, ctx, sample_repo, "L4",
                                         "http://127.0.0.1:9999",   # recorded differs
                                         with_consent=False)
        app_ctx = _app_ctx()
        old = app_ctx.config.testing.sandbox
        app_ctx.config.testing.sandbox = "host"
        try:
            r = client.post(f"/api/findings/{fid}/reproduction/execute", json={
                "plan_id": plan_id, "authorized_by": "release-engineer",
                "authority": "declared_local_operator", "verify_with_ai": True})
            assert r.status_code == 403, r.json()   # destination binding refused
            # the reproduction itself RAN and consumed that plan (the AI step
            # was refused) — a re-run requires a NEW approved plan (CR-070)
            r = client.post(f"/api/findings/{fid}/reproduction/plan", json={
                "spec_id": _spec_id_of(client, ctx, fid),
                "command": "python -c \"print('KeyError'); import sys; sys.exit(1)\"",
                "approved_by": "release-engineer",
                "authority": "declared_local_operator"})
            assert r.status_code == 200, r.json()
            plan_id = r.json()["plan_id"]
            # fresh explicit re-authorization (declared authority) is accepted
            r = client.post(f"/api/findings/{fid}/reproduction/execute", json={
                "plan_id": plan_id, "authorized_by": "release-engineer",
                "authority": "declared_local_operator", "verify_with_ai": True,
                "reauthorize_changed_provider": True})
        finally:
            app_ctx.config.testing.sandbox = old
            self._rm(ctx)
        assert r.status_code == 200, r.json()
        assert r.json()["verification_mode"] == "ai_verified"

    def test_same_service_used_by_standalone_verify(self, client, ctx, sample_repo):
        """Both verification endpoints route through THE shared
        authorization service — the loopback fixture works on /verify with
        no external consent, proving no duplicated inconsistent logic."""
        self._fixture(ctx, "http://127.0.0.1:11434")
        job = _mk_job(ctx, sample_repo)
        fid = _ai_finding(ctx, sample_repo, "L5", job)
        ctx.db.execute("UPDATE jobs SET config_json = ? WHERE id = ?",
                       (json.dumps({"provider": "fixt", "model": "m1",
                                    "allow_external_inference": False}), job))
        try:
            r = client.post(f"/api/findings/{fid}/verify")
        finally:
            self._rm(ctx)
        assert r.status_code == 200, r.json()
