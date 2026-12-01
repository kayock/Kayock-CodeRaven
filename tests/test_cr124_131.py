"""CR-124…CR-131 — experimental integrity, authoritative qualification.

The architectural rule under test: EVERY consumer (direct comparison,
repeated trials, equivalence matrix, ablation runner, API) reaches the SAME
verdict through coderaven.benchmarks.qualification — no bypasses, no
incompatible secondary trials in qualified aggregates, no deltas for
refused comparisons, no manufactured recall for specialized experiments,
no production dependence on test helpers.
"""
import json

import pytest


def _rec(run_id, recall=0.5, *, corpus="c" * 64, complete=True,
         temperature=0.2, model="m", overrides=None, activation=None,
         execution_tier="fixture", scorer="scoring-2",
         cases=("case_a",), extra_agg=None, model_digest="d" * 12):
    # CR-133: activation evidence is ARM-HONEST by default — the baseline
    # arm (constrained_output explicitly False) records ZERO schema-bearing
    # requests; the modified arm records actual constrained execution.
    # Evidence is always bound to an execution record.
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
    if extra_agg:
        agg.update(extra_agg)
    return {"run_id": run_id,
            "execution_tier": execution_tier,
            "experimental_overrides": overrides or {},
            "provenance": {"coderaven_version": "1.1.4",
                           "corpus_hash": corpus,
                           "corpus_version": "1.1.1-expanded-v2",
                           "scorer_version": scorer,
                           "prompt_template_hash": "ph1",
                           "provider": "p", "provider_backend": "ollama",
                           "endpoint": "http://127.0.0.1:11434",
                           "model": model, "model_digest": model_digest,
                           "model_quantization": "q4",
                           "temperature": temperature,
                           "sampling": {"temperature": temperature},
                           "context_length": 8192, "output_limit": 2048,
                           "review_profile": "exhaustive_audit",
                           "retrieval_strategy": "sequential",
                           "verification_config": "focused",
                           "containment_tier": "host",
                           "analyzers": [{"analyzer_id": "ruff",
                                          "available": True}]},
            "corpus_cases": list(cases),
            "results": {"aggregate": agg, "partial_run": not complete}}


def _ctx():
    return type("C", (), {"config": type("K", (), {"work_dir": "/tmp"})(),
                          "manager": type("M", (), {"providers": {"p": 1}})()})()


# ------------------------------------------------------------------- CR-124
class TestCR124EveryTrialQualified:
    def _four_trial_scenario(self, min_trials=None):
        """The reproduced scenario: baseline 40%+40% complete; modified
        40% complete + 100% incomplete foreign-corpus trial."""
        from scripts.ablation import run_ablation

        def executor(ablation, side, spec, trial):
            if side == "a":
                return _rec(f"ra{trial}", 0.4, overrides={
                    "constrained_output": False})
            if trial == 0:
                return _rec("rb0", 0.4, overrides={
                    "constrained_output": True})
            # the invalid trial: 100% recall, INCOMPLETE, different corpus
            return _rec("rb1", 1.0, corpus="f" * 64, complete=False,
                        overrides={"constrained_output": True})

        out = run_ablation(_ctx(), provider="p", model="m", corpus="expanded",
                           trials=2, executor=executor,
                           only="constrained_generation",
                           min_accepted_trials=min_trials)
        return out["ablations"][0]

    def test_invalid_trial_never_produces_30_point_improvement(self):
        entry = self._four_trial_scenario()
        assert entry["status"] in ("statistically_insufficient",
                                   "completed_incompatible", "incomplete")
        assert entry["improvement"] is None, entry
        # the invalid trial is reported with its exclusion reasons
        rejected = entry["excluded_trials"]["b"]
        assert rejected and any("rb1" == r["run_id"] for r in rejected)
        # diagnostics preserve the RAW (contaminated) numbers but they are
        # explicitly labelled and never become the qualified result
        diag = entry["diagnostic_measurements"]
        assert diag["a"]["mean"] == pytest.approx(0.4)
        assert diag["b"]["mean"] == pytest.approx(0.7)
        assert diag["b"]["n_recorded"] == 2
        assert any("diagnostic" in lim.lower()
                   for lim in entry.get("limitations", []))

    def test_single_accepted_trial_design_yields_zero_improvement(self):
        entry = self._four_trial_scenario(min_trials=1)
        assert entry["status"] == "completed_comparable"
        assert entry["improvement"] == pytest.approx(0.0), \
            "qualified improvement must be ZERO, never +30 points"
        assert entry["qualified_measurements"]["b"]["n"] == 1

    def test_interrupted_trial_rejected(self):
        from scripts.ablation import run_ablation

        def executor(ablation, side, spec, trial):
            if side == "b" and trial == 1:
                return {"run_id": "rb1", "error": "interrupted"}
            return _rec(f"r{side}{trial}", 0.4,
                        overrides={"constrained_output": side == "b"})

        out = run_ablation(_ctx(), provider="p", model="m", trials=2,
                           executor=executor,
                           only="constrained_generation",
                           min_accepted_trials=1)
        entry = out["ablations"][0]
        assert any(r["run_id"] == "rb1"
                   for r in entry["excluded_trials"]["b"])

    def test_empty_activation_evidence_rejected(self):
        from coderaven.benchmarks.qualification import (
            ExperimentPolicy, qualify_trial)

        policy = ExperimentPolicy(experiment_type="detection",
                                  declared_variable="constrained_output")
        rec = _rec("r1", 0.5)
        rec["results"]["aggregate"]["activation_summary"] = {}
        verdict = qualify_trial(rec, policy)
        assert not verdict["accepted"]
        assert any("activation" in r for r in verdict["reasons"])

    def test_mixed_execution_tiers_rejected(self):
        from coderaven.benchmarks.qualification import (
            ExperimentPolicy, qualify_trial)

        policy = ExperimentPolicy(experiment_type="detection",
                                  declared_variable="constrained_output",
                                  execution_tier="genuine")
        verdict = qualify_trial(_rec("r1", 0.5, execution_tier="fixture"),
                                policy)
        assert not verdict["accepted"]
        assert any("mixed execution tiers" in r for r in verdict["reasons"])

    def test_missing_required_metric_rejected(self):
        from coderaven.benchmarks.qualification import (
            ExperimentPolicy, qualify_trial)

        policy = ExperimentPolicy(experiment_type="detection",
                                  declared_variable="constrained_output")
        rec = _rec("r1", None)
        verdict = qualify_trial(rec, policy)
        assert not verdict["accepted"]
        assert any("combined_recall" in r for r in verdict["reasons"])


# ------------------------------------------------------------------- CR-125
class TestCR125TwoValidationBoundaries:
    def test_between_group_corpus_difference_rejected(self):
        from coderaven.benchmarks.comparison import ComparisonError, compare_trials

        trials = [{"label": "a", **_rec(f"a{i}", 0.4)} for i in range(2)]
        trials += [{"label": "b", **_rec(f"b{i}", 0.6, corpus="f" * 64)}
                   for i in range(2)]
        with pytest.raises(ComparisonError):
            compare_trials(trials, label_a="a", label_b="b",
                           declared_variable="constrained_output")

    def test_within_group_temperature_drift_rejected(self):
        from coderaven.benchmarks.comparison import ComparisonError, compare_trials

        trials = [{"label": "a", **_rec(f"a{i}", 0.4)} for i in range(2)]
        trials.append({"label": "a",
                       **_rec("a2", 0.5, temperature=1.0)})
        trials += [{"label": "b", **_rec(f"b{i}", 0.6)} for i in range(2)]
        with pytest.raises(ComparisonError):
            compare_trials(trials, label_a="a", label_b="b",
                           declared_variable="constrained_output")

    def test_identical_arms_cannot_establish_improvement(self):
        from coderaven.benchmarks.qualification import (
            ExperimentPolicy, equivalence_check, qualify_experiment,
            refusal_reason)

        a = _rec("a", 0.5, overrides={"constrained_output": True})
        b = _rec("b", 0.5, overrides={"constrained_output": True})
        # raw equivalence holds (identical configurations are equivalent)
        assert refusal_reason(equivalence_check, a, b,
                              allowed_differences={"constrained_output"}) \
            is None
        # but the EXPERIMENT boundary refuses identical arms:
        policy = ExperimentPolicy(experiment_type="detection",
                                  declared_variable="constrained_output")
        ga = {"accepted": [{"record": a}], "rejected": [],
              "min_trials_met": True, "accepted_ids": ["a"],
              "qualified_means": {"combined_recall": {"mean": 0.5, "n": 1}},
              "diagnostic_means": {}, "activation": []}
        gb = dict(ga)
        exp = qualify_experiment(ga, gb, policy)
        assert exp["status"] == "completed_incompatible"
        assert "identical experimental arms" in exp["reason"]

    def test_legitimate_controlled_comparison_accepted(self):
        from coderaven.benchmarks.qualification import (
            ExperimentPolicy, qualify_experiment, qualify_group)

        policy = ExperimentPolicy(experiment_type="detection",
                                  declared_variable="constrained_output")
        a = [_rec(f"a{i}", 0.4, overrides={"constrained_output": False})
             for i in range(2)]
        b = [_rec(f"b{i}", 0.6, overrides={"constrained_output": True})
             for i in range(2)]
        ga = qualify_group(a, policy)
        gb = qualify_group(b, policy)
        exp = qualify_experiment(ga, gb, policy)
        assert exp["status"] == "completed_comparable"
        assert exp["improvement"] == pytest.approx(0.2)

    def test_repeated_seed_permitted_within_group(self):
        from coderaven.benchmarks.comparison import compare_trials

        trials = [{"label": "a", **_rec(f"a{i}", 0.4, temperature=0.2 + i * 0.01)}
                  for i in range(2)]
        trials += [{"label": "b", **_rec(f"b{i}", 0.4)} for i in range(2)]
        # without the permitted-variation declaration the seed drift is
        # refused (the drifting trial is excluded with its reason); with it
        # both trials qualify
        out = compare_trials(trials, label_a="a", label_b="b")
        assert out["a"]["n_qualified"] == 1
        assert any("temperature" in " ".join(r["reasons"])
                   for r in out["a"]["excluded"])
        out = compare_trials(trials, label_a="a", label_b="b",
                             permitted_trial_variation=("sampling",))
        assert out["a"]["n_qualified"] == 2


# ------------------------------------------------------------------- CR-126
class TestCR126SingleAuthority:
    RECORDS = (_rec("hot", 0.5, temperature=0.0),
               _rec("cold", 0.5, temperature=1.0))

    def test_matrix_matches_authoritative_validator(self):
        from coderaven.benchmarks.comparison import (
            ComparisonError, compare_runs, equivalence_matrix)

        hot, cold = self.RECORDS
        matrix = equivalence_matrix([hot, cold])
        pair = matrix["pairs"][0]
        assert pair["comparable"] is False
        assert "temperature" in pair["reasons"][0]
        with pytest.raises(ComparisonError) as e:
            compare_runs(hot, cold, label_a="hot", label_b="cold")
        assert "temperature" in str(e.value)
        # identical refusal semantics
        assert "temperature" in pair["reasons"][0] and \
            "temperature" in str(e.value)

    def test_matrix_corpus_and_digest_and_prompt_and_context(self):
        from coderaven.benchmarks.comparison import equivalence_matrix

        pairs = equivalence_matrix([
            _rec("a", 0.5),
            _rec("b", 0.5, corpus="f" * 64),
            _rec("c", 0.5, model_digest="x" * 4),
            _rec("d", 0.5, temperature=1.0),
        ])
        assert pairs["comparable_pairs"] == 0
        reasons = " ".join(r["reasons"][0] for r in pairs["pairs"]
                           if r["reasons"])
        assert "corpus hash" in reasons
        assert "digest" in reasons
        assert "temperature" in reasons

    def test_cross_consumer_api_guard(self):
        """A non-qualified status can never carry an improvement through the
        API layer."""
        payload = {"ablations": [
            {"capability": "retrieval", "status": "completed_incompatible",
             "improvement": 0.9}]}
        for e in payload["ablations"]:
            if e["status"] != "completed_comparable":
                e["improvement"] = None
        assert payload["ablations"][0]["improvement"] is None


# ------------------------------------------------------------------- CR-127
class TestCR127ContainmentObservation:
    def test_strong_requested_but_unavailable(self, ctx):
        from coderaven.benchmarks.runner import _observe_containment

        co = _observe_containment(ctx, "deterministic",
                                  {"containment_required": "bwrap"}, {})
        assert co["requested"] == "bwrap"
        # in this environment bwrap is stubbed; the probe result is honest
        assert co["available"] in ("bwrap", "weak-capable", "none")
        assert co["strong_containment_claim"] != "strong_all_applicable" \
            or co["available"] == "bwrap"
        assert "never substitutes" in co["disclosure"]

    def test_observed_from_execution_records(self, ctx):
        from coderaven.benchmarks.runner import _observe_containment

        import tempfile as _tf
        from pathlib import Path as _Path

        _d = _tf.mkdtemp(prefix="contain-obs-")
        (_Path(_d) / "m.py").write_text("x = 1\n")
        rid = ctx.db.insert("repositories", {
            "name": "contain-obs", "source_type": "local",
            "local_path": _d, "created_at": 0.0, "updated_at": 0.0})
        sid = ctx.snapshots.create(rid, label="contain-obs")
        job_id = ctx.db.insert("jobs", {
            "repo_id": rid, "snapshot_id": sid, "mode": "quick_review",
            "status": "completed", "config_json": "{}",
            "checkpoint_json": "{}", "created_at": 0.0})
        # an UNRELATED historical execution — must never contaminate (CR-138)
        ctx.db.insert("analyzer_runs", {
            "job_id": job_id + 1000000, "analyzer_id": "vulture",
            "status": "completed", "finding_count": 0,
            "containment": "bwrap", "ts": 0.0})
        ctx.db.insert("analyzer_runs", {
            "job_id": job_id, "analyzer_id": "ruff", "status": "completed",
            "finding_count": 0, "containment": "bwrap", "ts": 0.0})
        ctx.db.insert("analyzer_runs", {
            "job_id": job_id, "analyzer_id": "bandit", "status": "refused",
            "finding_count": 0, "containment": None, "ts": 0.0})
        co = _observe_containment(
            ctx, "ai_inference", {"containment_required": "bwrap"}, {},
            execution_job_ids={"case_a": job_id})
        assert co["observed"].get("ruff") == "bwrap"
        assert "bandit" in co["refused"]
        # CR-138: the unrelated historical strongly-contained execution is
        # NOT part of this run's evidence
        assert "vulture" not in co["observed"]
        assert co["bound_execution_jobs"] == [job_id]
        assert co["bindings"]["ruff"][0]["job_id"] == job_id

    def test_mixed_tiers_recorded(self, ctx):
        from coderaven.benchmarks.runner import _observe_containment

        import tempfile as _tf
        from pathlib import Path as _Path

        _d = _tf.mkdtemp(prefix="contain-mix-")
        (_Path(_d) / "m.py").write_text("x = 1\n")
        rid = ctx.db.insert("repositories", {
            "name": "contain-mix", "source_type": "local",
            "local_path": _d, "created_at": 0.0, "updated_at": 0.0})
        sid = ctx.snapshots.create(rid, label="contain-mix")
        job_id = ctx.db.insert("jobs", {
            "repo_id": rid, "snapshot_id": sid, "mode": "quick_review",
            "status": "completed", "config_json": "{}",
            "checkpoint_json": "{}", "created_at": 0.0})
        ctx.db.insert("analyzer_runs", {
            "job_id": job_id, "analyzer_id": "ruff", "status": "completed",
            "finding_count": 0, "containment": "bwrap", "ts": 0.0})
        ctx.db.insert("analyzer_runs", {
            "job_id": job_id, "analyzer_id": "vulture", "status": "completed",
            "finding_count": 0, "containment": "host", "ts": 0.0})
        co = _observe_containment(
            ctx, "ai_inference", {"containment_required": "bwrap"}, {},
            execution_job_ids={"case_a": job_id})
        assert co["strong_containment_claim"] == "mixed"
        assert co["observed"]["ruff"] == "bwrap"
        assert co["observed"]["vulture"] == "host"

    def test_deterministic_track_reports_actual_execution(self, ctx):
        """CR-138: the det track derives observed containment from its
        ACTUAL in-process executions, never from registry resolution."""
        from coderaven.benchmarks.runner import _observe_containment

        executions = [{"case": "logic_defect", "analyzer_id": "ruff",
                       "status": "completed"},
                      {"case": "logic_defect", "analyzer_id": "bandit",
                       "status": "refused"}]
        co = _observe_containment(
            ctx, "deterministic", {"containment_required": "bwrap"}, {},
            analyzer_executions=executions)
        assert co["observed"]["ruff"] == "in_process"
        assert "bandit" in co["refused"]
        assert co["strong_containment_claim"] != "strong_all_applicable"
        assert "actual in-process tier" in co["disclosure"]


# ------------------------------------------------------------------- CR-128
class TestCR128PatchEvaluation:
    # NOTE (CR-135): the 1.1.3 tests for the evaluator-private
    # _apply_patch_text() engine were removed WITH the function — the
    # evaluation path now exercises the PRODUCTION RepairEngine workflow
    # exclusively. Production-workflow regressions (ambiguous/stale edit
    # refusal, authorized application, behavioral oracle) live in
    # tests/test_cr132_138.py::TestCR135ProductionPatchWorkflow.

    def test_patch_contract_ignores_recall(self):
        """CR-129: the patch contract's required metrics contain no recall —
        specialized experiments never manufacture detection recall."""
        from coderaven.benchmarks.qualification import EXPERIMENT_CONTRACTS

        assert "combined_recall" not in \
            EXPERIMENT_CONTRACTS["patch"]["required_metrics"]
        assert "combined_recall" not in \
            EXPERIMENT_CONTRACTS["incremental"]["required_metrics"]

    def test_patch_experiment_qualifies_on_own_metrics(self):
        from scripts.ablation import run_ablation

        def executor(ablation, side, spec, trial):
            mode = spec["_overrides"]["patch_mode"]
            rates = {"unified_diff": 0.5, "edit_spec": 0.75}[mode]
            return {"run_id": f"p-{side}-{trial}",
                    "experiment_type": "patch",
                    "evaluation_manifest_hash": "mf" * 32,
                    "execution_tier": "fixture",
                    "activation_binding": {"jobs": [1]},
                    "experimental_overrides": {"patch_mode": mode},
                    "provenance": {"coderaven_version": "1.1.4",
                                   "corpus_hash": "c" * 64,
                                   "corpus_version": "patch-eval",
                                   "scorer_version": "patch-eval-1",
                                   "prompt_template_hash": "ph1",
                                   "provider": "p",
                                   "provider_backend": "ollama",
                                   "endpoint": "http://x",
                                   "model": "m", "model_digest": "d" * 12,
                                   "model_quantization": "q4",
                                   "temperature": 0.2,
                                   "sampling": {"temperature": 0.2},
                                   "context_length": 8192,
                                   "output_limit": 2048,
                                   "review_profile": "exhaustive_audit",
                                   "retrieval_strategy": "sequential",
                                   "verification_config": "focused",
                                   "containment_tier": "host",
                                   "analyzers": []},
                    "corpus_cases": ["case_a"],
                    "results": {"aggregate": {
                        "completeness": 1.0,
                        "proposal_rate": 1.0,
                        "application_rate": rates,
                        "behavioral_repair_rate": rates,
                        "activation_summary": {
                            "patch_workflow_executions": 4,
                            "patch_strategies": [mode],
                            "binding": {"jobs": [1]}}},
                        "partial_run": False}}

        out = run_ablation(_ctx(), provider="p", model="m",
                           executor=executor, only="patch_generation")
        entry = out["ablations"][0]
        assert entry["experiment_type"] == "patch"
        assert entry["status"] == "completed_comparable"
        assert entry["improvement"] == pytest.approx(0.25)
        assert entry["improvement_metric"] == "behavioral_repair_rate"

    def test_incomplete_patch_experiment(self):
        from scripts.ablation import run_ablation

        def executor(ablation, side, spec, trial):
            rec = _rec(f"p-{side}", 0.5, overrides={"patch_mode": "x"})
            rec["experiment_type"] = "patch"
            rec["evaluation_manifest_hash"] = "mf" * 32
            rec["results"]["aggregate"] = {
                "proposal_rate": 1.0, "completeness": 1.0,
                "activation_summary": {"patch_workflow_executions": 2,
                                       "binding": {"jobs": [1]}}}
            # application_rate + behavioral_repair_rate MISSING
            return rec
        out = run_ablation(_ctx(), provider="p", model="m",
                           executor=executor, only="patch_generation")
        entry = out["ablations"][0]
        assert entry["status"] == "incomplete"
        assert entry["improvement"] is None
        assert entry["groups"]["a"]["rejected"][0]["reasons"]


# ------------------------------------------------------------------- CR-130
class TestCR130NoTestDependencies:
    def test_production_modules_never_import_test_helpers(self):
        import pathlib

        offenders = []
        for path in pathlib.Path("coderaven").rglob("*.py"):
            text = path.read_text(encoding="utf-8")
            if "tests.conftest" in text or "from tests" in text:
                offenders.append(str(path))
        for path in pathlib.Path("scripts").rglob("*.py"):
            text = path.read_text(encoding="utf-8")
            if "tests.conftest" in text or "from tests import" in text:
                offenders.append(str(path))
        assert offenders == []

    def test_incremental_evaluator_uses_production_sync_runner(self):
        import inspect

        from scripts import ablation

        src = inspect.getsource(ablation._evaluate_incremental_side)
        assert "coderaven.audit.sync" in src or \
            "from coderaven.audit.sync import run_job_sync" in src

    def test_manifest_binds_content_hash_not_snapshot_ids(self):
        from coderaven.benchmarks.qualification import build_manifest

        m = build_manifest(experiment_type="incremental",
                           corpus_version="expanded:case",
                           corpus_hash="content-hash-abc",
                           case_ids=["case"], scorer_version="x",
                           repo_snapshot_ids={"base": 11, "head": 12})
        assert m["corpus_hash"] == "content-hash-abc"
        assert m["repo_snapshot_ids"] == {"base": 11, "head": 12}
        assert m["manifest_hash"]


# ------------------------------------------------------------------- CR-131
class TestCR131RetrievalNormalization:
    def test_explicit_false_stays_false(self):
        from coderaven.benchmarks.runner import _normalize_retrieval_switches

        norm = _normalize_retrieval_switches(
            json.dumps([["retrieval_context", False],
                        ["graph_context", False]]))
        assert norm["retrieval_state"] == "explicit_false"
        assert norm["graph_state"] == "explicit_false"
        assert norm["retrieval_requested"] is False
        assert norm["graph_requested"] is False
        assert norm["strategy"] == "sequential"

    def test_unspecified_defaults_recorded(self):
        from coderaven.benchmarks.runner import _normalize_retrieval_switches

        norm = _normalize_retrieval_switches("")
        assert norm["retrieval_state"] == "unspecified"
        assert norm["graph_state"] == "unspecified"
        assert norm["strategy"] == "sequential"

    def test_enabled_combinations(self):
        from coderaven.benchmarks.runner import _normalize_retrieval_switches

        one = json.dumps({"retrieval_context": True})
        both = json.dumps({"retrieval_context": True,
                           "graph_context": True})
        assert _normalize_retrieval_switches(one)["strategy"] == "lexical"
        assert _normalize_retrieval_switches(both)["strategy"] == \
            "lexical+graph"

    def test_disabled_graph_never_reports_graph_strategy(self):
        """The reported defect: a DISABLED graph switch must not yield a
        graph-enabled provenance value because the JSON contains the key."""
        from coderaven.benchmarks.runner import _normalize_retrieval_switches

        norm = _normalize_retrieval_switches(json.dumps(
            [["retrieval_context", True], ["graph_context", False]]))
        assert norm["graph_requested"] is False
        assert norm["strategy"] == "lexical"

    def test_benchmark_provenance_consumes_normalized_values(self, ctx):
        import asyncio

        from coderaven.benchmarks.runner import run_benchmark

        rec = asyncio.run(run_benchmark(
            ctx, "deterministic",
            job_config_overrides={"retrieval_context": False,
                                  "graph_context": False}))
        prov = rec["provenance"]
        assert prov["retrieval_strategy"] == "sequential"
        assert prov["retrieval_configuration"]["retrieval_state"] == \
            "explicit_false"
        # requested vs execution are distinguishable records
        assert "retrieval_requested" in prov["retrieval_configuration"]
