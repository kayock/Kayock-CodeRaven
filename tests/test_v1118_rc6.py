"""RC6 engineering controls using fixture data only."""
import itertools
import json
import logging

from coderaven.ai.structured import parse_structured
from coderaven.analyzers.base import parse_json_output
from coderaven.api.routes_integrations import AnalyzerProbeRequest
from coderaven.benchmarks.metrics import MetricInputs, aggregate_metrics, compute_metrics
from coderaven.benchmarks.scoring import score_findings
from coderaven.core.logging_setup import setup_logging


def test_analyzer_noisy_arrays_and_schema():
    assert AnalyzerProbeRequest(repository_id=1, analyzers=[]).analyzer_consent == []
    assert parse_json_output('note\n[{"x":1},{"x":2}]\nnotice') == [{"x": 1}, {"x": 2}]
    assert parse_json_output("note\n[]\nnotice") == []
    assert parse_json_output('[INFO] notice\n[broken, {"x": 2}]') is None
    assert parse_json_output('note\n[{"x":1},\nnotice') is None


def test_metrics_macro_and_micro_are_distinct():
    cases = [compute_metrics(MetricInputs(matched_count=m, ground_truth_count=n))
             for m, n in ((1, 2), (2, 4), (3, 6))]
    assert all(c["strict_precision"]["value"] is None for c in cases)
    assert aggregate_metrics(cases)["seeded_defect_recall"] == 0.5
    for first, second in itertools.product(range(4), repeat=2):
        values = [compute_metrics(MetricInputs(matched_count=m, ground_truth_count=n))
                  for m, n in ((first, 3), (second, 7))]
        assert aggregate_metrics(values)["micro_seeded_defect_recall"] == (first + second) / 10


def test_info_row_has_no_effect_on_scoring():
    def claim(rank, line, uid):
        return {"severity": rank, "line_start": line, "uid": uid,
                "file_path": "a.py", "category": "fixture"}

    scoring = [claim("high", 1, "a"), claim("high", 2, "b")]
    ground_truth = [{"file": "a.py", "line": 1, "category": "fixture"}] * 2
    assert score_findings(scoring, ground_truth) == score_findings(
        [claim("info", 1, "i"), *scoring], ground_truth)


def test_structured_punctuation_survives_repair():
    value = 'smart “quote” and \u2603 and \\ and ,} and // and "\n'
    payload = json.dumps({"evidence": value}, ensure_ascii=False)
    assert parse_structured(payload[:-1] + ",}") == {"evidence": value}


def test_logging_closes_detached_file(tmp_path):
    root = logging.getLogger()
    old = root.handlers[:]
    level = root.level
    try:
        # Leave pytest-owned handlers out of the production reconfiguration.
        for handler in old:
            root.removeHandler(handler)
        setup_logging(log_file=str(tmp_path / "first.log"))
        detached = next(h for h in root.handlers if isinstance(h, logging.FileHandler))
        setup_logging(log_file=str(tmp_path / "second.log"))
        assert detached.stream is None
    finally:
        for handler in root.handlers[:]:
            root.removeHandler(handler)
            handler.close()
        for handler in old:
            root.addHandler(handler)
        root.setLevel(level)
