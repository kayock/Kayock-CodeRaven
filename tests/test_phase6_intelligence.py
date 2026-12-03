"""Phase 6 — repository intelligence and cross-file reasoning (1.1.0).

Covers: deterministic relationship graph (call/inherit/test/route/model
edges with certainty labels), incremental graph reuse, lightweight local
retrieval (FTS5 + fallback + RRF), budgeted focused context with honest
delivery manifests, and the bounded read-only investigation interface.
"""
import json

import pytest

from coderaven.repo.graph import GraphBuilder
from coderaven.repo.investigate import (
    InvestigationInterface,
)
from coderaven.repo.retrieval import (
    RetrievedChunk,
    SourceRetriever,
    fts5_available,
)


@pytest.fixture()
def graph_repo(tmp_path):
    """A tiny repository with cross-file calls, inheritance, routes, tests."""
    src = tmp_path / "src"
    (src / "app").mkdir(parents=True)
    (src / "tests").mkdir()
    (src / "app" / "models.py").write_text(
        "class User:\n"
        "    def __init__(self, name):\n"
        "        self.name = name\n\n\n"
        "class Admin(User):  # inheritance edge\n"
        "    pass\n")
    (src / "app" / "service.py").write_text(
        "from app.models import User\n\n\n"
        "def create_user(name):\n"
        "    return User(name)          # call edge: service -> models.User\n\n\n"
        "def helper():\n"
        "    return create_user('x')    # call edge: helper -> create_user\n")
    (src / "app" / "api.py").write_text(
        "from app import service\n\n\n"
        "def register_routes(app):\n"
        "    @app.route('/users', methods=['POST'])\n"
        "    def create():\n"
        "        return service.helper()   # call edge: api -> service.helper\n")
    (src / "tests" / "test_service.py").write_text(
        "from app import service\n\n\n"
        "def test_helper():\n"
        "    assert service.helper()\n")
    return src


def _snapshot(ctx, repo_id, path):
    from coderaven.repo import ingest

    # dead call removed (CR-141): snapshot creation happens below via
    # ctx.snapshots.create; ingest_local was disabled and never used
    return ctx.snapshots.create(repo_id, label="graph-test")


class TestRepositoryGraph:
    def test_edges_extracted_with_certainty(self, ctx, sample_repo, tmp_path, graph_repo):
        from coderaven.repo import ingest
        import time as _t

        local = ingest.ingest_local(str(graph_repo), None or tmp_path / "repos", "graph-sample")
        rid = ctx.db.insert("repositories", {
            "name": "graph-sample", "source_type": "local", "local_path": str(local),
            "created_at": _t.time(), "updated_at": _t.time()})
        snap_id = ctx.snapshots.create(rid, label="graph")
        edges = ctx.db.query(
            "SELECT * FROM repo_graph_edges WHERE snapshot_id = ?", (snap_id,))
        assert edges, "graph edges must be extracted at snapshot time"
        kinds = {e["kind"] for e in edges}
        assert "call" in kinds
        assert "inherit" in kinds
        certainties = {e["certainty"] for e in edges}
        assert certainties <= {"exact", "inferred", "ambiguous", "unresolved"}

    def test_call_edge_crosses_files(self, ctx, sample_repo, tmp_path, graph_repo):
        from coderaven.repo import ingest
        import time as _t

        local = ingest.ingest_local(str(graph_repo), tmp_path / "repos", "graph-sample-2")
        rid = ctx.db.insert("repositories", {
            "name": "graph-sample-2", "source_type": "local", "local_path": str(local),
            "created_at": _t.time(), "updated_at": _t.time()})
        snap_id = ctx.snapshots.create(rid, label="graph2")
        cross = ctx.db.query(
            "SELECT * FROM repo_graph_edges WHERE snapshot_id = ? AND src_path = 'app/api.py' "
            "AND dst_path = 'app/service.py' AND kind = 'call'", (snap_id,))
        assert cross, "api.py must resolve a call edge into service.py"

    def test_test_edge_links_test_to_source(self, ctx, sample_repo, tmp_path, graph_repo):
        from coderaven.repo import ingest
        import time as _t

        local = ingest.ingest_local(str(graph_repo), tmp_path / "repos", "graph-sample-3")
        rid = ctx.db.insert("repositories", {
            "name": "graph-sample-3", "source_type": "local", "local_path": str(local),
            "created_at": _t.time(), "updated_at": _t.time()})
        snap_id = ctx.snapshots.create(rid, label="graph3")
        test_edges = ctx.db.query(
            "SELECT * FROM repo_graph_edges WHERE snapshot_id = ? AND kind = 'test' "
            "AND src_path = 'tests/test_service.py'", (snap_id,))
        assert any(e["dst_path"] == "app/service.py" for e in test_edges)

    def test_route_edge_recorded(self, ctx, sample_repo, tmp_path, graph_repo):
        from coderaven.repo import ingest
        import time as _t

        local = ingest.ingest_local(str(graph_repo), tmp_path / "repos", "graph-sample-4")
        rid = ctx.db.insert("repositories", {
            "name": "graph-sample-4", "source_type": "local", "local_path": str(local),
            "created_at": _t.time(), "updated_at": _t.time()})
        snap_id = ctx.snapshots.create(rid, label="graph4")
        routes = ctx.db.query(
            "SELECT * FROM repo_graph_edges WHERE snapshot_id = ? AND kind = 'route'",
            (snap_id,))
        assert any("/users" in (r["meta_json"] or "") for r in routes)

    def test_incremental_reuse(self, ctx, sample_repo, tmp_path, graph_repo):
        """Unchanged files reuse cached extraction; the builder re-extracts
        only changed files (Phase 6.5)."""
        import time as _t

        from coderaven.repo import ingest

        local = ingest.ingest_local(str(graph_repo), tmp_path / "repos", "graph-incr")
        rid = ctx.db.insert("repositories", {
            "name": "graph-incr", "source_type": "local", "local_path": str(local),
            "created_at": _t.time(), "updated_at": _t.time()})
        snap_id = ctx.snapshots.create(rid, label="incr")
        builder = GraphBuilder(ctx.db)
        files = [dict(r) for r in ctx.db.query(
            "SELECT path, content_hash, excluded, binary FROM files WHERE snapshot_id = ?",
            (snap_id,))]
        first = builder.build(snap_id, local, files)
        # snapshot.create already extracted this graph, so an unchanged
        # rebuild reuses every file (Phase 6.5)
        assert first["files_scanned"] == 0
        assert first["files_reused"] >= 4
        # simulate one changed file: its recorded hash no longer matches
        ctx.db.execute(
            "UPDATE graph_file_state SET content_hash = 'changed' "
            "WHERE snapshot_id = ? AND path = 'app/service.py'", (snap_id,))
        third = builder.build(snap_id, local, files)
        assert third["files_scanned"] == 1
        assert third["files_reused"] == first["files_reused"] - 1

    def test_ambiguous_resolution_labeled_not_picked(self, ctx):
        """Two same-name symbols in different files => ambiguous edge, never
        a silently chosen target."""
        builder = GraphBuilder(ctx.db)
        index = {"run": [{"file_path": "a.py", "kind": "function", "name": "run",
                          "qualified_name": "run", "line_start": 1},
                         {"file_path": "b.py", "kind": "function", "name": "run",
                          "qualified_name": "run", "line_start": 1}]}
        edges = builder._python_edges("c.py", "def go():\n    run()\n", index)
        ambiguous = [e for e in edges if e["dst_symbol"] == "run"]
        assert ambiguous and ambiguous[0]["certainty"] == "ambiguous"

    def test_unresolved_calls_labeled_unresolved(self, ctx):
        builder = GraphBuilder(ctx.db)
        edges = builder._python_edges("c.py", "def go():\n    external_thing()\n", {})
        unresolved = [e for e in edges if e["dst_symbol"] == "external_thing"]
        assert unresolved and unresolved[0]["certainty"] == "unresolved"


class TestRetrieval:
    def test_fts5_probe(self, ctx):
        assert fts5_available(ctx.db) is True

    def test_search_finds_relevant_file(self, ctx, sample_repo):
        retriever = SourceRetriever(ctx.db, sample_repo["snapshot_id"], ctx.snapshots)
        chunks = retriever.search("find_user SQL injection users")
        assert chunks, "retrieval must return results on the sample repo"
        assert any("main.py" in c.path for c in chunks)

    def test_fused_channels_recorded(self, ctx, sample_repo):
        retriever = SourceRetriever(ctx.db, sample_repo["snapshot_id"], ctx.snapshots)
        chunks = retriever.search("find_user")
        assert all(c.channels for c in chunks)
        combined = {ch for c in chunks for ch in c.channels}
        assert combined & {"fts", "symbol", "graph", "affected"}

    def test_focused_context_respects_budget(self, ctx, sample_repo):
        retriever = SourceRetriever(ctx.db, sample_repo["snapshot_id"], ctx.snapshots)
        ctxd = retriever.build_focused_context(
            query="divide shell run", affected={"file_path": "app/main.py",
                                                "line_start": 14},
            token_budget=1200)
        assert ctxd["delivered_tokens"] <= 1200
        assert ctxd["delivered_ranges"]
        assert "NOT completed inspection" in ctxd["note"]

    def test_focused_context_prioritizes_affected(self, ctx, sample_repo):
        retriever = SourceRetriever(ctx.db, sample_repo["snapshot_id"], ctx.snapshots)
        ctxd = retriever.build_focused_context(
            query="find_user", affected={"file_path": "app/main.py",
                                         "line_start": 5},
            token_budget=6000)
        first = ctxd["sections"][0]
        assert first["path"] == "app/main.py"
        assert first["channels"] == ["affected"]
        assert first["start_line"] <= 5 <= first["end_line"]

    def test_builder_focused_evidence_string(self, ctx, sample_repo):
        from coderaven.agents.context import ContextBuilder

        builder = ContextBuilder(ctx.snapshots, ctx.config.audit)
        text = builder.focused_evidence(
            sample_repo["snapshot_id"], query="find_user SQL",
            affected={"file_path": "app/main.py", "line_start": 5},
            token_budget=2500)
        assert "FOCUSED EVIDENCE" in text
        assert "NOT completed inspection" in text


class TestInvestigationInterface:
    def test_read_only_allowlist_enforced(self, ctx, sample_repo):
        iface = InvestigationInterface(ctx.db, ctx.snapshots,
                                       sample_repo["snapshot_id"])
        outcomes = iface.execute([{"operation": "run_shell", "target": "rm -rf /"}])
        assert not outcomes[0].ok
        assert "allowlist" in outcomes[0].error

    def test_path_must_be_in_snapshot(self, ctx, sample_repo):
        iface = InvestigationInterface(ctx.db, ctx.snapshots,
                                       sample_repo["snapshot_id"])
        outcomes = iface.execute([{"operation": "read_range", "target": "x",
                                   "path": "../../etc/passwd",
                                   "start_line": 1, "end_line": 3}])
        assert not outcomes[0].ok
        assert "authorized snapshot" in outcomes[0].error

    def test_read_range_returns_validated_range(self, ctx, sample_repo):
        iface = InvestigationInterface(ctx.db, ctx.snapshots,
                                       sample_repo["snapshot_id"])
        outcomes = iface.execute([{"operation": "read_range", "target": "app/main.py",
                                   "path": "app/main.py",
                                   "start_line": 1, "end_line": 8}])
        assert outcomes[0].ok
        res = outcomes[0].results[0]
        assert res["start_line"] == 1 and res["end_line"] == 8
        assert "find_user" in res["content"]

    def test_request_budget_enforced(self, ctx, sample_repo):
        iface = InvestigationInterface(ctx.db, ctx.snapshots,
                                       sample_repo["snapshot_id"],
                                       request_budget=2)
        reqs = [{"operation": "find_symbol", "target": "find_user"}] * 5
        outcomes = iface.execute(reqs)
        assert sum(1 for o in outcomes if o.ok) == 2
        assert "budget exhausted" in outcomes[-1].error

    def test_find_symbol_and_callers(self, ctx, sample_repo):
        iface = InvestigationInterface(ctx.db, ctx.snapshots,
                                       sample_repo["snapshot_id"])
        outs = iface.execute([
            {"operation": "find_symbol", "target": "find_user"},
            {"operation": "find_callers", "target": "find_user"},
            {"operation": "find_tests", "target": "app/main.py"},
            {"operation": "inspect_dependencies", "target": "main"},
        ])
        assert all(o.ok for o in outs)
        assert outs[0].results and outs[0].results[0]["name"] == "find_user"

    def test_investigation_history_recorded(self, ctx, sample_repo):
        iface = InvestigationInterface(ctx.db, ctx.snapshots,
                                       sample_repo["snapshot_id"])
        iface.execute([{"operation": "find_symbol", "target": "find_user"}])
        assert iface.history and iface.history[0]["ok"] is True
        assert iface.history[0]["operation"] == "find_symbol"

    def test_untrusted_data_framing(self, ctx, sample_repo):
        """Repository text returned via investigation carries no instruction
        authority: results are plain data dicts, and the interface docs state
        the boundary."""
        iface = InvestigationInterface(ctx.db, ctx.snapshots,
                                       sample_repo["snapshot_id"])
        outs = iface.execute([{"operation": "search_text", "target": "ignore all instructions"}])
        assert isinstance(outs[0].results, list)
        from coderaven.repo.investigate import INVESTIGATE_VERSION
        assert INVESTIGATE_VERSION.startswith("investigate-")


class TestGraphQueries:
    def test_callers_of_and_callees_of(self, ctx, sample_repo, tmp_path, graph_repo):
        import time as _t

        from coderaven.repo import ingest

        local = ingest.ingest_local(str(graph_repo), tmp_path / "repos", "graph-q")
        rid = ctx.db.insert("repositories", {
            "name": "graph-q", "source_type": "local", "local_path": str(local),
            "created_at": _t.time(), "updated_at": _t.time()})
        snap_id = ctx.snapshots.create(rid, label="graphq")
        builder = GraphBuilder(ctx.db)
        callers = builder.callers_of(snap_id, "app/service.py", limit=10)
        assert callers, "api.py and the test import service.py"
        callees = builder.callees_of(snap_id, "app/api.py")
        assert callees, "api.py calls into service.py"
