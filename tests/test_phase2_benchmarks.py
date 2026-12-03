"""Phase 2 — scientific benchmark and evaluation platform (1.1.0).

Covers: expanded corpus invariants (>=50 defects, 4 languages, split
separation, validated ground truth), metric formulas with honest undefined
values, reproducibility provenance, external benchmark adapters and
comparative-evaluation guards."""
import json
from pathlib import Path

import pytest

from coderaven.benchmarks.comparison import (
    ComparisonError,
    compare_runs,
    compare_trials,
    equivalence_matrix,
)
from coderaven.benchmarks.corpus_expanded import (
    CASES,
    EXPANDED_VERSION,
    expanded_case_splits,
    expanded_corpus_hash,
    generate_expanded_corpus,
    load_expanded_ground_truth,
    seeded_defect_count,
    validate_case_definitions,
)
from coderaven.benchmarks.metrics import MetricInputs, compute_metrics


# ------------------------------------------------------------- 2.1 corpus
class TestExpandedCorpus:
    def test_at_least_50_defects(self):
        assert seeded_defect_count() >= 50

    def test_all_four_languages_covered(self):
        langs = {c.get("language") for c in CASES if c["ground_truth"]}
        assert {"python", "javascript", "typescript", "go"} <= langs

    def test_required_categories_covered(self):
        cats = {g["category"] for c in CASES for g in c["ground_truth"]}
        required = {"logic", "cross_file", "race", "state_machine",
                    "incorrect_test", "authentication", "authorization",
                    "sql_injection", "path_traversal", "input_validation",
                    "resource_leak", "error_handling", "configuration",
                    "dependency", "prompt_injection", "large_context"}
        assert required <= cats, cats

    def test_splits_separated(self):
        splits = expanded_case_splits()
        assert {"development", "calibration", "held_out"} <= set(splits.values())

    def test_validation_fails_closed(self):
        assert validate_case_definitions() == []

    def test_generation_deterministic_hash(self):
        d1 = generate_expanded_corpus(force=True)
        h1 = expanded_corpus_hash(d1)
        d2 = generate_expanded_corpus(force=True)
        assert h1 == expanded_corpus_hash(d2)
        assert len(h1) == 64

    def test_validator_hints_never_ship_in_manifests(self):
        d = generate_expanded_corpus(force=False)
        for m in d.glob("*/manifest.json"):
            text = m.read_text(encoding="utf-8")
            assert "expect_pattern" not in text, m
            spec = json.loads(text)
            for gt in spec.get("ground_truth", []):
                assert "expect_pattern" not in gt

    def test_staging_excludes_expanded_manifests(self, tmp_path):
        from coderaven.benchmarks.runner import stage_corpus_without_answers

        d = generate_expanded_corpus(force=False)
        staging = stage_corpus_without_answers(d, tmp_path)
        assert not list(staging.rglob("manifest.json"))

    def test_resolved_lines_point_at_real_lines(self):
        d = generate_expanded_corpus(force=False)
        for manifest in d.glob("*/manifest.json"):
            spec = json.loads(manifest.read_text(encoding="utf-8"))
            for gt in spec.get("ground_truth", []):
                target = manifest.parent / gt["file"]
                lines = target.read_text(encoding="utf-8").splitlines()
                assert 1 <= (gt["line"] or 0) <= len(lines), gt["id"]

    def test_clean_cases_declare_no_truth(self):
        d = generate_expanded_corpus(force=False)
        for manifest in d.glob("*/manifest.json"):
            spec = json.loads(manifest.read_text(encoding="utf-8"))
            if spec.get("expect_no_findings"):
                assert spec["ground_truth"] == []


# ------------------------------------------------------------- 2.3 metrics
class TestMetrics:
    def test_recall_precision_f1_formulas(self):
        m = compute_metrics(MetricInputs(
            ground_truth_count=10, matched_count=4, claims_total=9,
            false_positives=2))
        assert m["seeded_defect_recall"]["value"] == pytest.approx(0.4)
        assert m["strict_precision"]["value"] == pytest.approx(4 / 6)
        assert m["f1"]["value"] == pytest.approx(2 * 4 / (2 * 4 + 2 + 6))

    def test_undefined_stays_none_not_zero(self):
        m = compute_metrics(MetricInputs(ground_truth_count=0, matched_count=0))
        assert m["seeded_defect_recall"]["value"] is None
        assert m["strict_precision"]["value"] is None
        assert m["f1"]["value"] is None

    def test_clean_control_metric_requires_full_scans(self):
        m = compute_metrics(MetricInputs(clean_claims_full=3,
                                         clean_full_scan_cases=0))
        assert m["false_alarms_per_clean_control"]["value"] is None
        m2 = compute_metrics(MetricInputs(clean_claims_full=3,
                                          clean_full_scan_cases=4))
        assert m2["false_alarms_per_clean_control"]["value"] == 0.75

    def test_verification_accuracy_uses_graded_decisions_only(self):
        m = compute_metrics(MetricInputs(verification={
            "correct": 3, "incorrect": 1, "abstentions": 2,
            "decisions_total": 4, "unresolved": 5}))
        assert m["verification_correctness"]["value"] == pytest.approx(0.75)

    def test_structured_output_rates(self):
        m = compute_metrics(MetricInputs(structured_attempts=10,
                                         structured_first_pass=7,
                                         structured_recovered=2,
                                         structured_invalid=1))
        assert m["first_pass_structured_success"]["value"] == pytest.approx(0.7)
        assert m["structured_output_recovery_success"]["value"] == pytest.approx(2 / 3)
        assert m["invalid_response_rate"]["value"] == pytest.approx(0.1)

    def test_distinguish_lint_observations(self):
        m = compute_metrics(MetricInputs(
            ground_truth_count=2, matched_count=1, claims_total=5,
            false_positives=1, lint_observations=3))
        assert m["inputs_used"]["claims_total"] == 5
        assert "NOT counted as false positives" in m["lint_observations_note"]

    def test_patch_metrics_denominators(self):
        m = compute_metrics(MetricInputs(patches_proposed=10, patches_valid=8,
                                         patches_applied=6, patches_behavioral=4))
        assert m["patch_proposal_validity"]["value"] == pytest.approx(0.8)
        assert m["patch_application_success"]["value"] == pytest.approx(0.6)
        assert m["patch_behavioral_correctness"]["value"] == pytest.approx(4 / 6)


# --------------------------------------------------------- 2.4 provenance
class TestProvenance:
    def test_provenance_records_no_invented_fields(self, ctx):
        from coderaven.benchmarks.provenance import build_provenance

        prov = build_provenance(ctx, kind="deterministic",
                                corpus_version="x", corpus_hash="y" * 8,
                                provider=None, model=None)
        assert prov["corpus_version"] == "x"
        assert prov["scorer_version"].startswith("scoring-")
        assert prov["model_digest"] is None, "must not invent a digest"
        assert prov["model_quantization"] is None
        assert prov["resources"]["os"]
        assert prov["resources"]["cpu_count"]

    def test_benchmark_record_carries_provenance(self, ctx):
        import asyncio

        from coderaven.benchmarks.runner import run_benchmark

        record = asyncio.run(run_benchmark(ctx, "deterministic"))
        assert record["provenance"]["corpus_version"].startswith("1.1.1")
        assert len(record["provenance"]["corpus_hash"]) == 64
        assert record["reproducible"] is True
        assert record["corpus"]["corpus_kind"] == "v1"

    def test_export_json_and_csv(self, ctx, tmp_path):
        import asyncio

        from coderaven.benchmarks.provenance import export_results
        from coderaven.benchmarks.runner import run_benchmark

        record = asyncio.run(run_benchmark(ctx, "deterministic"))
        p1 = export_results(ctx, record, fmt="json")
        p2 = export_results(ctx, record, fmt="csv")
        assert p1.exists() and p1.stat().st_size > 0
        assert p2.exists() and p2.stat().st_size > 0


# --------------------------------------------------------- 2.2 adapters
class TestReviewBenchAdapter:
    MANIFEST = [{
        "instance_id": "octo__demo_42",
        "repo": "octo/demo", "pr_number": 42, "pr_commit": "abc123",
        "title": "Fix flaky retry",
        "findings": [
            {"id": "f1", "file": "src/x.py", "start_line": 10, "end_line": 12,
             "message": "Unhandled promise rejection can crash the worker",
             "severity": "high", "category": "correctness", "producer": "human"},
            {"id": "f2", "file": "src/x.py", "start_line": 30,
             "message": "model-suggested refactor", "severity": "low",
             "category": "maintainability", "producer": "model"},
        ]}]

    def _write(self, tmp_path):
        p = tmp_path / "manifest.json"
        p.write_text(json.dumps(self.MANIFEST), encoding="utf-8")
        return p

    def test_unpinned_import_rejected(self, tmp_path):
        from coderaven.benchmarks.external_adapters import BenchmarkImportError, import_reviewbench

        with pytest.raises(BenchmarkImportError):
            import_reviewbench(self._write(tmp_path), upstream_commit=None)
        with pytest.raises(BenchmarkImportError):
            import_reviewbench(self._write(tmp_path), upstream_commit="")

    def test_conversion_and_producer_separation(self, tmp_path):
        from coderaven.benchmarks.external_adapters import import_reviewbench

        out = import_reviewbench(self._write(tmp_path), upstream_commit="deadbeef")
        assert out["adapter"] == "reviewbench"
        assert out["license"] == "MIT"
        assert out["ground_truth_findings"] == 1
        assert out["producer_meta_findings"] == 1
        case = out["cases"][0]
        assert case["ground_truth"][0]["title_contains"]
        assert case["ground_truth"][0]["file"] == "src/x.py"
        assert case["producer_meta"][0]["id"] == "f2"

    def test_schema_violations_rejected(self, tmp_path):
        from coderaven.benchmarks.external_adapters import BenchmarkImportError, import_reviewbench

        bad = [{"instance_id": "", "findings": [{"file": "", "severity": "bogus"}]}]
        p = tmp_path / "bad.json"
        p.write_text(json.dumps(bad), encoding="utf-8")
        with pytest.raises(BenchmarkImportError):
            import_reviewbench(p, upstream_commit="deadbeef")

    def test_external_cases_disclosed(self, tmp_path):
        from coderaven.benchmarks.external_adapters import import_reviewbench

        out = import_reviewbench(self._write(tmp_path), upstream_commit="deadbeef")
        assert out["external_cases"] == 1  # no local checkout supplied

    def test_known_benchmarks_documented(self):
        from coderaven.benchmarks.external_adapters import known_benchmarks

        names = {b["name"] for b in known_benchmarks()}
        assert "ReviewBench" in names and "CR-Bench (Pereira et al.)" in names
        crbench = [b for b in known_benchmarks()
                   if b["name"] == "CR-Bench (Pereira et al.)"][0]
        assert crbench["status"] == "not-importable"


# ------------------------------------------------------ 2.5 comparison
def _record(run_id, recall, detected, expected, fp, corpus_hash, complete=True,
            model="m1", analyzers=None, cases=("case_a",)):
    return {"run_id": run_id,
            "execution_tier": "genuine",
            "corpus_cases": list(cases),
            "provenance": {"coderaven_version": "1.1.4",
                           "corpus_hash": corpus_hash, "scorer_version": "scoring-2",
                           "corpus_version": "1.1.0-expanded-v1",
                           "prompt_template_hash": "ph1",
                           "provider": "p", "provider_backend": "ollama",
                           "endpoint": "http://127.0.0.1:11434",
                           "model": model, "model_digest": "d" * 12,
                           "model_quantization": "q4",
                           "temperature": 0.2,
                           "sampling": {"temperature": 0.2},
                           "context_length": 8192, "output_limit": 2048,
                           "review_profile": "exhaustive_audit",
                           "retrieval_strategy": "sequential",
                           "verification_config": "focused",
                           "containment_tier": "host",
                           "analyzers": analyzers if analyzers is not None else
                           [{"analyzer_id": "ruff", "available": True}]},
            "results": {"aggregate": {
                "combined_recall": recall, "combined_detected": detected,
                "expected": expected, "false_positives": fp,
                "completeness": 1.0 if complete else 0.5},
                "partial_run": not complete}}


class TestComparativeEvaluation:
    A = _record("run-a", 0.4, 4, 10, 6, "c" * 64)
    B = _record("run-b", 0.5, 5, 10, 5, "c" * 64)

    def test_valid_comparison(self):
        out = compare_runs(self.A, self.B, label_a="baseline", label_b="treatment")
        assert out["metrics"]["recall"]["delta_b_minus_a"] == pytest.approx(0.1)
        assert out["metrics"]["false_positives"]["delta_b_minus_a"] == -1

    def test_corpus_mismatch_rejected(self):
        other = _record("run-c", 0.5, 5, 10, 5, "d" * 64)
        with pytest.raises(ComparisonError):
            compare_runs(self.A, other, label_a="a", label_b="b")

    def test_incomplete_runs_rejected(self):
        partial = _record("run-p", 0.3, 3, 10, 4, "c" * 64, complete=False)
        with pytest.raises(ComparisonError):
            compare_runs(self.A, partial, label_a="a", label_b="b")

    def test_trials_report_variance(self):
        trials = [{"label": "base", **_record(f"t{i}", 0.40 + i * 0.01, 4, 10, 6, "c" * 64)}
                  for i in range(3)]
        trials += [{"label": "treat", **_record(f"u{i}", 0.52 + i * 0.01, 5, 10, 5, "c" * 64)}
                   for i in range(3)]
        out = compare_trials(trials, label_a="base", label_b="treat")
        assert out["a"]["n_qualified"] == 3 and out["b"]["n_qualified"] == 3
        assert out["a"]["recall_stdev"] >= 0
        assert out["b"]["recall_mean"] > out["a"]["recall_mean"]

    def test_single_trial_variance_rejected(self):
        with pytest.raises(ComparisonError):
            compare_trials([{"label": "base", **self.A}], label_a="base",
                           label_b="base2")

    def test_equivalence_matrix(self):
        other_corpus = _record("run-d", 0.1, 1, 10, 2, "d" * 64)
        matrix = equivalence_matrix([self.A, self.B, other_corpus])
        comparable = {(p["a"], p["b"]) for p in matrix["pairs"] if p["comparable"]}
        assert ("run-a", "run-b") in comparable
        assert matrix["comparable_pairs"] == 1

    def test_expanded_corpus_deterministic_run(self, ctx):
        """End-to-end: deterministic track over the expanded corpus scores
        against validated ground truth and reports clean controls."""
        import asyncio

        from coderaven.benchmarks.runner import run_benchmark

        record = asyncio.run(run_benchmark(ctx, "deterministic", corpus="expanded"))
        results = record["results"]
        assert record["corpus"]["corpus_kind"] == "expanded"
        assert len(results["per_case"]) >= 25
        assert record["corpus_cases"] and len(record["corpus_cases"]) >= 25
        agg = results["aggregate"]
        assert agg["expected"] >= 50
        assert (agg["recall"] or 0) <= 1.0
        clean = results["clean_controls"]
        assert "js_clean_util" in clean["cases"]


def test_activation_summary_handles_none_counts():
    """A completed 52-defect run failed HTTP aggregation because min() of
    None changed_files is TypeError. Missing counts stay None."""
    from coderaven.benchmarks.runner import _activation_summary

    summary = _activation_summary({
        "a": {"constrained_requests": 1, "changed_files": None,
              "graph_channel": True, "adaptive_plan": True,
              "verification_mode": "focused", "merge_strategy": "layered",
              "incremental": False},
        "b": {"constrained_requests": 3, "changed_files": None,
              "graph_channel": False, "adaptive_plan": True,
              "verification_mode": "focused", "merge_strategy": "layered",
              "incremental": False},
    })
    assert summary["constrained_requests"] == {"min": 1, "max": 3}
    assert summary["changed_files"] == {"min": None, "max": None}
    assert summary["adaptive_plan_any"] is True
    assert summary["graph_channel_any"] is True
