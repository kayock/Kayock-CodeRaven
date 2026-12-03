"""RC3 qualification controls using temporary SQLite databases and source trees."""
from pathlib import Path
from types import SimpleNamespace

import pytest

from coderaven.api.context import get_context, set_context
from coderaven.api.routes_system import SettingsUpdate, get_settings, put_settings
from coderaven.audit.findings import validate_finding_coordinates
from coderaven.audit.historical import compare_findings
from coderaven.audit.qualification import ReleaseQualification
from coderaven.config import Config
from coderaven.db.database import Database
from coderaven.repo.retrieval import SourceRetriever
from coderaven.repo.snapshot import SnapshotService
from coderaven.testing.runners import detect_frameworks


def test_settings_upsert_and_atomic_failure(tmp_path, monkeypatch):
    db = Database(tmp_path / "settings.db")
    original = get_context()
    ctx = SimpleNamespace(config=Config(), db=db)
    set_context(ctx)
    try:
        put_settings(SettingsUpdate(max_concurrent_agents=3))
        put_settings(SettingsUpdate(max_concurrent_agents=4, enable_verification=False))
        assert get_settings()["audit"]["max_concurrent_agents"] == 4
        assert ctx.config.audit.max_concurrent_agents == 2
        assert db.query_one("SELECT value FROM settings WHERE key = 'audit.max_concurrent_agents'")[0] == "4"
        db.execute("CREATE TRIGGER fail_settings BEFORE UPDATE ON settings "
                   "WHEN NEW.key = 'audit.enable_verification' "
                   "BEGIN SELECT RAISE(ABORT, 'forced write failure'); END")
        with pytest.raises(Exception, match="forced write failure"):
            put_settings(SettingsUpdate(max_concurrent_agents=5, enable_verification=True))
        assert get_settings()["audit"]["max_concurrent_agents"] == 4
        assert ctx.config.audit.max_concurrent_agents == 2
        assert ctx.config.audit.enable_verification is False
        assert db.query_one("SELECT value FROM settings WHERE key = 'audit.max_concurrent_agents'")[0] == "4"
    finally:
        set_context(original)
        db.close()


def test_legacy_prior_consumed_once():
    basis = {"file_path": "source.py", "category": "logic", "evidence": "return 7", "line_start": 2}
    result = compare_findings([dict(basis, uid="old")],
                              [dict(basis, uid="one"), dict(basis, uid="two")])
    assert [f.get("previous_uid") for f in result["classifications"]] == ["old", None]


@pytest.mark.parametrize("suffix", ("ts", "js", "mjs", "cjs", "mts", "cts"))
def test_nested_playwright_detector_parity(tmp_path, suffix):
    relative = f"subdir/playwright.config.{suffix}"
    target = tmp_path / relative
    target.parent.mkdir()
    target.write_text("export default {};")
    snap = SimpleNamespace(files=lambda _: [{"path": relative}])
    assert "playwright" in detect_frameworks(tmp_path)
    assert ReleaseQualification(None, snap)._detected_frameworks(1) == {"playwright"}


def test_existing_retriever_populates_empty_fts(tmp_path):
    db = Database(tmp_path / "fts.db")
    try:
        rid = db.insert("repositories", {"name": "fixture", "source_type": "local",
                        "local_path": ".", "created_at": 1, "updated_at": 1})
        sid = db.insert("snapshots", {"repo_id": rid, "manifest_hash": "fixture", "created_at": 1})
        retriever = SourceRetriever(db, sid, SimpleNamespace(
            file_content=lambda *args, **kw: "def rarelandmark(): pass"))
        if not retriever.fts:
            pytest.skip("SQLite lacks FTS5")
        assert retriever.fts_channel("rarelandmark") == []
        db.insert("files", {"snapshot_id": sid, "path": "source.py", "size": 27})
        assert retriever.fts_channel("rarelandmark")[0]["path"] == "source.py"
        assert retriever._fts_row_count() == 1
        assert len(retriever.fts_channel("rarelandmark")) == 1
    finally:
        db.close()


def test_symbol_beyond_previous_source_window(tmp_path):
    db = Database(tmp_path / "lines.db")
    try:
        root = tmp_path / "src"
        root.mkdir()
        (root / "long.py").write_text("# " + "x" * 90 + "\n")
        with (root / "long.py").open("a") as stream:
            stream.write(("# " + "x" * 90 + "\n") * 5000 + "def late_symbol():\n    pass\n")
        rid = db.insert("repositories", {"name": "fixture", "source_type": "local",
                        "local_path": str(root), "created_at": 1, "updated_at": 1})
        service = SnapshotService(db, str(tmp_path), str(tmp_path), [], 2_000_000, 10, str(tmp_path))
        sid = service.create(rid)
        hits = SourceRetriever(db, sid, service).search("late_symbol")
        assert hits and "def late_symbol()" in hits[0].content
        assert hits[0].start_line == 4942 and hits[0].total_lines == 5003
        assert not hits[0].complete
    finally:
        db.close()


@pytest.mark.parametrize("start,end", [(True, 1), (1, 0), (1, float("inf")), (1.2, 3)])
def test_invalid_legacy_coordinate_values(start, end):
    assert validate_finding_coordinates({"line_start": start, "line_end": end})


def test_python_metadata_agrees_with_production_minimum():
    import ast
    import tomllib

    root = Path(__file__).resolve().parents[1]
    project = tomllib.loads((root / "pyproject.toml").read_text())["project"]
    assert project["requires-python"] == ">=3.12"
    for source in (root / "coderaven").rglob("*.py"):
        ast.parse(source.read_bytes(), filename=str(source), feature_version=(3, 12))
    for name in ("install.sh", "install.ps1"):
        assert "(3, 12)" in (root / "scripts" / name).read_text()


def test_old_dependency_rows_rebuilt_on_verified_reuse(tmp_path):
    from coderaven.repo.index import PARSER_VERSION

    db = Database(tmp_path / "snapshot.db")
    try:
        root = tmp_path / "src"
        root.mkdir()
        (root / "start.js").write_text("import './finish.js';")
        (root / "finish.js").write_text("export const value = 1;")
        rid = db.insert("repositories", {"name": "fixture", "source_type": "local",
                         "local_path": str(root), "created_at": 1, "updated_at": 1})
        service = SnapshotService(db, str(tmp_path), str(tmp_path), [], 2_000_000, 10, str(tmp_path))
        sid = service.create(rid)
        symbols = db.query_one("SELECT COUNT(*) FROM symbols WHERE snapshot_id=?", (sid,))[0]
        db.execute("DELETE FROM file_deps WHERE snapshot_id=?", (sid,))
        db.execute("UPDATE settings SET value='old' WHERE key=?", (f"snapshot.dependency_parser.{sid}",))
        assert service.create(rid) == sid
        assert service.create(rid) == sid
        assert db.query_one("SELECT COUNT(*) FROM symbols WHERE snapshot_id=?", (sid,))[0] == symbols
        deps = db.query("SELECT depends_on_path,external FROM file_deps WHERE snapshot_id=?", (sid,))
        assert [tuple(row) for row in deps] == [("finish.js", 0)]
        key = f"snapshot.dependency_parser.{sid}"
        assert db.query_one("SELECT value FROM settings WHERE key=?", (key,))[0] == PARSER_VERSION
    finally:
        db.close()


def test_coordinate_migration_preserves_unknown_and_verifier_checks_values(tmp_path):
    import sqlite3

    from coderaven.agents.verifier import VerificationEngine

    path = tmp_path / "location.db"
    initial = Database(path)
    initial.close()
    with sqlite3.connect(path) as connection:
        connection.execute("ALTER TABLE findings DROP COLUMN location_valid")
        connection.execute("DELETE FROM schema_version WHERE version=35")
        connection.execute(
            "INSERT INTO findings (uid,title,severity,created_at,updated_at,line_start,line_end) "
            "VALUES ('prior','fixture','low',1,1,2,3)")
    db = Database(path)
    try:
        before = db.query_one("SELECT uid,line_start,line_end,location_valid FROM findings")
        assert tuple(before) == ("prior", 2, 3, None)
        db.migrate()
        assert db.query_one("SELECT COUNT(*) FROM schema_version WHERE version=35")[0] == 1
        verifier = VerificationEngine.__new__(VerificationEngine)
        verifier.snap = SimpleNamespace(file_content=lambda *args: "line a\nline b\nline c\n")
        good = {"file_path": "source.py", "line_start": 2, "line_end": 3}
        assert verifier.deterministic_checks(1, good)["location_valid"]
        for invalid in (dict(good, line_start=1.5), dict(good, line_end=0),
                        dict(good, line_end=4), dict(good, location_valid=0)):
            assert not verifier.deterministic_checks(1, invalid)["location_valid"]
    finally:
        db.close()


def test_persisted_setting_applies_on_new_context(tmp_path):
    from coderaven.api.context import load_audit_settings

    db = Database(tmp_path / "restore.db")
    try:
        db.executemany("INSERT INTO settings VALUES (?,?)", [
            ("audit.max_concurrent_agents", "5"),
            ("audit.enable_verification", "False"),
            ("audit.max_concurrent_jobs", "0"),
            ("audit.unknown_setting", "123"),
        ])
        config = Config()
        load_audit_settings(config, db)
        assert config.audit.max_concurrent_agents == 5
        assert config.audit.enable_verification is False
        assert config.audit.max_concurrent_jobs == Config().audit.max_concurrent_jobs
        assert not hasattr(config.audit, "unknown_setting")
    finally:
        db.close()
