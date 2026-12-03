"""Independent RC7 controls for evidence intervals, benchmark math and ownership."""
import random
from itertools import permutations
from types import SimpleNamespace

from coderaven.agents.context import ContextBuilder
from coderaven.audit.findings import validate_location
from coderaven.benchmarks import corpus
from coderaven.benchmarks.metrics import MetricInputs, compute_metrics
from coderaven.benchmarks.scoring import maximum_matching
from coderaven.config import Config
from coderaven.repo.index import Indexer
from coderaven.repo.languages import physical_line_count, physical_lines
from coderaven.repo.retrieval import RetrievedChunk, SourceRetriever
from coderaven.testing.runners import TestRunner as AuditTestRunner


def test_physical_extent_and_capped_retrieval(tmp_path):
    (tmp_path / "one.py").write_text("one\n")
    assert physical_lines("a\rb\r\nc\n\u2028literal") == ["a", "b", "c", "\u2028literal"]
    assert physical_line_count("a\rb\r\nc\n\u2028literal") == 4
    assert physical_line_count("") == 0
    assert validate_location({"file_path": "one.py", "line_start": 2}, {"one.py"}, tmp_path)
    assert validate_location({"file_path": "one.py", "line_start": 1}, {"one.py"}, tmp_path) is None
    for newline in ("\n", "\r\n", "\r"):
        source = f"function alpha() {{ return 1; }}{newline}function beta() {{ return 2; }}{newline}"
        symbols = Indexer._tree_sitter_symbols("fixture.js", source, "javascript")
        if symbols:
            assert [symbol["line_start"] for symbol in symbols] == [1, 2]
    r = SourceRetriever.__new__(SourceRetriever)
    r.search = lambda *a, **kw: [RetrievedChunk(path="sample.py", start_line=1, end_line=100,
        total_lines=100, content=("x" * 99 + "\n") * 100, score=1, channels=["fixture"], complete=True)]
    section = r.build_focused_context(query="fixture", token_budget=1000)["sections"][0]
    assert section["end_line"] == len(section["content"].splitlines()) == 40


def test_absent_context_stays_unresolved():
    def absent(*args):
        raise FileNotFoundError("fixture")
    context = ContextBuilder(SimpleNamespace(file_content=absent), Config().audit)
    batches = context.build_batches(1, ["missing.py"], provider_name=None,
                                    model_context=8192, context_reserve=.5)
    assert not batches.complete
    assert batches.accounting.omitted_paths == ["missing.py"]


def test_corpus_repairs_missing_manifest(tmp_path, monkeypatch):
    root = tmp_path / "corpus"
    (root / "partial").mkdir(parents=True)
    monkeypatch.setattr(corpus, "CORPUS_DIR", root)
    assert corpus.generate_corpus() == root
    manifest = root / "clean_control" / "manifest.json"
    before = manifest.read_bytes()
    manifest.unlink()
    corpus.generate_corpus()
    assert manifest.read_bytes() == before
    assert len(list(root.glob("*/manifest.json"))) == len(corpus.CASES)


def test_matching_minimum_distance_oracle_and_unknown_metric():
    assert compute_metrics(MetricInputs(structured_attempts=10, structured_recovered=3))[
        "structured_output_recovery_success"]["value"] is None
    rng = random.Random(710)  # noqa: S311 - deterministic fixture
    for _ in range(150):
        claims = [rng.randint(1, 25) for _ in range(4)]
        truth = [rng.randint(1, 25) for _ in range(4)]

        def rank(order):
            costs = [abs(a-b) for a, b in zip(claims, order, strict=True) if abs(a-b) <= 5]
            return len(costs), -sum(costs)

        expected = max(map(rank, permutations(truth)))
        result = maximum_matching(
            [{"uid": str(i), "file_path": "a.py", "line_start": n, "category": "fixture"}
             for i, n in enumerate(claims)],
            [{"file": "a.py", "line": n, "category": "fixture"} for n in truth])
        assert (len(result), -sum(row[2] for row in result)) == expected


def test_same_job_runner_can_materialize_twice(tmp_path):
    snapshots = tmp_path / "snapshots"
    (snapshots / "1").mkdir(parents=True)
    runner = AuditTestRunner(Config().testing, snapshots, tmp_path, tmp_path)
    for _ in range(2):
        assert runner.run_all(1, 1, False)[0].status == "skipped"
    assert len(list(runner.work_dir.glob("job-1-*/worktree"))) == 2
