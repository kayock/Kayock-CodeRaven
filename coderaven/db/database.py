"""SQLite persistence: connection management, WAL mode, and schema migrations.

Migrations are applied in order and recorded in ``schema_version``. The same
schema works on Linux and Windows (pure stdlib sqlite3; no external service).
"""
from __future__ import annotations

import logging
import itertools
import sqlite3
from contextlib import contextmanager
import threading
import time
from collections.abc import Iterable
from pathlib import Path
from typing import Any

log = logging.getLogger("coderaven.db")

MIGRATIONS: list[tuple[int, str]] = [
    (1, """
    CREATE TABLE IF NOT EXISTS settings (
        key TEXT PRIMARY KEY, value TEXT NOT NULL)""",
     ),
    (2, """
    CREATE TABLE IF NOT EXISTS repositories (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        source_type TEXT NOT NULL,             -- local | git | zip | github
        source_url TEXT,
        local_path TEXT NOT NULL,
        default_branch TEXT,
        notes TEXT,
        created_at REAL NOT NULL,
        updated_at REAL NOT NULL)"""),
    (3, """
    CREATE TABLE IF NOT EXISTS snapshots (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        repo_id INTEGER NOT NULL REFERENCES repositories(id),
        commit_hash TEXT,
        manifest_hash TEXT NOT NULL,
        label TEXT,
        branch TEXT,
        tag TEXT,
        parent_snapshot_id INTEGER,
        created_at REAL NOT NULL)"""),
    (4, """
    CREATE TABLE IF NOT EXISTS files (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        snapshot_id INTEGER NOT NULL REFERENCES snapshots(id),
        path TEXT NOT NULL,
        content_hash TEXT,
        size INTEGER NOT NULL,
        language TEXT,
        excluded INTEGER NOT NULL DEFAULT 0,
        binary INTEGER NOT NULL DEFAULT 0,
        status TEXT NOT NULL DEFAULT 'active')"""),
    (5, """
    CREATE TABLE IF NOT EXISTS symbols (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        snapshot_id INTEGER NOT NULL REFERENCES snapshots(id),
        file_path TEXT NOT NULL,
        kind TEXT NOT NULL,                    -- function | class | method
        name TEXT NOT NULL,
        qualified_name TEXT,
        line_start INTEGER,
        line_end INTEGER,
        signature TEXT)"""),
    (6, """
    CREATE TABLE IF NOT EXISTS file_deps (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        snapshot_id INTEGER NOT NULL REFERENCES snapshots(id),
        file_path TEXT NOT NULL,
        depends_on_path TEXT NOT NULL,
        kind TEXT NOT NULL DEFAULT 'import',
        external INTEGER NOT NULL DEFAULT 0)"""),
    (7, """
    CREATE TABLE IF NOT EXISTS jobs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        repo_id INTEGER NOT NULL REFERENCES repositories(id),
        snapshot_id INTEGER REFERENCES snapshots(id),
        baseline_snapshot_id INTEGER,
        mode TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'queued', -- queued|running|paused|cancelling|cancelled|completed|failed
        stage TEXT,
        progress REAL NOT NULL DEFAULT 0,
        config_json TEXT NOT NULL DEFAULT '{}',
        checkpoint_json TEXT NOT NULL DEFAULT '{}',
        error TEXT,
        created_at REAL NOT NULL,
        started_at REAL,
        finished_at REAL,
        cancel_requested INTEGER NOT NULL DEFAULT 0,
        pause_requested INTEGER NOT NULL DEFAULT 0)"""),
    (8, """
    CREATE TABLE IF NOT EXISTS job_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        job_id INTEGER NOT NULL REFERENCES jobs(id),
        ts REAL NOT NULL,
        level TEXT NOT NULL DEFAULT 'info',
        stage TEXT,
        agent TEXT,
        message TEXT NOT NULL,
        data_json TEXT)"""),
    (9, """
    CREATE TABLE IF NOT EXISTS findings (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        job_id INTEGER REFERENCES jobs(id),
        snapshot_id INTEGER REFERENCES snapshots(id),
        uid TEXT NOT NULL,
        title TEXT NOT NULL,
        severity TEXT NOT NULL,                -- critical|high|medium|low|info
        confidence REAL NOT NULL DEFAULT 0.5,
        status TEXT NOT NULL DEFAULT 'suspected_defect',
        category TEXT,
        file_path TEXT,
        line_start INTEGER,
        line_end INTEGER,
        evidence TEXT,
        explanation TEXT,
        impact TEXT,
        reproduction TEXT,
        repair_recommendation TEXT,
        regression_test TEXT,
        origin_agent TEXT,
        origin_type TEXT NOT NULL DEFAULT 'ai',    -- ai | analyzer | test | verifier
        origin_tool TEXT,
        verification_json TEXT,
        dedup_key TEXT,
        merged_count INTEGER NOT NULL DEFAULT 0,
        created_at REAL NOT NULL,
        updated_at REAL NOT NULL)"""),
    (10, """
    CREATE TABLE IF NOT EXISTS coverage (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        job_id INTEGER NOT NULL REFERENCES jobs(id),
        file_path TEXT NOT NULL,
        language TEXT,
        ai_state TEXT NOT NULL DEFAULT 'not_examined',
        static_state TEXT NOT NULL DEFAULT 'not_examined',
        test_state TEXT NOT NULL DEFAULT 'not_examined',
        agents_json TEXT NOT NULL DEFAULT '[]',
        analyzers_json TEXT NOT NULL DEFAULT '[]',
        notes TEXT,
        updated_at REAL NOT NULL)"""),
    (11, """
    CREATE TABLE IF NOT EXISTS agent_runs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        job_id INTEGER NOT NULL REFERENCES jobs(id),
        agent_role TEXT NOT NULL,
        provider TEXT,
        model TEXT,
        status TEXT NOT NULL DEFAULT 'running',
        calls INTEGER NOT NULL DEFAULT 0,
        prompt_tokens INTEGER NOT NULL DEFAULT 0,
        completion_tokens INTEGER NOT NULL DEFAULT 0,
        started_at REAL NOT NULL,
        finished_at REAL,
        error TEXT)"""),
    (12, """
    CREATE TABLE IF NOT EXISTS test_runs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        job_id INTEGER REFERENCES jobs(id),
        framework TEXT NOT NULL,
        tier TEXT,                              -- unit|integration|e2e|mocked|live
        command TEXT NOT NULL,
        exit_code INTEGER,
        stdout_path TEXT,
        stderr_path TEXT,
        total INTEGER, passed INTEGER, failed INTEGER, skipped INTEGER,
        duration_sec REAL,
        coverage_json TEXT,
        env_json TEXT,
        sandbox_mode TEXT,
        created_at REAL NOT NULL)"""),
    (13, """
    CREATE TABLE IF NOT EXISTS knowledge (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        repo_id INTEGER NOT NULL REFERENCES repositories(id),
        kind TEXT NOT NULL,                     -- architecture|dependency_map|finding_history|standards|review_instructions|test_history|false_positive|accepted_risk|pattern
        subject TEXT,
        content TEXT NOT NULL,
        snapshot_hash TEXT,
        job_id INTEGER,
        created_at REAL NOT NULL,
        invalidated_at REAL)"""),
    (14, """
    CREATE TABLE IF NOT EXISTS repairs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        finding_id INTEGER NOT NULL REFERENCES findings(id),
        diff TEXT NOT NULL,
        proposed_by TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'proposed', -- proposed|approved|applied|rejected|failed
        target_path TEXT,
        created_at REAL NOT NULL,
        applied_at REAL,
        verification_job_id INTEGER)"""),
    (15, """
    CREATE TABLE IF NOT EXISTS qualifications (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        job_id INTEGER REFERENCES jobs(id),
        snapshot_id INTEGER REFERENCES snapshots(id),
        verdict TEXT NOT NULL,                  -- qualified|qualified_with_limitations|not_qualified|insufficient_evidence
        rationale TEXT NOT NULL,
        checks_json TEXT NOT NULL DEFAULT '[]',
        created_at REAL NOT NULL)"""),
    (16, """
    CREATE TABLE IF NOT EXISTS benchmarks (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        kind TEXT NOT NULL,                     -- deterministic | ai_inference
        started_at REAL NOT NULL,
        finished_at REAL,
        results_json TEXT)"""),
    (17, """
    CREATE TABLE IF NOT EXISTS reports (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        job_id INTEGER REFERENCES jobs(id),
        format TEXT NOT NULL,
        path TEXT NOT NULL,
        sha256 TEXT,
        created_at REAL NOT NULL)"""),
    (18, """
    CREATE TABLE IF NOT EXISTS github_actions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        job_id INTEGER REFERENCES jobs(id),
        kind TEXT NOT NULL,                     -- review_comment|pr_summary|check_run|sarif_upload
        target TEXT,
        payload_json TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'preview', -- preview|authorized|executed|declined|failed
        created_at REAL NOT NULL,
        executed_at REAL,
        result_json TEXT)"""),
    (19, """
    CREATE INDEX IF NOT EXISTS idx_findings_job ON findings(job_id);
    CREATE INDEX IF NOT EXISTS idx_findings_snap ON findings(snapshot_id);
    CREATE INDEX IF NOT EXISTS idx_files_snap ON files(snapshot_id);
    CREATE INDEX IF NOT EXISTS idx_symbols_snap ON symbols(snapshot_id);
    CREATE INDEX IF NOT EXISTS idx_deps_snap ON file_deps(snapshot_id);
    CREATE INDEX IF NOT EXISTS idx_events_job ON job_events(job_id, id);
    CREATE INDEX IF NOT EXISTS idx_coverage_job ON coverage(job_id);
    CREATE INDEX IF NOT EXISTS idx_jobs_repo ON jobs(repo_id);
    CREATE INDEX IF NOT EXISTS idx_knowledge_repo ON knowledge(repo_id);
    """),
    (20, """
    CREATE TABLE IF NOT EXISTS token_usage_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        provider TEXT NOT NULL,
        model TEXT NOT NULL,
        prompt_tokens INTEGER NOT NULL DEFAULT 0,
        completion_tokens INTEGER NOT NULL DEFAULT 0,
        ts REAL NOT NULL)"""),
    (21, """
    CREATE TABLE IF NOT EXISTS patches (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        job_id INTEGER REFERENCES jobs(id),
        finding_id INTEGER REFERENCES findings(id),
        patch_text TEXT NOT NULL,
        target_files TEXT,
        proposed_by TEXT NOT NULL,
        created_at REAL NOT NULL,
        export_path TEXT)"""),
    (22, """
    ALTER TABLE github_actions ADD COLUMN payload_hash TEXT;
    ALTER TABLE test_runs ADD COLUMN outcome TEXT;
    CREATE TABLE IF NOT EXISTS token_reservations (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        provider TEXT NOT NULL,
        estimated_tokens INTEGER NOT NULL,
        reconciled INTEGER NOT NULL DEFAULT 0,
        ts REAL NOT NULL)"""),
    (23, """
    ALTER TABLE token_usage_log ADD COLUMN kind TEXT DEFAULT 'reported';
    ALTER TABLE token_usage_log ADD COLUMN reservation_id INTEGER;
    ALTER TABLE token_reservations ADD COLUMN state TEXT DEFAULT 'open';
    ALTER TABLE token_reservations ADD COLUMN reconciled_tokens INTEGER DEFAULT 0;
    UPDATE token_reservations SET state = CASE WHEN reconciled = 1 THEN 'reconciled' ELSE 'open' END;
    ALTER TABLE github_actions ADD COLUMN outcome_certainty TEXT;
"""),
    (24, """
    ALTER TABLE findings ADD COLUMN reproduction_evidence_json TEXT;
    CREATE TABLE IF NOT EXISTS analyzer_runs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        job_id INTEGER NOT NULL,
        analyzer_id TEXT NOT NULL,
        status TEXT NOT NULL,
        finding_count INTEGER DEFAULT 0,
        ts REAL NOT NULL);
    -- CR-127: OBSERVED containment per analyzer execution.
    ALTER TABLE analyzer_runs ADD COLUMN containment TEXT;
    CREATE TABLE IF NOT EXISTS adjudications (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        finding_id INTEGER NOT NULL,
        finding_uid TEXT NOT NULL,
        job_id INTEGER,
        old_status TEXT,
        new_status TEXT NOT NULL,
        adjudicator TEXT NOT NULL,
        authority TEXT,
        justification TEXT NOT NULL,
        evidence_note TEXT,
        created_at REAL NOT NULL);
"""),
    (25, """
    -- CR-051: per-role inspection states (role -> {fully, ranges, chunks});
    -- agents_json remains a reporting index, never a completeness proof
    ALTER TABLE coverage ADD COLUMN role_states_json TEXT;
    -- CR-052: verification progress tracked SEPARATELY from inspection
    -- coverage; verification can never raise inspection completeness
    ALTER TABLE coverage ADD COLUMN verification_state TEXT DEFAULT 'not_started';
"""),
    (26, """
    -- CR-065: authoritative execution status and diagnostics; exit_code
    -- stays NULL when the runner never observed an exit (never inferred 0)
    ALTER TABLE test_runs ADD COLUMN status TEXT;
    ALTER TABLE test_runs ADD COLUMN error TEXT;
    -- (outcome already exists from an earlier migration)
    ALTER TABLE test_runs ADD COLUMN output_truncated INTEGER;
    -- CR-057: the snapshot this execution actually ran against, recorded by
    -- the runner at execution time (never copied from the finding)
    ALTER TABLE test_runs ADD COLUMN snapshot_id INTEGER;
    ALTER TABLE test_runs ADD COLUMN runner_id TEXT;
    -- CR-058: runner-recorded artifact manifest (path -> {sha256, size})
    ALTER TABLE test_runs ADD COLUMN artifact_hashes_json TEXT;
    -- CR-063: approved patch integrity + honest application lifecycle.
    -- The 1.0.4 apply path wrote status/applied_at/target_path columns that
    -- never existed — application state was silently lost.
    ALTER TABLE patches ADD COLUMN status TEXT;
    ALTER TABLE patches ADD COLUMN applied_at REAL;
    ALTER TABLE patches ADD COLUMN target_path TEXT;
    ALTER TABLE patches ADD COLUMN patch_hash TEXT;
    -- CR-056: immutable, approved assertion specifications persisted
    -- BEFORE execution; evidence evaluation consumes only these
    CREATE TABLE IF NOT EXISTS assertion_specs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        finding_id INTEGER NOT NULL,
        finding_uid TEXT NOT NULL,
        snapshot_id INTEGER NOT NULL,
        job_id INTEGER,
        spec_json TEXT NOT NULL,
        approved_by TEXT NOT NULL,
        authority TEXT,
        status TEXT NOT NULL DEFAULT 'approved',
        created_at REAL NOT NULL);
"""),
    (27, """
    -- CR-077: the specification hash is pinned AT APPROVAL TIME — evidence
    -- recording verifies the pinned hash instead of re-deriving it
    ALTER TABLE assertion_specs ADD COLUMN spec_hash TEXT;
    -- CR-070: immutable, approved reproduction execution plans. The exact
    -- command, environment, isolation policy, resource limits and network
    -- authorization are persisted BEFORE execution; execution consumes the
    -- approved plan exactly (atomic claiming prevents replay/concurrency)
    CREATE TABLE IF NOT EXISTS reproduction_plans (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        finding_id INTEGER NOT NULL,
        finding_uid TEXT NOT NULL,
        snapshot_id INTEGER NOT NULL,
        job_id INTEGER NOT NULL,
        spec_id INTEGER NOT NULL,
        spec_hash TEXT NOT NULL,
        command TEXT NOT NULL,
        env_json TEXT NOT NULL,
        isolation_policy TEXT NOT NULL,
        resource_limits_json TEXT NOT NULL,
        allow_network INTEGER NOT NULL DEFAULT 0,
        plan_hash TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'approved',
        approved_by TEXT NOT NULL,
        authority TEXT,
        created_at REAL NOT NULL,
        claimed_at REAL,
        executed_run_id INTEGER,
        completed_at REAL);
    -- CR-070/077: execution records bind their plan and record the
    -- execution start identity for chronology validation
    ALTER TABLE test_runs ADD COLUMN plan_id INTEGER;
    ALTER TABLE test_runs ADD COLUMN started_at REAL;
    -- CR-076: patch integrity hash bound AT PROPOSAL VALIDATION TIME
    -- (target manifest, operation types, snapshot identity, exact text)
    ALTER TABLE patches ADD COLUMN validation_hash TEXT;
"""),
    (28, """
    -- CR-080: the COMPLETE effective isolation policy is frozen at plan
    -- approval time (resolved sandbox tier, weak-tier authorization,
    -- network policy, environment, resource limits) and enforced by the
    -- runner at execution — runtime configuration can never weaken an
    -- approved plan's isolation
    ALTER TABLE reproduction_plans ADD COLUMN isolation_json TEXT;
"""),
    (29, """
    -- CR-099: durable per-case benchmark results. Every scored case is
    -- persisted the moment it is scored; an interrupted benchmark run can
    -- resume without double-scoring a case (UNIQUE(run_id, kind, case_name)).
    CREATE TABLE IF NOT EXISTS benchmark_case_results (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        run_id TEXT NOT NULL,
        kind TEXT NOT NULL,
        case_name TEXT NOT NULL,
        status TEXT NOT NULL,
        result_json TEXT NOT NULL,
        created_at REAL NOT NULL,
        UNIQUE(run_id, kind, case_name));
    -- CR-102: merge provenance. When findings merge, the survivor keeps its
    -- identity and every merged finding's origin (agent/tool/type/evidence)
    -- is retained in an append-only table — merged evidence and originating
    -- agents are never lost.
    CREATE TABLE IF NOT EXISTS finding_merges (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        job_id INTEGER,
        survivor_uid TEXT NOT NULL,
        merged_uid TEXT NOT NULL,
        origin_agent TEXT,
        origin_tool TEXT,
        origin_type TEXT,
        strategy TEXT,
        evidence TEXT,
        merged_at REAL NOT NULL);
    -- CR-101: stable finding fingerprint (canonical path + symbol + defect
    -- family + rule + normalized evidence), independent of line shifts and
    -- generated titles.
    ALTER TABLE findings ADD COLUMN finding_fingerprint TEXT;
"""),
    (30, """
    -- Phase 3.3: structured-output reliability events. Every structured
    -- request records its outcome so first-pass success, recovery success,
    -- retry counts, token overhead and final failure rates are MEASURED,
    -- never assumed. Constrained decoding usage is recorded per request.
    CREATE TABLE IF NOT EXISTS structured_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        job_id INTEGER,
        agent_role TEXT,
        schema_name TEXT NOT NULL,
        attempt INTEGER NOT NULL DEFAULT 1,
        outcome TEXT NOT NULL,               -- first_pass | recovered | failed
        constrained INTEGER,                 -- provider-native schema output used
        attempts_used INTEGER,
        extra_tokens INTEGER DEFAULT 0,
        error TEXT,
        created_at REAL NOT NULL);
    -- Phase 5.4: verification evidence cache. An AI verdict is cached ONLY
    -- while snapshot identity (manifest hash), the affected source content,
    -- the verification criteria version and the provider/model remain
    -- identical — the key binds ALL of them; any change invalidates.
    CREATE TABLE IF NOT EXISTS verification_cache (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        cache_key TEXT NOT NULL UNIQUE,
        finding_uid TEXT,
        snapshot_id INTEGER,
        status TEXT NOT NULL,
        verdict_json TEXT NOT NULL,
        created_at REAL NOT NULL);
    -- Phase 6.1: deterministic repository relationship graph with explicit
    -- edge certainty. Approximate call graphs are retrieval aids, never
    -- presented as complete program understanding.
    CREATE TABLE IF NOT EXISTS repo_graph_edges (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        snapshot_id INTEGER NOT NULL,
        src_path TEXT NOT NULL,
        src_symbol TEXT,
        dst_path TEXT NOT NULL,
        dst_symbol TEXT,
        kind TEXT NOT NULL,                  -- call|inherit|test|route|model|config
        certainty TEXT NOT NULL,             -- exact|inferred|ambiguous|unresolved
        meta_json TEXT,
        created_at REAL NOT NULL,
        UNIQUE(snapshot_id, src_path, src_symbol, dst_path, dst_symbol, kind));
    CREATE INDEX IF NOT EXISTS idx_graph_edges_src ON repo_graph_edges(snapshot_id, src_path);
    CREATE INDEX IF NOT EXISTS idx_graph_edges_dst ON repo_graph_edges(snapshot_id, dst_path);
    -- Phase 6.5: incremental extraction state (per file + per snapshot)
    CREATE TABLE IF NOT EXISTS graph_file_state (
        snapshot_id INTEGER NOT NULL,
        path TEXT NOT NULL,
        content_hash TEXT,
        edge_count INTEGER DEFAULT 0,
        extracted_at REAL NOT NULL,
        PRIMARY KEY (snapshot_id, path));
    CREATE TABLE IF NOT EXISTS graph_state (
        snapshot_id INTEGER PRIMARY KEY,
        graph_version TEXT,
        state_json TEXT,
        updated_at REAL NOT NULL);
    -- CR-107: patch generation strategy + structured-edit validation outcome
    ALTER TABLE patches ADD COLUMN patch_strategy TEXT;
    -- CR-113: immutable benchmark run configuration persisted BEFORE
    -- execution; resume validates compatibility against this record.
    CREATE TABLE IF NOT EXISTS benchmark_runs (
        run_id TEXT PRIMARY KEY,
        kind TEXT NOT NULL,
        corpus_version TEXT,
        corpus_hash TEXT,
        provider TEXT,
        model TEXT,
        provider_backend TEXT,
        scorer_version TEXT,
        profile TEXT,
        analyzer_config TEXT,
        sampling_json TEXT,
        config_hash TEXT,
        status TEXT NOT NULL DEFAULT 'running',
        created_at REAL NOT NULL);
    -- CR-121: the EFFECTIVE benchmark configuration (normalized, secret-free)
    -- persisted as an immutable JSON manifest before execution.
    ALTER TABLE benchmark_runs ADD COLUMN effective_config_json TEXT;
"""),
    (31, """
    -- CR-127 containment was appended to migration 24 AFTER that version had
    -- already been applied on 1.0.10 databases. Those installs never received
    -- the column. Idempotent add (see migrate() _ensure_column as well).
    ALTER TABLE analyzer_runs ADD COLUMN containment TEXT;
"""),
    (32, """
    -- CR-098 scoring reads analyzer_runs.error; the original table never
    -- defined it. Add it so expanded AI benchmarks can persist case scores.
    ALTER TABLE analyzer_runs ADD COLUMN error TEXT;
"""),
    (33, """
    -- 1.1.6 P0.5: bind token-usage rows to their audit job so the operator
    -- can see per-request diagnostics (prompt/completion tokens, timeout vs
    -- failure kinds) on the job page instead of digging through the ledger.
    -- Advisory bookkeeping only; NULL for non-audit inference.
    ALTER TABLE token_usage_log ADD COLUMN job_id INTEGER;
"""),
    (34, """
    -- CR-173: per-file source extent (total source lines) recorded at
    -- coverage initialization. Completeness is measured against the FILE's
    -- real size — acknowledging one delivered line of a 100-line file must
    -- never produce a fully_examined aggregate.
    ALTER TABLE coverage ADD COLUMN total_lines INTEGER;
"""),
    (35, """
    -- IR-058 (1.1.17): explicit coordinate-validity accounting on findings.
    -- NULL = not assessed; 1 = valid; 0 = invalid (fractional, reversed or
    -- non-positive coordinates). Consumers must not ground evidence in
    -- coordinates flagged invalid.
    ALTER TABLE findings ADD COLUMN location_valid INTEGER;
    """),
]


class DatabaseClosedError(RuntimeError):
    """IR-007 (1.1.17): raised on use of an EXPLICITLY closed database.
    Closure is terminal — a closed handle never silently reopens; the
    error carries the closer fingerprint so the stray close is diagnosed
    at the failure site."""


class Database:
    """Thin synchronous sqlite3 wrapper. All access is serialized with a lock
    and every mutation runs inside a transaction helper."""

    def __init__(self, path: str | Path):
        self.path = str(path)
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        # IR-007/IR-008 (1.1.17): explicit lifecycle state + diagnostics
        self._closed = False
        self.closed_at: float | None = None
        self.closed_by: str | None = None
        self.open_count = 0
        self.close_count = 0
        self.open_count += 1
        log.info("database %s opened by %s", self.path,
                 self._caller_fingerprint())
        self._conn_handle: sqlite3.Connection | None = None
        self._conn = self._open()
        # CR-149: ONE re-entrant write/transaction lock guards ALL
        # connection use. A transaction holds it for its whole duration, so
        # no other thread can write (or read) inside another thread's
        # transaction, and rollback can never discard an unrelated write.
        # Ownership is thread-local: only the owning thread commits/rolls
        # back; nested transactions in the owning thread use SAVEPOINTs.
        # Deadlock-free by construction: this is the only lock.
        self._tx_lock = threading.RLock()
        self._tx_owner = threading.local()
        self._sp_seq = itertools.count(1)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._conn.execute("PRAGMA busy_timeout=30000")
        try:
            self.migrate()
        except BaseException:
            self._conn.close()
            raise

    # ------------------------------------------------------------- primitives
    @contextmanager
    def transaction(self):
        """CR-047 + CR-149: atomic, OWNED transaction.

        The re-entrant transaction lock is held for the WHOLE transaction:
        concurrent threads block for its duration (SQLite is single-writer
        anyway) and can no longer interleave writes into it — 1.1.10's
        shared ``_in_tx`` flag let an unrelated thread's write join the
        transaction and be discarded by its rollback. Ownership is
        thread-local; only the owning thread commits or rolls back. Nested
        ``transaction()`` calls in the owning thread are SAVEPOINTs.
        Transactions must not span awaits that hop threads."""
        with self._tx_lock:
            if getattr(self._tx_owner, "active", False):
                # nested transaction in the OWNING thread: savepoint
                sp = f"sp_{next(self._sp_seq)}"
                self._conn.execute(f"SAVEPOINT {sp}")
                try:
                    yield self
                except BaseException:
                    self._conn.execute(f"ROLLBACK TO {sp}")
                    self._conn.execute(f"RELEASE {sp}")
                    raise
                else:
                    self._conn.execute(f"RELEASE {sp}")
                return
            self._conn.execute("BEGIN IMMEDIATE")
            self._tx_owner.active = True
            try:
                yield self
                self._conn.commit()
            except BaseException:
                self._conn.rollback()
                raise
            finally:
                self._tx_owner.active = False

    def execute_rowcount(self, sql: str, params: Iterable[Any] = ()) -> int:
        """Run a mutation and return the affected ROW COUNT — the primitive
        for atomic state transitions (e.g. CR-070 plan claiming) where the
        WHERE guard decides success."""
        with self._tx_lock:
            try:
                cur = self._conn.execute(sql, tuple(params))
                if not getattr(self._tx_owner, "active", False):
                    self._conn.commit()
                return cur.rowcount
            except BaseException:
                # 1.1.6: a FAILED statement must not leave sqlite3's implicit
                # transaction open (e.g. an FK violation from an event for a
                # job id that does not exist). A leaked transaction poisoned
                # every later BEGIN IMMEDIATE on the shared connection with
                # "cannot start a transaction within a transaction" — the
                # 1.1.5 code only committed on the success path.
                if not getattr(self._tx_owner, "active", False):
                    try:
                        self._conn.rollback()
                    except sqlite3.Error:
                        pass
                raise

    def execute(self, sql: str, params: Iterable[Any] = ()) -> int:
        """Run a mutation, return lastrowid."""
        with self._tx_lock:
            try:
                cur = self._conn.execute(sql, tuple(params))
                if not getattr(self._tx_owner, "active", False):
                    # CR-047: inside an explicit transaction, commit control
                    # belongs to the transaction context (atomic rollback)
                    self._conn.commit()
                return cur.lastrowid or 0
            except BaseException:
                # 1.1.6: rollback on failure — see execute_rowcount
                if not getattr(self._tx_owner, "active", False):
                    try:
                        self._conn.rollback()
                    except sqlite3.Error:
                        pass
                raise

    def executemany(self, sql: str, seq: Iterable[tuple]) -> None:
        """CR-149: ``with self._conn`` COMMITTED unconditionally on exit —
        rows written inside a transaction that later rolled back stayed
        committed. executemany now joins the owning thread's transaction
        (atomic with it) or forms its own committed unit when none is
        active."""
        with self._tx_lock:
            try:
                self._conn.executemany(sql, list(seq))
                if not getattr(self._tx_owner, "active", False):
                    self._conn.commit()
            except BaseException:
                if not getattr(self._tx_owner, "active", False):
                    try:
                        self._conn.rollback()
                    except sqlite3.Error:
                        pass
                raise

    def query(self, sql: str, params: Iterable[Any] = ()) -> list[sqlite3.Row]:
        """CR-149: reads share the transaction lock — a concurrent reader
        can no longer observe or interleave with another thread's open
        transaction (same-thread reads inside the owner's own transaction
        still see its uncommitted state, which is the intended semantics)."""
        with self._tx_lock:
            return self._conn.execute(sql, tuple(params)).fetchall()

    def query_one(self, sql: str, params: Iterable[Any] = ()) -> sqlite3.Row | None:
        with self._tx_lock:
            return self._conn.execute(sql, tuple(params)).fetchone()

    def update(self, table: str, row_id: int, fields: dict[str, Any]) -> None:
        if not fields:
            return
        cols = ", ".join(f"{k} = ?" for k in fields)
        values = [*list(fields.values()), row_id]
        # nosec S608: table/column names come from internal constants only; values parameterized
        # security-audit justification: only internal identifiers interpolated; user values always bound via '?' params
        self.execute(f"UPDATE {table} SET {cols} WHERE id = ?", values)  # nosec

    def insert(self, table: str, fields: dict[str, Any]) -> int:
        cols = ", ".join(fields)
        marks = ", ".join("?" for _ in fields)
        # nosec S608: table/column names come from internal constants only; values parameterized
        return self.execute(
            f"INSERT INTO {table} ({cols}) VALUES ({marks})", list(fields.values())  # nosec - only internal identifiers interpolated; user values always bound via '?' params
        )

    # IR-007/IR-008 (1.1.17): the connection lifecycle is EXPLICIT and
    # terminal. 1.1.16's CR-195 transparent reconnection silently replaced
    # a closed handle with a fresh one — an explicitly closed database
    # must not pretend to work afterwards: use-after-close now raises
    # DatabaseClosedError carrying WHO closed the handle and WHEN, so a
    # stray closer is diagnosed at the failure site instead of being
    # absorbed. Every open/close is logged with a caller fingerprint
    # (IR-008) and exposed as counters/attributes.
    @staticmethod
    def _caller_fingerprint() -> str:
        """First stack frame outside this module — the code responsible
        for opening or closing the handle (IR-008 diagnostics)."""
        import inspect

        for frame in inspect.stack():
            if not frame.filename.endswith("db/database.py"):
                return (f"{Path(frame.filename).name}:{frame.lineno} "
                        f"({frame.function})")
        return "unknown"

    def _open(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, check_same_thread=False, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=30000")
        return conn

    @property
    def _conn(self) -> sqlite3.Connection:
        if self._closed:
            raise DatabaseClosedError(
                f"database {self.path} was closed at {self.closed_at} by "
                f"{self.closed_by} — explicit closure is terminal; create "
                "a new Database(path) instead of reusing a closed handle")
        return self._conn_handle

    @_conn.setter
    def _conn(self, value: sqlite3.Connection) -> None:
        self._conn_handle = value

    def close(self) -> None:
        """IR-006: an UNFINISHED transaction is rolled back, never
        committed — closure must not smuggle uncommitted state into the
        database. IR-008: the close is logged with the closer's caller
        fingerprint and recorded on the object."""
        closer = self._caller_fingerprint()
        with self._tx_lock:
            active_tx = bool(getattr(self._tx_owner, "active", False))
            if active_tx:
                log.warning(
                    "database %s closed while a transaction was ACTIVE — "
                    "rolled back (not committed); closer=%s", self.path,
                    closer)
                try:
                    self._conn_handle.rollback()
                except sqlite3.Error:
                    pass
            try:
                if not active_tx:
                    self._conn_handle.commit()
                self._conn_handle.close()
            except (sqlite3.Error, AttributeError):
                pass
            self._conn_handle = None
            self._closed = True
            self.closed_at = time.time()
            self.closed_by = closer
            self.close_count += 1
            log.info("database %s closed by %s (open_count=%d close_count=%d)",
                     self.path, closer, self.open_count, self.close_count)

    # ------------------------------------------------------------- migrations
    def migrate(self) -> None:
        # Own the writer lock before reading the schema version so concurrent
        # starters cannot both apply a pending migration.
        with self.transaction():
            self.execute("CREATE TABLE IF NOT EXISTS schema_version (version INTEGER NOT NULL)")
            current = self.query_one("SELECT MAX(version) AS v FROM schema_version")["v"] or 0
            for version, script in MIGRATIONS:
                if version <= current:
                    continue
                pending = ""
                for char in script:
                    pending += char
                    if char != ";" or not sqlite3.complete_statement(pending):
                        continue
                    self._migration_statement(pending)
                    pending = ""
                if pending.strip():
                    self._migration_statement(pending)
                if version == 26:
                    self.execute("UPDATE test_runs SET status = 'legacy_unverified' WHERE status IS NULL")
                if version == 27:
                    self.execute("UPDATE assertion_specs SET status = 'legacy_unpinned' "
                                 "WHERE spec_hash IS NULL AND status = 'approved'")
                self.execute("INSERT INTO schema_version (version) VALUES (?)", (version,))
            columns = {row["name"] for row in self.query("PRAGMA table_info(analyzer_runs)")}
            if columns and "containment" not in columns:
                self.execute("ALTER TABLE analyzer_runs ADD COLUMN containment TEXT")
            if columns and "error" not in columns:
                self.execute("ALTER TABLE analyzer_runs ADD COLUMN error TEXT")

    def _migration_statement(self, statement: str) -> None:
        # Historical schemas acquired these exact columns through backfill
        # before the numbered migrations containing the same additions.
        try:
            self.execute(statement)
        except sqlite3.OperationalError as error:
            if str(error).lower() not in {"duplicate column name: containment",
                                           "duplicate column name: error"}:
                raise
            column = str(error).rsplit(" ", 1)[-1].lower()
            expected = f"ALTER TABLE analyzer_runs ADD COLUMN {column} TEXT;"
            if not statement.strip().endswith(expected):
                raise


def utcnow() -> float:
    return time.time()
