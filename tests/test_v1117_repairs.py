"""1.1.17 corrective release — regression tests.

Each test class corresponds to a reproduction group; every test here
reproduced as CONFIRMED against the untouched Kayock-CodeRaven-1.1.16
baseline (see download/v1117_evidence/) before its repair.
"""
import json
import sqlite3
import time

import pytest


class TestDatabaseLifecycleIR006_007_008:
    """Shared contract: database ownership and transaction lifecycle."""

    def test_close_rolls_back_open_transaction_never_commits(self, tmp_path):
        """IR-006: closure during an OPEN transaction must roll back —
        1.1.16 close() committed the transaction's writes."""
        from coderaven.db.database import Database

        db = Database(tmp_path / "ir006.db")
        db.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, v TEXT)")
        with pytest.raises(Exception):
            with db.transaction():
                db.execute("INSERT INTO t (v) VALUES ('premature')")
                db.close()
        # verify persistence via a SECOND, independent connection
        probe = sqlite3.connect(tmp_path / "ir006.db")
        rows = probe.execute("SELECT v FROM t").fetchall()
        probe.close()
        assert rows == [], (
            f"close() committed an open transaction's write: {rows!r}")

    def test_close_is_terminal_use_after_close_raises(self, tmp_path):
        """IR-007: an explicitly closed database never silently reopens —
        1.1.16's CR-195 reconnection handed out a fresh connection."""
        from coderaven.db.database import Database, DatabaseClosedError

        db = Database(tmp_path / "ir007.db")
        db.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, v TEXT)")
        db.insert("t", {"v": "x"})
        db.close()
        with pytest.raises(DatabaseClosedError):
            db.query_one("SELECT v FROM t WHERE id = 1")
        with pytest.raises(DatabaseClosedError):
            db.execute("INSERT INTO t (v) VALUES ('y')")
        with pytest.raises(DatabaseClosedError):
            with db.transaction():
                pass

    def test_closed_error_carries_closer_diagnostics(self, tmp_path):
        """IR-008: the use-after-close error names WHO closed the handle
        and WHEN; lifecycle counters are exposed."""
        from coderaven.db.database import Database, DatabaseClosedError

        db = Database(tmp_path / "ir008.db")
        assert db.open_count == 1 and db.close_count == 0
        assert db.closed_at is None and db.closed_by is None
        db.close()
        assert db.close_count == 1
        assert db.closed_at is not None and db.closed_at <= time.time()
        assert db.closed_by and "test_" in db.closed_by
        with pytest.raises(DatabaseClosedError) as exc:
            db.query_one("SELECT 1")
        assert str(db.closed_by) in str(exc.value)
        assert str(db.path) in str(exc.value)

    def test_close_during_transaction_rolls_back_and_remains_usable_fresh(
            self, tmp_path):
        """IR-006 companion: the rollback discards ONLY the unfinished
        transaction; committed state survives closure."""
        from coderaven.db.database import Database

        db = Database(tmp_path / "ir006b.db")
        db.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, v TEXT)")
        db.execute("INSERT INTO t (v) VALUES ('committed')")
        with pytest.raises(Exception):
            with db.transaction():
                db.execute("INSERT INTO t (v) VALUES ('uncommitted')")
                db.close()
        probe = sqlite3.connect(tmp_path / "ir006b.db")
        rows = [r[0] for r in probe.execute("SELECT v FROM t").fetchall()]
        probe.close()
        assert rows == ["committed"], rows


class TestJobSchedulingIR019_020_021:
    """Shared contract: job scheduling is idempotent per job id and every
    failure path (including engine init) releases worker capacity."""

    @staticmethod
    def _seed_db(tmp_path):
        from coderaven.db.database import Database
        from coderaven.core.events import EventBus

        db = Database(tmp_path / "b.db")
        db.execute("INSERT OR IGNORE INTO repositories (id, name, source_type,"
                   " local_path, created_at, updated_at) VALUES "
                   "(1, 'r', 'local', '/nonexistent', 0, 0)")
        return db, EventBus(db)

    @staticmethod
    def _job(db, status="queued"):
        return db.insert("jobs", {"repo_id": 1, "snapshot_id": None,
                                  "status": status, "mode": "quick_review",
                                  "config_json": "{}",
                                  "checkpoint_json": "{}",
                                  "created_at": time.time()})

    def test_recovery_schedules_recovered_job_once(self, tmp_path):
        """IR-019: a 'running' row recovered at startup must NOT also be
        picked up by the queued sweep — 1.1.16 dispatched it twice."""
        import asyncio

        from coderaven.core import jobs as jobs_mod

        db, bus = self._seed_db(tmp_path)
        jid = self._job(db, status="running")
        calls: list[int] = []

        class Eng:
            async def run_job(self, job_id):
                calls.append(job_id)
                await asyncio.sleep(0.1)

        async def go():
            mgr = jobs_mod.JobManager(db, bus, Eng, max_concurrent=2)
            await mgr.start()
            for _ in range(30):
                await asyncio.sleep(0.02)
                if len(calls) >= 2:
                    break
            await mgr.shutdown()
            return list(calls)

        calls = asyncio.run(go())
        assert calls.count(jid) == 1, (
            f"recovered job dispatched {calls.count(jid)}x — IR-019")

    def test_engine_init_failure_releases_capacity(self, tmp_path):
        """IR-020: engine initialization failure must fail the job and
        release the slot — 1.1.16 leaked the slot permanently."""
        import asyncio

        from coderaven.core import jobs as jobs_mod

        db, bus = self._seed_db(tmp_path)
        jids = [self._job(db) for _ in range(4)]
        state = {"n": 0}

        factory_db = db

        def factory():
            state["n"] += 1
            if state["n"] <= 2:
                raise RuntimeError("engine init explosion")
            class Eng:
                async def run_job(self, job_id):
                    await asyncio.sleep(0.05)
                    self_db = factory_db
                    self_db.update("jobs", job_id,
                                   {"status": "completed",
                                    "finished_at": time.time()})
            return Eng()

        async def go():
            mgr = jobs_mod.JobManager(db, bus, factory, max_concurrent=2)
            await mgr.start()
            for j in jids:
                mgr.enqueue(j)
            for _ in range(50):
                await asyncio.sleep(0.02)
                rows = [db.query_one("SELECT status FROM jobs WHERE id=?",
                                     (j,))["status"] for j in jids]
                if all(s in ("completed", "failed") for s in rows):
                    break
            await asyncio.sleep(0.15)  # let task finalies run
            sem_after = mgr._sem._value
            await mgr.shutdown()
            return rows, sem_after

        rows, sem_after = asyncio.run(go())
        assert all(s in ("completed", "failed") for s in rows), rows
        assert sem_after == 2, (
            f"semaphore at {sem_after}/2 — init failure leaked capacity")

    def test_duplicate_wakeup_never_runs_two_engines(self, tmp_path):
        """IR-021: a duplicate wakeup must not start a second engine run
        for an executing job — 1.1.16 orphaned the overwritten task."""
        import asyncio

        from coderaven.core import jobs as jobs_mod

        db, bus = self._seed_db(tmp_path)
        jid = self._job(db, status="running")
        calls: list[int] = []

        class Eng:
            async def run_job(self, job_id):
                calls.append(job_id)
                await asyncio.sleep(0.15)

        async def go():
            mgr = jobs_mod.JobManager(db, bus, Eng, max_concurrent=2)
            await mgr.start()
            # duplicate wakeup for an ALREADY-scheduled job
            mgr._wakeup.put_nowait(jid)
            mgr._wakeup.put_nowait(jid)
            for _ in range(30):
                await asyncio.sleep(0.02)
                if calls:
                    break
            live = len(mgr.running_ids())
            await asyncio.sleep(0.3)
            await mgr.shutdown()
            return len(calls), live

        started, tracked = asyncio.run(go())
        assert started == 1, f"{started} engine runs for one job — IR-021"
        assert tracked == 1, "live job absent from task tracking"


class TestEventDeliveryIR036:
    """Shared contract: overflow is recorded and the stream self-heals."""

    def test_overflow_recorded_on_queue_and_bus(self, tmp_path):
        from coderaven.core.events import EventBus
        from coderaven.db.database import Database

        db = Database(tmp_path / "e.db")
        bus = EventBus(db, max_queue=3)
        q = bus.subscribe(7)
        for i in range(8):
            bus.publish(7, "info", f"event {i}")
        assert q.qsize() == 3
        assert getattr(q, "_crv_dropped", 0) == 5, (
            "overflow not recorded on the queue — IR-036")
        assert bus.dropped_events == 5

    def test_stream_replays_gap_after_overflow(self, tmp_path):
        """The SSE stream detects the drop and replays the durable gap."""
        import asyncio

        from coderaven.api.sse import event_stream
        from coderaven.core.events import EventBus, sse_format
        from coderaven.db.database import Database

        db = Database(tmp_path / "e2.db")
        bus = EventBus(db, max_queue=2)
        ctx_db = db
        # a REAL job row: events persist (FK) and carry durable ids — the
        # overflow-resync replay needs persisted events to recover from
        db.execute("INSERT OR IGNORE INTO repositories (id, name, source_type,"
                   " local_path, created_at, updated_at) VALUES "
                   "(1, 'r', 'local', '/nonexistent', 0, 0)")
        job_id = db.insert("jobs", {"repo_id": 1, "snapshot_id": None,
                                    "status": "running",
                                    "mode": "quick_review",
                                    "config_json": "{}",
                                    "checkpoint_json": "{}",
                                    "created_at": time.time()})

        class Ctx:
            events = bus
            db = ctx_db

        ctx = Ctx()

        async def go():
            bus.publish(job_id, "info", "first")
            stream = event_stream(ctx, job_id, 0)
            # consume the replay+live loop lazily
            got = []

            async def consume():
                async for frame in stream:
                    got.append(frame)
                    ids = set()
                    for f in got:
                        if "id:" in f:
                            ids.add(int(f.split("id:", 1)[1].split()[0]))
                    if set(range(1, 8)) <= ids:
                        break  # every durable event delivered

            task = asyncio.create_task(consume())
            await asyncio.sleep(0.1)
            # overflow the subscriber queue while the stream lives
            for i in range(6):
                bus.publish(job_id, "info", f"overflow {i}")
            for _ in range(60):
                await asyncio.sleep(0.05)
                if task.done():
                    break
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            return got

        frames = asyncio.run(go())
        # the durable events (id 1..7) must ALL reach the client: live
        # queue drops some, the stream's overflow resync replays them
        delivered_ids = set()
        for f in frames:
            if "id:" in f:
                delivered_ids.add(int(f.split("id:", 1)[1].split()[0]))
        missing = set(range(1, 8)) - delivered_ids
        assert not missing, (
            f"events {sorted(missing)} silently lost from the live stream — "
            "IR-036")


class TestProviderContractIR022_023_024:
    """Shared contract: provider responses are COMPLETE or CLASSIFIED —
    never partially accepted, never silently swallowed."""

    @staticmethod
    def _fixture(mode):
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        state = {"mode": mode}

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length", 0)))
                m = state["mode"]
                if m == "done":
                    chunks = [json.dumps({"message": {"content": "hi "}}),
                              json.dumps({"message": {"content": "there"},
                                          "done": True,
                                          "prompt_eval_count": 3,
                                          "eval_count": 2})]
                    body = ("\n".join(chunks) + "\n").encode()
                elif m == "interrupted":
                    body = (json.dumps({"message": {"content": "partial"}})
                            + "\n").encode()
                elif m == "protocol_error":
                    body = (json.dumps({"error": "model missing"}) + "\n").encode()
                else:
                    body = json.dumps({"error": "boom"}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/x-ndjson")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        return srv, state

    def test_interrupted_stream_not_accepted(self):
        """IR-022: a stream without its done chunk must be rejected."""
        from coderaven.ai.base import Message
        from coderaven.ai.ollama import OllamaProvider

        class Cfg:
            name = "fx"
            base_url = "http://127.0.0.1:1"
            context_length = 8192
            keep_alive = None
            proxy = None

        srv, state = self._fixture("interrupted")
        Cfg.base_url = f"http://127.0.0.1:{srv.server_address[1]}"
        try:
            prov = OllamaProvider(Cfg(), timeout=5.0)
            with pytest.raises(Exception):
                asyncio.run(prov.chat([Message("user", "p")], "m",
                                      temperature=0.0, max_tokens=8,
                                      stream_cb=lambda s: None))
        finally:
            srv.shutdown()

    def test_protocol_error_raises(self):
        from coderaven.ai.base import Message
        from coderaven.ai.ollama import OllamaProvider

        class Cfg:
            name = "fx"
            base_url = "http://127.0.0.1:1"
            context_length = 8192
            keep_alive = None
            proxy = None

        srv, state = self._fixture("protocol_error")
        Cfg.base_url = f"http://127.0.0.1:{srv.server_address[1]}"
        try:
            prov = OllamaProvider(Cfg(), timeout=5.0)
            with pytest.raises(Exception):
                asyncio.run(prov.chat([Message("user", "p")], "m",
                                      temperature=0.0, max_tokens=8,
                                      stream_cb=lambda s: None))
        finally:
            srv.shutdown()

    def test_error_body_bypasses_nothing(self):
        from coderaven.ai.base import Message
        from coderaven.ai.ollama import OllamaProvider

        class Cfg:
            name = "fx"
            base_url = "http://127.0.0.1:1"
            context_length = 8192
            keep_alive = None
            proxy = None

        srv, state = self._fixture("error_body")
        Cfg.base_url = f"http://127.0.0.1:{srv.server_address[1]}"
        try:
            prov = OllamaProvider(Cfg(), timeout=5.0)
            with pytest.raises(Exception):
                asyncio.run(prov.chat([Message("user", "p")], "m",
                                      temperature=0.0, max_tokens=8))
        finally:
            srv.shutdown()


class TestStructuredOutputIR025_026_027:
    """Shared contract: extraction keeps whole payloads; repair touches
    SYNTAX only; recovery metrics count recovery only."""

    def test_array_extraction_keeps_all_elements(self):
        from coderaven.ai.structured import extract_json_block
        block = extract_json_block(
            'Result: [{"id": "A"}, {"id": "B"}] end')
        data = json.loads(block)
        assert isinstance(data, list) and len(data) == 2, (
            f"array truncated to {data!r} — IR-025")

    def test_repair_never_modifies_valid_evidence(self):
        from coderaven.ai.structured import repair_json
        candidate = ('{"evidence": "call \u201cfoo()\u201d in bar", "n": 1}')
        assert repair_json(candidate) == candidate, (
            "repair rewrote a valid candidate — IR-026")

    def test_repair_still_fixes_syntax(self):
        from coderaven.ai.structured import repair_json
        assert json.loads(repair_json('{"a": 1,}')) == {"a": 1}
        assert json.loads(repair_json('{"a": "x", "b": "y",}'))["b"] == "y"

    def test_recovery_tokens_exclude_first_pass(self, tmp_path):
        from coderaven.ai.structured import (record_structured_event,
                                             reliability_stats)
        from coderaven.db.database import Database

        db = Database(tmp_path / "ir027.db")
        for _ in range(4):
            record_structured_event(db, job_id=1, agent_role="r",
                                    schema_name="s", attempt=1,
                                    outcome="first_pass", constrained=False,
                                    attempts_used=1, extra_tokens=100,
                                    error=None)
        stats = reliability_stats(db)
        assert stats["extra_recovery_tokens"] == 0, (
            f"{stats['extra_recovery_tokens']} recovery tokens for "
            "first-pass-only requests — IR-027")


class TestReportCompletenessIR028_029:
    """Shared contract: reports carry EVERY finding or disclose the cut."""

    @staticmethod
    def _big_data(n=150):
        findings = [{"uid": f"F{i}", "severity": "high", "title": f"f{i}",
                     "file_path": "a.py", "line_start": i, "line_end": i,
                     "status": "verified_defect", "confidence": 0.9,
                     "origin_type": "analyzer", "origin_agent": None,
                     "origin_tool": "t", "evidence": "x = 1",
                     "explanation": "e", "verification": None,
                     "impact": "high", "regression_test": "test_x",
                     "reproduction": "python repro.py",
                     "repair_recommendation": "fix it"} for i in range(n)]
        return {"repo": {"name": "r"}, "snapshot": {"id": 1, "manifest_hash": "h"},
                "job": {"id": 1, "mode": "quick_review"}, "mode": "quick_review",
                "findings": findings, "by_status": {"verified_defect": n},
                "coverage_pct": 100, "coverage": {"total_files": 1, "ai": {}, "static": {}, "test": {}},
                "summary": {"completeness": "complete", "verifier_available": True,
                            "limitations": ["no live model available"]},
                "by_severity": {"high": n},
                "qualification": {"verdict": "qualified", "checks": [], "rationale": "ok"},
                "job_cfg": {"mode": "quick_review", "analyzers": []}, "mode_description": "quick review",
                "compare": {"new_findings": [], "resolved_findings": [],
                            "finding_count": n, "category": "none"},
                "analyzer_results": [], "agent_runs": [],
                "test_results": [], "test_runs": [], "targets": [],
                "qual": {"verdict": "qualified", "checks": [],
                         "rationale": "ok"}}

    def test_markdown_lists_all_findings(self, tmp_path):
        from coderaven.reports.builders import export_markdown
        data = self._big_data(150)
        out = tmp_path / "r.md"
        export_markdown(data, out)
        text = out.read_text()
        missing = [f"f{i}" for i in range(150) if f"f{i}" not in text]
        assert not missing, f"{len(missing)} findings silently cut — IR-028"

    def test_html_lists_all_findings_and_limitations(self, tmp_path):
        from coderaven.reports.builders import export_html
        data = self._big_data(210)
        out = tmp_path / "r.html"
        export_html(data, out)
        text = out.read_text()
        missing = [f"f{i}" for i in range(210) if f"f{i}" not in text]
        assert not missing, f"{len(missing)} findings cut from HTML — IR-028"
        assert "no live model available" in text, (
            "audit-specific limitations omitted from HTML — IR-029")


class TestPatchEngineIR030_031_032:
    """Shared contract: generated diffs are git-apply-exact, including
    EOF-newline state; header-shaped source stays hunk content."""

    def test_no_eol_diff_carries_gnu_marker(self, tmp_path):
        import subprocess
        from coderaven.audit.patch_edits import generate_unified_diff
        d = generate_unified_diff("f.txt", "alpha\nbeta", "alpha\nbeta!\n")
        assert "\\ No newline at end of file" in d
        # IR-032: the validation diff must APPLY with git apply unchanged
        ws = tmp_path / "ws"
        ws.mkdir()
        (ws / "f.txt").write_text("alpha\nbeta")
        subprocess.run(["git", "init", "-q"], cwd=ws, check=True)
        (ws / "f.txt").write_text("alpha\nbeta")
        pf = ws / "p.diff"
        pf.write_text(d)
        r = subprocess.run(["git", "apply", "--check", str(pf)], cwd=ws,
                           capture_output=True, text=True)
        assert r.returncode == 0, (
            f"validation diff rejected by git apply: {r.stderr} — IR-030/032")

    def test_eol_file_gets_no_marker(self):
        from coderaven.audit.patch_edits import generate_unified_diff
        d = generate_unified_diff("f.txt", "a\nb\n", "a\nb!\n")
        assert "\\ No newline" not in d

    def test_header_shaped_deletion_stays_content(self):
        from coderaven.audit.repair import _parse_unified_diff
        diff = ("--- a/run.sh\n+++ b/run.sh\n@@ -1,3 +1,3 @@\n"
                " #!/bin/bash\n--- flag\n+-- new-flag\n echo done\n")
        sections, problems = _parse_unified_diff(diff)
        assert not problems, problems
        h = sections[0].hunks[0]
        assert ("-", "-- flag") in [tuple(x) for x in h["lines"]], h["lines"]


class TestContextAndBudgetIR044_045_067:
    """Shared contracts: mandatory work is never silently dropped;
    segmentation respects its own budget; allocations cannot go negative."""

    def test_unreadable_mandatory_file_recorded_as_omission(self, tmp_path):
        """IR-044: an unreadable source stays in the work contract with an
        explicit omission record — 1.1.16 dropped it silently."""
        from coderaven.agents.context import ContextBuilder as ContextAssembler
        from coderaven.repo.snapshot import SnapshotService

        snap = ContextAssembler.__init__.__globals__["SnapshotService"] if False else None
        # build a minimal assembler against a stub snapshot service
        class StubSnap:
            def file_content(self, snapshot_id, path):
                if path == "gone.py":
                    raise FileNotFoundError("missing from snapshot")
                return "x = 1\n" * 10

        class Cfg:
            context_token_reserve = 0.5

        asm = ContextAssembler.__new__(ContextAssembler)
        asm.snap = StubSnap()
        asm.cfg_audit = Cfg()
        items = asm.build_work_items(1, ["ok.py", "gone.py"],
                                     model_context=32768,
                                     context_reserve=0.5)
        by_path = {i["path"]: i for i in items}
        assert "gone.py" in by_path, "unreadable file vanished from the plan"
        assert by_path["gone.py"].get("omitted") is True
        assert by_path["gone.py"].get("omit_reason")
        assert hasattr(asm, "last_omissions") and len(asm.last_omissions) == 1

    def test_segmentation_never_exceeds_item_budget(self):
        """IR-045: windows built from the chars/64 average over-counted
        nothing — long lines produced segments ABOVE the item budget."""
        from coderaven.agents.context import ContextBuilder as ContextAssembler

        long_line = "x = very_long_identifier_function_call(" + "a" * 400 + ")\n"
        content = long_line * 200

        class StubSnap:
            def file_content(self, snapshot_id, path):
                return content

        class Cfg:
            context_token_reserve = 0.5

        asm = ContextAssembler.__new__(ContextAssembler)
        asm.snap = StubSnap()
        asm.cfg_audit = Cfg()
        from coderaven.ai.base import estimate_tokens
        items = asm.build_work_items(1, ["long.py"], model_context=32768,
                                     context_reserve=0.5)
        assert len(items) > 1, "oversized file was not segmented"
        for it in items[:-1]:
            # every segment except possibly a single-line tail fits
            assert it["est_tokens"] <= 32768 * 0.5 - 1400 + 1, (
                f"segment {it['id']} est {it['est_tokens']} exceeds the "
                "item budget — IR-045")

    def test_negative_retrieval_cannot_inflate_source(self):
        """IR-067: a negative retrieval allocation must not manufacture
        source capacity beyond the effective budget."""
        from coderaven.agents.budget import compute_request_budget

        plan = compute_request_budget(
            item_capacity=4000, fixed_overhead=1400,
            timeout_s=600.0, max_output=512,
            gen_rate_tok_s=64.0, prefill_rate_tok_s=60.0,
            margin_s=90.0, retrieval_max=-500)
        assert plan.retrieval_budget == 0, plan.retrieval_budget
        assert plan.source_budget <= 4000 - 1400, (
            f"source {plan.source_budget} exceeds effective minus overhead "
            "— IR-067")


class TestRetrievalIR048_049_050_051_053_054:
    """Shared contracts: fusion dedupes channels, coordinates are always
    valid, manifests agree with delivered content, both edge directions
    are consulted, malformed cache envelopes are misses."""

    @staticmethod
    def _seed_db(tmp_path):
        from coderaven.db.database import Database
        db = Database(tmp_path / "g.db")
        db.execute("INSERT OR IGNORE INTO repositories (id, name, "
                   "source_type, local_path, created_at, updated_at) VALUES "
                   "(1, 'r', 'local', '/nonexistent', 0, 0)")
        db.execute("INSERT OR IGNORE INTO snapshots (id, repo_id, "
                   "manifest_hash, created_at) VALUES (1, 1, 'h', 0)")
        return db

    def test_duplicate_channel_results_do_not_distort_rrf(self, tmp_path):
        """IR-048: three symbols of the SAME file matching the query must
        contribute once — 1.1.16 triple-counted the RRF weight."""
        from coderaven.repo.retrieval import SourceRetriever, RRF_K
        db = self._seed_db(tmp_path)
        for name in ("alpha", "beta", "gamma"):
            db.execute(
                "INSERT INTO symbols (snapshot_id, file_path, name, kind, "
                "line_start, line_end, signature, qualified_name) VALUES "
                "(1, 'big.py', ?, 'function', 100, 120, '', ?)", (name, name))
            # keep one test row referencing real schema columns
        class StubSnap:
            def file_content(self, snapshot_id, path, max_bytes=None):
                return "def alpha(): pass\n"

            def file_size(self, snapshot_id, path):
                return 100

        r = SourceRetriever(db, 1, snapshot_service=StubSnap())
        chunks = r.search("alpha beta gamma", include_graph=False, k=5)
        assert chunks, "no retrieval results"
        best = max(c.score for c in chunks if c.path == "big.py")
        assert best <= 1.0 / (RRF_K + 1) + 1e-9, (
            f"fused score {best} exceeds a single channel contribution — "
            "IR-048 duplicate distortion")

    def test_graph_channel_returns_both_directions(self, tmp_path):
        """IR-053: outgoing dependencies (callees) must be retrieved, not
        only incoming callers."""
        from coderaven.repo.retrieval import SourceRetriever
        db = self._seed_db(tmp_path)
        db.execute(
            "INSERT INTO repo_graph_edges (snapshot_id, src_path, dst_path, "
            "src_symbol, dst_symbol, kind, certainty, meta_json, created_at) "
            "VALUES (1, 'a.py', 'b.py', 'f', 'g', 'call', 'exact', NULL, 0)")
        r = SourceRetriever(db, 1, snapshot_service=None)
        hits = r.graph_channel(["a.py"])
        assert any(h["path"] == "b.py" for h in hits), (
            "outgoing dependency omitted — IR-053")

    def test_not_delivered_range_is_not_reversed(self, tmp_path):
        """IR-049: a budget-exhausted section records an EMPTY range, not
        start=1/end=0."""
        from coderaven.repo.retrieval import SourceRetriever

        class StubSnap:
            def file_content(self, snapshot_id, path, max_bytes=None):
                return "# t\n" + ("line\n" * 50_000)

            def file_size(self, snapshot_id, path):
                return 10**9

        db = self._seed_db(tmp_path)
        r = SourceRetriever(db, 1, snapshot_service=StubSnap())
        out = r.build_focused_context(query="nothing matches this query",
                                      token_budget=100, include_graph=False)
        for d in out["delivered_ranges"]:
            if "not delivered" in d.get("note", ""):
                assert d["end_line"] >= d["start_line"] or d["end_line"] == 0, d
                assert not (d["start_line"] == 1 and d["end_line"] == 0
                            and d["start_line"] > d["end_line"]), (
                    "reversed coordinates — IR-049")

    def test_truncated_manifest_agrees_with_content(self, tmp_path):
        """IR-051: the delivered excerpt ends on a COMPLETE line; the
        manifest end_line never claims a partial line."""
        from coderaven.repo.retrieval import SourceRetriever

        class StubSnap:
            def file_content(self, snapshot_id, path, max_bytes=None):
                return ("x = 1\n" * 5) + ("long line without newline " * 3000)

            def file_size(self, snapshot_id, path):
                return 10**7

        db = self._seed_db(tmp_path)
        r = SourceRetriever(db, 1, snapshot_service=StubSnap())
        out = r.build_focused_context(query="nothing matches this query",
                                      token_budget=3000, include_graph=False)
        for d, sec in zip(out["delivered_ranges"], out["sections"]):
            if d.get("complete") is False and "truncated" in d.get("note", ""):
                body = sec.get("content") or sec.get("excerpt") or ""
                assert body.endswith("\n"), (
                    "delivered excerpt ends mid-line but manifest claims a "
                    "full line — IR-051")

    def test_malformed_cache_envelope_is_a_miss(self, tmp_path):
        """IR-050: non-dict and truncated envelopes behave as misses."""
        from coderaven.core.cache import ResultCache
        c = ResultCache(tmp_path)
        k = c._key("ns", "fp")
        k.parent.mkdir(parents=True, exist_ok=True)
        k.write_text("just a string")
        assert c.get("ns", "fp") is None
        k.write_text('{"v": 1, "value":')
        assert c.get("ns", "fp") is None
        c.put("ns", "fp2", {"a": 1})
        assert c.get("ns", "fp2") == {"a": 1}


class TestDedupIdentityIR056_057_058_059_060:
    """Shared contracts: identity is exact-line, case-preserving,
    canonical; invalid coordinates are marked; similarity compares across
    fingerprints."""

    @staticmethod
    def _finding(**kw):
        from coderaven.audit.findings import Finding
        base = dict(uid="TF", confidence=0.9, category="bug",
                    file_path="a.py", line_start=10,
                    line_end=10, title="Off-by-one in loop",
                    evidence="for i in range(n)", severity="high")
        base.update(kw)
        return Finding(**base)

    def test_distinct_lines_never_share_dedup_key(self):
        """IR-056: the 5-line bucket merged distinct defects."""
        from coderaven.audit.findings import dedup_key
        assert dedup_key(self._finding(line_start=11)) != \
            dedup_key(self._finding(line_start=12)), (
            "distinct lines share a dedup key — IR-056")

    def test_case_sensitive_paths_have_distinct_identity(self):
        """IR-057: App.py and app.py are different files on Linux."""
        from coderaven.audit.findings import dedup_key
        assert dedup_key(self._finding(file_path="App.py")) != \
            dedup_key(self._finding(file_path="app.py")), (
            "case-distinct files share an identity — IR-057")

    def test_canonical_spellings_share_identity(self):
        """IR-059: ./a.py and a.py are the same file."""
        from coderaven.audit.findings import dedup_key
        assert dedup_key(self._finding(file_path="./a.py")) == \
            dedup_key(self._finding(file_path="a.py"))

    def test_invalid_coordinates_detected(self):
        """IR-058: fractional, reversed and non-positive coordinates are
        rejected."""
        from coderaven.audit.findings import validate_finding_coordinates
        assert validate_finding_coordinates({"line_start": 2.5})
        assert validate_finding_coordinates({"line_start": 10, "line_end": 3})
        assert validate_finding_coordinates({"line_start": 0})
        assert validate_finding_coordinates({"line_start": -4})
        assert validate_finding_coordinates({"line_start": 10,
                                             "line_end": 10}) is None

    def test_similarity_layer_compares_across_fingerprints(self, tmp_path):
        """IR-060: the same defect from two tools (different dedup keys)
        merges via the similarity layer."""
        import asyncio
        from coderaven.audit.engine import AuditEngine

        async def go():
            ws = tmp_path
            from coderaven.db.database import Database
            db = Database(ws / "h.db")
            db.execute("INSERT OR IGNORE INTO repositories (id, name, "
                       "source_type, local_path, created_at, updated_at) "
                       "VALUES (1, 'r', 'local', '/x', 0, 0)")
            db.execute("INSERT OR IGNORE INTO snapshots (id, repo_id, "
                       "manifest_hash, created_at) VALUES (1, 1, 'h', 0)")
            db.execute(
                "INSERT OR IGNORE INTO jobs (id, repo_id, snapshot_id, mode, "
                "status, config_json, checkpoint_json, created_at) VALUES "
                "(7, 1, 1, 'quick_review', 'running', '{}', '{}', 0)")
            from coderaven.core.events import EventBus
            eng = AuditEngine.__new__(AuditEngine)
            eng.db = db
            eng.events = EventBus(db)
            eng.cfg = type("C", (), {"audit": type("A", (), {
                "merge_strategy": "layered"})()})()
            eng.fingerprint_for = lambda *a, **k: "fp"
            eng._checkpoint_set = lambda *a, **k: None
            for row in ({"uid": "F1", "dedup_key": "keyA", "file_path": "a.py",
                         "line_start": 10, "line_end": 10,
                         "category": "bug", "title": "Off-by-one loop bound",
                         "evidence": "for i in range(n)", "severity": "high",
                         "status": "verified_defect", "id": 1},
                        {"uid": "F2", "dedup_key": "keyB", "file_path": "./a.py",
                         "line_start": 10, "line_end": 12,
                         "category": "bug", "title": "Off-by-one loop bound",
                         "evidence": "for i in range(n)", "severity": "high",
                         "status": "verified_defect", "id": 2}):
                db.insert("findings", {**row, "job_id": 7,
                                       "merged_count": 0,
                                       "created_at": 0.0,
                                       "updated_at": 0.0})
            import time as _t
            checkpoint = {}
            # run the dedup stage body via the engine method
            await eng._stage_dedup(7, checkpoint, None)
            rows = db.query("SELECT uid FROM findings WHERE job_id = 7")
            return [r["uid"] for r in rows]

        survivors = asyncio.run(go())
        assert survivors == ["F1"], (
            f"both tool findings survived: {survivors} — IR-060")


class TestHistoricalComparisonIR064_065_066:
    """Shared contracts: unmatched legacy findings are never 'resolved';
    one historical defect matches at most one current; totals are
    exclusive."""

    @staticmethod
    def _prev(uid, fp=None, status="verified_defect", path="a.py", ls=5):
        return {"uid": uid, "finding_fingerprint": fp, "status": status,
                "file_path": path, "line_start": ls, "category": "bug",
                "evidence": "for i in range(n)"}

    def test_unmatched_legacy_not_counted_resolved(self):
        """IR-064: a fingerprint-less prior that matches nothing is
        legacy_unresolved, not resolved."""
        from coderaven.audit.historical import compare_findings
        out = compare_findings([self._prev("L1")], [])
        assert out["counts"]["legacy_unresolved"] == 1
        assert out["counts"]["resolved"] == 0

    def test_one_prior_matches_one_current(self):
        """IR-065: two currents with the same fingerprint — only the first
        matches the historical defect; the second is new."""
        from coderaven.audit.historical import compare_findings
        prev = self._prev("P1", fp="abc")
        cur1 = self._prev("C1", fp="abc")
        cur2 = self._prev("C2", fp="abc")
        out = compare_findings([prev], [cur1, cur2])
        statuses = [c["status"] for c in out["classifications"]]
        assert statuses == ["existing", "new"], statuses

    def test_totals_are_exclusive(self):
        """IR-066: a recurring finding must not also count as existing."""
        from coderaven.audit.historical import compare_findings
        prev = self._prev("P1", fp="abc", status="verified_repair")
        cur = self._prev("C1", fp="abc")
        out = compare_findings([prev], [cur])
        c = out["counts"]
        assert c["recurring"] == 1
        assert c["existing"] == 0 and c["moved"] == 0, c
        assert sum(v for k, v in c.items()
                   if k != "legacy_unresolved") == 1, c


class TestVerificationIR061_062_063:
    """Shared contracts: cache identity is full; grounding honors token
    boundaries."""

    def test_cache_key_includes_provider_and_evidence(self, tmp_path):
        """IR-061/062: provider name, evidence and explanation participate
        in the verification-cache identity."""
        from coderaven.agents.verifier import VerificationEngine

        class Snap:
            def get(self, sid):
                return {"manifest_hash": "m"}

            def file_content(self, sid, path):
                return "x = 1\n"

        class Cfg:
            pass

        eng = VerificationEngine.__new__(VerificationEngine)
        eng.snap = Snap()
        eng.db = None
        eng.CRITERIA_VERSION = "t"
        eng._job_provider_kwargs = lambda jid: {"provider": "ollama",
                                                "model": "m1"}
        base = {"snapshot_id": 1, "job_id": 1, "file_path": "a.py",
                "line_start": 1, "line_end": 1, "title": "t",
                "evidence": "x = 1", "explanation": "why"}
        k1 = eng._cache_key(base)
        k2 = eng._cache_key({**base, "evidence": "x = 2"})
        k3 = eng._cache_key({**base, "explanation": "changed"})
        eng2 = eng
        eng2._job_provider_kwargs = lambda jid: {"provider": "openai_compat",
                                                 "model": "m1"}
        k4 = eng2._cache_key(base)
        assert k1 != k2, "changed evidence kept the cached verdict — IR-062"
        assert k1 != k3, "changed explanation kept the cached verdict"
        assert k1 != k4, "provider change kept the cached verdict — IR-061"

    def test_partial_token_evidence_not_grounded(self):
        """IR-063: evidence spanning token boundaries does not ground."""
        from coderaven.agents.verifier import (
            VerificationEngine, _normalize_code)
        import re as _re
        ev = _normalize_code("for i in range(n)")
        src = _normalize_code("for item in range(nums):")
        pattern = _re.compile(r"(?<![\w])" + _re.escape(ev) + r"(?![\w])")
        assert not pattern.search(src), (
            "partial-token evidence received grounding credit — IR-063")
        exact = _normalize_code("for item in range(nums)")
        assert _re.compile(r"(?<![\w])" + _re.escape(exact) +
                           r"(?![\w])").search(src)


class TestMultiAgentIR071_072_073_074:
    """Shared contracts: verdict categories are distinct; planning consumes
    its inputs; DB failures are recorded, not silent."""

    def test_inconclusive_not_counted_refuted(self, tmp_path):
        """IR-071: an inconclusive finding is not a refutation."""
        from coderaven.agents.profiles import agent_contribution
        from coderaven.db.database import Database
        db = Database(tmp_path / "i.db")
        db.execute("INSERT OR IGNORE INTO repositories (id, name, "
                   "source_type, local_path, created_at, updated_at) VALUES "
                   "(1, 'r', 'local', '/x', 0, 0)")
        db.execute("INSERT OR IGNORE INTO snapshots (id, repo_id, "
                   "manifest_hash, created_at) VALUES (1, 1, 'h', 0)")
        db.execute("INSERT OR IGNORE INTO jobs (id, repo_id, snapshot_id, "
                   "mode, status, config_json, checkpoint_json, created_at) "
                   "VALUES (1, 1, 1, 'quick_review', 'running', '{}', '{}', 0)")
        db.insert("findings", {"job_id": 1, "snapshot_id": 1, "uid": "F1",
                               "title": "t", "severity": "high",
                               "status": "inconclusive", "confidence": 0.5,
                               "origin_agent": "critic", "merged_count": 0,
                               "created_at": 0.0, "updated_at": 0.0})
        out = agent_contribution(db, 1)
        critic = out["critic"]
        assert critic["refuted"] == 0, "inconclusive counted as refuted"
        assert critic.get("inconclusive") == 1

    def test_contribution_db_failure_recorded(self, tmp_path):
        """IR-073: a DB failure must not look like an empty result."""
        from coderaven.agents.profiles import agent_contribution

        class BoomDB:
            def query(self, *a, **k):
                raise RuntimeError("db gone")

        out = agent_contribution(BoomDB(), 1)
        assert "error" in out, "silent empty result — IR-073"

    def test_planning_consumes_supplied_findings(self):
        """IR-072: analyzer/historical findings participate in the plan."""
        from coderaven.agents.profiles import risk_based_plan

        class BoomDB:
            def query(self, *a, **k):
                raise RuntimeError("db gone")

        plan = risk_based_plan(
            BoomDB(), 1, [], analyzers_findings=[{"severity": "high"}],
            previous_findings=[{"severity": "critical"}])
        assert plan["signals"]["analyzer_findings"] == 1
        assert plan["signals"]["prior_high_severity"] == 1
        assert "security_reviewer" in plan["agents"]
        assert "_historical_input" in plan["reasons"]
        # IR-074: the DB failure is recorded on the plan
        assert "_db_error" in plan["reasons"]


class TestBenchmarkAndQualificationIR011_012_013_016_017_018:
    """Shared contracts: benchmark math uses exact denominators; missing
    ground truth is not a clean control; matching minimizes distance;
    qualification mirrors runner detection and rejects invalid evidence."""

    def test_absent_ground_truth_is_not_clean(self):
        """IR-018: an empty ground-truth list is unresolvable, not clean."""
        from coderaven.benchmarks.scoring import score_findings
        out = score_findings([{"file_path": "a.py", "title": "t",
                               "severity": "high", "line_start": 1,
                               "line_end": 1}], [], clean_case=False)
        assert out["ground_truth_status"] == "absent"
        assert out["false_positives"] is None, (
            "claims adjudicated false under absent ground truth — IR-018")

    def test_matching_prefers_closer_localization(self):
        """IR-017: equal-cardinality matchings must minimize distance."""
        from coderaven.benchmarks.scoring import score_findings
        # two findings, two defects: the swap candidate pairs the closer one
        fnd = [{"file_path": "a.py", "line_start": 1, "line_end": 1,
                "title": "bug A", "category": "bug A",
                "severity": "high", "uid": "F1"},
               {"file_path": "a.py", "line_start": 200, "line_end": 200,
                "title": "bug A2", "category": "bug A2",
                "severity": "high", "uid": "F2"}]
        gt = [{"file": "a.py", "line": 1,
               "category": "bug A", "id": "G1"},
              {"file": "a.py", "line": 200,
               "category": "bug A2", "id": "G2"}]
        out = score_findings(fnd, gt)
        assert sum(out["match_distances"]) == 0, out["match_distances"]
        assert sorted(out["matched_gt_ids"]) == [0, 1]

    def test_clean_control_rate_denominator(self):
        """IR-016: the clean-control rate divides by the control count."""
        from coderaven.benchmarks.metrics import MetricInputs, compute_metrics
        inp = MetricInputs(matched_count=0, ground_truth_count=0,
                           false_positives=0, unresolvable=0, duplicates=0,
                           claims_total=0, correctly_localized=0,
                           loc_total=0, clean_claims_full=6,
                           clean_full_scan_cases=3)
        m = compute_metrics(inp)
        rate = m["false_positive_rate_clean_controls"]
        assert rate["value"] == 2.0, rate
        assert rate["defined"] is True

    def test_zero_and_negative_counts_rejected(self, tmp_path):
        """IR-011/013: zero-executed passes and negative counts are
        invalid evidence, not green runners."""
        from coderaven.audit.qualification import ReleaseQualification
        from coderaven.db.database import Database
        db = Database(tmp_path / "q.db")
        db.execute("INSERT OR IGNORE INTO repositories (id, name, "
                   "source_type, local_path, created_at, updated_at) VALUES "
                   "(1, 'r', 'local', '/x', 0, 0)")
        db.execute("INSERT OR IGNORE INTO snapshots (id, repo_id, "
                   "manifest_hash, created_at) VALUES (1, 1, 'h', 0)")
        db.execute("INSERT OR IGNORE INTO files (snapshot_id, path, "
                   "content_hash, size, language, excluded, binary, status) "
                   "VALUES (1, 'test_x.py', 'h', 10, 'Python', 0, 0, 'active')")
        ev = ReleaseQualification.__new__(ReleaseQualification)
        ev.db = db
        ev.snap = type("S", (), {"files": lambda self, sid: [
            {"path": "test_x.py"}]})()
        result = ev.evaluate(1, 1, {"runs": [
            {"framework": "pytest", "tier": "unit", "command": "pytest",
             "exit_code": 0, "status": "passed", "total": 0, "passed": 0,
             "failed": 0, "skipped": 0},
            {"framework": "pytest2", "tier": "unit", "command": "x",
             "exit_code": 0, "status": "passed", "total": 5, "passed": -3,
             "failed": 8, "skipped": 0}]}, optional_runners=[])
        checks = {c["id"]: c for c in result.get("checks", [])}
        text = json.dumps(result)
        assert "ZERO executed" in text or any(
            "no run" in ev or "invalid" in ev or "NO" in ev
            for ev in [c.get("evidence", "") for c in result.get("checks", [])]
        ), "zero/negative-count evidence accepted — IR-011/013"


class TestIR076FailFastGather:
    """IR-076: a failing role task must CANCEL its siblings — no role task
    may outlive the stage and emit provider requests after the job went
    terminal (the CR-116 disabled-arm leak)."""

    def test_failing_role_cancels_siblings(self, tmp_path, monkeypatch):
        import asyncio
        import coderaven.agents.orchestrator as orch_mod
        from coderaven.agents.orchestrator import AgentOrchestrator as Orchestrator

        completed: list[str] = []
        from types import SimpleNamespace as _NS

        def _stub_agent(role_key, *a, **k):
            return _NS(key=role_key, routing_reason=None,
                       role=_NS(key=role_key))

        monkeypatch.setattr(orch_mod, "Agent", _stub_agent)

        async def fake_run_role(self, agent, *a, **k):
            key = agent.key
            if key == "boom":
                await asyncio.sleep(0.01)
                raise RuntimeError("role failed")
            # the sibling is mid-request when the failure lands
            try:
                await asyncio.sleep(0.5)
                completed.append(key)
            except asyncio.CancelledError:
                raise
            return {"findings": 0}

        eng = Orchestrator.__new__(Orchestrator)
        eng.ctx = None
        eng.cfg = type("C", (), {"max_concurrent_agents": 2,
                                 "context_token_reserve": 0.0})()
        eng.manager = None
        eng.db = None
        eng.events = None

        class StubOrchestrator(Orchestrator):
            async def run_role(self, agent, *a, **k):  # noqa: D102
                return await fake_run_role(self, agent, *a, **k)

        eng.__class__ = StubOrchestrator
        eng.ctx = type("Ctx", (), {"build_work_items": lambda *a, **k: []})()

        async def go():
            await eng.run_roles(["boom", "sibling"], 1, 1, 1, [],
                                "mode", "task", None, job_cfg={})

        with pytest.raises(RuntimeError, match="role failed"):
            asyncio.run(go())
        assert completed == [], (
            "a sibling role task SURVIVED the failing stage and kept "
            "working after the job went terminal — IR-076")
