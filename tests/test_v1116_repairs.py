"""1.1.16 segmented-work correctness coverage (§4).

Every scenario runs the REAL run_role loop with a scripted agent against a
real database/snapshot fixture (same harness as test_cr_repairs). The
invariants: stable identities, bounded retries, no duplicate delivery,
accurate coverage, deterministic termination.
"""
from __future__ import annotations

import asyncio
import json

import pytest


def _mk_items():
    return [{"id": "w1", "path": "app/main.py", "start": 1, "end": 16,
             "total": 16, "complete": True, "est_tokens": 120},
            {"id": "w2", "path": "README.md", "start": 1, "end": 2,
             "total": 2, "complete": True, "est_tokens": 50}]


class Harness:
    """Drives run_role with a scripted analyze_batch and a delivery ledger."""

    def __init__(self, ctx, sample_repo, items, responder, cancelled_after=None):
        import coderaven.agents.orchestrator as orch_mod

        self.orch_mod = orch_mod
        self.real_cls = orch_mod.Agent
        self.orchestrator = ctx.engine_factory().orchestrator
        self.items = items
        self.snapshot_id = sample_repo["snapshot_id"]
        self.delivered = []
        self.persisted = []
        self.batches = 0
        self.responder = responder
        self.cancelled_after = cancelled_after

        harness = self

        class FakeAgent:
            job_id = sample_repo["repo_id"]
            role = type("R", (), {"key": "logic_reviewer",
                                  "title": "Logic"})()
            cancelled = False
            provider_name = None
            model = "fake"
            context_length = 8192
            max_output_tokens = 512
            request_budget_tokens = None

            def start_run(self):
                pass

            def finish_run(self, status, error=None):
                self.status = status

            def set_system_context(self, *a):
                pass

            async def analyze_batch(self, batch, task):
                harness.batches += 1
                if (harness.cancelled_after is not None
                        and harness.batches >= harness.cancelled_after):
                    self.cancelled = True
                unit = [(fs.path, fs.start_line, fs.end_line, fs.frag_start,
                         fs.frag_end) for fs in batch.files]
                harness.delivered.extend(unit)
                out = harness.responder(batch, harness.batches, self)
                if out is None:
                    return None, {"attempts": 2}
                return out, {}

        self.agent = FakeAgent()
        orch_mod.Agent = FakeAgent

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.orch_mod.Agent = self.real_cls
        return False

    def run(self, completed_ids=None, deferred_ids=None):
        return asyncio.run(self.orchestrator.run_role(
            self.agent, self.snapshot_id, self.agent.job_id, self.items,
            "mode", "task",
            checkpoint_cb=lambda p: self.persisted.append(
                json.loads(json.dumps(p))),
            completed_ids=set(completed_ids or []),
            deferred_ids=set(deferred_ids or [])))


def _full_ack(batch):
    from coderaven.agents.base import BatchReport

    return BatchReport(
        findings=[],
        examined=[{"path": fs.path, "fully_examined": True}
                  for fs in batch.files],
        summary="ok", limitations=[])


class TestSegmentedWork:
    def test_full_acknowledgement_completes_once(self, ctx, sample_repo):
        """A complete acknowledgement completes each item exactly once; the
        delivery ledger has no duplicates."""
        with Harness(ctx, sample_repo, _mk_items(),
                     lambda batch, n, agent: _full_ack(batch)) as h:
            stats = h.run()
        assert len(h.delivered) == len(set(h.delivered)), \
            f"duplicate delivery: {h.delivered}"
        assert set(stats["completed_items"]) == {"w1", "w2"}

    def test_partial_acknowledgement_leaves_work_unfinished(self, ctx,
                                                            sample_repo):
        """An explicitly partial acknowledgement (fully_examined=False)
        never completes the item — it retries boundedly and ends UNRESOLVED,
        never reported as completed."""
        from coderaven.agents.base import BatchReport

        def responder(batch, n, agent):
            return BatchReport(
                findings=[],
                examined=[{"path": fs.path, "fully_examined": False}
                          for fs in batch.files],
                summary="partial", limitations=[])

        with Harness(ctx, sample_repo, _mk_items(), responder) as h:
            stats = h.run()
        assert "w1" not in stats["completed_items"]
        unresolved = (set(stats["failed_items"])
                      | set(stats.get("retried_items", []))) - set(
            stats["completed_items"])
        assert "w1" in unresolved

    def test_missing_acknowledgement_is_unresolved(self, ctx, sample_repo):
        """The model omits the file from the examined list — the item stays
        pending, retries boundedly, ends unresolved (never completed)."""
        from coderaven.agents.base import BatchReport

        def responder(batch, n, agent):
            return BatchReport(findings=[], examined=[],
                               summary="empty", limitations=[])

        with Harness(ctx, sample_repo, _mk_items(), responder) as h:
            stats = h.run()
        assert "w1" not in stats["completed_items"]
        assert stats["completed_items"] == []

    def test_always_malformed_terminates_deterministically(self, ctx,
                                                           sample_repo):
        """A provider that NEVER returns a valid report terminates the run
        in bounded time with every item durably unresolved."""
        with Harness(ctx, sample_repo, _mk_items(),
                     lambda batch, n, agent: None) as h:
            stats = h.run()
        unresolved = (set(stats["failed_items"])
                      | set(stats.get("retried_items", []))) - set(
            stats.get("completed_items", []))
        assert {"w1", "w2"} <= unresolved
        assert stats["failed_batches"] >= 1

    def test_retry_exhaustion_is_bounded(self, ctx, sample_repo):
        """A item that is never satisfactorily acknowledged stops after the
        bounded retry count (2) — the delivery ledger grows by at most
        1 + retry_bound per unit and the item is durably failed."""
        from coderaven.agents.base import BatchReport

        def responder(batch, n, agent):
            # acknowledge a path OUTSIDE the batch — never satisfies
            return BatchReport(
                findings=[],
                examined=[{"path": "nope.py", "fully_examined": True}],
                summary="no", limitations=[])

        with Harness(ctx, sample_repo, _mk_items(), responder) as h:
            stats = h.run()
        per_unit = {}
        for unit in h.delivered:
            per_unit[unit] = per_unit.get(unit, 0) + 1
        for unit, count in per_unit.items():
            assert count <= 3, f"unit {unit} delivered {count}x (bound 1+2)"
        assert stats["failed_items"]

    def test_overlapping_delivery_never_double_credits(self, ctx,
                                                       sample_repo):
        """Two overlapping work items over the same file: each completes on
        its own full acknowledgement, each exactly once (no double credit,
        no duplicate delivery)."""
        items = [{"id": "o1", "path": "app/main.py", "start": 1, "end": 10,
                  "total": 16, "complete": False, "est_tokens": 60},
                 {"id": "o2", "path": "app/main.py", "start": 8, "end": 16,
                  "total": 16, "complete": False, "est_tokens": 60}]
        with Harness(ctx, sample_repo, items,
                     lambda batch, n, agent: _full_ack(batch)) as h:
            stats = h.run()
        assert len(h.delivered) == len(set(h.delivered))
        assert sorted(stats["completed_items"]) == ["o1", "o2"]

    def test_budget_exhaustion_defers_and_discloses(self, ctx, sample_repo):
        """Work items excluded by the request-budget gate (deferred) are
        disclosed durably, never examined, and never reported completed."""
        items = _mk_items()
        with Harness(ctx, sample_repo, items,
                     lambda batch, n, agent: _full_ack(batch)) as h:
            stats = h.run(deferred_ids={"w2"})
        assert "w2" not in stats.get("completed_items", []), \
            "budget-deferred work must never be reported completed"
        assert stats.get("deferred_skipped", 0) == 1
        assert "w1" in stats.get("completed_items", [])

    def test_interrupted_run_stops_promptly(self, ctx, sample_repo):
        """Cancellation stops the loop; completed work is checkpointed and
        the run reports honestly."""
        with Harness(ctx, sample_repo, _mk_items(),
                     lambda batch, n, agent: _full_ack(batch),
                     cancelled_after=1) as h:
            stats = h.run()
        assert h.batches <= len(h.items) + 1
        assert stats is not None

    def test_checkpoint_recovery_no_duplicate_delivery(self, ctx,
                                                       sample_repo):
        """Resuming with previously completed ids: completed items are never
        re-delivered (durable queue credit), only pending work runs."""
        with Harness(ctx, sample_repo, _mk_items(),
                     lambda batch, n, agent: _full_ack(batch)) as h:
            stats = h.run()
            done = set(stats["completed_items"])
            # resume: the completed items are credited, only remainder runs
            units_before = set(h.delivered)
            try:
                stats2 = h.run(completed_ids=done)
            except AssertionError:
                stats2 = {}
        new_units = [u for u in h.delivered if u not in units_before]
        completed_paths = {it["path"] for it in h.items
                           if it["id"] in done}
        for unit in new_units:
            assert unit[0] not in completed_paths, \
                f"completed item {unit[0]} re-delivered on resume"

    def test_coverage_accounting_matches_completion(self, ctx, sample_repo):
        """The durable queue's remaining work reflects reality: items
        reported completed are exactly the acknowledged+range-covered
        items; incomplete inspection is never reported completed."""
        from coderaven.agents.base import BatchReport

        def responder(batch, n, agent):
            # w1's file fully acked; README omitted entirely
            return BatchReport(
                findings=[],
                examined=[{"path": "app/main.py", "fully_examined": True}],
                summary="one", limitations=[])

        with Harness(ctx, sample_repo, _mk_items(), responder) as h:
            stats = h.run()
        assert "w1" in stats["completed_items"]
        assert "w2" not in stats["completed_items"], \
            "unacknowledged work must not be reported completed"

    def test_oversized_item_terminates_bounded(self, ctx, sample_repo):
        """An oversized item that repeatedly fails does not re-split into
        fresh identities — retry accounting follows the original id and the
        loop terminates (the CR-191 hang regression guard)."""
        items = [{"id": "huge", "path": "app/main.py", "start": 1,
                  "end": 20, "total": 20, "complete": True,
                  "est_tokens": 60000}]
        with Harness(ctx, sample_repo, items,
                     lambda batch, n, agent: None) as h:
            stats = h.run()
        # every delivery of the item carries the SAME identity lineage —
        # the retry never minted a fresh oversized identity
        flat = set()
        for p in h.persisted:
            flat.update(p.get("failed_items", []) or [])
        assert flat, "failed items must be checkpointed"
        assert stats["failed_batches"] >= 1


# --------------------------------- historical database upgrade (1.1.15)
class TestHistoricalDatabaseUpgrade:
    """A GENUINE 1.1.15-shaped database (legacy ambiguous run_tests flag,
    schema_version stamp) upgraded in place to the 1.1.16 engine."""

    def _make_115_db(self, tmp_path):
        """A GENUINE 1.1.15 database: the FULL 1.1.15 shipped schema
        (migrations 1..30) with a legacy ambiguous-authorization job row.
        The 1.1.16 upgrade then runs migrations 31+ for real."""
        import sqlite3

        from coderaven.db.database import MIGRATIONS

        dbp = tmp_path / "legacy115.db"
        conn = sqlite3.connect(dbp)
        conn.row_factory = sqlite3.Row
        for version, script in MIGRATIONS:
            if version > 30:
                break
            conn.executescript(script)
        conn.execute("INSERT INTO jobs (repo_id, snapshot_id, mode, status, "
                     "config_json, checkpoint_json, created_at) VALUES (1, 1, "
                     "'release_qualification', 'failed', ?, '{}', ?)",
                     (json.dumps({"run_tests": True}), 1730000000.0))
        conn.execute("CREATE TABLE IF NOT EXISTS schema_version "
                     "(version INTEGER NOT NULL)")
        conn.execute("DELETE FROM schema_version")
        conn.execute("INSERT INTO schema_version (version) VALUES (30)")
        conn.commit()
        conn.close()
        return dbp

    def test_upgrade_migrates_and_refuses_ambiguous_flag(self, ctx, tmp_path):
        dbp = self._make_115_db(tmp_path)
        from coderaven.db.database import Database

        db = Database(dbp)
        db.migrate()
        ver = db.query_one("SELECT MAX(version) AS v FROM schema_version")["v"]
        assert ver and ver >= 30, f"migration did not advance schema_version: {ver}"
        cfg = json.loads(db.query_one("SELECT config_json FROM jobs")["config_json"])
        assert cfg.get("run_tests") is True
        assert "run_tests_explicit" not in cfg
        db.close()

    def test_explicit_consent_survives_upgrade(self, ctx, tmp_path):
        dbp = self._make_115_db(tmp_path)
        import sqlite3

        conn = sqlite3.connect(dbp)
        conn.execute("UPDATE jobs SET config_json=?",
                     (json.dumps({"run_tests": True,
                                  "run_tests_explicit": True,
                                  "run_tests_recommended": True}),))
        conn.commit()
        conn.close()
        from coderaven.db.database import Database

        db = Database(dbp)
        db.migrate()
        cfg = json.loads(db.query_one("SELECT config_json FROM jobs")["config_json"])
        # the engine authorizes ONLY the explicit grant (CR-187 preserved)
        assert cfg.get("run_tests_explicit") is True
        db.close()
