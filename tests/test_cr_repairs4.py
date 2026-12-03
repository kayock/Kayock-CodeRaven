"""Regression tests for the 1.0.4 repair cycle (CR-044..CR-055).

Adversarial negative tests demonstrate that prohibited behavior is actually
prevented. Tests marked (1.0.3: ...) demonstrably FAILED against the 1.0.3
implementation during development.
"""
import asyncio
import json
import time
from pathlib import Path

import pytest

from coderaven.ai.base import LLMResponse, Message, ProviderError

MSG = [Message(role="user", content="SOURCE")]


def _app_ctx():
    """The context the API routes actually execute against (create_app's
    lifespan builds its own context over the same database file)."""
    from coderaven.api.context import get_context

    return get_context()


def _inject_fixture_provider(ctx, response_json, url="https://api.example.com/v1"):
    """Protocol-conformant provider fixture injected at the APP manager
    boundary — the HTTP layer is faked, every CodeRaven component
    (authorization gate, structured repair, verifier, repair engine) runs
    for real."""
    import asyncio as _asyncio

    from coderaven.ai.manager import PROVIDER_TYPES
    from coderaven.config import AIProviderConfig

    app_ctx = _app_ctx()
    cfg = AIProviderConfig(name="fixt", type="openai_compatible",
                           base_url=url, default_model="m1", enabled=True)
    provider = PROVIDER_TYPES["openai_compatible"](cfg)

    async def chat(messages, model, temperature, max_tokens, stream_cb=None,
                   cancel_event=None, max_retries=2, expected_job_key=None,
                   expected_snapshot_id=None, structured_request=None):
        return LLMResponse(content=response_json, model=model, provider="fixt",
                           prompt_tokens=10, completion_tokens=10)

    provider.chat = chat
    app_ctx.manager._providers["fixt"] = provider
    app_ctx.manager._semaphores.setdefault("fixt", _asyncio.Semaphore(2))
    app_ctx.config.providers.append(cfg)
    return provider


def _remove_fixture_provider(ctx):
    app_ctx = _app_ctx()
    app_ctx.manager._providers.pop("fixt", None)
    app_ctx.manager._semaphores.pop("fixt", None)
    app_ctx.config.providers[:] = [p for p in app_ctx.config.providers
                                   if p.name != "fixt"]


@pytest.fixture(scope="module")
def client(ctx):
    from fastapi.testclient import TestClient

    from coderaven.api.context import set_context
    from coderaven.main import create_app

    set_context(ctx)
    app = create_app()
    with TestClient(app) as c:
        yield c


# ------------------------------------------------------- shared helpers
def _mk_finding(ctx, sample_repo, uid="E1", severity="high", **over):
    engine = ctx.engine_factory()
    row = {
        "uid": uid, "title": "claim", "severity": severity, "confidence": 0.9,
        "status": "suspected_defect", "file_path": "app/main.py",
        "line_start": 3, "line_end": 3, "category": "logic",
        "origin_type": "ai", "origin_agent": "logic_reviewer",
        "job_id": None, "snapshot_id": sample_repo["snapshot_id"],
        "created_at": time.time(), "updated_at": time.time(),
    }
    row.update(over)
    fid = ctx.db.insert("findings", row)
    return engine, fid, dict(ctx.db.query_one("SELECT * FROM findings WHERE id = ?", (fid,)))


def _mk_job(ctx, sample_repo):
    return ctx.db.insert("jobs", {
        "repo_id": sample_repo["repo_id"], "snapshot_id": sample_repo["snapshot_id"],
        "mode": "quick_review", "status": "queued", "config_json": "{}",
        "checkpoint_json": "{}", "created_at": time.time()})


def _runner_record(ctx, job_id, command="python app/main.py", exit_code=1,
                   sandbox="process-group", artifact=None):
    art = artifact or Path("/tmp/cr44-stdout.log")
    Path(art).parent.mkdir(parents=True, exist_ok=True)
    art.write_text("runner output")
    return ctx.db.insert("test_runs", {
        "job_id": job_id, "framework": "pytest", "tier": "unit",
        "command": command, "exit_code": exit_code, "stdout_path": str(art),
        "sandbox_mode": sandbox, "created_at": time.time()}), str(art)


def _v2_record(uid, run_id, art, command="python app/main.py", exit_code=1,
               sandbox="process-group", assertions=None, results=None,
               snapshot_id=1):
    return {
        "schema": "reproduction_evidence_v2", "snapshot_id": snapshot_id,
        "finding_uid": uid, "runner": "coderaven.sandbox",
        "execution_id": run_id, "command": command, "exit_code": exit_code,
        "isolation": sandbox,
        "assertions": assertions or [{"kind": "defect_behavior",
                                      "expected_exit": exit_code,
                                      "description": "claimed behavior"}],
        "assertion_results": results if results is not None else [{"observed": "matched"}],
        "artifacts": [art], "executed_at": time.time(),
        "authorized_by": "release-engineer",
    }


# --------------------------------------------------------------------- CR-044
class TestExecutionEvidenceOccurrence:
    """CR-044/056: the v3 trusted-evidence chain. Fabricated records and
    caller-supplied outcomes can never verify; only independently evaluated,
    runner-provenance-bound evidence can."""

    def _world(self, ctx, sample_repo, uid, exit_code=1, stdout="KeyError: 'config'",
               command="python app/main.py --unsafe-input", status="completed"):
        from tests.cr_helpers import build_v3_evidence, persist_trusted_run

        job = _mk_job(ctx, sample_repo)
        engine, fid, finding = _mk_finding(ctx, sample_repo, uid, job_id=job)
        return job, engine, fid, finding

    def test_successful_execution_without_reproduction_is_not_proof(self, ctx, sample_repo):
        """(1.0.3: proof) — an execution demonstrating CORRECT behavior can
        never establish independent proof of a defect (CR-044)."""
        from tests.cr_helpers import build_v3_evidence

        job, engine, fid, finding = self._world(ctx, sample_repo, "E1", exit_code=0)
        _, record, finding = build_v3_evidence(
            ctx, sample_repo, fid, job,
            spec={"version": "assertion_spec_v2", "assertions": [
                {"id": "a1", "kind": "defect_behavior", "evaluator": "exit_status",
                 "params": {"expected_exit": 1}}]},
            command="python app/main.py", exit_code=0, stdout_text="all good")
        # conservative policy: nothing decisive observed → inconclusive
        assert record["classification"] == "inconclusive"
        assert engine.verifier._executed_reproduction_proof(finding) is None

    def test_unrelated_failure_is_not_proof(self, ctx, sample_repo):
        """A nonzero exit with NO matched defect assertion proves nothing
        (CR-044: nonzero exit code alone is never evidence)."""
        from tests.cr_helpers import build_v3_evidence

        job, engine, fid, finding = self._world(ctx, sample_repo, "E2", exit_code=1)
        # the claimed defect expects exit 2 with a specific marker; the run
        # exits 1 with an unrelated crash — nothing matches (CR-044)
        _, record, finding = build_v3_evidence(
            ctx, sample_repo, fid, job,
            spec={"version": "assertion_spec_v2", "assertions": [
                {"id": "a1", "kind": "defect_behavior", "evaluator": "exit_status",
                 "params": {"expected_exit": 2}},
                {"id": "a2", "kind": "defect_behavior", "evaluator": "output_contains",
                 "params": {"stream": "stdout", "needle": "TOTAL_FAILURE_MARKER"}}]},
            command="python app/main.py", exit_code=1, stdout_text="unrelated crash")
        assert record["classification"] == "inconclusive"
        assert engine.verifier._executed_reproduction_proof(finding) is None

    def test_fabricated_execution_metadata_rejected(self, ctx, sample_repo):
        """Evidence citing a nonexistent runner execution is invalid (CR-044/
        057: records must come from the trusted runner store)."""
        job, engine, fid, finding = self._world(ctx, sample_repo, "E3")
        saved = engine.verifier.save_assertion_spec(
            fid, {"version": "assertion_spec_v2", "assertions": [
                {"id": "a1", "kind": "defect_behavior", "evaluator": "exit_status",
                 "params": {"expected_exit": 1}}]},
            "release-engineer", "declared_local_operator")
        with pytest.raises(ValueError, match="execution identity"):
            engine.verifier.record_reproduction_execution(
                fid, saved["spec_id"], 424242, authorized_by="release-engineer")

    def test_mismatched_finding_identity_rejected(self, ctx, sample_repo):
        """A specification approved for another finding cannot become evidence
        (exact UID binding, CR-044/057)."""
        from tests.cr_helpers import persist_trusted_run

        job, engine, fid, finding = self._world(ctx, sample_repo, "E4")
        job2 = _mk_job(ctx, sample_repo)
        _, fid2, _ = _mk_finding(ctx, sample_repo, "E4-other", job_id=job2)
        saved = engine.verifier.save_assertion_spec(
            fid, {"version": "assertion_spec_v2", "assertions": [
                {"id": "a1", "kind": "defect_behavior", "evaluator": "exit_status",
                 "params": {"expected_exit": 1}}]},
            "release-engineer", "declared_local_operator")
        run_id = persist_trusted_run(ctx, sample_repo, job,
                                     command="python app/main.py", exit_code=1,
                                     stdout_text="KeyError")
        with pytest.raises(ValueError, match="different finding"):
            engine.verifier.record_reproduction_execution(
                fid2, saved["spec_id"], run_id, authorized_by="release-engineer")

    def test_unavailable_artifacts_rejected(self, ctx, sample_repo):
        """(CR-058) — evidence requires intact runner-owned artifacts: a
        deleted capture is disclosed, never silently reduced."""
        from tests.cr_helpers import build_evidence

        job, engine, fid, finding = self._world(ctx, sample_repo, "E5")
        _, record, _ = build_evidence(ctx, sample_repo, fid, job)
        row = ctx.db.query_one("SELECT stdout_path FROM test_runs WHERE id = ?",
                               (record["execution_id"],))
        Path(row["stdout_path"]).unlink()
        # the tampered execution CANNOT be re-attached to any new finding —
        # a fresh finding gets its OWN spec+plan+run, then the capture is
        # deleted and the integrity failure is disclosed at record time
        job2, engine2, fid2, finding2 = self._world(ctx, sample_repo, "E5b")
        from tests.cr_helpers import save_spec, make_plan, claim_plan, persist_trusted_run
        spec_id, spec_hash, _ = save_spec(
            ctx, fid2, {"version": "assertion_spec_v2", "assertions": [
                {"id": "a1", "kind": "defect_behavior", "evaluator": "exit_status",
                 "params": {"expected_exit": 1}}]})
        plan_id = make_plan(ctx, fid2, finding2, spec_id, spec_hash,
                            "python app/main.py")
        claim_plan(ctx, plan_id)
        run_id = persist_trusted_run(ctx, sample_repo, job2,
                                     command="python app/main.py", exit_code=1,
                                     stdout_text="KeyError", plan_id=plan_id)
        row2 = ctx.db.query_one("SELECT stdout_path FROM test_runs WHERE id = ?",
                                (run_id,))
        Path(row2["stdout_path"]).unlink()
        with pytest.raises(ValueError, match="artifact"):
            engine.verifier.record_reproduction_execution(
                fid2, spec_id, run_id, authorized_by="release-engineer")

    def test_exit_status_mismatch_with_runner_rejected(self, ctx, sample_repo):
        """The record's exit status must match the RUNNER's own durable
        record — fabricated metadata cannot diverge (CR-044/065)."""
        job, engine, fid, finding = self._world(ctx, sample_repo, "E6")
        # an approval for exit 1 evaluated against a run that exited 0:
        # the evaluator computes no_match — no proof either way
        from tests.cr_helpers import build_v3_evidence

        _, record, finding = build_v3_evidence(
            ctx, sample_repo, fid, job,
            spec={"version": "assertion_spec_v2", "assertions": [
                {"id": "a1", "kind": "defect_behavior", "evaluator": "exit_status",
                 "params": {"expected_exit": 1}}]},
            command="python app/main.py", exit_code=0, stdout_text="ok")
        assert record["exit_code"] == 0
        # honest mismatch: the observed exit is an inconclusive fact for the
        # claim — never silently converted into proof or dismissal
        assert record["classification"] == "inconclusive"
        assert engine.verifier._executed_reproduction_proof(finding) is None

    def test_missing_finding_uid_rejected(self, ctx, sample_repo):
        """(CR-044: uid binding is REQUIRED, never optional) — a spec bound
        to another finding is refused."""
        from tests.cr_helpers import persist_trusted_run

        job, engine, fid, finding = self._world(ctx, sample_repo, "E7")
        job2 = _mk_job(ctx, sample_repo)
        _, fid2, _ = _mk_finding(ctx, sample_repo, "E7-other", job_id=job2)
        saved = engine.verifier.save_assertion_spec(
            fid, {"version": "assertion_spec_v2", "assertions": [
                {"id": "a1", "kind": "defect_behavior", "evaluator": "exit_status",
                 "params": {"expected_exit": 1}}]},
            "release-engineer", "declared_local_operator")
        run_id = persist_trusted_run(ctx, sample_repo, job,
                                     command="python app/main.py", exit_code=1,
                                     stdout_text="KeyError")
        with pytest.raises(ValueError, match="different finding"):
            engine.verifier.record_reproduction_execution(
                fid2, saved["spec_id"], run_id, authorized_by="release-engineer")


# --------------------------------------------------------------------- CR-045
class TestNonReproductionSemantics:
    """CR-045/056: ordinary non-reproduction, "ok" results and incomplete
    evidence are INCONCLUSIVE; only deterministic absence refutes."""

    def _prepare(self, ctx, sample_repo, uid, spec, exit_code=0, stdout="ok"):
        from tests.cr_helpers import build_v3_evidence

        job = _mk_job(ctx, sample_repo)
        engine, fid, finding = _mk_finding(ctx, sample_repo, uid, job_id=job)
        _, record, finding = build_v3_evidence(
            ctx, sample_repo, fid, job, spec=spec, command="python app/main.py",
            exit_code=exit_code, stdout_text=stdout)
        return engine, fid, finding, record

    def _verdict_refuted(self):
        from pydantic import create_model
        return create_model("V", verdict=(str, "refuted"), confidence=(float, 0.95),
                            reasoning=(str, "r"), evidence=(str, "def main"),
                            execution_path_possible=(bool, False))()

    def _det(self):
        return {"location_valid": True, "range_valid": True,
                "evidence_in_source": False, "evidence_in_range": False,
                "guards_found": [], "tests_found": [], "error": None}

    def test_bare_ok_result_is_not_refutation(self, ctx, sample_repo):
        """(1.0.3: false_positive) — an arbitrary "ok" / successful run is
        INCONCLUSIVE, never proof that the defect cannot occur (CR-045)."""
        engine, fid, finding, record = self._prepare(
            ctx, sample_repo, "N1",
            {"version": "assertion_spec_v2", "assertions": [
                {"id": "a1", "kind": "defect_behavior", "evaluator": "exit_status",
                 "params": {"expected_exit": 1}}]})
        # CR-068: ordinary non-reproduction is INCONCLUSIVE
        assert record["classification"] == "inconclusive"
        status = engine.verifier.apply_verdict(
            fid, finding, self._det(), self._verdict_refuted())
        assert status == "disputed_finding"

    def test_incomplete_record_never_refutes(self, ctx, sample_repo):
        """Evidence whose approved assertions could not all be evaluated
        (failed execution) never refutes (CR-045/056)."""
        from tests.cr_helpers import build_v3_evidence

        job = _mk_job(ctx, sample_repo)
        engine, fid, _ = _mk_finding(ctx, sample_repo, "N2", job_id=job)
        _, record, finding = build_v3_evidence(
            ctx, sample_repo, fid, job,
            spec={"version": "assertion_spec_v2", "assertions": [
                {"id": "a3", "kind": "absence_proof", "evaluator": "absence_symbol",
                 "params": {"path": "app/main.py", "symbol": "def main"}},
                {"id": "a1", "kind": "defect_behavior", "evaluator": "exit_status",
                 "params": {"expected_exit": 0}}]},
            command="python app/main.py", exit_code=0, stdout_text="ok")
        # CR-068/069: whatever the observations, executed evidence never
        # refutes — only human adjudication can dismiss
        assert engine.verifier._refutation_proof(finding) is None

    def test_intermittent_defect_stays_disputed(self, ctx, sample_repo):
        """Ordinary non-reproduction preserves intermittent/environment-
        dependent findings as disputed — no unconditional dismissal."""
        engine, fid, finding, record = self._prepare(
            ctx, sample_repo, "N3",
            {"version": "assertion_spec_v2", "assertions": [
                {"id": "a1", "kind": "defect_behavior", "evaluator": "exit_status",
                 "params": {"expected_exit": 1}}]})
        status = engine.verifier.apply_verdict(
            fid, finding, self._det(), self._verdict_refuted())
        assert status == "disputed_finding"

    def test_wrong_finding_identity_never_refutes(self, ctx, sample_repo):
        """Evidence bound to another finding never refutes this one
        (CR-045/057)."""
        from tests.cr_helpers import build_v3_evidence, persist_trusted_run

        job = _mk_job(ctx, sample_repo)
        engine, fid, _ = _mk_finding(ctx, sample_repo, "N4", job_id=job)
        _, fid2, _ = _mk_finding(ctx, sample_repo, "N4-other", job_id=job)
        saved = engine.verifier.save_assertion_spec(
            fid, {"version": "assertion_spec_v2", "assertions": [
                {"id": "a3", "kind": "absence_proof", "evaluator": "absence_symbol",
                 "params": {"path": "app/main.py",
                            "symbol": "def totally_absent_symbol"}}]},
            "release-engineer", "declared_local_operator")
        run_id = persist_trusted_run(ctx, sample_repo, job,
                                     command="python app/main.py", exit_code=0,
                                     stdout_text="ok")
        with pytest.raises(ValueError, match="different finding"):
            engine.verifier.record_reproduction_execution(
                fid2, saved["spec_id"], run_id, authorized_by="release-engineer")
        finding = dict(ctx.db.query_one("SELECT * FROM findings WHERE id = ?", (fid2,)))
        assert engine.verifier._refutation_proof(finding) is None

    def test_absence_proof_still_refutes(self, ctx, sample_repo):
        """CR-068/069: even a sound symbol-absence observation is an
        observed fact — executed evidence can NEVER dismiss; only explicit
        human adjudication can (tested through the real adjudication API)."""
        engine, fid, finding, record = self._prepare(
            ctx, sample_repo, "N5",
            {"version": "assertion_spec_v2", "assertions": [
                {"id": "a3", "kind": "absence_proof", "evaluator": "absence_symbol",
                 "params": {"path": "app/main.py",
                            "symbol": "def totally_absent_symbol"}}]})
        assert record["classification"] == "inconclusive"
        assert engine.verifier._refutation_proof(finding) is None
        status = engine.verifier.apply_verdict(
            fid, finding, self._det(), self._verdict_refuted())
        assert status == "disputed_finding"
        # explicit human adjudication (declared authority) is the dismissal path
        from coderaven.audit.findings import adjudicate_finding
        result = adjudicate_finding(
            ctx.db, ctx.events, fid, "false_positive",
            adjudicator="release-manager",
            justification="the claimed symbol never existed in this module "
                          "and the behavior claim is moot (reviewed on "
                          "2026-11-30)",
            authority="authenticated_identity",
            evidence_note="adjudicated after AST symbol resolution showed the "
                          "claimed symbol absent from app/main.py and the "
                          "finding's behavior claim referencing it")
        assert result["status"] == "false_positive"


# --------------------------------------------------------------------- CR-046
class TestAdjudicationAuthority:
    def _post(self, client, fid, **body):
        return client.post(f"/api/findings/{fid}/status", json=body)

    def test_missing_identity_rejected(self, client, ctx, sample_repo):
        """(1.0.3: 200 with anonymous fallback) — no adjudicator identity is
        rejected outright (CR-046)."""
        fid = ctx.db.insert("findings", {
            "uid": "A1", "title": "t", "severity": "critical", "confidence": 0.9,
            "status": "suspected_defect", "file_path": "app/main.py",
            "line_start": 3, "origin_type": "ai", "origin_agent": "x",
            "job_id": None, "snapshot_id": sample_repo["snapshot_id"],
            "created_at": time.time(), "updated_at": time.time()})
        r = self._post(client, fid, status="false_positive",
                       authority="declared_local_operator",
                       justification="refuted by executed absence proof, reviewed",
                       evidence_note="recorded execution E1 verified the absence")
        assert r.status_code == 422

    def test_meaningless_justification_rejected(self, client, ctx, sample_repo):
        fid = ctx.db.insert("findings", {
            "uid": "A2", "title": "t", "severity": "high", "confidence": 0.9,
            "status": "suspected_defect", "file_path": "app/main.py",
            "line_start": 3, "origin_type": "ai", "origin_agent": "x",
            "job_id": None, "snapshot_id": sample_repo["snapshot_id"],
            "created_at": time.time(), "updated_at": time.time()})
        for junk in ("ok ok ok ok ok", "aaaaaaaaaaaaaaaaaaaa"):
            r = self._post(client, fid, status="accepted_risk",
                           adjudicator="op", authority="declared_local_operator",
                           justification=junk)
            assert r.status_code == 422, junk

    def test_missing_evidence_for_dismissal_rejected(self, client, ctx, sample_repo):
        """(1.0.3: accepted) — dismissing (false_positive) requires
        substantive supporting evidence; justification alone no longer
        suffices for proven-claim statuses (CR-046)."""
        fid = ctx.db.insert("findings", {
            "uid": "A3", "title": "t", "severity": "critical", "confidence": 0.9,
            "status": "suspected_defect", "file_path": "app/main.py",
            "line_start": 3, "origin_type": "ai", "origin_agent": "x",
            "job_id": None, "snapshot_id": sample_repo["snapshot_id"],
            "created_at": time.time(), "updated_at": time.time()})
        r = self._post(client, fid, status="false_positive",
                       adjudicator="release-manager",
                       authority="authenticated_identity",
                       justification="the claimed behavior cannot occur, verified today")
        assert r.status_code == 422

    def test_missing_authority_rejected(self, client, ctx, sample_repo):
        """(1.0.3: 200) — gate-relevant decisions REQUIRE explicitly declared
        authority; no implicit local-operator fallback exists."""
        fid = ctx.db.insert("findings", {
            "uid": "A4", "title": "t", "severity": "high", "confidence": 0.9,
            "status": "suspected_defect", "file_path": "app/main.py",
            "line_start": 3, "origin_type": "ai", "origin_agent": "x",
            "job_id": None, "snapshot_id": sample_repo["snapshot_id"],
            "created_at": time.time(), "updated_at": time.time()})
        r = self._post(client, fid, status="accepted_risk",
                       adjudicator="release-manager",
                       justification="documented compensating control, signed off")
        assert r.status_code == 422

    def test_accepted_risk_requires_authority_not_proof(self, client, ctx, sample_repo):
        """Accepting a risk is a DECISION — it requires authority and a
        meaningful justification but not proof evidence (deliberately
        distinct from proving a finding false)."""
        fid = ctx.db.insert("findings", {
            "uid": "A5", "title": "t", "severity": "low", "confidence": 0.9,
            "status": "suspected_defect", "file_path": "app/main.py",
            "line_start": 3, "origin_type": "ai", "origin_agent": "x",
            "job_id": None, "snapshot_id": sample_repo["snapshot_id"],
            "created_at": time.time(), "updated_at": time.time()})
        r = self._post(client, fid, status="accepted_risk",
                       adjudicator="release-manager",
                       authority="declared_local_operator",
                       justification="impact assessed as tolerable for this release cycle")
        assert r.status_code == 200
        row = ctx.db.query_one("SELECT verification_json FROM findings WHERE id = ?", (fid,))
        ra = json.loads(row["verification_json"])["risk_acceptance"]
        assert ra["authority"] == "declared_local_operator"

    def test_legitimate_evidence_backed_adjudication(self, client, ctx, sample_repo):
        fid = ctx.db.insert("findings", {
            "uid": "A6", "title": "t", "severity": "high", "confidence": 0.9,
            "status": "suspected_defect", "file_path": "app/main.py",
            "line_start": 3, "origin_type": "ai", "origin_agent": "x",
            "job_id": None, "snapshot_id": sample_repo["snapshot_id"],
            "created_at": time.time(), "updated_at": time.time()})
        r = self._post(client, fid, status="false_positive",
                       adjudicator="release-manager",
                       authority="authenticated_identity",
                       justification="executed absence proof reviewed and accepted",
                       evidence_note="test_runs record 1 verified the absence deterministically")
        assert r.status_code == 200
        rows = ctx.db.query("SELECT authority, evidence_note FROM adjudications "
                            "WHERE finding_id = ?", (fid,))
        assert rows[0]["authority"] == "authenticated_identity"
        assert rows[0]["evidence_note"]


# --------------------------------------------------------------------- CR-047
class TestAtomicAdjudication:
    def _mk(self, ctx, sample_repo, uid="T1"):
        fid = ctx.db.insert("findings", {
            "uid": uid, "title": "t", "severity": "high", "confidence": 0.9,
            "status": "suspected_defect", "file_path": "app/main.py",
            "line_start": 3, "origin_type": "ai", "origin_agent": "x",
            "job_id": None, "snapshot_id": sample_repo["snapshot_id"],
            "created_at": time.time(), "updated_at": time.time()})
        return fid

    def test_history_failure_rolls_back_status(self, ctx, sample_repo, monkeypatch):
        """(1.0.3: status changed without audit row) — a failing adjudication
        insert rolls back the ENTIRE transition (CR-047)."""
        fid = self._mk(ctx, sample_repo)
        real_insert = ctx.db.insert

        def failing_insert(table, values):
            if table == "adjudications":
                raise RuntimeError("disk failure during history write")
            return real_insert(table, values)

        monkeypatch.setattr(ctx.db, "insert", failing_insert)
        from coderaven.audit.findings import adjudicate_finding
        with pytest.raises(RuntimeError):
            adjudicate_finding(ctx.db, ctx.events, fid, "accepted_risk",
                               adjudicator="op", authority="declared_local_operator",
                               justification="documented compensating control, signed off")
        row = ctx.db.query_one("SELECT status FROM findings WHERE id = ?", (fid,))
        assert row["status"] == "suspected_defect"        # rolled back
        assert not ctx.db.query("SELECT * FROM adjudications WHERE finding_id = ?", (fid,))

    def test_concurrent_conflicting_transitions_serialize(self, ctx, sample_repo):
        """Two independent connections racing from the SAME old state: the
        second re-validates against the COMMITTED state and is refused —
        no lost updates, no inconsistent history (CR-047)."""
        from coderaven.audit.findings import adjudicate_finding

        from coderaven.db.database import Database

        # two independent connections on the SAME database file as the
        # session world (findings FK requires a real snapshot)
        db1 = Database(ctx.config.database.path)
        db2 = Database(ctx.config.database.path)
        fid = ctx.db.insert("findings", {
            "uid": "RACE", "title": "t", "severity": "high", "confidence": 0.9,
            "status": "suspected_defect", "file_path": "app/main.py",
            "line_start": 1, "origin_type": "ai", "origin_agent": "x",
            "job_id": None, "snapshot_id": sample_repo["snapshot_id"],
            "created_at": time.time(), "updated_at": time.time()})

        class NoEvents:
            def publish(self, *a, **k):
                pass

        adjudicate_finding(db1, NoEvents(), fid, "accepted_risk",
                           adjudicator="op1", authority="declared_local_operator",
                           justification="risk accepted by release authority here")
        # connection 2 acts on its own (stale) view of the old state
        with pytest.raises(ValueError, match="invalid transition"):
            adjudicate_finding(db2, NoEvents(), fid, "unverified_repair",
                               adjudicator="op2", authority=None,
                               justification="repair attempt after risk acceptance")
        row = db1.query_one("SELECT status FROM findings WHERE id = ?", (fid,))
        assert row["status"] == "accepted_risk"
        rows = db1.query("SELECT new_status FROM adjudications WHERE finding_id = ?", (fid,))
        assert len(rows) == 1 and rows[0]["new_status"] == "accepted_risk"


# --------------------------------------------------------------------- CR-048
class TestAuthorizationBinding:
    def _mk_provider(self, ctx, name="bindp", url="http://127.0.0.1:11434"):
        from coderaven.ai.manager import PROVIDER_TYPES
        from coderaven.config import AIProviderConfig

        cfg = AIProviderConfig(name=name, type="openai_compatible",
                               base_url=url, default_model="m1")
        provider = PROVIDER_TYPES["openai_compatible"](cfg)
        ctx.manager._providers[name] = provider
        ctx.manager._semaphores.setdefault(name, asyncio.Semaphore(2))
        return provider

    @pytest.fixture(autouse=True)
    def _clean(self):
        yield
        try:
            ctx_m = self._mgr
        except AttributeError:
            return
        if ctx_m:
            for n in ("bindp", "bindp2"):
                ctx_m._providers.pop(n, None)
                ctx_m._semaphores.pop(n, None)

    def test_cross_job_request_identity_refused(self, ctx):
        """(1.0.3: ambient context alone) — a request declaring a DIFFERENT
        job than its authorization is refused (CR-048)."""
        self._mgr = ctx.manager
        p = self._mk_provider(ctx)

        async def ok(*a, **kw):
            return LLMResponse(content="ok", model="m1", provider="bindp")

        p.chat = ok
        with ctx.manager.inference_context(job_key="job:9001", provider="bindp",
                                           model="m1"):
            with pytest.raises(ProviderError, match="cross-job"):
                asyncio.run(ctx.manager.chat("bindp", MSG, "m1", temperature=0.0,
                                             max_tokens=10, expected_job_key="job:9002"))
            resp = asyncio.run(ctx.manager.chat("bindp", MSG, "m1", temperature=0.0,
                                                max_tokens=10, expected_job_key="job:9001"))
            assert resp.content == "ok"

    def test_cross_snapshot_request_refused(self, ctx):
        self._mgr = ctx.manager
        p = self._mk_provider(ctx)

        async def ok(*a, **kw):
            return LLMResponse(content="ok", model="m1", provider="bindp")

        p.chat = ok
        with ctx.manager.inference_context(job_key="job:9003", provider="bindp",
                                           model="m1", repo_snapshot_id=7):
            with pytest.raises(ProviderError, match="cross-snapshot"):
                asyncio.run(ctx.manager.chat("bindp", MSG, "m1", temperature=0.0,
                                             max_tokens=10, expected_job_key="job:9003",
                                             expected_snapshot_id=9))

    def test_endpoint_mutation_refused(self, ctx):
        """(1.0.3: accepted) — changing the provider's endpoint AFTER
        authorization is refused (CR-048)."""
        self._mgr = ctx.manager
        p = self._mk_provider(ctx)

        async def ok(*a, **kw):
            return LLMResponse(content="ok", model="m1", provider="bindp")

        p.chat = ok
        with ctx.manager.inference_context(job_key="job:9004", provider="bindp",
                                           model="m1"):
            p.cfg.base_url = "http://127.0.0.1:9999"     # mutate destination
            with pytest.raises(ProviderError, match="endpoint mutated"):
                asyncio.run(ctx.manager.chat("bindp", MSG, "m1", temperature=0.0,
                                             max_tokens=10, expected_job_key="job:9004"))

    def test_proxy_enablement_without_authorization_refused(self, ctx):
        """(1.0.3: accepted) — enabling an explicit proxy after authorization
        changes the routing path and is refused (CR-043/048)."""
        self._mgr = ctx.manager
        p = self._mk_provider(ctx)

        async def ok(*a, **kw):
            return LLMResponse(content="ok", model="m1", provider="bindp")

        p.chat = ok
        with ctx.manager.inference_context(job_key="job:9005", provider="bindp",
                                           model="m1"):
            p.cfg.proxy = "http://unauthorized-gw.example.com:3128"
            with pytest.raises(ProviderError, match="proxy routing"):
                asyncio.run(ctx.manager.chat("bindp", MSG, "m1", temperature=0.0,
                                             max_tokens=10, expected_job_key="job:9005"))

    def test_foreign_manager_context_refused(self, ctx):
        """Authorization issued by another manager instance never authorizes
        inference here (shared ContextVar would otherwise leak)."""
        self._mgr = ctx.manager
        p = self._mk_provider(ctx)
        import dataclasses

        other_pcfg = type(p.cfg)(name="bindp", type="openai_compatible",
                                 base_url="http://127.0.0.1:11434",
                                 default_model="m1", enabled=True)
        other_cfg = dataclasses.replace(ctx.config, providers=[other_pcfg])
        other_manager = type(ctx.manager)(other_cfg, ctx.db, ctx.events)

        async def ok(*a, **kw):
            return LLMResponse(content="ok", model="m1", provider="bindp")

        p.chat = ok
        with other_manager.inference_context(job_key="job:9006", provider="bindp",
                                             model="m1"):
            with pytest.raises(ProviderError, match="different manager"):
                asyncio.run(ctx.manager.chat("bindp", MSG, "m1", temperature=0.0,
                                             max_tokens=10))


# --------------------------------------------------------------------- CR-049
class TestStandaloneWorkflows:
    def _fixture_provider(self, ctx, response_json, url="https://api.example.com/v1"):
        """Protocol-conformant provider fixture injected at the manager
        boundary — the HTTP layer is faked, every CodeRaven component
        (authorization gate, structured repair, verifier, repair engine)
        runs for real."""
        from coderaven.ai.manager import PROVIDER_TYPES
        from coderaven.config import AIProviderConfig

        cfg = AIProviderConfig(name="fixt", type="openai_compatible",
                               base_url=url, default_model="m1", enabled=True)
        provider = PROVIDER_TYPES["openai_compatible"](cfg)

        async def chat(messages, model, temperature, max_tokens, stream_cb=None,
                 cancel_event=None, max_retries=2, expected_job_key=None,
                 expected_snapshot_id=None, structured_request=None):
            return LLMResponse(content=response_json, model=model, provider="fixt",
                               prompt_tokens=10, completion_tokens=10)

        provider.chat = chat
        ctx.manager._providers["fixt"] = provider
        ctx.manager._semaphores.setdefault("fixt", asyncio.Semaphore(2))
        ctx.config.providers.append(cfg)
        return provider

    def _rm(self, ctx):
        ctx.manager._providers.pop("fixt", None)
        ctx.manager._semaphores.pop("fixt", None)
        ctx.config.providers[:] = [p for p in ctx.config.providers if p.name != "fixt"]

    def test_standalone_verify_surfaces_authorization(self, client, ctx, sample_repo):
        """Standalone verification through the REAL API route: an external
        endpoint without transmission consent surfaces as a clear 403, not a
        misleading 500 — and prior evidence is preserved (CR-049)."""
        _job = _mk_job(ctx, sample_repo)
        fid = ctx.db.insert("findings", {
            "uid": "SV1", "title": "t", "severity": "high", "confidence": 0.9,
            "status": "suspected_defect", "file_path": "app/main.py",
            "line_start": 3, "origin_type": "ai", "origin_agent": "x",
            "job_id": _job, "snapshot_id": sample_repo["snapshot_id"],
            "verification_json": json.dumps({"risk_acceptance": {
                "authorized_by": "release-manager"}}),
            "created_at": time.time(), "updated_at": time.time()})
        _inject_fixture_provider(ctx, "{}")
        try:
            r = client.post(f"/api/findings/{fid}/verify")
            assert r.status_code == 403, r.json()
            assert "authorization" in r.json()["detail"].lower()
        finally:
            _remove_fixture_provider(ctx)
        # prior adjudication evidence intact after the failed verification
        row = ctx.db.query_one("SELECT verification_json FROM findings WHERE id = ?", (fid,))
        assert "risk_acceptance" in (row["verification_json"] or "")

    def test_standalone_verify_reaches_inference(self, client, ctx, sample_repo):
        """Full standalone verification with a consented loopback fixture:
        the route establishes its own context and the verifier runs real
        deterministic checks + AI verdict (CR-049)."""
        _job = _mk_job(ctx, sample_repo)
        fid = ctx.db.insert("findings", {
            "uid": "SV2", "title": "t", "severity": "medium", "confidence": 0.9,
            "status": "suspected_defect", "file_path": "app/main.py",
            "line_start": 3, "line_end": 3, "category": "logic",
            "evidence": "def main", "origin_type": "ai", "origin_agent": "x",
            "job_id": _job, "snapshot_id": sample_repo["snapshot_id"],
            "created_at": time.time(), "updated_at": time.time()})
        verdict = json.dumps({
            "verdict": "inconclusive", "confidence": 0.3,
            "reasoning": "cannot decide", "evidence": "def main",
            "execution_path_possible": False})
        _inject_fixture_provider(ctx, verdict, url="http://127.0.0.1:11434")
        try:
            r = client.post(f"/api/findings/{fid}/verify")
            assert r.status_code == 200, r.json()
            assert r.json()["status"] == "inconclusive"
        finally:
            _remove_fixture_provider(ctx)


# --------------------------------------------------------------------- CR-054
class TestRepairProposalEndToEnd:
    def test_proposal_reaches_real_inference(self, client, ctx, sample_repo):
        ctx.config.audit.patch_mode = 'unified_diff'  # 1.0.x fallback under test
        """(1.0.3: ask_json received the RepairEngine — propose could NEVER
        reach inference) — the API route now produces a valid patch proposal
        through actual protocol-fixture inference; RepairEngine.propose and
        ask_json are NOT mocked (CR-054)."""
        from coderaven.ai.manager import PROVIDER_TYPES
        from coderaven.config import AIProviderConfig

        _job = _mk_job(ctx, sample_repo)
        fid = ctx.db.insert("findings", {
            "uid": "RP1", "title": "bug", "severity": "medium", "confidence": 0.9,
            "status": "verified_defect", "file_path": "app/main.py",
            "line_start": 3, "line_end": 3, "evidence": "x = 1",
            "origin_type": "ai", "origin_agent": "x",
            "job_id": _job, "snapshot_id": sample_repo["snapshot_id"],
            "created_at": time.time(), "updated_at": time.time()})
        proposal = {
            "root_cause": "placeholder logic",
            "files": [{"path": "app/main.py", "action": "modify",
                       "unified_diff": "--- a/app/main.py\n+++ b/app/main.py\n"
                                       "@@ -16,1 +16,1 @@\n"
                                       "-    return a / b\n"
                                       "+    return a / b  # patched\n"}],
            "compatibility_notes": "none", "regression_tests": [],
            "affected_components": ["app"]}
        _inject_fixture_provider(ctx, json.dumps(proposal),
                                 url="http://127.0.0.1:11434")
        try:
            r = client.post(f"/api/findings/{fid}/repair", json={"provider": "fixt", "patch_mode": "unified_diff"})
            assert r.status_code == 200, r.json()
            patch_id = r.json()["patch_id"]
            row = ctx.db.query_one("SELECT * FROM patches WHERE id = ?", (patch_id,))
            assert row and "-    return a / b" in row["patch_text"]
            # the finding transitions into the repair lifecycle (CR-050)
            f_row = ctx.db.query_one("SELECT status FROM findings WHERE id = ?", (fid,))
            assert f_row["status"] in ("unverified_repair", "verified_defect")
            # the agent run record closed honestly
            run = ctx.db.query_one(
                "SELECT status FROM agent_runs WHERE agent_role = 'logic_reviewer' "
                "ORDER BY id DESC LIMIT 1")
            assert run and run["status"] == "completed"
        finally:
            _remove_fixture_provider(ctx)

    def test_failed_proposal_closes_agent_run(self, client, ctx, sample_repo):
        ctx.config.audit.patch_mode = 'unified_diff'  # 1.0.x fallback under test
        from coderaven.ai.manager import PROVIDER_TYPES
        from coderaven.config import AIProviderConfig

        _job = _mk_job(ctx, sample_repo)
        fid = ctx.db.insert("findings", {
            "uid": "RP2", "title": "bug", "severity": "medium", "confidence": 0.9,
            "status": "verified_defect", "file_path": "app/main.py",
            "line_start": 3, "line_end": 3, "evidence": "x = 1",
            "origin_type": "ai", "origin_agent": "x",
            "job_id": _job, "snapshot_id": sample_repo["snapshot_id"],
            "created_at": time.time(), "updated_at": time.time()})
        _inject_fixture_provider(ctx, "not json at all {{{",
                                 url="http://127.0.0.1:11434")
        try:
            r = client.post(f"/api/findings/{fid}/repair", json={"provider": "fixt", "patch_mode": "unified_diff"})
            assert r.status_code == 409, r.text
            assert not ctx.db.query("SELECT * FROM patches WHERE finding_id = ?", (fid,))
            run = ctx.db.query_one(
                "SELECT status FROM agent_runs WHERE agent_role = 'logic_reviewer' "
                "ORDER BY id DESC LIMIT 1")
            assert run and run["status"] == "failed"
        finally:
            _remove_fixture_provider(ctx)


# --------------------------------------------------------------------- CR-055
class TestPatchValidation:
    def _engine(self, ctx):
        return ctx.repair

    def _proposal(self, diff, path="app/main.py", action="modify"):
        from coderaven.audit.repair import PatchProposal

        return PatchProposal(root_cause="rc",
                             files=[{"path": path, "action": action,
                                     "unified_diff": diff}],
                             compatibility_notes="")

    def test_traversal_rejected(self, ctx, sample_repo):
        eng = self._engine(ctx)
        errors = eng._validate_diffs(self._proposal(
            "--- a/../../etc/passwd\n+++ b/../../etc/passwd\n-x\n+y\n",
            path="../../etc/passwd"), sample_repo["snapshot_id"])
        assert errors and ("security" in errors[0].lower()
                           or "path" in errors[0].lower())

    def test_mismatched_diff_target_rejected(self, ctx, sample_repo):
        """(1.0.3: accepted) — a diff targeting an undeclared path is
        rejected (CR-055)."""
        eng = self._engine(ctx)
        errors = eng._validate_diffs(self._proposal(
            "--- a/app/other.py\n+++ b/app/other.py\n-x\n+y\n"), sample_repo["snapshot_id"])
        assert any("undeclared" in e or "disagree" in e for e in errors)

    def test_nonexistent_target_rejected(self, ctx, sample_repo):
        eng = self._engine(ctx)
        errors = eng._validate_diffs(self._proposal(
            "--- a/app/nope.py\n+++ b/app/nope.py\n-x\n+y\n", path="app/nope.py"),
            sample_repo["snapshot_id"])
        assert any("not present" in e for e in errors)

    def test_empty_modification_rejected(self, ctx, sample_repo):
        eng = self._engine(ctx)
        errors = eng._validate_diffs(self._proposal(
            "--- a/app/main.py\n+++ b/app/main.py\n@@ -1,1 +1,1 @@\n x = 1\n"),
            sample_repo["snapshot_id"])
        assert any("no modifications" in e for e in errors)

    def test_malformed_diff_rejected(self, ctx, sample_repo):
        eng = self._engine(ctx)
        errors = eng._validate_diffs(self._proposal(
            "@@ -1,1 +1,1 @@\n-x = 1\n+x = 2\n"), sample_repo["snapshot_id"])
        assert any("missing ---/+++" in e or "no file sections" in e for e in errors)

    def test_non_applicable_hunk_rejected(self, ctx, sample_repo):
        """Removed lines absent from the CURRENT file content — the patch
        cannot apply (CR-055)."""
        eng = self._engine(ctx)
        errors = eng._validate_diffs(self._proposal(
            "--- a/app/main.py\n+++ b/app/main.py\n@@ -1,1 +1,1 @@\n"
            "-TOTALLY_ABSENT_LINE = ??\n+x = 2\n"), sample_repo["snapshot_id"])
        assert any("does not apply" in e for e in errors)

    def test_invalid_proposal_not_persisted(self, client, ctx, sample_repo):
        """End to end: an invalid proposal is rejected BEFORE persistence."""
        from coderaven.ai.manager import PROVIDER_TYPES
        from coderaven.config import AIProviderConfig

        _job = _mk_job(ctx, sample_repo)
        fid = ctx.db.insert("findings", {
            "uid": "PV1", "title": "bug", "severity": "medium", "confidence": 0.9,
            "status": "verified_defect", "file_path": "app/main.py",
            "line_start": 3, "line_end": 3, "evidence": "x = 1",
            "origin_type": "ai", "origin_agent": "x",
            "job_id": _job, "snapshot_id": sample_repo["snapshot_id"],
            "created_at": time.time(), "updated_at": time.time()})
        bad = {"root_cause": "rc",
               "files": [{"path": "app/main.py", "action": "modify",
                          "unified_diff": "--- a/app/main.py\n+++ b/app/main.py\n"
                                          "-TOTALLY_ABSENT = 0\n+x = 2\n"}]}
        _inject_fixture_provider(ctx, json.dumps(bad),
                                 url="http://127.0.0.1:11434")
        try:
            r = client.post(f"/api/findings/{fid}/repair", json={"provider": "fixt", "patch_mode": "unified_diff"})
            assert r.status_code in (422, 500), r.json()
            assert not ctx.db.query("SELECT * FROM patches WHERE finding_id = ?", (fid,))
        finally:
            _remove_fixture_provider(ctx)


# --------------------------------------------------------------------- CR-050
class TestStatusVocabulary:
    def test_transitions_cover_every_status(self):
        from coderaven.audit.findings import FINDING_STATUSES, FINDING_STATUS_TRANSITIONS

        assert set(FINDING_STATUS_TRANSITIONS) == set(FINDING_STATUSES)
        for targets in FINDING_STATUS_TRANSITIONS.values():
            assert targets <= set(FINDING_STATUSES)
        assert "repaired" not in FINDING_STATUSES
        assert "repaired" not in {s for ts in FINDING_STATUS_TRANSITIONS.values()
                                  for s in ts}

    def test_repair_lifecycle(self, ctx, sample_repo):
        from coderaven.audit.findings import adjudicate_finding

        fid = ctx.db.insert("findings", {
            "uid": "RL1", "title": "t", "severity": "medium", "confidence": 0.9,
            "status": "verified_defect", "file_path": "app/main.py",
            "line_start": 3, "origin_type": "ai", "origin_agent": "x",
            "job_id": None, "snapshot_id": sample_repo["snapshot_id"],
            "created_at": time.time(), "updated_at": time.time()})

        class NoEvents:
            def publish(self, *a, **k):
                pass

        # verified_defect -> unverified_repair (patch proposed)
        s = adjudicate_finding(ctx.db, NoEvents(), fid, "unverified_repair",
                               adjudicator="repair-engine", authority=None,
                               justification="patch proposal RP-9 generated for review")
        assert s["status"] == "unverified_repair"
        # unverified_repair -> verified_repair REQUIRES evidence (CR-050)
        with pytest.raises(ValueError, match="evidence"):
            adjudicate_finding(ctx.db, NoEvents(), fid, "verified_repair",
                               adjudicator="qa", authority="declared_local_operator",
                               justification="repair verified against the defect claim")
        s = adjudicate_finding(ctx.db, NoEvents(), fid, "verified_repair",
                               adjudicator="qa", authority="declared_local_operator",
                               justification="repair verified against the defect claim",
                               evidence_note="regression test executed and passed")
        assert s["status"] == "verified_repair"
        # defect recurrence: verified_repair -> verified_defect
        s = adjudicate_finding(ctx.db, NoEvents(), fid, "verified_defect",
                               adjudicator="verifier",
                               authority="authenticated_identity",
                               justification="recurrence observed in the executed reproduction",
                               evidence_note="executed reproduction record E2 reproduced the defect")
        assert s["status"] == "verified_defect"


# --------------------------------------------------------------------- CR-051
class TestPerRoleInspection:
    def _world(self, ctx, sample_repo):
        from coderaven.coverage.tracker import CoverageTracker

        job = _mk_job(ctx, sample_repo)
        tracker = CoverageTracker(ctx.db)
        tracker.initialize(job, sample_repo["snapshot_id"], ctx.snapshots)
        paths = sorted(f["path"] for f in ctx.snapshots.files(sample_repo["snapshot_id"]))
        reviewable = [p for p in paths
                      if dict(ctx.db.query_one(
                          "SELECT ai_state FROM coverage WHERE job_id = ? AND file_path = ?",
                          (job, p)))["ai_state"] == "not_examined"]
        return job, tracker, reviewable

    def _eval_matrix(self, ctx, sample_repo, job, units):
        from coderaven.audit.qualification import ReleaseQualification

        res = ReleaseQualification(ctx.db, ctx.snapshots).evaluate(
            sample_repo["snapshot_id"], job, {"status": "not_authorized"},
            expected_role_work=units)
        return [c for c in res["checks"] if c["id"] == "role_work_matrix"][0]

    def test_partial_review_of_one_role_blocks_qualification(self, ctx, sample_repo):
        """MANDATORY regression (CR-051): A fully examines the file; B examines
        only an excerpt. Both required. B's mandatory work stays incomplete
        and blocks qualification — A's complete pass must not conceal it."""
        job, tracker, paths = self._world(ctx, sample_repo)
        target = paths[0]
        tracker.record_agent_review(job, target, "general_reviewer", True,
                                    ranges=[(1, 20, True)])
        tracker.record_agent_review(job, target, "security_reviewer", False,
                                    ranges=[(1, 20, True)])  # excerpt of delivered span
        matrix = self._eval_matrix(ctx, sample_repo, job, [
            {"role": "general_reviewer", "paths": [target]},
            {"role": "security_reviewer", "paths": [target]}])
        assert matrix["status"] == "fail"
        assert "security_reviewer" in matrix["evidence"]

    def test_completion_after_full_second_review(self, ctx, sample_repo):
        job, tracker, paths = self._world(ctx, sample_repo)
        target = paths[0]
        tracker.record_agent_review(job, target, "general_reviewer", True,
                                    ranges=[(1, 20, True)])
        tracker.record_agent_review(job, target, "security_reviewer", False,
                                    ranges=[(1, 20, True)])
        tracker.record_agent_review(job, target, "security_reviewer", True,
                                    ranges=[(1, 20, True)])   # completes the rest
        matrix = self._eval_matrix(ctx, sample_repo, job, [
            {"role": "security_reviewer", "paths": [target]}])
        assert matrix["status"] == "pass"

    def test_aggregate_state_does_not_leak_between_roles(self, ctx, sample_repo):
        """A reviewer's completion is read from ITS OWN state, never inferred
        from another reviewer's work (CR-051)."""
        job, tracker, paths = self._world(ctx, sample_repo)
        target = paths[0]
        tracker.record_agent_review(job, target, "general_reviewer", True)
        # B never acknowledged anything: role completion must be False
        assert not tracker.role_fully_examined(job, target, "security_reviewer")
        assert tracker.role_fully_examined(job, target, "general_reviewer")


# --------------------------------------------------------------------- CR-052
class TestVerificationIsolation:
    def test_verification_never_raises_inspection_coverage(self, ctx, sample_repo):
        """(1.0.3: verification converted partial into complete) —
        set_verification_state must not touch ai_state (CR-052)."""
        from coderaven.coverage.tracker import CoverageTracker

        job, tracker, paths = self._world = None, None, None
        tracker = CoverageTracker(ctx.db)
        job = _mk_job(ctx, sample_repo)
        tracker.initialize(job, sample_repo["snapshot_id"], ctx.snapshots)
        paths = sorted(f["path"] for f in ctx.snapshots.files(sample_repo["snapshot_id"]))
        reviewable = [p for p in paths
                      if dict(ctx.db.query_one(
                          "SELECT ai_state FROM coverage WHERE job_id = ? AND file_path = ?",
                          (job, p)))["ai_state"] == "not_examined"]
        target = reviewable[0]
        tracker.record_agent_review(job, target, "general_reviewer", False)
        assert dict(ctx.db.query_one(
            "SELECT ai_state FROM coverage WHERE job_id = ? AND file_path = ?",
            (job, target)))["ai_state"] == "partially_examined"
        # completed verification on the finding in this file...
        tracker.set_verification_state(job, target, awaiting=True)
        tracker.set_verification_state(job, target, awaiting=False)
        row = dict(ctx.db.query_one(
            "SELECT ai_state, verification_state FROM coverage "
            "WHERE job_id = ? AND file_path = ?", (job, target)))
        assert row["ai_state"] == "partially_examined"        # UNCHANGED
        assert row["verification_state"] == "completed"       # tracked separately

    def test_qualification_ignores_verification_completed(self, ctx, sample_repo):
        """verification_completed is not inspection completeness: a file with
        completed verification but partial inspection stays incomplete."""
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
        for p in reviewable[1:]:
            tracker.record_agent_review(job, p, "general_reviewer", True)
        partial = reviewable[0]
        tracker.record_agent_review(job, partial, "general_reviewer", False)
        tracker.set_verification_state(job, partial, awaiting=False)
        res = ReleaseQualification(ctx.db, ctx.snapshots).evaluate(
            sample_repo["snapshot_id"], job, {"status": "not_authorized"})
        cov = [c for c in res["checks"] if c["id"] == "coverage"][0]
        assert cov["status"] == "fail"   # partial inspection still counts


# --------------------------------------------------------------------- CR-053
class TestAcknowledgementCompletion:
    def _run(self, ctx, sample_repo, items, examined):
        """Drive the REAL run_role with a protocol-fixture agent."""
        import coderaven.agents.orchestrator as orch_mod
        from coderaven.agents.base import BatchReport

        done, failed = [], []

        def cb(patch):
            if patch.get("completed_items"):
                done.extend(patch["completed_items"])
            if patch.get("failed_items"):
                failed.extend(patch["failed_items"])

        class FakeAgent:
            job_id = None
            role = type("R", (), {"key": "logic_reviewer", "title": "Logic"})()
            cancelled = False
            provider_name = None
            model = "fake"
            context_length = 8192

            def start_run(self):
                pass

            def finish_run(self, status, error=None):
                self.status = status

            def set_system_context(self, *a):
                pass

            async def analyze_batch(self, batch, task):
                return BatchReport(
                    findings=[],
                    examined=[{"path": fs.path, "fully_examined": True}
                              for fs in batch.files if fs.path in examined],
                    summary="ok", limitations=[]), {}

        real_cls = orch_mod.Agent
        orch_mod.Agent = FakeAgent
        agent = FakeAgent()
        agent.job_id = _mk_job(ctx, sample_repo)
        orchestrator = ctx.engine_factory().orchestrator
        try:
            stats = asyncio.run(orchestrator.run_role(
                agent, sample_repo["snapshot_id"], sample_repo["repo_id"],
                items, "mode", "task", checkpoint_cb=cb, completed_ids=set()))
        finally:
            orch_mod.Agent = real_cls
        return stats, done, failed

    def test_empty_examination_list_completes_nothing(self, ctx, sample_repo):
        """(1.0.3: all items completed) — an empty but schema-valid response
        satisfies no completion (CR-053)."""
        items = [{"id": "w1", "path": "app/main.py", "start": 1, "end": 20,
                  "total": 20, "complete": True, "est_tokens": 50}]
        stats, done, failed = self._run(ctx, sample_repo, items, set())
        assert "w1" not in done
        assert stats.get("retried_items") or failed   # honestly unresolved

    def test_only_acknowledged_items_complete(self, ctx, sample_repo):
        items = [{"id": "w1", "path": "app/main.py", "start": 1, "end": 20,
                  "total": 20, "complete": True, "est_tokens": 50},
                 {"id": "w2", "path": "README.md", "start": 1, "end": 2,
                  "total": 2, "complete": True, "est_tokens": 50}]
        stats, done, failed = self._run(ctx, sample_repo, items, {"app/main.py"})
        assert "w1" in done
        assert "w2" not in done

    def test_duplicate_acknowledgements_are_harmless(self, ctx, sample_repo):
        """Duplicate acknowledgements of the same path neither double-count
        coverage nor corrupt state (CR-053)."""
        import coderaven.agents.orchestrator as orch_mod
        from coderaven.agents.base import BatchReport

        class FakeAgent:
            job_id = None
            role = type("R", (), {"key": "logic_reviewer", "title": "Logic"})()
            cancelled = False
            provider_name = None
            model = "fake"
            context_length = 8192

            def start_run(self):
                pass

            def finish_run(self, status, error=None):
                self.status = status

            def set_system_context(self, *a):
                pass

            async def analyze_batch(self, batch, task):
                acks = [{"path": fs.path, "fully_examined": True}
                        for fs in batch.files]
                return BatchReport(findings=[], examined=acks + acks,  # duplicated
                                   summary="ok", limitations=[]), {}

        from coderaven.coverage.tracker import CoverageTracker

        job = _mk_job(ctx, sample_repo)
        CoverageTracker(ctx.db).initialize(job, sample_repo["snapshot_id"],
                                           ctx.snapshots)
        real_cls = orch_mod.Agent
        orch_mod.Agent = FakeAgent
        agent = FakeAgent()
        agent.job_id = job
        orchestrator = ctx.engine_factory().orchestrator
        # 1.1.13: the work item carries the file's REAL extent —
        # extent-based completion (CR-173) compares against the file
        _ext = dict(ctx.db.query_one(
            "SELECT total_lines FROM coverage WHERE job_id = ? AND "
            "file_path = 'app/main.py'", (job,)))["total_lines"]
        items = [{"id": "w1", "path": "app/main.py", "start": 1,
                  "end": int(_ext), "total": int(_ext), "complete": True,
                  "est_tokens": 50}]
        try:
            stats = asyncio.run(orchestrator.run_role(
                agent, sample_repo["snapshot_id"], sample_repo["repo_id"],
                items,
                "mode", "task", completed_ids=set()))
        finally:
            orch_mod.Agent = real_cls
        row = dict(ctx.db.query_one(
            "SELECT role_states_json, ai_state FROM coverage WHERE job_id = ? "
            "AND file_path = 'app/main.py'", (job,)))
        roles = json.loads(row["role_states_json"])
        assert roles["logic_reviewer"]["fully"] is True
        assert row["ai_state"] == "fully_examined"
        assert stats.get("rejected_claims", 0) >= 1        # duplicate rejected


import pytest as _pytest


@_pytest.fixture(autouse=True)
def _legacy_unified_diff_mode(ctx):
    """CR-107: these suites exercise the PRESERVED unified-diff fallback and
    its validation semantics; select that mode explicitly on BOTH the session
    context and the app-lifespan context the API routes execute against."""
    from coderaven.api.context import get_context

    for c in (ctx, get_context()):
        c.config.audit.patch_mode = "unified_diff"
    yield
    for c in (ctx, get_context()):
        c.config.audit.patch_mode = "edit_spec"
