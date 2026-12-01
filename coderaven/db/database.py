"""SQLite persistence: connection management, WAL mode, and schema migrations.

Migrations are applied in order and recorded in ``schema_version``. The same
schema works on Linux and Windows (pure stdlib sqlite3; no external service).
"""
from __future__ import annotations

import logging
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
]


class Database:
    """Thin synchronous sqlite3 wrapper. All access is serialized with a lock
    and every mutation runs inside a transaction helper."""

    def __init__(self, path: str | Path):
        self.path = str(path)
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.path, check_same_thread=False, timeout=30)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._conn.execute("PRAGMA busy_timeout=30000")
        self.migrate()

    # ------------------------------------------------------------- primitives
    @contextmanager
    def transaction(self):
        """CR-047: atomic multi-statement transaction with BEGIN IMMEDIATE
        — writer-level serialization makes concurrent transitions safe: the
        second writer blocks until the first commits, then re-validates
        against the committed state. Any exception rolls back ALL changes."""
        self._conn.execute("BEGIN IMMEDIATE")
        self._in_tx = True
        try:
            yield self
        except BaseException:
            self._conn.rollback()
            raise
        else:
            self._conn.commit()
        finally:
            self._in_tx = False

    def execute_rowcount(self, sql: str, params: Iterable[Any] = ()) -> int:
        """Run a mutation and return the affected ROW COUNT — the primitive
        for atomic state transitions (e.g. CR-070 plan claiming) where the
        WHERE guard decides success."""
        with self._lock:
            cur = self._conn.execute(sql, tuple(params))
            if not getattr(self, "_in_tx", False):
                self._conn.commit()
            return cur.rowcount

    def execute(self, sql: str, params: Iterable[Any] = ()) -> int:
        """Run a mutation, return lastrowid."""
        with self._lock:
            cur = self._conn.execute(sql, tuple(params))
            if not getattr(self, "_in_tx", False):
                # CR-047: inside an explicit transaction, commit control
                # belongs to the transaction context (atomic rollback)
                self._conn.commit()
            return cur.lastrowid or 0

    def executemany(self, sql: str, seq: Iterable[tuple]) -> None:
        with self._lock, self._conn:
            self._conn.executemany(sql, seq)

    def query(self, sql: str, params: Iterable[Any] = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._conn.execute(sql, tuple(params)).fetchall()

    def query_one(self, sql: str, params: Iterable[Any] = ()) -> sqlite3.Row | None:
        with self._lock:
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

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.commit()
                self._conn.close()
            except sqlite3.Error:
                pass

    # ------------------------------------------------------------- migrations
    def migrate(self) -> None:
        with self._lock:
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS schema_version (version INTEGER NOT NULL)"
            )
            row = self._conn.execute(
                "SELECT MAX(version) AS v FROM schema_version"
            ).fetchone()
            current = (row["v"] if row and row["v"] is not None else 0)
            for version, script in MIGRATIONS:
                if version <= current:
                    continue
                t0 = time.time()
                with self._conn:
                    try:
                        self._conn.executescript(script)
                    except sqlite3.OperationalError as exc:
                        # Duplicate-column from an in-place edit of an already
                        # applied migration (e.g. analyzer_runs.containment).
                        if "duplicate column" not in str(exc).lower():
                            raise
                    self._conn.execute(
                        "INSERT INTO schema_version (version) VALUES (?)", (version,)
                    )
                log.info("applied migration %s in %.0fms", version, (time.time() - t0) * 1000)
                if version >= 26:
                    # CR-065: conservative backfill — existing rows lack
                    # execution provenance; mark them explicitly instead of
                    # inventing an execution status
                    self._conn.execute(
                        "UPDATE test_runs SET status = 'legacy_unverified' "
                        "WHERE status IS NULL")
                if version >= 27:
                    # CR-077: pre-1.0.6 specifications carry no approval-time
                    # hash — they stay valid records but cannot anchor NEW
                    # evidence until re-approved (conservative, never invented)
                    self._conn.execute(
                        "UPDATE assertion_specs SET status = 'legacy_unpinned' "
                        "WHERE spec_hash IS NULL AND status = 'approved'")
            self._conn.commit()
            cols = {r["name"] for r in self._conn.execute(
                "PRAGMA table_info(analyzer_runs)")}
            if cols:
                if "containment" not in cols:
                    self._conn.execute(
                        "ALTER TABLE analyzer_runs ADD COLUMN containment TEXT")
                if "error" not in cols:
                    self._conn.execute(
                        "ALTER TABLE analyzer_runs ADD COLUMN error TEXT")
                self._conn.commit()


def utcnow() -> float:
    return time.time()
