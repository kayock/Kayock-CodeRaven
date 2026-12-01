"""Indexing, snapshot, and language detection tests."""
import json
from pathlib import Path

import pytest

from coderaven.repo.index import Indexer, snapshot_manifest_hash
from coderaven.repo.languages import detect_language, language_for_content


def test_language_detection():
    assert detect_language(Path("a/b/main.py"))[0] == "Python"
    assert detect_language(Path("x.ts"))[0] == "TypeScript"
    assert detect_language(Path("Dockerfile"))[0] == "Dockerfile"
    assert detect_language(Path("image.png"))[0] is None


def test_python_symbols():
    idx = Indexer([".git"], 100000, 1000, "/tmp/cr-test-cache")
    src = ("def top():\n    pass\n\n\nclass A:\n"
           "    def method(self):\n        pass\n\n"
           "    async def amethod(self, x):\n        return x\n")
    syms = idx.extract_symbols("a.py", "python", src)
    names = {s["name"] for s in syms}
    assert "top" in names and "A" in names and "A.method" in names and "A.amethod" in names
    kinds = {s["name"]: s["kind"] for s in syms}
    assert kinds["A"] == "class" and kinds["A.method"] == "method"


def test_tree_sitter_symbols_js():
    try:
        from coderaven.repo.languages import get_tree_sitter_parser
        get_tree_sitter_parser("javascript")
    except Exception:
        pytest.skip("no Tree-sitter javascript grammar available")
    idx = Indexer([".git"], 100000, 1000, "/tmp/cr-test-cache")
    src = "function hello(a) {\n  return a;\n}\n"
    syms = idx.extract_symbols("a.js", "javascript", src)
    assert any(s["name"] == "hello" for s in syms)


def test_python_deps_internal_resolution():
    idx = Indexer([".git"], 100000, 1000, "/tmp/cr-test-cache")
    src = "from app.main import find_user\nimport os\n"
    deps = idx.extract_dependencies("app/views.py", "python", src)
    modules = [d["module"] for d in deps]
    assert "app.main" in modules and "os" in modules
    paths = {"app/main.py", "app/__init__.py"}
    assert idx.resolve_internal("app.main", "app/views.py", paths) == "app/main.py"


def test_manifest_hash_deterministic():
    entries = [{"path": "a.py", "content_hash": "h1", "size": 10, "language": "Python", "excluded": False}]
    assert snapshot_manifest_hash(entries) == snapshot_manifest_hash(list(reversed(entries)))
    entries2 = [dict(entries[0], content_hash="h2")]
    assert snapshot_manifest_hash(entries) != snapshot_manifest_hash(entries2)


def test_duplicates():
    dup = ("def process(items):\n"
           "    total = 0\n"
           "    for item in items:\n"
           "        if item.price > 0:\n"
           "            total += item.price * item.qty\n"
           "        else:\n"
           "            total += 0\n"
           "    if total > 100:\n"
           "        total -= 10\n"
           "    if total < 0:\n"
           "        total = 0\n"
           "    return total\n")
    idx = Indexer([".git"], 100000, 1000, "/tmp/cr-test-cache")
    pairs = idx.find_duplicates([("a.py", dup), ("b.py", dup), ("c.py", "x = 1\n")])
    assert pairs and set(pairs[0]["files"]) == {"a.py", "b.py"}


def test_snapshot_reuse_identical(sample_repo, ctx):
    """Creating a second snapshot without changes reuses the manifest-identical one."""
    sid = ctx.snapshots.create(sample_repo["repo_id"], label="again")
    assert sid == sample_repo["snapshot_id"]


def test_snapshot_files_and_content(sample_repo, ctx):
    files = ctx.snapshots.indexable_files(sample_repo["snapshot_id"])
    assert any(f["path"].endswith("main.py") for f in files)
    content = ctx.snapshots.file_content(sample_repo["snapshot_id"], "app/main.py")
    assert "shell=True" in content
    try:
        ctx.snapshots.file_content(sample_repo["snapshot_id"], "../../etc/passwd")
        raise AssertionError("traversal should fail")
    except Exception:
        pass


def test_incremental_symbol_cache(tmp_path):
    cache_dir = tmp_path / "cache"
    idx = Indexer([".git"], 100000, 1000, str(cache_dir))
    src = "def f():\n    return 42\n"
    first = idx.extract_symbols("m.py", "python", src)
    second = idx.extract_symbols("m.py", "python", src)
    assert first == second
    assert list(cache_dir.rglob("*.json")), "cache files should be written"


def test_cached_go_deps_without_file_path_are_repaired(tmp_path):
    cache_dir = tmp_path / "cache"
    idx = Indexer([".git"], 100000, 1000, str(cache_dir))
    src = 'package api\n\nimport (\n    "fmt"\n)\n'
    fp = __import__("coderaven.core.cache", fromlist=["ResultCache"]).ResultCache.fingerprint(
        "deps", "api.go", "go", src)
    idx.cache.put("deps", fp, [{"module": "fmt", "kind": "import",
                                "relative": False, "external": True}])
    deps = idx.extract_dependencies("api.go", "go", src)
    assert deps and deps[0]["file_path"] == "api.go"


def test_go_deps_include_file_path():
    idx = Indexer([".git"], 100000, 1000, "/tmp/cr-test-cache")
    src = 'package api\n\nimport (\n    "fmt"\n    "os"\n)\n'
    deps = idx.extract_dependencies("api.go", "go", src)
    assert deps
    assert all("file_path" in d and d["file_path"] == "api.go" for d in deps)


def test_analyzer_runs_containment_column(ctx):
    """1.0.10 databases missed analyzer_runs.containment after it was edited
    into already-applied migration 24. Migration 31 must restore it."""
    cols = {r["name"] for r in ctx.db.query("PRAGMA table_info(analyzer_runs)")}
    assert "containment" in cols
    assert "error" in cols
