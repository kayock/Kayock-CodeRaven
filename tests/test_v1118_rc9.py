"""RC9 repair contracts exercised with disposable repositories and artifacts."""
from concurrent.futures import ProcessPoolExecutor
import difflib
import json
import subprocess
from pathlib import Path
from tempfile import mkdtemp
from types import SimpleNamespace
from unittest.mock import patch

from coderaven.agents import evidence
from coderaven.audit.repair import PatchProposal, RepairEngine
from coderaven.benchmarks.corpus import _complete_corpus, _publish_corpus
from coderaven.benchmarks.qualification import ExperimentPolicy, qualify_group
from coderaven.db.database import Database
from coderaven.reports.common import _report_scratch, recover_report_files
from scripts.gen_regression_report import main


def test_malformed_benchmark_measurements_stay_unknown():
    policy = ExperimentPolicy(experiment_type="detection", declared_variable="none")
    records = [{"results": {"aggregate": {"completeness": "bad", "combined_recall": value}}}
               for value in ("unknown", float("nan"), True, None, 0)]
    result = qualify_group(records, policy)
    assert not result["accepted"]
    assert result["diagnostic_means"]["combined_recall"] == {"mean": 0.0, "n_recorded": 1}
    assert qualify_group(records[:-1], policy)["diagnostic_means"]["combined_recall"]["mean"] is None


def _generate(destination, force=True):
    def populate(root):
        case = root / "case"
        case.mkdir()
        (case / "manifest.json").write_text('{"corpus_version":"fixture"}')
        (case / "example.py").write_text("answer = 42\n")

    return _publish_corpus(destination, "fixture", {"case": {"example.py"}}, populate, force=force)


def test_corpus_concurrent_publication_and_recovery(tmp_path):
    destination = tmp_path / "corpus"
    with ProcessPoolExecutor(2) as pool:
        assert list(pool.map(_generate, [destination, destination])) == [destination, destination]
    expected = {"case": {"example.py"}}
    assert _complete_corpus(destination, "fixture", expected)
    backup = destination.with_name(".corpus.previous")
    destination.rename(backup)
    abandoned = tmp_path / ".corpus.build-abandoned"
    abandoned.mkdir()
    assert _generate(destination, False) == destination
    assert _complete_corpus(destination, "fixture", expected)
    assert not backup.exists() and not abandoned.exists()


def test_report_recovery_keeps_active_scratch(tmp_path):
    db = Database(tmp_path / "db.sqlite")
    try:
        abandoned = Path(mkdtemp(prefix=".report-", dir=tmp_path))
        (abandoned / "partial").touch()
        with _report_scratch(db, tmp_path) as active:
            recover_report_files(db, tmp_path)
            assert active.is_dir() and not abandoned.exists()
        assert not active.exists()
    finally:
        db.close()


def test_truncated_evidence_is_observation_only():
    run = {"artifact_hashes_json": '{"truncated":true}', "status": "completed", "exit_code": 0}
    assertion = {"id": "fixture", "kind": "defect", "evaluator": "output_contains",
                 "params": {"needle": "marker"}}
    with patch.object(evidence, "_read_captured", return_value=("partial prefix", "", [])):
        result = evidence.evaluate_spec({"assertions": [assertion]}, run, None)
    assert result["classification"] == "inconclusive"
    assert result["results"][0]["result"] == "not_run"
    assert result["results"][0]["capture_complete"] is False
    with patch.object(evidence, "_read_captured", return_value=("marker", "", [])):
        result = evidence.evaluate_assertion(assertion, run, None)
    assert result["result"] == "matched" and "truncated" in result["observed_fact"]


def test_canonical_patch_for_existing_empty_file(tmp_path):
    snapshot = SimpleNamespace(files=lambda _: [{"path": "empty.py"}], file_content=lambda *_: "")
    body = "".join(difflib.unified_diff([], ["answer = 42\n"], "a/empty.py", "b/empty.py"))
    plan = PatchProposal(root_cause="empty fixture",
                         files=[{"path": "empty.py", "action": "modify", "unified_diff": body}])
    engine = RepairEngine(None, snapshot, None, None, tmp_path)
    assert not engine._validate_diffs(plan, 1)
    (tmp_path / "empty.py").touch()
    patch_path = tmp_path / "change.diff"
    patch_path.write_text(body)
    for options in (("--check",), ()):
        subprocess.run(["git", "apply", *options, str(patch_path)], cwd=tmp_path,
                       check=True, capture_output=True)
    assert (tmp_path / "empty.py").read_text() == "answer = 42\n"


def test_nested_junit_counts_leaf_testcases_once(tmp_path):
    source, output = tmp_path / "input.xml", tmp_path / "result.json"
    source.write_text("""<testsuites><testsuite tests="4"><testsuite tests="4">
        <testcase name="ok"/><testcase name="failed"><failure/></testcase>
        <testcase name="error"><error/></testcase><testcase name="skip"><skipped/></testcase>
        </testsuite></testsuite></testsuites>""")
    main(str(source), str(output))
    assert json.loads(output.read_text())["totals"] == {
        "tests": 4, "passed": 1, "failures": 1, "errors": 1, "skipped": 1}
