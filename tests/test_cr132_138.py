"""CR-132…CR-138 — final experimental integrity repairs.

CR-132: the COMPLETE normalized effective configuration participates in
within-group and between-group equivalence (every supported switch, with
its production default substituted when absent; new override keys join
automatically).
CR-133: capability activation evidence must ESTABLISH the experimental
difference (capability-specific contracts against observed execution
records, bound to the trial's jobs) — a nonempty dictionary never suffices.
CR-134: behavioral repair requires an EXECUTED before/after behavioral
oracle through the production sandbox; text disappearance never counts.
CR-135: the patch evaluator exercises the PRODUCTION RepairEngine workflow
(proposal validation → authorized application → disposable working copy);
no alternative patch engine exists.
CR-136: specialized trials carry their complete measurement-contract
metadata (manifest identity, experiment type, execution tier from trusted
records, binding, completion).
CR-137: honest execution-tier vocabulary; unknown tiers never qualify or
compare definitively.
CR-138: containment observations bind to THIS benchmark run's execution
records only; historical contamination is impossible.
"""
import json
import time
from pathlib import Path

import pytest


# ---------------------------------------------------------------- helpers
def _rec(run_id, recall=0.5, *, corpus="c" * 64, complete=True,
         temperature=0.2, overrides=None, activation=None,
         execution_tier="fixture", provenance_job=None):
    """Arm-honest detection record: the baseline arm records ZERO
    schema-bearing requests, the modified arm records actual execution;
    evidence is always bound to an execution identity (CR-133)."""
    if activation is None:
        constrained = (overrides or {}).get("constrained_output")
        if constrained is False:
            activation = {"constrained_requests": {"min": 0, "max": 0},
                          "bound_jobs": [1]}
        else:
            activation = {"constrained_requests": {"min": 1, "max": 1},
                          "bound_jobs": [1]}
    agg = {"combined_recall": recall, "completeness": 1.0 if complete else 0.5,
           "activation_summary": activation}
    prov = {"coderaven_version": "1.1.4",
            "corpus_hash": corpus,
            "corpus_version": "1.1.1-expanded-v2",
            "scorer_version": "scoring-2",
            "prompt_template_hash": "ph1",
            "provider": "p", "provider_backend": "ollama",
            "endpoint": "http://127.0.0.1:11434",
            "model": "m", "model_digest": "d" * 12,
            "model_quantization": "q4",
            "temperature": temperature,
            "sampling": {"temperature": temperature},
            "context_length": 8192, "output_limit": 2048,
            "review_profile": "exhaustive_audit",
            "retrieval_strategy": "sequential",
            "verification_config": "focused",
            "containment_tier": "host",
            "analyzers": [{"analyzer_id": "ruff", "available": True}]}
    if provenance_job is not None:
        prov["job_id"] = provenance_job
    return {"run_id": run_id,
            "execution_tier": execution_tier,
            "experimental_overrides": overrides or {},
            "provenance": prov,
            "corpus_cases": ["case_a"],
            "results": {"aggregate": agg, "partial_run": not complete}}


def _ctx():
    return type("C", (), {"config": type("K", (), {"work_dir": "/tmp"})(),
                          "manager": type("M", (), {"providers": {"p": 1}})()})()


# ------------------------------------------------------------------ CR-132
class TestCR132CompleteConfigValidation:
    def _run(self, executor, only="constrained_generation", trials=2,
             min_trials=None):
        from scripts.ablation import run_ablation

        out = run_ablation(_ctx(), provider="p", model="m", corpus="expanded",
                           trials=trials, executor=executor, only=only,
                           min_accepted_trials=min_trials)
        return out["ablations"][0]

    def test_four_trial_reproduction_rejected(self):
        """THE reproduced scenario: the baseline group mixes
        constrained_output False (0.4) and True (1.0). The incompatible
        trial must be rejected and no qualified baseline mean of 0.70 may
        appear."""
        def executor(ablation, side, spec, trial):
            if side == "a":
                return _rec(f"ra{trial}", 0.4 if trial == 0 else 1.0,
                            overrides={"constrained_output": trial == 1})
            return _rec(f"rb{trial}", 0.5 + 0.1 * trial,
                        overrides={"constrained_output": True})

        entry = self._run(executor)
        assert entry["status"] == "statistically_insufficient"
        assert entry["improvement"] is None
        rejected = entry["excluded_trials"]["a"]
        assert any("ra1" == r["run_id"] for r in rejected)
        assert any("constrained_output" in r["reasons"][0] for r in rejected)
        # the qualified mean uses ACCEPTED trials only — never 0.70
        qa = entry["qualified_measurements"]["a"]["mean"]
        assert qa == pytest.approx(0.4)
        # the contaminated mean survives only as labelled diagnostics
        assert entry["diagnostic_measurements"]["a"]["mean"] == \
            pytest.approx(0.7)

    @pytest.mark.parametrize("key,value", [
        ("response_mode", "compact"),
        ("merge_strategy", "legacy"),
        ("patch_mode", "unified_diff"),
        ("incremental_review", True),
        ("constrained_output", True),
    ])
    def test_every_switch_is_enforced_within_groups(self, key, value):
        """A switch that differs inside ONE configuration group is refused —
        for every supported experimental switch."""
        from coderaven.benchmarks.qualification import (
            ExperimentPolicy, QualificationRefused, equivalence_check)

        policy = ExperimentPolicy(experiment_type="detection",
                                  declared_variable="constrained_output")
        base = _rec("r1", 0.4, overrides={"constrained_output": False})
        drifting = _rec("r2", 0.4, overrides={"constrained_output": False,
                                              key: value})
        with pytest.raises(QualificationRefused) as exc:
            equivalence_check(base, drifting,
                              allowed_differences=policy.within_group_allowed())
        assert key in str(exc.value)

    def test_absent_switch_vs_explicit_true_rejected(self):
        """Normalization: an ABSENT switch means its production default —
        {} is equivalent to the default, but never to an explicit True."""
        from coderaven.benchmarks.qualification import (
            QualificationRefused, equivalence_check)

        legacy = _rec("r1", 0.4, overrides={})          # absent == default
        explicit = _rec("r2", 0.4, overrides={"incremental_review": True})
        with pytest.raises(QualificationRefused) as exc:
            equivalence_check(legacy, explicit)
        assert "incremental_review" in str(exc.value)
        # the default value itself compares honestly against absence
        default = _rec("r3", 0.4, overrides={"incremental_review": False})
        from coderaven.benchmarks.qualification import equivalence_check \
            as _eq
        _eq(legacy, default)  # must NOT raise

    def test_new_config_field_cannot_bypass(self):
        """A newly introduced configuration field present on both records
        joins the normalized comparison automatically."""
        from coderaven.benchmarks.qualification import (
            QualificationRefused, equivalence_check)

        a = _rec("r1", 0.4)
        b = _rec("r2", 0.4)
        a["experimental_overrides"]["future_switch"] = "alpha"
        b["experimental_overrides"]["future_switch"] = "beta"
        with pytest.raises(QualificationRefused) as exc:
            equivalence_check(a, b)
        assert "future_switch" in str(exc.value)

    def test_one_sided_config_field_is_unexplained_difference(self):
        """A configuration field present in only one record is an
        unexplained difference — it cannot be ignored because the other
        record omitted it."""
        from coderaven.benchmarks.qualification import (
            QualificationRefused, equivalence_check)

        a = _rec("r1", 0.4)
        b = _rec("r2", 0.4)
        a["experimental_overrides"]["future_switch"] = "alpha"
        with pytest.raises(QualificationRefused) as exc:
            equivalence_check(a, b)
        assert "future_switch" in str(exc.value)

    def test_declared_variable_fixed_within_group(self):
        from coderaven.benchmarks.qualification import (
            ExperimentPolicy, QualificationRefused, equivalence_check)

        policy = ExperimentPolicy(experiment_type="detection",
                                  declared_variable="constrained_output")
        a = _rec("r1", 0.4, overrides={"constrained_output": False})
        b = _rec("r2", 0.4, overrides={"constrained_output": True})
        with pytest.raises(QualificationRefused):
            equivalence_check(a, b,
                              allowed_differences=policy.within_group_allowed())
        # between the groups the declared variable MAY differ
        equivalence_check(a, b,
                          allowed_differences=policy.between_group_allowed())


# ------------------------------------------------------------------ CR-133
class TestCR133ActivationEvidence:
    def _run(self, executor, only="constrained_generation", trials=2,
             min_trials=None):
        from scripts.ablation import run_ablation

        out = run_ablation(_ctx(), provider="p", model="m", corpus="expanded",
                           trials=trials, executor=executor, only=only,
                           min_accepted_trials=min_trials)
        return out["ablations"][0]

    def test_both_arms_zero_constrained_refused(self):
        """All four trials record zero actual constrained requests: the
        configuration differs but the production behavior does not — the
        experiment must NOT qualify."""
        def executor(ablation, side, spec, trial):
            act = {"constrained_requests": {"min": 0, "max": 0},
                   "bound_jobs": [1]}
            overrides = {"constrained_output": side == "b"}
            return _rec(f"r{side}{trial}", 0.4 if side == "a" else 0.6,
                        overrides=overrides, activation=act)

        entry = self._run(executor, min_trials=2)
        assert entry["status"] == "completed_incompatible"
        assert entry["improvement"] is None
        assert "activation evidence does not establish" in \
            (entry.get("reason") or "")
        # at least one arm's evidence shows the capability never executed
        assert ("ZERO" in (entry.get("reason") or "")
                or "never actually executed" in (entry.get("reason") or ""))

    def test_modified_arm_zero_execution_refused(self):
        """The modified arm records the configuration but never executes the
        capability — no improvement may be published."""
        def executor(ablation, side, spec, trial):
            act = {"constrained_requests": {"min": 1, "max": 1},
                   "bound_jobs": [1]} if side == "a" and False else \
                {"constrained_requests": {"min": 0, "max": 0},
                 "bound_jobs": [1]}
            return _rec(f"r{side}{trial}", 0.4 if side == "a" else 0.9,
                        overrides={"constrained_output": side == "b"},
                        activation=act)

        entry = self._run(executor, min_trials=1)
        assert entry["status"] == "completed_incompatible"
        assert entry["improvement"] is None

    def test_identical_capability_behavior_refused(self):
        """A declared variable without a specific contract: identical
        observed capability behavior on both arms cannot establish an
        improvement."""
        from coderaven.benchmarks.qualification import (
            ExperimentPolicy, QualificationRefused, activation_refusal)

        act = {"some_capability": {"min": 3, "max": 3}}
        reason = activation_refusal("model", act, dict(act))
        assert reason and "identical" in reason

    def test_unrelated_job_binding_rejected(self):
        """Activation evidence bound to a DIFFERENT job than the trial's
        execution cannot qualify the trial (CR-133)."""
        from coderaven.benchmarks.qualification import (
            ExperimentPolicy, qualify_trial)

        policy = ExperimentPolicy(experiment_type="detection",
                                  declared_variable="constrained_output")
        rec = _rec("r1", 0.5, provenance_job=7)
        rec["results"]["aggregate"]["activation_summary"] = {
            "constrained_requests": {"min": 1, "max": 1},
            "bound_jobs": [42]}
        verdict = qualify_trial(rec, policy)
        assert not verdict["accepted"]
        assert any("unrelated" in r for r in verdict["reasons"])

    def test_genuine_observable_difference_qualifies(self):
        """Arm-honest activation (baseline zero, modified executing) with a
        real measured difference qualifies and publishes the improvement."""
        def executor(ablation, side, spec, trial):
            act = {"constrained_requests": {"min": 0, "max": 0},
                   "bound_jobs": [1]} if side == "a" else \
                {"constrained_requests": {"min": 1, "max": 1},
                 "bound_jobs": [1]}
            return _rec(f"r{side}{trial}", 0.4 if side == "a" else 0.6,
                        overrides={"constrained_output": side == "b"},
                        activation=act)

        entry = self._run(executor, min_trials=2)
        assert entry["status"] == "completed_comparable"
        assert entry["improvement"] == pytest.approx(0.2)
        assert entry["capability_activation_evidence"]["a"][
            "constrained_requests"]["max"] == 0
        assert entry["capability_activation_evidence"]["b"][
            "constrained_requests"]["min"] == 1


# ------------------------------------------------------------------ CR-134
class TestCR134BehavioralOracles:
    def test_oracle_classifies_honest_outcomes(self, tmp_path):
        from scripts.ablation import _run_behavioral_oracle

        (tmp_path / "ok.py").write_text("def test_ok():\n    assert 1\n")
        res = _run_behavioral_oracle(tmp_path, "ok.py")
        assert res["outcome"] == "passed"
        assert res["containment"]  # the applied containment tier is recorded
        (tmp_path / "bad.py").write_text(
            "def test_bad():\n    assert 1 == 2\n")
        res = _run_behavioral_oracle(tmp_path, "bad.py")
        assert res["outcome"] == "failed_tests"
        assert (res["failed_tests"] or 0) >= 1
        res = _run_behavioral_oracle(tmp_path, "missing.py")
        assert res["outcome"] in ("collection_error", "no_tests_collected",
                                  "interrupted", "exit_1", "exit_2")

    def test_rename_and_delete_never_establish_repair(self, tmp_path):
        """CR-134 semantics encoded at the counting layer: only an oracle
        that FAILED before and PASSES after counts as behavioral repair; a
        rename keeps the oracle failing, a deletion breaks collection."""
        from scripts.ablation import _run_behavioral_oracle

        # a defective module + oracle that catches the defect
        (tmp_path / "calc.py").write_text(
            "def apply_discount(total, percent):\n"
            "    return total - percent  # defective: not a percentage\n")
        (tmp_path / "tests.py").write_text(
            "from calc import apply_discount\n\n\n"
            "def test_discount():\n"
            "    assert apply_discount(200, 10) == 180\n")
        before = _run_behavioral_oracle(tmp_path, "tests.py")
        assert before["outcome"] == "failed_tests"
        # cosmetic rename: behavior unchanged → still failing
        (tmp_path / "calc.py").write_text(
            "def apply_discount(amount, percent):\n"
            "    return amount - percent  # defective: not a percentage\n")
        after_rename = _run_behavioral_oracle(tmp_path, "tests.py")
        assert after_rename["outcome"] == "failed_tests"
        assert after_rename["outcome"] != "passed"
        # deletion of the defective function: collection error, NOT repair
        (tmp_path / "calc.py").write_text("")
        after_delete = _run_behavioral_oracle(tmp_path, "tests.py")
        assert after_delete["outcome"] != "passed"
        # genuine repair: the executed oracle passes afterwards
        (tmp_path / "calc.py").write_text(
            "def apply_discount(total, percent):\n"
            "    return total - total * percent / 100\n")
        after_repair = _run_behavioral_oracle(tmp_path, "tests.py")
        assert after_repair["outcome"] == "passed"

    def test_no_oracle_stays_unresolved(self):
        """Without a behavioral oracle the repair outcome can never be
        claimed — the evaluator records unresolved, never repair."""
        import inspect

        from scripts import ablation

        src = inspect.getsource(ablation._evaluate_patch_side)
        assert "no_behavioral_oracle" in src
        assert "behavioral_repair\"] += 1" in src.replace("'", '"') or \
            "behavioral_repair" in src
        # the defect marker disappearance logic is GONE
        assert "evidence not in after_text" not in \
            inspect.getsource(ablation)
        assert "regressions\"] += 0" not in inspect.getsource(ablation)

    def test_new_failing_identity_not_concealed_by_count(self, tmp_path):
        """Equal failure COUNTS must not conceal a newly failing test:
        correcting one failure while introducing another is a regression."""
        from scripts.ablation import (
            _is_behavioral_regression, _run_behavioral_oracle)

        (tmp_path / "calc.py").write_text(
            "def apply_discount(total, percent):\n"
            "    return total - percent  # defective\n\n\n"
            "def cheap(a, b):\n"
            "    return a - b\n")
        (tmp_path / "tests.py").write_text(
            "from calc import apply_discount, cheap\n\n\n"
            "def test_discount():\n"
            "    assert apply_discount(200, 10) == 180\n\n\n"
            "def test_cheap():\n"
            "    assert cheap(2, 3) == -1\n")
        before = _run_behavioral_oracle(tmp_path, "tests.py")
        assert before["outcome"] == "failed_tests"
        assert before["failed_tests"] == 1
        assert any("test_discount" in i for i in before["failed_identities"])
        assert not any("test_cheap" in i for i in before["failed_identities"])
        # "repair" the seeded defect but break an unrelated passing test
        (tmp_path / "calc.py").write_text(
            "def apply_discount(total, percent):\n"
            "    return total - total * percent / 100\n\n\n"
            "def cheap(a, b):\n"
            "    return a + b  # newly broken\n")
        after = _run_behavioral_oracle(tmp_path, "tests.py")
        assert after["outcome"] == "failed_tests"
        assert after["failed_tests"] == 1
        assert any("test_cheap" in i for i in after["failed_identities"])
        assert not any("test_discount" in i for i in after["failed_identities"])
        assert _is_behavioral_regression(before, after)
        # count comparison would have treated this as non-regression
        assert after["failed_tests"] == before["failed_tests"]


# ------------------------------------------------------------------ CR-135
class TestCR135ProductionPatchWorkflow:
    def test_no_alternative_patch_engine_exists(self):
        import inspect

        from scripts import ablation

        assert not hasattr(ablation, "_apply_patch_text")
        src = inspect.getsource(ablation)
        assert ".replace(old, new" not in src
        # the production workflow is invoked
        assert "ctx.repair.propose" in src
        assert "ctx.repair.apply" in src

    def _setup_case(self, ctx, tmp_path, duplicated_anchor=False):
        """A real repository with a defective module and a behavioral
        oracle, ingested + snapshotted + jobbed exactly like production."""
        from coderaven.repo import ingest

        src = tmp_path / "src"
        (src / "app").mkdir(parents=True)
        (src / "app" / "__init__.py").write_text("")
        body = (
            "def apply_discount(total, percent):\n"
            "    return total - percent  # defective\n\n\n"
            "def cheap(a, b):\n"
            "    return a - b\n")
        if duplicated_anchor:
            body += "\n\ndef cheap2(a, b):\n    return a - b\n"
        (src / "app" / "calc.py").write_text(body)
        (src / "tests.py").write_text(
            "from app.calc import apply_discount, cheap\n\n\n"
            "def test_discount():\n"
            "    assert apply_discount(200, 10) == 180\n\n\n"
            "def test_cheap():\n    assert cheap(2, 3) == -1\n")
        local = ingest.ingest_local(str(src), Path(ctx.config.repos_dir),
                                    f"patch-eval-{time.time_ns()}")
        rid = ctx.db.insert("repositories", {
            "name": f"patch-eval-{time.time_ns()}", "source_type": "local",
            "local_path": str(local), "created_at": time.time(),
            "updated_at": time.time()})
        snap_id = ctx.snapshots.create(rid, label="patch-eval")
        job_id = ctx.db.insert("jobs", {
            "repo_id": rid, "snapshot_id": snap_id, "mode": "quick_review",
            "status": "completed", "config_json": "{}",
            "checkpoint_json": "{}", "created_at": time.time()})
        fid = ctx.db.insert("findings", {
            "uid": "PE1", "title": "discount math", "severity": "high",
            "confidence": 0.9, "status": "verified_defect",
            "file_path": "app/calc.py", "line_start": 2, "line_end": 2,
            "evidence": "return total - percent",
            "origin_type": "ai", "origin_agent": "logic_reviewer",
            "job_id": job_id, "snapshot_id": snap_id,
            "created_at": time.time(), "updated_at": time.time()})
        row = dict(ctx.db.query_one(
            "SELECT id, uid, file_path, line_start, line_end, severity, "
            "evidence FROM findings WHERE id = ?", (fid,)))
        from coderaven.benchmarks.qualification import build_manifest

        manifest = build_manifest(
            experiment_type="patch", corpus_version="patch-eval",
            corpus_hash="h" * 64, case_ids=["patch_case"],
            scorer_version="patch-eval-1", provider="fixt", model="m1",
            repo_snapshot_ids={"patch_case": snap_id})
        manifest["cases"] = [{"case_id": "patch_case", "job_id": job_id,
                              "snapshot_id": snap_id, "repo_id": rid,
                              "repo_path": str(local), "findings": [row]}]
        manifest["provider"] = "fixt"
        manifest["model"] = "m1"
        manifest["coderaven_version"] = "1.1.4"
        return manifest, src / "app" / "calc.py"

    def _inject_fixture(self, ctx, response_json):
        """Protocol-conformant provider fixture at the manager boundary.
        Returns a cleanup callable — the session-scoped context must be
        restored after each test, or later tests would see a "usable
        provider" and attempt real benchmark execution (the 1.1.4 suite
        hang)."""
        from coderaven.ai.manager import PROVIDER_TYPES
        from coderaven.ai.base import LLMResponse
        from coderaven.config import AIProviderConfig
        import asyncio

        cfg = AIProviderConfig(name="fixt", type="openai_compatible",
                               base_url="http://127.0.0.1:11434",
                               default_model="m1", enabled=True)
        provider = PROVIDER_TYPES["openai_compatible"](cfg)

        async def chat(messages, model, temperature, max_tokens,
                       stream_cb=None, cancel_event=None, max_retries=2,
                       expected_job_key=None, expected_snapshot_id=None,
                       structured_request=None):
            return LLMResponse(content=response_json, model=model,
                               provider="fixt", prompt_tokens=10,
                               completion_tokens=10)

        provider.chat = chat
        ctx.manager._providers["fixt"] = provider
        ctx.manager._semaphores.setdefault(
            "fixt", asyncio.Semaphore(2))
        ctx.config.providers.append(cfg)

        def _cleanup():
            ctx.manager._providers.pop("fixt", None)
            try:
                ctx.config.providers.remove(cfg)
            except ValueError:
                pass

        return _cleanup

    def _spec(self, mode="edit_spec"):
        return {"_label": "edit_spec",
                "_overrides": {"patch_mode": mode}}

    def _ablation_stub(self):
        return {"a": self._spec("unified_diff"),
                "b": self._spec("edit_spec")}

    def test_genuine_repair_through_production_workflow(self, ctx, tmp_path):
        """CR-135 integration: the evaluator drives the PRODUCTION repair
        workflow — real proposal (protocol-fixture inference), production
        authorized application into the disposable working copy, and a real
        executed behavioral oracle before + after. The original repository
        is never modified."""
        from scripts.ablation import _evaluate_patch_side

        proposal = {
            "file_path": "app/calc.py",
            "original": "    return total - percent  # defective",
            "replacement": "    return total - total * percent / 100",
            "explanation": "percentage math",
            "expected_behavior_change": "discount computed correctly",
        }
        cleanup = self._inject_fixture(ctx, json.dumps(proposal))
        try:
            manifest, repo_file = self._setup_case(ctx, tmp_path)
            original_text = repo_file.read_text()
            rec = _evaluate_patch_side(ctx, manifest, self._ablation_stub(),
                                       "b", self._spec())
        finally:
            cleanup()
        agg = rec["results"]["aggregate"]
        assert agg["proposal_rate"] == 1.0
        assert agg["valid_proposal_rate"] == 1.0
        assert agg["application_rate"] == 1.0
        # behavioral repair claimed ONLY through the executed oracle
        assert agg["behavioral_tests_executed"] >= 2
        assert agg["defects_demonstrated_before"] == 1
        assert agg["behavioral_repair_rate"] == 1.0
        assert rec["execution_tier"] == "genuine"  # agent runs recorded
        assert rec["experiment_type"] == "patch"
        assert rec["evaluation_manifest_hash"]
        # per-execution records carry the oracle outcomes + containment
        rec0 = rec["results"]["execution_records"][0]
        assert rec0["oracle_before"]["outcome"] == "failed_tests"
        assert rec0["oracle_after"]["outcome"] == "passed"
        assert rec0["oracle_after"]["containment"]
        # CR-135: the ORIGINAL repository is never modified
        assert repo_file.read_text() == original_text

    def test_ambiguous_edit_refused_by_production_validation(
            self, ctx, tmp_path):
        """An edit whose anchor matches MULTIPLE source locations is
        refused by the production snapshot validation — never silently
        applied at the first occurrence."""
        from scripts.ablation import _evaluate_patch_side

        proposal = {
            "file_path": "app/calc.py",
            "original": "    return a - b",
            "replacement": "    return a - b  # tweaked",
            "explanation": "ambiguous edit",
        }
        cleanup = self._inject_fixture(ctx, json.dumps(proposal))
        try:
            manifest, repo_file = self._setup_case(ctx, tmp_path,
                                                   duplicated_anchor=True)
            original_text = repo_file.read_text()
            rec = _evaluate_patch_side(ctx, manifest, self._ablation_stub(),
                                       "b", self._spec())
        finally:
            cleanup()
        agg = rec["results"]["aggregate"]
        assert agg["application_rate"] == 0.0
        assert agg["unresolved_rate"] + agg["stale_edits_rejected"] >= 1
        assert repo_file.read_text() == original_text

    def test_behaviorally_wrong_patch_not_credited(self, ctx, tmp_path):
        """A valid, applicable patch that does NOT restore behavior fails
        the oracle afterwards and is never counted as a repair."""
        from scripts.ablation import _evaluate_patch_side

        proposal = {
            "file_path": "app/calc.py",
            "original": "    return total - percent  # defective",
            "replacement": "    return total - percent  # 'fixed' comment",
            "explanation": "cosmetic",
        }
        cleanup = self._inject_fixture(ctx, json.dumps(proposal))
        try:
            manifest, repo_file = self._setup_case(ctx, tmp_path)
            rec = _evaluate_patch_side(ctx, manifest, self._ablation_stub(),
                                       "b", self._spec())
        finally:
            cleanup()
        agg = rec["results"]["aggregate"]
        # the patch applied, but the oracle still fails afterwards
        assert agg["application_rate"] == 1.0
        assert agg["behavioral_repair_rate"] == 0.0
        rec0 = rec["results"]["execution_records"][0]
        assert rec0["oracle_after"]["outcome"] == "failed_tests"

    def test_identity_regression_through_production_workflow(
            self, ctx, tmp_path):
        """A patch that restores the seeded defect's oracle while breaking
        an unrelated passing test is a regression — equal failure counts
        cannot conceal the new failing identity."""
        from scripts.ablation import _evaluate_patch_side

        proposal = {
            "file_path": "app/calc.py",
            "original": (
                "def apply_discount(total, percent):\n"
                "    return total - percent  # defective\n\n\n"
                "def cheap(a, b):\n"
                "    return a - b"),
            "replacement": (
                "def apply_discount(total, percent):\n"
                "    return total - total * percent / 100\n\n\n"
                "def cheap(a, b):\n"
                "    return a + b"),
            "explanation": "fixes discount, breaks cheap",
        }
        cleanup = self._inject_fixture(ctx, json.dumps(proposal))
        try:
            manifest, repo_file = self._setup_case(ctx, tmp_path)
            rec = _evaluate_patch_side(ctx, manifest, self._ablation_stub(),
                                       "b", self._spec())
        finally:
            cleanup()
        agg = rec["results"]["aggregate"]
        assert agg["application_rate"] == 1.0
        assert agg["behavioral_repair_rate"] == 0.0
        assert agg["regression_rate"] == 1.0
        rec0 = rec["results"]["execution_records"][0]
        before_ids = rec0["oracle_before"]["failed_identities"]
        after_ids = rec0["oracle_after"]["failed_identities"]
        assert rec0["oracle_before"]["failed_tests"] == \
            rec0["oracle_after"]["failed_tests"]
        assert set(after_ids) - set(before_ids)


# ------------------------------------------------------------------ CR-136
class TestCR136SpecializedContracts:
    def test_missing_manifest_identity_rejected(self):
        from coderaven.benchmarks.qualification import (
            ExperimentPolicy, qualify_trial)

        policy = ExperimentPolicy(experiment_type="patch",
                                  declared_variable="patch_mode")
        rec = _rec("p1", overrides={"patch_mode": "edit_spec"})
        rec["experiment_type"] = "patch"
        rec["results"]["aggregate"].update({
            "proposal_rate": 1.0, "application_rate": 1.0,
            "behavioral_repair_rate": 0.5})
        verdict = qualify_trial(rec, policy)
        assert not verdict["accepted"]
        assert any("evaluation" in r and "manifest" in r
                   for r in verdict["reasons"])

    def test_experiment_type_mismatch_rejected(self):
        from coderaven.benchmarks.qualification import (
            ExperimentPolicy, qualify_trial)

        policy = ExperimentPolicy(experiment_type="patch",
                                  declared_variable="patch_mode")
        rec = _rec("p1", overrides={"patch_mode": "edit_spec"})
        rec["experiment_type"] = "incremental"
        rec["evaluation_manifest_hash"] = "mf" * 32
        rec["results"]["aggregate"].update({
            "proposal_rate": 1.0, "application_rate": 1.0,
            "behavioral_repair_rate": 0.5})
        verdict = qualify_trial(rec, policy)
        assert not verdict["accepted"]
        assert any("experiment type mismatch" in r for r in verdict["reasons"])

    def test_complete_specialized_trial_accepted(self):
        from coderaven.benchmarks.qualification import (
            ExperimentPolicy, qualify_trial)

        policy = ExperimentPolicy(experiment_type="patch",
                                  declared_variable="patch_mode",
                                  execution_tier="genuine")
        rec = _rec("p1", overrides={"patch_mode": "edit_spec"},
                   execution_tier="genuine")
        rec["experiment_type"] = "patch"
        rec["evaluation_manifest_hash"] = "mf" * 32
        rec["activation_binding"] = {"jobs": [1]}
        rec["results"]["aggregate"].update({
            "proposal_rate": 1.0, "application_rate": 1.0,
            "behavioral_repair_rate": 0.5})
        rec["results"]["aggregate"]["activation_summary"] = {
            "patch_workflow_executions": 2, "patch_strategies": ["edit_spec"],
            "binding": {"jobs": [1]}}
        verdict = qualify_trial(rec, policy)
        assert verdict["accepted"], verdict["reasons"]

    def test_missing_quantization_rejects_specialized_trial(self):
        from coderaven.benchmarks.qualification import (
            ExperimentPolicy, qualify_trial)

        policy = ExperimentPolicy(experiment_type="patch",
                                  declared_variable="patch_mode",
                                  execution_tier="genuine")
        rec = _rec("p1", overrides={"patch_mode": "edit_spec"},
                   execution_tier="genuine")
        rec["experiment_type"] = "patch"
        rec["evaluation_manifest_hash"] = "mf" * 32
        rec["activation_binding"] = {"jobs": [1]}
        rec["results"]["aggregate"].update({
            "proposal_rate": 1.0, "application_rate": 1.0,
            "behavioral_repair_rate": 0.5})
        rec["results"]["aggregate"]["activation_summary"] = {
            "patch_workflow_executions": 2, "patch_strategies": ["edit_spec"],
            "binding": {"jobs": [1]}}
        rec["provenance"]["model_quantization"] = None
        verdict = qualify_trial(rec, policy)
        assert not verdict["accepted"]
        assert any("quantization" in r for r in verdict["reasons"])

    def test_missing_review_profile_rejects_specialized_trial(self):
        from coderaven.benchmarks.qualification import (
            ExperimentPolicy, qualify_trial)

        policy = ExperimentPolicy(experiment_type="patch",
                                  declared_variable="patch_mode",
                                  execution_tier="genuine")
        rec = _rec("p1", overrides={"patch_mode": "edit_spec"},
                   execution_tier="genuine")
        rec["experiment_type"] = "patch"
        rec["evaluation_manifest_hash"] = "mf" * 32
        rec["activation_binding"] = {"jobs": [1]}
        rec["results"]["aggregate"].update({
            "proposal_rate": 1.0, "application_rate": 1.0,
            "behavioral_repair_rate": 0.5})
        rec["results"]["aggregate"]["activation_summary"] = {
            "patch_workflow_executions": 2, "patch_strategies": ["edit_spec"],
            "binding": {"jobs": [1]}}
        rec["provenance"]["review_profile"] = None
        verdict = qualify_trial(rec, policy)
        assert not verdict["accepted"]
        assert any("review profile" in r for r in verdict["reasons"])

    def test_missing_containment_rejects_specialized_trial(self):
        from coderaven.benchmarks.qualification import (
            ExperimentPolicy, qualify_trial)

        policy = ExperimentPolicy(experiment_type="incremental",
                                  declared_variable="incremental_review",
                                  execution_tier="genuine")
        rec = _rec("i1", overrides={"incremental_review": True},
                   execution_tier="genuine")
        rec["experiment_type"] = "incremental"
        rec["evaluation_manifest_hash"] = "mf" * 32
        rec["activation_binding"] = {"jobs": [1]}
        rec["results"]["aggregate"].update({
            "changed_scope": 1, "historical_comparison": 1})
        rec["results"]["aggregate"]["activation_summary"] = {
            "incremental_any": True, "binding": {"jobs": [1]}}
        rec["provenance"]["containment_tier"] = None
        verdict = qualify_trial(rec, policy)
        assert not verdict["accepted"]
        assert any("containment" in r for r in verdict["reasons"])

    def test_specialized_provenance_records_available_evidence(self, ctx):
        """When the actual audit/testing config supplies review profile
        and containment, specialized provenance records them instead of
        leaving the required evidence as None."""
        from scripts.ablation import _specialized_provenance

        manifest = {"coderaven_version": "1.1.5", "corpus_hash": "h" * 64,
                    "corpus_version": "v", "provider": "missing-provider",
                    "model": "m", "manifest_hash": "mf" * 32,
                    "repo_snapshot_ids": {}}
        prov = _specialized_provenance(
            ctx, manifest, {"patch_mode": "edit_spec"},
            scorer="patch-eval-1", tier="unknown",
            execution_records=[{"oracle_after": {"containment": "host"}}])
        assert prov["review_profile"]
        assert prov["containment_tier"]
        assert "host" in (prov.get("containment_observed") or [])

    def test_specialized_tier_from_records_not_labels(self, ctx):
        """The patch evaluator derives its execution tier from trusted
        agent-run records: jobs WITHOUT inference records are 'unknown'."""
        import tempfile
        from pathlib import Path as _Path

        from coderaven.repo import ingest

        _d = _Path(tempfile.mkdtemp(prefix="tier-probe-"))
        (_d / "m.py").write_text("x = 1\n")
        local = ingest.ingest_local(str(_d), Path(ctx.config.repos_dir),
                                    "tier-probe")
        rid = ctx.db.insert("repositories", {
            "name": "tier-probe", "source_type": "local",
            "local_path": str(local), "created_at": 0.0, "updated_at": 0.0})
        snap = ctx.snapshots.create(rid, label="tier-probe")
        job_id = ctx.db.insert("jobs", {
            "repo_id": rid, "snapshot_id": snap, "mode": "quick_review",
            "status": "completed", "config_json": "{}",
            "checkpoint_json": "{}", "created_at": 0.0})
        manifest = {"manifest_hash": "mf" * 32, "case_ids": ["c"],
                    "corpus_hash": "h" * 64, "corpus_version": "v",
                    "provider": "p", "model": "m",
                    "repo_snapshot_ids": {"c": snap},
                    "cases": [{"case_id": "c", "job_id": job_id,
                               "snapshot_id": snap, "repo_id": rid,
                               "repo_path": str(local), "findings": []}]}
        manifest["coderaven_version"] = "1.1.4"
        from scripts.ablation import _evaluate_patch_side

        rec = _evaluate_patch_side(
            ctx, manifest,
            {"a": {"_label": "u", "_overrides": {"patch_mode": "unified_diff"}},
             "b": {"_label": "e", "_overrides": {"patch_mode": "edit_spec"}}},
            "b", {"_label": "e", "_overrides": {"patch_mode": "edit_spec"}})
        # no agent_runs exist for this job → the tier is honestly unknown
        assert rec["execution_tier"] == "unknown"


# ------------------------------------------------------------------ CR-137
class TestCR137ExecutionTiers:
    def test_vocabulary_and_normalization(self):
        from coderaven.benchmarks.qualification import (
            EXECUTION_TIERS, normalize_execution_tier)

        assert set(EXECUTION_TIERS) == {
            "genuine", "protocol_fixture", "deterministic_only", "mixed",
            "not_applicable", "unknown"}
        assert normalize_execution_tier("fixture") == "protocol_fixture"
        assert normalize_execution_tier(None) == "unknown"
        assert normalize_execution_tier("mystery") == "unknown"
        assert normalize_execution_tier("genuine") == "genuine"

    def test_unknown_tiers_never_compare(self):
        from coderaven.benchmarks.qualification import (
            QualificationRefused, equivalence_check)

        a = _rec("r1", 0.4, execution_tier=None)
        b = _rec("r2", 0.4, execution_tier="genuine")
        with pytest.raises(QualificationRefused) as exc:
            equivalence_check(a, b)
        assert "unknown" in str(exc.value)
        # unknown vs unknown is refused too: unknown evidence can never
        # establish a definitive comparison
        b2 = _rec("r3", 0.4, execution_tier=None)
        with pytest.raises(QualificationRefused):
            equivalence_check(a, b2)

    def test_fixture_vs_genuine_refused(self):
        from coderaven.benchmarks.qualification import (
            QualificationRefused, equivalence_check)

        a = _rec("r1", 0.4, execution_tier="fixture")
        b = _rec("r2", 0.4, execution_tier="genuine")
        with pytest.raises(QualificationRefused) as exc:
            equivalence_check(a, b)
        assert "execution tier" in str(exc.value)

    def test_mixed_trial_rejected_by_trial_qualification(self):
        from coderaven.benchmarks.qualification import (
            ExperimentPolicy, qualify_trial)

        policy = ExperimentPolicy(experiment_type="detection",
                                  declared_variable="constrained_output",
                                  execution_tier="genuine")
        rec = _rec("r1", 0.5, execution_tier="mixed")
        verdict = qualify_trial(rec, policy)
        assert not verdict["accepted"]
        assert any("mixed execution" in r for r in verdict["reasons"])

    def test_unknown_trial_rejected(self):
        from coderaven.benchmarks.qualification import (
            ExperimentPolicy, qualify_trial)

        policy = ExperimentPolicy(experiment_type="detection",
                                  declared_variable="constrained_output")
        rec = _rec("r1", 0.5, execution_tier="mystery-tier")
        verdict = qualify_trial(rec, policy)
        assert not verdict["accepted"]
        assert any("unknown" in r for r in verdict["reasons"])

    def test_valid_tiers_qualify(self):
        """Fixture functional qualification, deterministic-only experiments
        and genuine comparisons each qualify within their own tier."""
        from coderaven.benchmarks.qualification import (
            ExperimentPolicy, qualify_trial)

        for tier in ("protocol_fixture", "deterministic_only", "genuine"):
            policy = ExperimentPolicy(experiment_type="detection",
                                      declared_variable="constrained_output",
                                      execution_tier=tier)
            verdict = qualify_trial(
                _rec("r1", 0.5, execution_tier=tier,
                     overrides={"constrained_output": True}), policy)
            assert verdict["accepted"], (tier, verdict["reasons"])

    def test_benchmark_records_carry_derived_tier(self, ctx):
        """The runner derives the tier from execution records — the
        deterministic benchmark records deterministic_only."""
        import asyncio

        from coderaven.benchmarks.runner import run_benchmark

        record = asyncio.run(run_benchmark(ctx, "deterministic"))
        assert record["execution_tier"] == "deterministic_only"
        assert record["provenance"]["execution_tier"] == \
            "deterministic_only"


# ------------------------------------------------------------------ CR-138
class TestCR138ContainmentBinding:
    def test_historical_strong_never_contaminates_refused_run(self, ctx):
        from coderaven.benchmarks.runner import _observe_containment

        import tempfile
        from pathlib import Path as _Path

        _d = _Path(tempfile.mkdtemp(prefix="c138a-"))
        (_d / "m.py").write_text("x = 1\n")
        rid = ctx.db.insert("repositories", {
            "name": "c138a", "source_type": "local", "local_path": str(_d),
            "created_at": 0.0, "updated_at": 0.0})
        snap = ctx.snapshots.create(rid, label="c138a")
        historical = ctx.db.insert("jobs", {
            "repo_id": rid, "snapshot_id": snap, "mode": "quick_review",
            "status": "completed", "config_json": "{}",
            "checkpoint_json": "{}", "created_at": 0.0})
        ctx.db.insert("analyzer_runs", {
            "job_id": historical, "analyzer_id": "ruff", "status": "completed",
            "finding_count": 0, "containment": "bwrap", "ts": 0.0})
        # the CURRENT run's only job refused execution
        current = ctx.db.insert("jobs", {
            "repo_id": rid, "snapshot_id": snap, "mode": "quick_review",
            "status": "completed", "config_json": "{}",
            "checkpoint_json": "{}", "created_at": 0.0})
        ctx.db.insert("analyzer_runs", {
            "job_id": current, "analyzer_id": "ruff", "status": "refused",
            "finding_count": 0, "containment": None, "ts": 0.0})
        co = _observe_containment(
            ctx, "ai_inference", {"containment_required": "bwrap"}, {},
            execution_job_ids={"case": current})
        assert "ruff" in co["refused"]
        assert co["observed"] == {}
        assert co["strong_containment_claim"] != "strong_all_applicable"

    def test_historical_weak_never_contaminates_strong_run(self, ctx):
        from coderaven.benchmarks.runner import _observe_containment

        import tempfile
        from pathlib import Path as _Path

        _d = _Path(tempfile.mkdtemp(prefix="c138b-"))
        (_d / "m.py").write_text("x = 1\n")
        rid = ctx.db.insert("repositories", {
            "name": "c138b", "source_type": "local", "local_path": str(_d),
            "created_at": 0.0, "updated_at": 0.0})
        snap = ctx.snapshots.create(rid, label="c138b")
        historical = ctx.db.insert("jobs", {
            "repo_id": rid, "snapshot_id": snap, "mode": "quick_review",
            "status": "completed", "config_json": "{}",
            "checkpoint_json": "{}", "created_at": 0.0})
        ctx.db.insert("analyzer_runs", {
            "job_id": historical, "analyzer_id": "ruff", "status": "completed",
            "finding_count": 0, "containment": "host", "ts": 0.0})
        current = ctx.db.insert("jobs", {
            "repo_id": rid, "snapshot_id": snap, "mode": "quick_review",
            "status": "completed", "config_json": "{}",
            "checkpoint_json": "{}", "created_at": 0.0})
        ctx.db.insert("analyzer_runs", {
            "job_id": current, "analyzer_id": "ruff", "status": "completed",
            "finding_count": 0, "containment": "bwrap", "ts": 0.0})
        co = _observe_containment(
            ctx, "ai_inference", {"containment_required": "bwrap"}, {},
            execution_job_ids={"case": current})
        assert co["observed"] == {"ruff": "bwrap"}
        assert co["strong_containment_claim"] == "strong_all_applicable"
        assert co["bindings"]["ruff"][0]["job_id"] == current

    def test_concurrent_runs_remain_isolated(self, ctx):
        from coderaven.benchmarks.runner import _observe_containment

        import tempfile
        from pathlib import Path as _Path

        _d = _Path(tempfile.mkdtemp(prefix="c138c-"))
        (_d / "m.py").write_text("x = 1\n")
        rid = ctx.db.insert("repositories", {
            "name": "c138c", "source_type": "local", "local_path": str(_d),
            "created_at": 0.0, "updated_at": 0.0})
        snap = ctx.snapshots.create(rid, label="c138c")
        run_a = ctx.db.insert("jobs", {
            "repo_id": rid, "snapshot_id": snap, "mode": "quick_review",
            "status": "completed", "config_json": "{}",
            "checkpoint_json": "{}", "created_at": 0.0})
        run_b = ctx.db.insert("jobs", {
            "repo_id": rid, "snapshot_id": snap, "mode": "quick_review",
            "status": "completed", "config_json": "{}",
            "checkpoint_json": "{}", "created_at": 0.0})
        ctx.db.insert("analyzer_runs", {
            "job_id": run_a, "analyzer_id": "ruff", "status": "completed",
            "finding_count": 0, "containment": "bwrap", "ts": 0.0})
        ctx.db.insert("analyzer_runs", {
            "job_id": run_b, "analyzer_id": "ruff", "status": "completed",
            "finding_count": 0, "containment": "host", "ts": 0.0})
        co_a = _observe_containment(
            ctx, "ai_inference", {"containment_required": "bwrap"}, {},
            execution_job_ids={"case": run_a})
        co_b = _observe_containment(
            ctx, "ai_inference", {"containment_required": "bwrap"}, {},
            execution_job_ids={"case": run_b})
        assert co_a["observed"] == {"ruff": "bwrap"}
        assert co_b["observed"] == {"ruff": "host"}

    def test_no_execution_stays_unknown(self, ctx):
        from coderaven.benchmarks.runner import _observe_containment

        co = _observe_containment(
            ctx, "ai_inference", {"containment_required": "bwrap"}, {},
            execution_job_ids={})
        assert co["strong_containment_claim"] == "unknown"

    def test_requested_containment_without_execution_unproven(self, ctx):
        """Requested strong containment NEVER establishes observed
        enforcement, even when the configuration asks for it."""
        from coderaven.benchmarks.runner import _observe_containment

        co = _observe_containment(
            ctx, "ai_inference", {"containment_required": "bwrap"}, {},
            execution_job_ids={"case": 987654})
        assert co["requested"] == "bwrap"
        assert co["observed"] == {}
        assert co["strong_containment_claim"] == "unknown"

    def test_fixture_never_kernel_enforcement(self):
        from coderaven.benchmarks.provenance import build_provenance

        prov = build_provenance(
            None, kind="ai_inference", corpus_version="v",
            corpus_hash="h" * 64, provider="fixt", model="m",
            containment_observed={"fixture_execution": True,
                                  "observed": {"ruff": "stub-bwrap"}},
            execution_tier="protocol_fixture")
        assert prov["execution_tier"] == "protocol_fixture"
        co = prov["containment_observed"]
        assert co["fixture_execution"] is True
        # a stub/fixture tier is not kernel enforcement: the strong set is
        # bwrap-only and the fixture tier never claims it
        assert co["observed"]["ruff"] != "bwrap"
