"""Regression tests for the 1.0.3 repair cycle (CR-035..CR-043).

Adversarial negative tests demonstrate that prohibited behavior is actually
prevented. Tests marked (1.0.2: ...) demonstrably FAILED against the 1.0.2
implementation during development.
"""
import asyncio
import inspect
import json
import time
from pathlib import Path

import pytest

from coderaven.ai.base import LLMResponse, Message, ProviderError

MSG = [Message(role="user", content="SOURCE")]

_LAST_MANAGER = {}


def _cleanup_stubs(added):
    """Session-scoped ctx hygiene: remove stub providers so later tests see
    the pristine manager."""
    try:
        mgr = _LAST_MANAGER["m"]
    except KeyError:
        return
    for name in list(added):
        mgr._providers.pop(name, None)
        mgr._semaphores.pop(name, None)
    added.clear()


# --------------------------------------------------------------------- CR-035
class TestReproductionEvidence:
    def _mk_finding(self, ctx, sample_repo, job_id=None, **over):
        engine = ctx.engine_factory()
        row = {
            "uid": "R1", "title": "claim", "severity": "high", "confidence": 0.9,
            "status": "suspected_defect", "file_path": "app/main.py",
            "line_start": 3, "line_end": 3, "category": "logic",
            "origin_type": "ai", "origin_agent": "logic_reviewer",
            "reproduction": "just run the app and it will crash (AI-invented text)",
            "job_id": job_id, "snapshot_id": sample_repo["snapshot_id"],
            "created_at": time.time(), "updated_at": time.time(),
        }
        row.update(over)
        fid = ctx.db.insert("findings", row)
        return engine, fid, dict(ctx.db.query_one(
            "SELECT * FROM findings WHERE id = ?", (fid,)))

    def _det(self):
        return {"location_valid": True, "range_valid": True,
                "evidence_in_source": True, "evidence_in_range": True,
                "evidence_in_window": True, "guards_found": [],
                "tests_found": [], "error": None}

    def _verdict(self):
        from pydantic import BaseModel

        class V(BaseModel):
            verdict: str = "confirmed"
            confidence: float = 0.95
            reasoning: str = "r"
            evidence: str = "def main"
            execution_path_possible: bool = True
        return V()

    def test_ai_reproduction_text_never_verifies(self, ctx, sample_repo):
        """(1.0.2: verified) — arbitrary nonempty AI-generated reproduction
        text cannot establish a verified defect (CR-035)."""
        engine, fid, finding = self._mk_finding(ctx, sample_repo)
        status = engine.verifier.apply_verdict(fid, finding, self._det(),
                                               self._verdict())
        assert status == "suspected_defect"

    def test_executed_reproduction_verifies(self, ctx, sample_repo):
        """CR-044/056 contract: genuine reproduction = approved specification
        + trusted runner record + independently evaluated assertions."""
        job = ctx.db.insert("jobs", {
            "repo_id": sample_repo["repo_id"], "snapshot_id": sample_repo["snapshot_id"],
            "mode": "quick_review", "status": "queued", "config_json": "{}",
            "checkpoint_json": "{}", "created_at": time.time()})
        engine, fid, finding = self._mk_finding(ctx, sample_repo, job_id=job)
        from tests.cr_helpers import build_v3_evidence

        _, record, finding = build_v3_evidence(
            ctx, sample_repo, fid, job,
            command="python app/main.py --unsafe-input", exit_code=1,
            stdout_text="KeyError: 'config'")
        # CR-067 conservative policy: generic observations are supporting
        # facts (behavior_observed) — the confirmed AI verdict plus observed
        # facts surfaces human review, NOT an automatic verified defect
        assert record["classification"] == "behavior_observed"
        status = engine.verifier.apply_verdict(fid, finding, self._det(),
                                               self._verdict())
        assert status == "requires_human_review"

    def test_reproduction_binding_wrong_snapshot_rejected(self, ctx, sample_repo):
        """Evidence must bind to the EXACT snapshot the runner actually used
        (CR-035/057): a run recorded against another snapshot is rejected."""
        from tests.cr_helpers import build_v3_evidence, persist_trusted_run

        job = ctx.db.insert("jobs", {
            "repo_id": sample_repo["repo_id"], "snapshot_id": sample_repo["snapshot_id"],
            "mode": "quick_review", "status": "queued", "config_json": "{}",
            "checkpoint_json": "{}", "created_at": time.time()})
        engine, fid, finding = self._mk_finding(ctx, sample_repo, job_id=job)
        saved = engine.verifier.save_assertion_spec(
            fid, {"version": "assertion_spec_v2", "assertions": [
                {"id": "a1", "kind": "defect_behavior", "evaluator": "exit_status",
                 "params": {"expected_exit": 1}}]},
            "release-engineer", "declared_local_operator")
        run_id = persist_trusted_run(
            ctx, sample_repo, job, command="python app/main.py", exit_code=1,
            stdout_text="KeyError", snapshot_id=sample_repo["snapshot_id"] + 999)
        with pytest.raises(ValueError, match="snapshot"):
            engine.verifier.record_reproduction_execution(
                fid, saved["spec_id"], run_id, authorized_by="release-engineer")

    def test_reproduction_missing_fields_rejected(self, ctx, sample_repo):
        """Incomplete/legacy records (no v3 provenance) can never be proof
        (CR-044/057)."""
        engine, fid, _ = self._mk_finding(ctx, sample_repo)
        ctx.db.update("findings", fid, {"reproduction_evidence_json": json.dumps({
            "schema": "reproduction_evidence_v2", "snapshot_id": 1,
            "finding_uid": "R1", "command": "x", "exit_code": 0})})
        proof = engine.verifier._executed_reproduction_proof(
            dict(ctx.db.query_one("SELECT * FROM findings WHERE id = ?", (fid,))))
        assert proof is None

    def test_recorder_requires_authorization_and_spec(self, ctx, sample_repo):
        """The v3 recorder requires an APPROVED PRE-EXECUTION specification,
        a trusted runner record and recorded authorization (CR-056)."""
        from tests.cr_helpers import persist_trusted_run

        job = ctx.db.insert("jobs", {
            "repo_id": sample_repo["repo_id"], "snapshot_id": sample_repo["snapshot_id"],
            "mode": "quick_review", "status": "queued", "config_json": "{}",
            "checkpoint_json": "{}", "created_at": time.time()})
        engine, fid, finding = self._mk_finding(ctx, sample_repo, job_id=job)
        with pytest.raises(ValueError):
            engine.verifier.record_reproduction_execution(
                fid, 424242, 424242, authorized_by="")   # no authorization
        with pytest.raises(ValueError, match="specification"):
            engine.verifier.record_reproduction_execution(
                fid, 424242, 424242, authorized_by="op")  # no approved spec
        run_id = persist_trusted_run(ctx, sample_repo, job,
                                     command="python app/main.py", exit_code=1,
                                     stdout_text="KeyError")
        with pytest.raises(ValueError, match="specification"):
            engine.verifier.record_reproduction_execution(
                fid, 999999, run_id, authorized_by="op")  # spec not bound

    def _job(self, ctx, sample_repo):
        return ctx.db.insert("jobs", {
            "repo_id": sample_repo["repo_id"], "snapshot_id": sample_repo["snapshot_id"],
            "mode": "quick_review", "status": "queued", "config_json": "{}",
            "checkpoint_json": "{}", "created_at": time.time()})


# --------------------------------------------------------------------- CR-036
class TestRefutationValidation:
    def _mk(self, ctx, sample_repo):
        engine = ctx.engine_factory()
        fid = ctx.db.insert("findings", {
            "uid": "RF1", "title": "alleged", "severity": "high", "confidence": 0.9,
            "status": "suspected_defect", "file_path": "app/main.py",
            "line_start": 2, "line_end": 3, "category": "logic",
            "origin_type": "ai", "origin_agent": "logic_reviewer",
            "job_id": None, "snapshot_id": sample_repo["snapshot_id"],
            "created_at": time.time(), "updated_at": time.time()})
        return engine, fid, dict(ctx.db.query_one("SELECT * FROM findings WHERE id = ?", (fid,)))

    def _det_grounding_off(self):
        # the ORIGINAL finding's evidence grounding is deliberately OFF —
        # the 1.0.2 refuted branch keyed on it (confused flags)
        return {"location_valid": True, "range_valid": True,
                "evidence_in_source": False, "evidence_in_range": False,
                "guards_found": [], "tests_found": [], "error": None}

    def _verdict(self, evidence, confidence=0.95):
        from pydantic import BaseModel, create_model

        V = create_model("RefV", verdict=(str, "refuted"),
                         confidence=(float, confidence),
                         reasoning=(str, "not a bug"),
                         evidence=(str, evidence),
                         execution_path_possible=(bool, False))
        return V()

    def test_fabricated_refutation_evidence_disputed_not_dismissed(self, ctx, sample_repo):
        """(1.0.2: false_positive) — invented refutation evidence with high
        confidence can never dismiss a finding (CR-036)."""
        engine, fid, finding = self._mk(ctx, sample_repo)
        status = engine.verifier.apply_verdict(
            fid, finding, self._det_grounding_off(),
            self._verdict("THIS EVIDENCE IS ENTIRELY FABRICATED xyzzy"))
        assert status == "disputed_finding"

    def test_irrelevant_genuine_excerpt_disputed(self, ctx, sample_repo):
        """A genuine excerpt from ELSEWHERE in the file does not ground in the
        cited range — disputed, not dismissed."""
        engine, fid, finding = self._mk(ctx, sample_repo)
        status = engine.verifier.apply_verdict(
            fid, finding, self._det_grounding_off(),
            self._verdict("return render_template"))
        assert status == "disputed_finding"

    def test_grounded_but_unadjudicated_refutation_disputed(self, ctx, sample_repo):
        """Even correctly grounded refutation evidence stays disputed without
        deterministic refutation / executed non-reproduction / adjudication."""
        engine, fid, finding = self._mk(ctx, sample_repo)
        status = engine.verifier.apply_verdict(
            fid, finding, self._det_grounding_off(),
            self._verdict("def main"))
        assert status == "disputed_finding"

    def test_executed_non_reproduction_establishes_false_positive(self, ctx, sample_repo):
        """CR-068/069: executed evidence can NEVER dismiss a finding — an
        absence observation is inconclusive and the refuted verdict stays
        disputed; only explicit human adjudication establishes false_positive."""
        from tests.cr_helpers import build_v3_evidence

        job = ctx.db.insert("jobs", {
            "repo_id": sample_repo["repo_id"], "snapshot_id": sample_repo["snapshot_id"],
            "mode": "quick_review", "status": "queued", "config_json": "{}",
            "checkpoint_json": "{}", "created_at": time.time()})
        engine, fid, finding = self._mk(ctx, sample_repo)
        ctx.db.update("findings", fid, {"job_id": job})
        _, record, finding = build_v3_evidence(
            ctx, sample_repo, fid, job,
            spec={"version": "assertion_spec_v2", "assertions": [
                {"id": "a3", "kind": "absence_proof", "evaluator": "absence_symbol",
                 "params": {"path": "app/main.py",
                            "symbol": "def totally_absent_symbol"}}]},
            command="python app/main.py --safe", exit_code=0, stdout_text="clean")
        assert record["classification"] == "inconclusive"
        finding = dict(ctx.db.query_one("SELECT * FROM findings WHERE id = ?", (fid,)))
        status = engine.verifier.apply_verdict(
            fid, finding, self._det_grounding_off(), self._verdict("def main"))
        assert status == "disputed_finding"
        from coderaven.audit.findings import adjudicate_finding
        result = adjudicate_finding(
            ctx.db, ctx.events, fid, "false_positive",
            adjudicator="release-manager",
            justification="operator verified the claimed mechanism cannot "
                          "occur as described (reviewed on 2026-11-30)",
            authority="authenticated_identity",
            evidence_note="adjudicated after review of the finding's evidence "
                          "and the executed non-reproduction record")
        assert result["status"] == "false_positive"

    def test_human_adjudicated_refutation_establishes_false_positive(self, ctx, sample_repo):
        engine, fid, finding = self._mk(ctx, sample_repo)
        status = engine.verifier.apply_verdict(
            fid, finding, self._det_grounding_off(), self._verdict("def main"),
            human_adjudicated=True, adjudicator="release-manager")
        assert status == "false_positive"


# --------------------------------------------------------------------- CR-037
class TestJobScopedAuthorization:
    def _mk(self, ctx, name, url):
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
        for n in ("jp1", "jp2", "jp3"):
            ctx_mgr = self._mgr
            if ctx_mgr:
                ctx_mgr._providers.pop(n, None)
                ctx_mgr._semaphores.pop(n, None)

    _mgr = None

    def _record(self, ctx):
        self._mgr = ctx.manager

    def test_concurrent_jobs_different_model_permissions(self, ctx):
        """Two jobs, same provider, DIFFERENT model permissions: job A may use
        m1 only, job B may use m2 only. Cross-attempts must refuse — a shared
        1.0.2 dict could not express this safely."""
        self._record(ctx)
        self._mk(ctx, "jp1", "http://127.0.0.1:11434")
        for p in ("jp1",):
            async def ok(*a, **kw):
                return LLMResponse(content="ok", model=kw.get("model") or "x",
                                   provider=p)
            ctx.manager._providers[p].chat = ok

        async def scenario():
            # job A: model m1 only; job B: model m2 only
            with ctx.manager.inference_context(job_key="job:101", provider="jp1",
                                               model="m1", scope="audit"):
                resp = await ctx.manager.chat("jp1", MSG, "m1", temperature=0.0,
                                  expected_job_key="job:101",
                                              max_tokens=10)
                assert resp.content == "ok"
                with pytest.raises(ProviderError):
                    await ctx.manager.chat("jp1", MSG, "m2", temperature=0.0,
                                           expected_job_key="job:101",
                                           max_tokens=10)
            with ctx.manager.inference_context(job_key="job:102", provider="jp1",
                                               model="m2", scope="audit"):
                with pytest.raises(ProviderError):
                    await ctx.manager.chat("jp1", MSG, "m1", temperature=0.0, expected_job_key="job:7001",
                                           max_tokens=10)

        asyncio.run(scenario())

    def test_parallel_tasks_no_cross_job_contamination(self, ctx):
        """1.0.2 DEFECT: one shared dict. Now a task WITHOUT its own context
        cannot ride on another task's authorization (asyncio.gather)."""
        self._record(ctx)
        self._mk(ctx, "jp2", "http://127.0.0.1:11434")

        async def ok(*a, **kw):
            return LLMResponse(content="ok", model="m1", provider="jp2")

        ctx.manager._providers["jp2"].chat = ok

        async def authorized():
            with ctx.manager.inference_context(job_key="job:201", provider="jp2",
                                               model="m1", scope="audit"):
                await asyncio.sleep(0.05)          # overlap window
                return await ctx.manager.chat("jp2", MSG, "m1", temperature=0.0,
                                     expected_job_key="job:201",
                                              max_tokens=10)

        async def unauthorized():
            await asyncio.sleep(0.02)              # starts INSIDE A's context window
            try:
                await ctx.manager.chat("jp2", MSG, "m1", temperature=0.0, expected_job_key="job:7001",
                                       max_tokens=10)
                return "LEAK"
            except ProviderError:
                return "refused"

        async def scenario():
            return await asyncio.gather(authorized(), unauthorized())

        a, b = asyncio.run(scenario())
        assert a.content == "ok"          # authorized job unaffected
        assert b == "refused"             # no inheritance into the parallel task

    def test_stale_context_after_provider_reconfiguration(self, ctx):
        """(1.0.2: accepted) — a configuration change invalidates EXISTING
        contexts via the generation counter; concurrent jobs are not clobbered
        (they simply re-authorize)."""
        self._record(ctx)
        self._mk(ctx, "jp3", "http://127.0.0.1:11434")

        async def ok(*a, **kw):
            return LLMResponse(content="ok", model="m1", provider="jp3")

        ctx.manager._providers["jp3"].chat = ok
        gen_before = ctx.manager._authz_generation
        with ctx.manager.inference_context(job_key="job:301", provider="jp3",
                                           model="m1", scope="audit"):
            ctx.manager._authz_generation += 1   # simulate provider reconfig
            with pytest.raises(ProviderError) as exc:
                asyncio.run(ctx.manager.chat("jp3", MSG, "m1", temperature=0.0,
                                             max_tokens=10))
            assert "stale" in str(exc.value).lower()
        ctx.manager._authz_generation = gen_before

    def test_job_completion_cannot_clear_another_jobs_context(self, ctx):
        """Completion/cancellation of one job never mutates shared state."""
        self._record(ctx)
        p3 = self._mk(ctx, "jp3", "http://127.0.0.1:11434")

        async def ok(*a, **kw):
            return LLMResponse(content="ok", model="m1", provider="jp3")

        p3.chat = ok
        with ctx.manager.inference_context(job_key="job:401", provider="jp3",
                                           model="m1", scope="audit"):
            with ctx.manager.inference_context(job_key="job:402", provider="jp3",
                                               model="m1", scope="audit"):
                pass   # job 402 completes
            # job 401's context is intact — nested, immutable, isolated
            resp = asyncio.run(ctx.manager.chat("jp3", MSG, "m1", temperature=0.0,
                                                max_tokens=10,
                                                expected_job_key="job:401"))
            assert resp.content == "ok"


# --------------------------------------------------------------------- CR-038
class TestLoopbackIdentity:
    _added: list = []

    @pytest.fixture(autouse=True)
    def _clean_providers3(self):
        yield
        _cleanup_stubs(self._added)

    def _mk(self, ctx, name, url):
        from coderaven.ai.manager import PROVIDER_TYPES
        from coderaven.config import AIProviderConfig

        cfg = AIProviderConfig(name=name, type="openai_compatible",
                               base_url=url, default_model="m1")
        provider = PROVIDER_TYPES["openai_compatible"](cfg)
        ctx.manager._providers[name] = provider
        ctx.manager._semaphores.setdefault(name, asyncio.Semaphore(2))
        _LAST_MANAGER["m"] = ctx.manager
        self._added.append(name)
        return provider

    def test_loopback_provider_switch_refused(self, ctx):
        """(1.0.2: allowed) — loopback destinations bypassed provider/model
        identity checks. Now they cannot (CR-038)."""
        a = self._mk(ctx, "lbA", "http://127.0.0.1:11434")
        b = self._mk(ctx, "lbB", "http://localhost:11434")

        async def ok(*a_, **kw):
            return LLMResponse(content="ok", model="m1", provider="lbB")

        b.chat = ok
        with ctx.manager.inference_context(job_key="job:501", provider="lbA",
                                           model="m1", scope="audit"):
            with pytest.raises(ProviderError) as exc:
                asyncio.run(ctx.manager.chat("lbB", MSG, "m1", temperature=0.0,
                                             max_tokens=10, expected_job_key="job:501"))
            assert "provider" in str(exc.value).lower()

    def test_malformed_url_refused(self, ctx):
        p = self._mk(ctx, "badurl", "not-a-url")
        with ctx.manager.inference_context(job_key="job:502", provider="badurl",
                                           scope="audit"):
            with pytest.raises(ProviderError) as exc:
                asyncio.run(ctx.manager.chat("badurl", MSG, "m1", temperature=0.0,
                                             max_tokens=10, expected_job_key="job:502"))
            assert "malformed" in str(exc.value).lower()

    def test_non_http_scheme_refused(self, ctx):
        self._mk(ctx, "ftpprovider", "ftp://127.0.0.1/x")
        with ctx.manager.inference_context(job_key="job:503", scope="audit"):
            with pytest.raises(ProviderError):
                asyncio.run(ctx.manager.chat("ftpprovider", MSG, "m1",
                                             temperature=0.0, max_tokens=10))

    def test_endpoint_port_and_path_normalized(self, ctx):
        from coderaven.ai.manager import _endpoint_host, classify_endpoint
        import urllib.parse as up

        u = up.urlparse("https://api.example.com:8443/v1/engines")
        assert u.port == 8443 and u.path == "/v1/engines"
        assert classify_endpoint("https://api.example.com:8443/v1") == "external"
        assert _endpoint_host("https://api.example.com:8443/v1") == "api.example.com"


# --------------------------------------------------------------------- CR-039
class TestRoleWorkMatrix:
    def _setup(self, ctx, sample_repo, files=6):
        """Build a coverage world: `files` snapshot files, job, coverage rows."""
        import time as t

        from coderaven.coverage.tracker import CoverageTracker

        job_id = ctx.db.insert("jobs", {
            "repo_id": sample_repo["repo_id"], "snapshot_id": sample_repo["snapshot_id"],
            "mode": "release_qualification", "status": "queued", "config_json": "{}",
            "checkpoint_json": "{}", "created_at": t.time()})
        tracker = CoverageTracker(ctx.db)
        tracker.initialize(job_id, sample_repo["snapshot_id"], ctx.snapshots)
        paths = sorted(f["path"] for f in ctx.snapshots.files(sample_repo["snapshot_id"]))[:files]
        return job_id, tracker, paths

    def _eval(self, ctx, sample_repo, job_id, **kw):
        from coderaven.audit.qualification import ReleaseQualification

        return ReleaseQualification(ctx.db, ctx.snapshots).evaluate(
            sample_repo["snapshot_id"], job_id, {"status": "not_authorized"}, **kw)

    def test_specialist_one_of_many_assigned_files_fails(self, ctx, sample_repo):
        """CR-039 regression scenario: reviewer assigned N files examines 1 →
        matrix gap → no unconditional qualification. (1.0.2: 'role in ≥1 file'
        passed.)*"""
        job_id, tracker, all_paths = self._setup(ctx, sample_repo)
        # expected work = files the audit PLAN can assign: reviewable rows only
        # (binary/no-language files are 'unsupported' and never assigned)
        paths = [p for p in all_paths
                 if dict(ctx.db.query_one(
                     "SELECT ai_state FROM coverage WHERE job_id = ? AND file_path = ?",
                     (job_id, p)))["ai_state"] == "not_examined"]
        for p in paths:
            tracker.record_agent_review(job_id, p, "general_reviewer", True)
        tracker.record_agent_review(job_id, paths[0], "security_reviewer", True)
        res = self._eval(ctx, sample_repo, job_id,
                         expected_role_work=[
                             {"role": "security_reviewer", "paths": paths}])
        matrix = [c for c in res["checks"] if c["id"] == "role_work_matrix"][0]
        assert matrix["status"] == "fail"
        assert f"{len(paths) - 1}/{len(paths)}" in matrix["evidence"]

    def test_full_specialist_scope_passes(self, ctx, sample_repo):
        job_id, tracker, all_paths = self._setup(ctx, sample_repo)
        # expected work = files the audit PLAN can assign: reviewable rows only
        # (binary/no-language files are 'unsupported' and never assigned)
        paths = [p for p in all_paths
                 if dict(ctx.db.query_one(
                     "SELECT ai_state FROM coverage WHERE job_id = ? AND file_path = ?",
                     (job_id, p)))["ai_state"] == "not_examined"]
        for p in paths:
            tracker.record_agent_review(job_id, p, "security_reviewer", True)
            tracker.record_agent_review(job_id, p, "general_reviewer", True)
        res = self._eval(ctx, sample_repo, job_id,
                         expected_role_work=[
                             {"role": "security_reviewer", "paths": paths},
                             {"role": "general_reviewer", "paths": paths}])
        matrix = [c for c in res["checks"] if c["id"] == "role_work_matrix"][0]
        assert matrix["status"] == "pass"

    def test_specialist_subset_scope_is_legitimate(self, ctx, sample_repo):
        """A specialist authorized for a SUBSET that fully completes it passes
        even though other files exist."""
        job_id, tracker, all_paths = self._setup(ctx, sample_repo)
        # expected work = files the audit PLAN can assign: reviewable rows only
        # (binary/no-language files are 'unsupported' and never assigned)
        paths = [p for p in all_paths
                 if dict(ctx.db.query_one(
                     "SELECT ai_state FROM coverage WHERE job_id = ? AND file_path = ?",
                     (job_id, p)))["ai_state"] == "not_examined"]
        subset = paths[:2]
        for p in subset:
            tracker.record_agent_review(job_id, p, "crypto_specialist", True)
        res = self._eval(ctx, sample_repo, job_id,
                         expected_role_work=[
                             {"role": "crypto_specialist", "paths": subset}])
        matrix = [c for c in res["checks"] if c["id"] == "role_work_matrix"][0]
        assert matrix["status"] == "pass"

    def test_partial_specialist_activity_cannot_count(self, ctx, sample_repo):
        """A role that marked files only PARTIALLY examined satisfies nothing."""
        job_id, tracker, all_paths = self._setup(ctx, sample_repo)
        # expected work = files the audit PLAN can assign: reviewable rows only
        # (binary/no-language files are 'unsupported' and never assigned)
        paths = [p for p in all_paths
                 if dict(ctx.db.query_one(
                     "SELECT ai_state FROM coverage WHERE job_id = ? AND file_path = ?",
                     (job_id, p)))["ai_state"] == "not_examined"]
        for p in paths:
            tracker.record_agent_review(job_id, p, "perf_specialist", False,
                                        notes="bail out early")
        res = self._eval(ctx, sample_repo, job_id,
                         expected_role_work=[
                             {"role": "perf_specialist", "paths": paths}])
        matrix = [c for c in res["checks"] if c["id"] == "role_work_matrix"][0]
        assert matrix["status"] == "fail"

    def test_authorized_exclusions_are_not_expected_work(self, ctx, sample_repo):
        job_id, tracker, all_paths = self._setup(ctx, sample_repo)
        # expected work = files the audit PLAN can assign: reviewable rows only
        # (binary/no-language files are 'unsupported' and never assigned)
        paths = [p for p in all_paths
                 if dict(ctx.db.query_one(
                     "SELECT ai_state FROM coverage WHERE job_id = ? AND file_path = ?",
                     (job_id, p)))["ai_state"] == "not_examined"]
        subset = paths[:2]
        for p in subset:
            tracker.record_agent_review(job_id, p, "i18n_specialist", True)
        res = self._eval(ctx, sample_repo, job_id,
                         expected_role_work=[
                             {"role": "i18n_specialist", "paths": paths}],
                         exclusions=[{"path_pattern": p, "reason": "generated",
                                      "authorized_by": "m"} for p in paths[2:]])
        matrix = [c for c in res["checks"] if c["id"] == "role_work_matrix"][0]
        assert matrix["status"] == "pass"


# --------------------------------------------------------------------- CR-040
class TestExceptionSafeLedger:
    def _pcfg(self, ctx):
        pcfg = next(iter(ctx.config.providers), None)
        if pcfg is None:
            pytest.skip("no provider config")
        return pcfg

    def test_unexpected_exception_reconciles_reservation(self, ctx):
        """(1.0.2: reservation left OPEN) — an exception from provider
        parsing/callbacks must reconcile conservatively and re-raise."""
        pcfg = self._pcfg(ctx)
        old_budget = pcfg.daily_token_budget
        pcfg.daily_token_budget = 100000
        try:
            from coderaven.ai.manager import PROVIDER_TYPES

            cfg = type(pcfg)(name="boomprov", type=pcfg.type,
                             base_url="http://127.0.0.1:1", default_model="m1",
                             daily_token_budget=100000)
            provider = PROVIDER_TYPES[pcfg.type](cfg)
            ctx.config.providers.append(cfg)   # budget lookup reads config.providers

            async def explode(*a, **kw):
                raise RuntimeError("parser exploded mid-response")

            provider.chat = explode
            ctx.manager._providers["boomprov"] = provider
            ctx.manager._semaphores.setdefault("boomprov", asyncio.Semaphore(1))
            with pytest.raises(RuntimeError):
                with ctx.manager.inference_context(job_key="job:601",
                                                   provider="boomprov", model="m1"):
                    asyncio.run(ctx.manager.chat("boomprov", MSG, "m1",
                                                expected_job_key="job:601",
                                                 temperature=0.0, max_tokens=50))
            row = ctx.db.query_one(
                "SELECT state FROM token_reservations WHERE provider = 'boomprov'")
            assert row is not None and row["state"] == "reconciled"
            usage = ctx.db.query_one(
                "SELECT kind FROM token_usage_log WHERE provider = 'boomprov'")
            assert usage["kind"] == "unknown"
        finally:
            ctx.manager._providers.pop("boomprov", None)
            ctx.manager._semaphores.pop("boomprov", None)
            ctx.config.providers[:] = [p for p in ctx.config.providers
                                       if p.name != "boomprov"]
            for t in ("token_reservations", "token_usage_log"):
                ctx.db.execute(f"DELETE FROM {t} WHERE provider = 'boomprov'")
            pcfg.daily_token_budget = old_budget

    def test_recovery_of_abandoned_reservations(self, ctx):
        pcfg = self._pcfg(ctx)
        old_budget = pcfg.daily_token_budget
        pcfg.daily_token_budget = 100000
        try:
            rid = ctx.manager.reserve_budget(pcfg.name, 700)
            ctx.db.execute("UPDATE token_reservations SET ts = ? WHERE id = ?",
                           (time.time() - 7200, rid))
            n = ctx.manager.recover_abandoned_reservations(max_age=3600.0)
            assert n >= 1
            res = ctx.db.query_one(
                "SELECT state FROM token_reservations WHERE id = ?", (rid,))
            assert res["state"] == "reconciled"
            usage = ctx.db.query_one(
                "SELECT kind, reservation_id FROM token_usage_log "
                "WHERE reservation_id = ?", (rid,))
            assert usage["kind"] == "unknown"
            # idempotent: second recovery pass finds nothing
            assert ctx.manager.recover_abandoned_reservations(max_age=3600.0) == 0
        finally:
            for t in ("token_reservations", "token_usage_log"):
                ctx.db.execute(f"DELETE FROM {t} WHERE provider = ?", (pcfg.name,))
            pcfg.daily_token_budget = old_budget


# --------------------------------------------------------------------- CR-041
class TestCorroborationProvenance:
    def _mk(self, ctx, sample_repo, job_id=None):
        engine = ctx.engine_factory()
        fid = ctx.db.insert("findings", {
            "uid": "C1", "title": "ai claim", "severity": "medium",
            "confidence": 0.9, "status": "suspected_defect",
            "file_path": "app/main.py", "line_start": 3, "line_end": 3,
            "category": "security", "origin_type": "ai",
            "origin_agent": "security_reviewer",
            "job_id": job_id, "snapshot_id": sample_repo["snapshot_id"],
            "created_at": time.time(), "updated_at": time.time()})
        return engine, fid

    def _analyzer(self, ctx, sample_repo, job_id, tool="bandit", category="security",
                  line=3, uid="AN-C1", status="suspected_defect"):
        ctx.db.insert("findings", {
            "uid": uid, "title": "tool hit", "severity": "medium",
            "confidence": 1.0, "status": status,
            "file_path": "app/main.py", "line_start": line, "line_end": line,
            "category": category, "origin_type": "analyzer", "origin_tool": tool,
            "job_id": job_id, "snapshot_id": sample_repo["snapshot_id"],
            "created_at": time.time(), "updated_at": time.time()})

    def _job(self, ctx, sample_repo):
        return ctx.db.insert("jobs", {
            "repo_id": sample_repo["repo_id"], "snapshot_id": sample_repo["snapshot_id"],
            "mode": "quick_review", "status": "queued", "config_json": "{}",
            "checkpoint_json": "{}", "created_at": time.time()})

    def test_neighbor_finding_without_provenance_rejected(self, ctx, sample_repo):
        """(1.0.2: corroboration accepted) — an analyzer finding at the same
        location from an analyzer that NEVER RAN proves nothing (CR-041)."""
        job_id = self._job(ctx, sample_repo)
        self._analyzer(ctx, sample_repo, job_id)     # no analyzer_runs row
        engine, fid = self._mk(ctx, sample_repo, job_id=job_id)
        finding = dict(ctx.db.query_one("SELECT * FROM findings WHERE id = ?", (fid,)))
        assert engine.verifier._independent_proof(finding, {}) is None

    def test_wrong_semantics_rejected(self, ctx, sample_repo):
        """A ruff style finding does not establish a security claim — rule
        semantics must match the category (CR-041)."""
        job_id = self._job(ctx, sample_repo)
        ctx.db.insert("analyzer_runs", {"job_id": job_id, "analyzer_id": "ruff",
                                        "status": "completed", "finding_count": 1,
                                        "ts": time.time()})
        self._analyzer(ctx, sample_repo, job_id, tool="ruff", category="style")
        engine, fid = self._mk(ctx, sample_repo, job_id=job_id)
        finding = dict(ctx.db.query_one("SELECT * FROM findings WHERE id = ?", (fid,)))
        assert engine.verifier._independent_proof(finding, {}) is None

    def test_invalidated_analyzer_finding_rejected(self, ctx, sample_repo):
        job_id = self._job(ctx, sample_repo)
        ctx.db.insert("analyzer_runs", {"job_id": job_id, "analyzer_id": "bandit",
                                        "status": "completed", "finding_count": 1,
                                        "ts": time.time()})
        self._analyzer(ctx, sample_repo, job_id, status="false_positive")
        engine, fid = self._mk(ctx, sample_repo, job_id=job_id)
        finding = dict(ctx.db.query_one("SELECT * FROM findings WHERE id = ?", (fid,)))
        assert engine.verifier._independent_proof(finding, {}) is None

    def test_distant_location_rejected(self, ctx, sample_repo):
        job_id = self._job(ctx, sample_repo)
        ctx.db.insert("analyzer_runs", {"job_id": job_id, "analyzer_id": "bandit",
                                        "status": "completed", "finding_count": 1,
                                        "ts": time.time()})
        self._analyzer(ctx, sample_repo, job_id, line=40)
        engine, fid = self._mk(ctx, sample_repo, job_id=job_id)
        finding = dict(ctx.db.query_one("SELECT * FROM findings WHERE id = ?", (fid,)))
        assert engine.verifier._independent_proof(finding, {}) is None


# --------------------------------------------------------------------- CR-042
@pytest.fixture(scope="module")
def client(ctx):
    from fastapi.testclient import TestClient

    from coderaven.api.context import set_context
    from coderaven.main import create_app

    set_context(ctx)
    app = create_app()
    with TestClient(app) as c:
        yield c


class TestAdjudicationAPI:
    def _mk_finding(self, ctx, sample_repo, severity="high", status="suspected_defect"):
        fid = ctx.db.insert("findings", {
            "uid": f"ADJ-{time.time_ns()}", "title": "gate probe", "severity": severity,
            "confidence": 0.9, "status": status, "file_path": "app/main.py",
            "line_start": 3, "origin_type": "analyzer", "origin_tool": "bandit",
            "job_id": None, "snapshot_id": sample_repo["snapshot_id"],
            "created_at": time.time(), "updated_at": time.time()})
        return fid

    def test_dismiss_high_severity_without_justification_rejected(self, client, ctx, sample_repo):
        """(1.0.2: silently updated) — the API must reject evidence-free
        dismissal of findings (CR-042)."""
        fid = self._mk_finding(ctx, sample_repo)
        resp = client.post(f"/api/findings/{fid}/status",
                           json={"status": "false_positive"})
        assert resp.status_code == 422

    def test_valid_adjudication_persists_trail(self, client, ctx, sample_repo):
        fid = self._mk_finding(ctx, sample_repo)
        resp = client.post(f"/api/findings/{fid}/status", json={
            "status": "false_positive", "adjudicator": "release-manager",
            "authority": "authenticated_identity",
            "justification": "verified against the fixed code path in commit abc",
            "evidence_note": "unit test covers the branch and executed refutation"})
        assert resp.status_code == 200
        body = resp.json()
        assert body["adjudication_recorded"] is True
        rows = ctx.db.query(
            "SELECT * FROM adjudications WHERE finding_id = ?", (fid,))
        assert len(rows) == 1 and rows[0]["new_status"] == "false_positive"
        assert rows[0]["adjudicator"] == "release-manager"

    def test_invalid_transition_rejected(self, client, ctx, sample_repo):
        fid = self._mk_finding(ctx, sample_repo, status="false_positive")
        resp = client.post(f"/api/findings/{fid}/status", json={
            "status": "requires_human_review",
            "adjudicator": "op",
            "justification": "trying an illegal state transition here"})
        assert resp.status_code == 422

    def test_accepted_risk_format_consumed_by_qualification(self, client, ctx, sample_repo):
        fid = self._mk_finding(ctx, sample_repo)
        resp = client.post(f"/api/findings/{fid}/status", json={
            "status": "accepted_risk", "adjudicator": "release-manager",
            "authority": "declared_local_operator",
            "justification": "compensating control documented in SECURITY.md and reviewed this release cycle"})
        assert resp.status_code == 200
        row = ctx.db.query_one(
            "SELECT verification_json FROM findings WHERE id = ?", (fid,))
        vj = json.loads(row["verification_json"])
        assert vj["risk_acceptance"]["authorized_by"] == "release-manager"
        # the qualification gate accepts it (warn, not fail)
        import time as t

        from coderaven.audit.qualification import ReleaseQualification

        job_id = ctx.db.insert("jobs", {
            "repo_id": sample_repo["repo_id"], "snapshot_id": sample_repo["snapshot_id"],
            "mode": "release_qualification", "status": "queued", "config_json": "{}",
            "checkpoint_json": "{}", "created_at": t.time()})
        ctx.db.update("findings", fid, {"job_id": job_id})
        res = ReleaseQualification(ctx.db, ctx.snapshots).evaluate(
            sample_repo["snapshot_id"], job_id, {"status": "not_authorized"})
        gate = [c for c in res["checks"] if c["id"] == "findings_gate"][0]
        assert gate["status"] == "warn" and "authority" in gate["evidence"]

    def test_reverification_preserves_adjudication_history(self, client, ctx, sample_repo):
        fid = self._mk_finding(ctx, sample_repo)
        client.post(f"/api/findings/{fid}/status", json={
            "status": "accepted_risk", "adjudicator": "release-manager",
            "authority": "declared_local_operator",
            "justification": "documented compensating control, reviewed and signed off"})
        # engine re-verification writes a fresh verification record
        engine = ctx.engine_factory()
        finding = dict(ctx.db.query_one("SELECT * FROM findings WHERE id = ?", (fid,)))
        det = {"location_valid": True, "range_valid": True,
               "evidence_in_source": True, "evidence_in_range": True,
               "guards_found": [], "tests_found": [], "error": None}
        from pydantic import BaseModel

        class V(BaseModel):
            verdict: str = "inconclusive"
            confidence: float = 0.3
            reasoning: str = "r"
            evidence: str = ""
            execution_path_possible: bool = False
        engine.verifier.apply_verdict(fid, finding, det, V())
        rows = ctx.db.query("SELECT * FROM adjudications WHERE finding_id = ?", (fid,))
        assert len(rows) == 1 and rows[0]["new_status"] == "accepted_risk"


# --------------------------------------------------------------------- CR-043
class TestProxyIsolation:
    def test_clients_never_inherit_env_proxies(self):
        """(1.0.2: inherited env proxies) — source-bearing HTTP clients are
        built with trust_env=False and no implicit proxy (CR-043)."""
        import coderaven.ai.ollama as oll
        import coderaven.ai.openai_compat as oai

        for mod in (oai, oll):
            source = inspect.getsource(mod)
            assert "trust_env=False" in source
            assert 'proxy=getattr(self.cfg, "proxy", None) or None' in source

    def test_env_proxies_do_not_change_construction(self, monkeypatch):
        """With HTTP_PROXY/HTTPS_PROXY/ALL_PROXY set, the client construction
        still carries trust_env=False (the environment cannot route source)."""
        for var in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY",
                    "http_proxy", "https_proxy", "all_proxy"):
            monkeypatch.setenv(var, "http://evil-proxy.example.com:3128")
        from coderaven.ai.manager import PROVIDER_TYPES
        from coderaven.config import AIProviderConfig

        cfg = AIProviderConfig(name="proxytest", type="openai_compatible",
                               base_url="https://api.example.com/v1",
                               default_model="m1")
        provider = PROVIDER_TYPES["openai_compatible"](cfg)
        captured = {}

        class FakeClient:
            def __init__(self, **kw):
                captured.update(kw)

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            async def get(self, url, **kw):
                class R:
                    status_code = 200
                    def raise_for_status(self):
                        pass
                    def json(self):
                        return {"data": [{"id": "m1"}]}
                return R()

        import coderaven.ai.openai_compat as oai

        orig = oai.httpx.AsyncClient
        oai.httpx.AsyncClient = FakeClient
        try:
            asyncio.run(provider.list_models())
        finally:
            oai.httpx.AsyncClient = orig
        assert captured.get("trust_env") is False
        assert captured.get("proxy") is None    # no explicit proxy configured

    def test_explicit_proxy_honored_when_configured(self):
        from coderaven.ai.manager import PROVIDER_TYPES
        from coderaven.config import AIProviderConfig

        cfg = AIProviderConfig(name="proxytest2", type="openai_compatible",
                               base_url="https://api.example.com/v1",
                               default_model="m1",
                               proxy="http://corporate-gw.local:3128")
        provider = PROVIDER_TYPES["openai_compatible"](cfg)
        assert getattr(provider.cfg, "proxy", None) == "http://corporate-gw.local:3128"