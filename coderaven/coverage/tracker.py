"""Audit coverage tracking (product spec §9) — the honesty ledger.

Three independent dimensions are tracked per file:
  ai_state     — what AI agents actually inspected (not claimed, what the
                 context builder actually included and the agent acknowledged)
  static_state — which deterministic analyzers covered the file
  test_state   — test-run execution coverage where a coverage report exists

Distinct states: not_examined, partially_examined, fully_examined, excluded,
unsupported, analysis_failed, awaiting_verification, verification_completed.

These metrics measure *inspection coverage* (did an agent receive and reason
about the file), NOT defect absence, and NOT test suite line-coverage unless a
coverage report was actually produced.
"""
from __future__ import annotations

import json
import time

from coderaven.repo.languages import physical_line_count
from coderaven.db.database import Database

AI_STATES = ["not_examined", "partially_examined", "fully_examined", "excluded",
             "unsupported", "analysis_failed", "awaiting_verification",
             "verification_completed"]
STATIC_STATES = ["not_examined", "partially_examined", "fully_examined",
                 "excluded", "unsupported", "analysis_failed"]
TEST_STATES = ["not_examined", "partially_examined", "fully_examined", "excluded",
               "unsupported", "analysis_failed"]

METRIC_DEFINITIONS = {
    "ai_state": "Did AI agents receive the file content in their context and acknowledge examining it? "
                "fully_examined = whole file included and agent reported complete examination; "
                "partially_examined = excerpt/slices only.",
    "static_state": "Did at least one applicable deterministic analyzer execute over the file? "
                    "fully_examined = every applicable analyzer selected for the job covered the file.",
    "test_state": "Was the file exercised by an executed test run with a line-coverage report? "
                  "Requires an actual coverage artifact; otherwise stays not_examined. "
                  "Passing tests alone never set this to fully_examined.",
}


class CoverageTracker:
    def __init__(self, db: Database):
        self.db = db

    # ------------------------------------------------------------ lifecycle
    def initialize(self, job_id: int, snapshot_id: int, snapshot_service) -> int:
        """Create coverage rows for every snapshot file with honest defaults.
        CR-173: the file's real source extent (total lines) is recorded so
        completeness can be measured against the FILE, not against whatever
        excerpt happened to be delivered."""
        files = snapshot_service.files(snapshot_id, include_excluded=True)
        rows = []
        extents: dict[str, int | None] = {}
        for f in files:
            if f["status"] == "active" and not f["excluded"] and not f["binary"]:
                # 1.1.12 audit: an unknown-extension TEXT file still reaches
                # agents (indexable_files has no language filter) and agents
                # DO acknowledge examining it — marking it "unsupported"
                # permanently refused that credit (record_agent_review
                # returns early). Only BINARY content is not AI-inspectable.
                ai_state, static_state, test_state = ("not_examined",
                                                      "not_examined",
                                                      "not_examined")
                # CR-173: source extent for honest completeness accounting
                try:
                    content = snapshot_service.file_content(snapshot_id,
                                                            f["path"])
                    extents[f["path"]] = physical_line_count(content)
                except Exception:
                    extents[f["path"]] = None
            elif f["status"] == "active" and f["binary"]:
                ai_state, static_state, test_state = "unsupported", "unsupported", "unsupported"
            else:
                ai_state, static_state, test_state = "excluded", "excluded", "excluded"
            rows.append((job_id, f["path"], f.get("language"), ai_state, static_state,
                         test_state, "[]", "[]", None, time.time(),
                         extents.get(f["path"])))
        self.db.executemany(
            "INSERT INTO coverage (job_id, file_path, language, ai_state, static_state, "
            "test_state, agents_json, analyzers_json, notes, updated_at, total_lines) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT DO NOTHING", rows)
        return len(rows)

    def _touch(self, job_id: int, path: str) -> dict | None:
        row = self.db.query_one("SELECT * FROM coverage WHERE job_id = ? AND file_path = ?",
                                (job_id, path))
        return dict(row) if row else None

    # ------------------------------------------------------------- updates
    def record_agent_review(self, job_id: int, path: str, agent_key: str, fully: bool,
                            notes: str | None = None,
                            ranges: list[tuple] | None = None) -> None:
        """CR-051: record an inspection acknowledgement PER ROLE. `ranges` are
        the delivered chunks the agent acknowledged as included
        ((start, end, included) tuples). Each role's completion lives in its
        OWN role_states_json entry — one reviewer's complete pass can never
        be inferred from another reviewer's work. agents_json remains a
        reporting index only and never proves completeness."""
        row = self._touch(job_id, path)
        if not row or row["ai_state"] in ("excluded", "unsupported"):
            return
        agents = json.loads(row["agents_json"] or "[]")
        if agent_key not in agents:
            agents.append(agent_key)
        # aggregate ai_state: raised to fully_examined only when EVERY role
        # that has acknowledged work on this file examined it fully; a role
        # examining an excerpt must keep the file partial regardless of
        # other roles' complete passes (CR-051)
        roles = self._role_states(row)
        rs = roles.get(agent_key) or {"acked": [], "delivered": [], "chunks": 0}
        delivered = [(int(s), int(e), bool(inc)) for (s, e, inc) in (ranges or [])]
        # CR-051: completion is computed from what this role ACKNOWLEDGED
        # covering versus what was DELIVERED to it — only a fully-included,
        # fully-examined acknowledgement credits content; a partial review
        # never adds coverage and never inherits another role's work
        rs["delivered"] = self._merge_ranges(rs.get("delivered") or [], delivered)
        if fully:
            rs["acked"] = self._merge_ranges(rs.get("acked") or [], delivered)
        acked = [(s, e, True) for (s, e) in rs.get("acked") or []]
        delivered_spans = [(s, e, True) for (s, e) in rs.get("delivered") or []]
        if delivered_spans:
            covered = self._spans_cover(acked, delivered_spans)
        else:
            # no chunk manifest recorded (legacy/direct calls): the explicit
            # fully flag is the only available signal
            covered = bool(fully) or bool(rs.get("fully"))
        total_lines = row.get("total_lines")
        if total_lines:
            try:
                total_lines = int(total_lines)
            except (TypeError, ValueError):
                total_lines = None
        if total_lines and total_lines > 0 and (rs.get("acked") or []):
            # CR-173: extent completion applies when chunk spans were
            # acknowledged — a partial excerpt can never satisfy the file's
            # real extent. Legacy direct calls without any chunk manifest
            # keep the explicit whole-file contract (CR-051 fallback): there
            # is no span evidence to contradict, and the caller asserted a
            # complete examination.
            ack_spans = [(int(s), int(e)) for (s, e) in (rs.get("acked") or [])]
            # IR-015 (1.1.17): acknowledgement alone cannot credit content
            # that was NEVER DELIVERED — the extent check runs on the
            # acknowledged spans INTERSECTED with the actually-delivered
            # spans (when a delivery manifest exists).
            if delivered_spans:
                ack_set = set(ack_spans)
                deliv_set = {(int(s), int(e)) for (s, e, _i) in delivered_spans}
                effective = sorted(ack_set & deliv_set)
            else:
                effective = ack_spans
            covered = self._spans_cover_extent(effective, total_lines)
        rs["fully"] = bool(covered)
        rs["ranges"] = rs["acked"]
        rs["chunks"] = len(rs.get("acked") or [])
        roles[agent_key] = rs
        aggregate_full = all(r.get("fully") for r in roles.values()) and bool(roles)
        # CR-159: analysis_failed is a HISTORICAL event, not a current-state
        # prison — a later successful whole-file acknowledgement must improve
        # the aggregate from the authoritative role records (reproduced: the
        # aggregate stayed analysis_failed after a fully-examined pass). The
        # failure reason is preserved in notes; current coverage reflects
        # what has actually been acknowledged now. Only files that cannot
        # receive AI inspection at all (excluded/unsupported) keep their state.
        if row["ai_state"] in ("not_examined", "partially_examined",
                               "analysis_failed"):
            new_state = "fully_examined" if aggregate_full else "partially_examined"
        elif row["ai_state"] == "fully_examined":
            new_state = "fully_examined" if aggregate_full else "partially_examined"
        else:   # excluded/unsupported keep their state
            new_state = row["ai_state"]
        self.db.update("coverage", row["id"], {
            "agents_json": json.dumps(agents),
            "role_states_json": json.dumps(roles),
            "ai_state": new_state,
            "notes": notes if notes else row["notes"],
            "updated_at": time.time(),
        })

    @staticmethod
    def _spans_cover_extent(acked: list, total_lines: int) -> bool:
        """CR-173: True when the union of acknowledged spans covers the
        file's WHOLE source extent [1..total_lines]. This is the honest
        completion test — delivery-relative coverage cannot credit an
        excerpt as a full examination."""
        if not acked or not total_lines or int(total_lines) <= 0:
            return False
        return bool(CoverageTracker._spans_cover(
            [(int(s), int(e), True) for (s, e) in acked],
            [(1, int(total_lines), True)]))

    @staticmethod
    def _spans_cover(acked: list, delivered: list) -> bool:
        """CR-051: True when every delivered span lies inside the union of
        acknowledged spans (accurate chunk-merge semantics)."""
        if not delivered:
            return False
        ack = sorted((int(s), int(e)) for (s, e, _i) in acked)
        merged: list[list] = []
        for s, e in ack:
            if merged and s <= merged[-1][1] + 1:
                merged[-1][1] = max(merged[-1][1], e)
            else:
                merged.append([s, e])
        for s, e, _i in delivered:
            s, e = int(s), int(e)
            if not any(lo <= s and e <= hi for lo, hi in merged):
                return False
        return True

    @staticmethod
    def _merge_ranges(existing: list, incoming: list[tuple]) -> list[list]:
        """CR-051: merge acknowledged chunk ranges accurately across
        multiple acknowledgements (dedupe + coalesce overlaps)."""
        triples = []
        for r in list(existing) + list(incoming):
            s, e = int(r[0]), int(r[1])
            inc = bool(r[2]) if len(r) > 2 else True
            triples.append((s, e, inc))
        spans = sorted({(s, e) for (s, e, inc) in triples if inc})
        merged: list[list] = []
        for s, e in spans:
            if merged and s <= merged[-1][1] + 1:
                merged[-1][1] = max(merged[-1][1], e)
            else:
                merged.append([s, e])
        return merged

    @staticmethod
    def _role_states(row: dict) -> dict:
        try:
            data = json.loads(row.get("role_states_json") or "{}")
            return data if isinstance(data, dict) else {}
        except (ValueError, TypeError):
            return {}

    def role_fully_examined(self, job_id: int, path: str, agent_key: str) -> bool:
        """CR-051: THIS role's completion for THIS file — never inferred from
        another role's work. Falls back to the legacy aggregate signal only
        for rows recorded before per-role states existed."""
        row = self._touch(job_id, path)
        if not row:
            return False
        roles = self._role_states(row)
        if agent_key in roles:
            return bool(roles[agent_key].get("fully"))
        return (agent_key in json.loads(row["agents_json"] or "[]")
                and row["ai_state"] == "fully_examined")

    def record_analyzer(self, job_id: int, paths: list[str], analyzer_id: str,
                        complete: bool | None = None) -> None:
        """Record one analyzer's execution over paths. ``complete`` states
        whether the file's applicable analyzer set is now fully covered —
        1.1.12 audit: ANY covered analyzer flipped the state to
        fully_examined even when OTHER selected analyzers skipped the file,
        overstating static coverage against METRIC_DEFINITIONS."""
        for path in paths:
            row = self._touch(job_id, path)
            if not row or row["static_state"] in ("excluded", "unsupported"):
                continue
            analyzers = json.loads(row["analyzers_json"] or "[]")
            if analyzer_id not in analyzers:
                analyzers.append(analyzer_id)
            if complete is True:
                state = "fully_examined"
            elif complete is False:
                state = "partially_examined"
            else:
                # IR-014 (1.1.17): an unspecified completion flag means ONE
                # analyzer finished — that is PARTIAL static coverage unless
                # the caller proves every applicable analyzer covered the
                # file (pass complete=True). 1.1.16 guessed fully_examined
                # here and overstated static coverage.
                state = ("partially_examined" if row["static_state"]
                         in ("not_examined", "fully_examined")
                         else row["static_state"])
            self.db.update("coverage", row["id"], {
                "analyzers_json": json.dumps(analyzers), "static_state": state,
                "updated_at": time.time(),
            })

    def record_analysis_failed(self, job_id: int, path: str, dimension: str, reason: str) -> None:
        row = self._touch(job_id, path)
        if not row:
            return
        state = "analysis_failed"
        field = {"ai": "ai_state", "static": "static_state", "test": "test_state"}.get(dimension)
        if field:
            self.db.update("coverage", row["id"], {field: state,
                          "notes": f"{reason} ({row['notes'] or ''})"[:500],
                          "updated_at": time.time()})

    def set_verification_state(self, job_id: int, path: str, awaiting: bool) -> None:
        """CR-052: verification progress is tracked in the SEPARATE
        verification_state column and NEVER changes ai_state — verifying a
        finding on a partially examined file must not convert it into
        apparently complete AI inspection coverage."""
        row = self._touch(job_id, path)
        if not row:
            return
        state = "awaiting" if awaiting else "completed"
        self.db.update("coverage", row["id"], {
            "verification_state": state, "updated_at": time.time()})

    def set_test_coverage(self, job_id: int, covered_paths: dict[str, str]) -> None:
        """Apply a coverage report: path -> fully|partially."""
        for path, state in covered_paths.items():
            row = self._touch(job_id, path)
            if row and row["test_state"] not in ("excluded", "unsupported", "analysis_failed"):
                self.db.update("coverage", row["id"], {"test_state": state, "updated_at": time.time()})

    # -------------------------------------------------------------- queries
    def summary(self, job_id: int) -> dict:
        rows = self.db.query(
            "SELECT ai_state, static_state, test_state, COUNT(*) AS n FROM coverage "
            "WHERE job_id = ? GROUP BY ai_state, static_state, test_state", (job_id,))
        def counts(dim: str) -> dict:
            agg: dict[str, int] = {}
            for r in rows:
                agg[r[dim]] = agg.get(r[dim], 0) + r["n"]
            return agg
        total_row = self.db.query_one("SELECT COUNT(*) AS n FROM coverage WHERE job_id = ?", (job_id,))
        return {
            "total_files": total_row["n"] if total_row else 0,
            "ai": counts("ai_state"),
            "static": counts("static_state"),
            "test": counts("test_state"),
            "definitions": METRIC_DEFINITIONS,
        }

    def matrix(self, job_id: int, limit: int = 500) -> dict:
        rows = self.db.query(
            "SELECT file_path, language, ai_state, static_state, test_state, agents_json, "
            "analyzers_json FROM coverage WHERE job_id = ? ORDER BY file_path LIMIT ?",
            (job_id, limit))
        files = []
        agents_used: dict[str, int] = {}
        for r in rows:
            agents = json.loads(r["agents_json"] or "[]")
            for a in agents:
                agents_used[a] = agents_used.get(a, 0) + 1
            files.append({
                "path": r["file_path"], "language": r["language"],
                "ai_state": r["ai_state"], "static_state": r["static_state"],
                "test_state": r["test_state"], "agents": agents,
                "analyzers": json.loads(r["analyzers_json"] or "[]"),
            })
        return {"files": files, "agents_used": agents_used}

    def files_in_state(self, job_id: int, dimension: str, state: str) -> list[str]:
        col = {"ai": "ai_state", "static": "static_state", "test": "test_state"}.get(dimension)
        if not col:
            raise ValueError(dimension)
        # security-audit justification: only internal identifiers interpolated; user values always bound via '?' params
        rows = self.db.query(f"SELECT file_path FROM coverage WHERE job_id = ? AND {col} = ?",  # nosec
                             (job_id, state))
        return [r["file_path"] for r in rows]
