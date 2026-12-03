import pytest

from coderaven.benchmarks.metrics import MetricInputs, compute_metrics
from coderaven.agents.context import ContextBuilder
from coderaven.repo.index import Indexer, safe_read


def test_ir016_false_alarms_are_per_control():
    metrics = compute_metrics(MetricInputs(clean_claims_full=6,
                                          clean_full_scan_cases=3))
    assert metrics["false_alarms_per_clean_control"]["value"] == 2.0


def test_f1_includes_false_negatives():
    metrics = compute_metrics(MetricInputs(ground_truth_count=10,
                                          matched_count=2,
                                          false_positives=0))
    assert metrics["seeded_defect_recall"]["value"] == 0.2
    assert metrics["strict_precision"]["value"] == 1.0
    assert metrics["f1"]["value"] == pytest.approx(1 / 3)


def test_js_side_effect_import_after_newline():
    deps = Indexer._js_deps("src/app.js", "const x = 1\nimport './polyfill.js';\n")
    assert [d["module"] for d in deps] == ["./polyfill.js"]


def test_all_go_import_blocks_are_processed():
    source = 'package p\nimport (\n "fmt"\n)\nimport (\n alias "example/x"\n)\n'
    deps = Indexer._go_deps("main.go", source)
    assert {d["module"] for d in deps} == {"fmt", "example/x"}


def test_nested_function_is_not_method():
    symbols = Indexer._python_symbols(
        "x.py", "def outer():\n    def inner():\n        pass\n")
    assert [(s["name"], s["kind"]) for s in symbols] == [
        ("outer", "function"), ("outer.inner", "function")]


def test_nested_function_inside_method_is_not_method():
    symbols = Indexer._python_symbols(
        "x.py",
        "class Service:\n"
        "    def method(self):\n"
        "        def callback():\n"
        "            pass\n")
    assert [(s["name"], s["kind"]) for s in symbols] == [
        ("Service", "class"),
        ("Service.method", "method"),
        ("Service.method.callback", "function"),
    ]


def test_ir042_safe_read_is_bounded(tmp_path, monkeypatch):
    target = tmp_path / "large.txt"
    target.write_bytes(b"abcdef" * 100_000)

    def whole_file_read_forbidden(_self):
        raise AssertionError("safe_read must not allocate the whole file")

    monkeypatch.setattr(type(target), "read_bytes", whole_file_read_forbidden)
    assert safe_read(tmp_path, "large.txt", max_bytes=7) == "abcdefa"
    assert safe_read(tmp_path, "large.txt", max_bytes=0) == ""
    with pytest.raises(ValueError):
        safe_read(tmp_path, "large.txt", max_bytes=-1)


def test_architecture_components_report_languages():
    arch = Indexer.architecture_map(["src/a.py", "src/b.js"], [])
    assert arch["components"]["src"]["languages"] == ["JavaScript", "Python"]


def test_ir046_context_ranges_read_source_once(monkeypatch):
    from coderaven.agents import context

    split = context.physical_lines
    splits = []

    def count(source, *, keepends=False):
        splits.append(source)
        return split(source, keepends=keepends)

    monkeypatch.setattr(context, "physical_lines", count)

    class CountingSnapshot:
        def __init__(self):
            self.calls = 0
            self.source = "one\ntwo\nthree\nfour\n"

        def file_content(self, snapshot_id, path):
            self.calls += 1
            return self.source

    snapshot = CountingSnapshot()
    builder = ContextBuilder.__new__(ContextBuilder)
    builder.snap = snapshot
    group = [
        {"id": "a:1", "path": "a.py", "start": 1, "end": 2},
        {"id": "a:2", "path": "a.py", "start": 3, "end": 4},
    ]
    batch = builder.assemble_group(1, group, "", "", "")
    assert snapshot.calls == 1
    assert splits == [snapshot.source]
    assert [f.content for f in batch.files] == ["one\ntwo\n", "three\nfour\n"]


@pytest.mark.parametrize(("before", "after"), [
    ("alpha\n-- old", "alpha\n++ new"),
    ("alpha\r\n-- old\r\n", "alpha\r\n++ new\r\n"),
    ("alpha\r\nbeta\n-- old\r", "alpha\r\nbeta\n++ new"),
    ("one\u2028old\n", "one\u2028new\n"),
    ("alpha\nbeta", "alpha\nbeta\n"),
    ("alpha\nbeta\n", "alpha\nbeta"),
])
def test_generated_patch_round_trips_exact_bytes(tmp_path, before, after):
    import subprocess

    from coderaven.audit.patch_edits import generate_unified_diff
    from coderaven.audit.repair import _parse_unified_diff, _check_hunk_applicability

    target = tmp_path / "sample.txt"
    target.write_bytes(before.encode())
    patch = generate_unified_diff(target.name, before, after)
    sections, problems = _parse_unified_diff(patch)
    assert not problems
    lines = before.removesuffix("\n").split("\n")
    for hunk in sections[0].hunks:
        ok, reason = _check_hunk_applicability(lines, hunk)
        assert ok, reason
    result = subprocess.run(
        ["git", "apply", "-"], input=patch.encode(), cwd=tmp_path,
        capture_output=True, timeout=10,
    )
    assert result.returncode == 0, result.stderr.decode()
    assert target.read_bytes() == after.encode()


def test_cache_failed_publication_preserves_previous_value(tmp_path, monkeypatch):
    from pathlib import Path

    from coderaven.core.cache import ResultCache

    cache = ResultCache(tmp_path)
    cache.put("analysis", "same-source", {"generation": 1})

    def fail_replace(self, target):
        assert cache.get("analysis", "same-source") == {"generation": 1}
        raise OSError("simulated publication failure")

    monkeypatch.setattr(Path, "replace", fail_replace)
    cache.put("analysis", "same-source", {"generation": 2})
    assert cache.get("analysis", "same-source") == {"generation": 1}
    assert len(list((tmp_path / "cache" / "analysis").iterdir())) == 1


def test_f1_is_undefined_without_false_positive_evidence():
    metrics = compute_metrics(MetricInputs(
        ground_truth_count=5, matched_count=3, false_positives=None,
    ))
    assert metrics["f1"]["value"] is None
    assert not metrics["f1"]["defined"]


@pytest.mark.parametrize("sample", ["日本語".encode(), "one\u2028old\n".encode(), "日本語".encode()[:-1]])
def test_utf8_text_is_indexable_at_binary_probe_boundaries(sample):
    from coderaven.core.security import is_probably_binary

    assert not is_probably_binary(sample)
    assert is_probably_binary(b"text\x00data")
    assert is_probably_binary(b"\xff\xfd\x01\x02")


@pytest.mark.asyncio
async def test_openai_error_envelope_without_choices(monkeypatch):
    import httpx

    from coderaven.ai.base import Message, ProviderRequestError
    from coderaven.ai.openai_compat import OpenAICompatibleProvider
    from coderaven.config import AIProviderConfig

    client_class = httpx.AsyncClient
    transport = httpx.MockTransport(
        lambda _: httpx.Response(200, json={"error": {"message": "fixture error"}}),
    )
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: client_class(
        transport=transport, **kwargs,
    ))
    provider = OpenAICompatibleProvider(AIProviderConfig(
        name="fixture", base_url="http://127.0.0.1:1",
    ))
    with pytest.raises(ProviderRequestError, match="fixture error"):
        await provider.chat([Message("user", "fixture")], "fixture",
                            temperature=0, max_tokens=5)
