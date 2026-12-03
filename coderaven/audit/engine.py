"""Audit engine: staged, checkpointed execution of an audit job.

Stages (each resumable via the job checkpoint):
  prepare → static_analysis → ai_analysis → tests → verification → dedup →
  coverage_finalize → knowledge_update → compare → qualification → summarize

Honesty rules enforced here:
  - analyzers that did not run are recorded as unavailable/failed/skipped
  - AI analysis only counts as examination when a batch actually ran
  - verification availability is recorded on every finding
  - the final summary distinguishes verified vs unverified findings
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from pathlib import Path

from coderaven.agents.context import ContextBuilder
from coderaven.agents.orchestrator import AgentOrchestrator
from coderaven.agents.verifier import VerificationEngine
from coderaven.analyzers import registry
from coderaven.audit.findings import dedup_key as finding_dedup_key
from coderaven.audit.findings import finding_row, merge_duplicate, validate_location
from coderaven.audit.modes import get_mode
from coderaven.core.events import EventBus
from coderaven.coverage.tracker import CoverageTracker

log = logging.getLogger("coderaven.engine")

STAGES = ["prepare", "static_analysis", "ai_analysis", "tests", "verification",
          "historical",
          "dedup", "coverage_finalize", "knowledge_update", "compare",
          "qualification", "summarize"]

SEVERITY_RANK = {"info": 0, "low": 1, "medium": 2, "high": 3, "critical": 4}

# P0.2: progress floor published for each stage BEFORE its handler runs.
# The 1.1.5 dashboard showed the LAST COMPLETED stage (job 65 sat at
# 35% / static_analysis for the whole 46-minute run). These floors make
# ``jobs.stage`` / ``jobs.progress`` reflect the stage actually executing;
# handlers still move progress further within long stages (batch progress).
STAGE_PROGRESS_FLOOR = {
    "prepare": 0.03,
    "static_analysis": 0.15,
    "ai_analysis": 0.35,
    "tests": 0.72,
    "verification": 0.75,
    "historical": 0.84,
    "dedup": 0.86,
    "coverage_finalize": 0.90,
    "knowledge_update": 0.93,
    "compare": 0.95,
    "qualification": 0.97,
    "summarize": 0.99,
}


class AuditEngine:
    def __init__(self, db, config, events: EventBus, snapshot_service, manager,
                 cache, test_runner):
        self.db = db
        self.cfg = config
        self.events = events
        self.snap = snapshot_service
        self.manager = manager
        self.cache = cache
        self.test_runner = test_runner
        self.coverage = CoverageTracker(db)
        ctx = ContextBuilder(snapshot_service, config.audit)
        self.orchestrator = AgentOrchestrator(db, events, snapshot_service, ctx,
                                              manager, config.audit, self.coverage)
        self.verifier = VerificationEngine(db, events, snapshot_service, manager,
                                           config.audit, self.coverage)

    # --------------------------------------------------------------- driver
    async def run_job(self, job_id: int) -> None:
        job = self.db.query_one("SELECT * FROM jobs WHERE id = ?", (job_id,))
        if not job:
            raise ValueError(f"job {job_id} not found")
        # CR-147: durable eligibility check at the dispatch boundary —
        # ATOMIC claim: only a queued/paused job without a cancel request
        # may transition to running (race-free against concurrent dispatch
        # and against jobs cancelled while queued). Terminal and
        # cancel-requested jobs never reach execution.
        _claim = self.db.execute_rowcount(
            "UPDATE jobs SET status = 'running', started_at = ? "
            "WHERE id = ? AND status IN ('queued', 'paused') "
            "AND COALESCE(cancel_requested, 0) = 0",
            (time.time(), job_id))
        if _claim == 0:
            job = self.db.query_one(
                "SELECT status, cancel_requested FROM jobs WHERE id = ?",
                (job_id,))
            if job is None:
                raise ValueError(f"job {job_id} not found")
            if job["cancel_requested"] and job["status"] != "cancelled":
                self.events.publish(
                    job_id, "warning",
                    "dispatch refused: job is cancel-requested — cancelled "
                    "at the dispatch boundary without reaching execution",
                    stage="dispatch")
                # record the terminal state before propagating (the engine
                # contract: cancellation is always recorded by run_job)
                self.db.update("jobs", job_id, {
                    "status": "cancelled", "pause_requested": 0, "finished_at": time.time()})
                raise asyncio.CancelledError()
            self.events.publish(
                job_id, "warning",
                f"dispatch refused: job is not eligible for execution "
                f"(status={job['status'] if job else '?'})",
                stage="dispatch")
            return
        # CR-161: snapshot integrity is enforced at the dispatch boundary —
        # covering fresh audits, recovery resumes and re-dispatches. The
        # 1.1.11 validator existed but prepare never consulted it
        # (reproduced: corrupted snapshot accepted for auditing). Read-only
        # check; historical manifests are never rewritten.
        # CR-169: a NEWLY created dashboard/API job legitimately carries
        # snapshot_id=None — the snapshot is created by the prepare stage.
        # The gate therefore runs only when a snapshot is already assigned
        # (existing, resumed, recovered audits); preparation creates the
        # snapshot and validates it immediately after publication.
        # Validation is DEFERRED for fresh jobs, never bypassed.
        if job["snapshot_id"]:
            _integrity = self.snap.verify_snapshot_integrity(job["snapshot_id"])
            if _integrity is not None:
                self.events.publish(
                    job_id, "error",
                    f"REFUSED: snapshot {job['snapshot_id']} integrity verification "
                    f"FAILED ({_integrity.get('reason')}; "
                    f"{_integrity.get('problem_count', '?')} problem(s)) — the "
                    "materialized source does not match its manifest; audit "
                    "examination is not permitted on corrupted snapshots",
                    stage="prepare")
                raise ValueError(
                    f"snapshot {job['snapshot_id']} failed integrity "
                    f"verification: {_integrity.get('reason')} — audit refused")
        self.events.publish(job_id, "info", f"job started (mode={job['mode']})", stage="start")
        checkpoint = json.loads(job["checkpoint_json"] or "{}")
        completed: list[str] = checkpoint.get("completed_stages", [])
        from coderaven.core.cancel import CancelToken

        token = CancelToken()
        token.bind_loop(asyncio.get_running_loop())
        cancel = token  # handlers observe token.cancelled / token.wait_async
        paused = False
        try:
            for stage in STAGES:
                if self.db.query_one("SELECT cancel_requested FROM jobs WHERE id = ?", (job_id,))["cancel_requested"]:
                    # CR-132: cancel the cooperative token so thread-stage
                    # work (test runners, analyzers) observes it too — the
                    # asyncio task cancel alone left worker threads running
                    # to completion against a job the UI already showed as
                    # cancelled
                    token.cancel("job cancel requested")
                    raise asyncio.CancelledError()
                if self.db.query_one("SELECT pause_requested FROM jobs WHERE id = ?", (job_id,))["pause_requested"]:
                    paused = True
                    break
                if stage in completed:
                    continue
                handler = getattr(self, f"_stage_{stage}", None)
                if handler is None:
                    continue
                # P0.2: the stage column and the published event describe the
                # stage that is ABOUT to run, not the last completed one.
                # The in-progress stage is NOT added to completed_stages here;
                # resume/pause at stage boundaries keeps its meaning.
                floor = STAGE_PROGRESS_FLOOR.get(stage)
                stage_patch = {"stage": stage,
                               "checkpoint_json": json.dumps(checkpoint, default=str)}
                if floor is not None:
                    current = self.db.query_one(
                        "SELECT progress FROM jobs WHERE id = ?", (job_id,))["progress"]
                    if (current or 0) < floor:
                        stage_patch["progress"] = floor
                self.db.update("jobs", job_id, stage_patch)
                self.events.publish(job_id, "info", f"stage: {stage} (in progress)",
                                    stage=stage, data={"stage_in_progress": stage})
                await handler(job_id, checkpoint, cancel)
                # 1.1.11 audit (CR-145 completion): a handler that records
                # stage_status="partial" (verification paused/cancelled
                # mid-way) must NOT enter completed_stages — the 1.1.11
                # in-handler removal was a no-op because this append runs
                # after the handler returns. The stage re-runs on resume
                # and only findings without stored verification records
                # are re-verified.
                _sdata = checkpoint.get("stage_data", {}).get(stage, {})
                if isinstance(_sdata, dict) and \
                        _sdata.get("stage_status") == "partial":
                    self.events.publish(
                        job_id, "warning",
                        f"stage {stage} paused before completion — NOT "
                        "recorded as completed; resume re-runs unfinished "
                        "work only",
                        stage=stage)
                else:
                    completed.append(stage)
                checkpoint["completed_stages"] = completed
                self.db.update("jobs", job_id, {
                    "stage": stage, "checkpoint_json": json.dumps(checkpoint, default=str),
                })
            if paused:
                checkpoint.setdefault("completed_stages", completed)
                if not self.db.execute_rowcount(
                        "UPDATE jobs SET status='paused', checkpoint_json=? "
                        "WHERE id=? AND status='running' AND COALESCE(cancel_requested,0)=0",
                        (json.dumps(checkpoint, default=str), job_id)):
                    raise asyncio.CancelledError
                self.events.publish(job_id, "warning",
                                    f"job paused at stage boundary; resume continues from "
                                    f"'{completed[-1] if completed else 'start'}'",
                                    stage="paused")
                return
            # IR-034 (1.1.17): a cancel request arriving DURING the last
            # stage was ignored — the loop only checks cancel_requested at
            # stage START, so the completion write ran anyway. The
            # terminal-state write re-checks the cancel flag.
            if self.db.query_one(
                    "SELECT cancel_requested FROM jobs WHERE id = ?",
                    (job_id,))["cancel_requested"]:
                self.db.update("jobs", job_id, {
                    "status": "cancelled", "pause_requested": 0, "finished_at": time.time()})
                self.events.publish(
                    job_id, "warning",
                    "job cancelled — cancellation arrived during the final "
                    "stage and was honored before completion",
                    stage="cancelled")
                return
            # IR-033 (1.1.17): the job must NOT be marked completed while a
            # mandatory stage neither completed NOR recorded an explicit
            # skip reason — 1.1.16 marked completed on loop exit even when
            # stages were silently skipped (handler=None) or never entered.
            missing = [s for s in STAGES if s not in completed and not
                       ((checkpoint.get("stage_data", {}) or {})
                        .get(s, {}) or {}).get("skipped")]
            if missing:
                self.db.update("jobs", job_id, {
                    "status": "failed",
                    "error": ("mandatory stage(s) did not complete: "
                              + ", ".join(missing)),
                    "finished_at": time.time()})
                self.events.publish(
                    job_id, "error",
                    "job NOT completed — unfinished mandatory stage(s): "
                    + ", ".join(missing), stage="failed")
                return
            if not self.db.execute_rowcount(
                    "UPDATE jobs SET status='completed', progress=1, pause_requested=0, "
                    "finished_at=? WHERE id=? AND status='running' AND COALESCE(cancel_requested,0)=0",
                    (time.time(), job_id)):
                raise asyncio.CancelledError
            self.events.publish(job_id, "info", "job completed", stage="done")
        except asyncio.CancelledError:
            self.db.update("jobs", job_id, {"status": "cancelled", "pause_requested": 0, "finished_at": time.time()})
            self.events.publish(job_id, "warning", "job cancelled", stage="cancelled")
            raise

    # ---------------------------------------------------------------- helpers
    def _job(self, job_id: int) -> dict:
        return dict(self.db.query_one("SELECT * FROM jobs WHERE id = ?", (job_id,)))

    def _checkpoint_set(self, job_id: int, checkpoint: dict, key: str, value) -> None:
        checkpoint.setdefault("stage_data", {})[key] = value
        self.db.update("jobs", job_id, {"checkpoint_json": json.dumps(checkpoint, default=str)})

    def _stage_done(self, checkpoint: dict) -> list[str]:
        return checkpoint.setdefault("completed_stages", [])

    # ----------------------------------------------------------------- stages
    async def _stage_prepare(self, job_id: int, checkpoint: dict, cancel: asyncio.Event) -> None:
        job = self._job(job_id)
        job_cfg = json.loads(job["config_json"] or "{}")
        # CR-064: record the EXACT inference identity this audit authorized
        # (provider, model, normalized destination) so any later standalone
        # operation can bind to it and REFUSE changed configurations
        try:
            _prov = self.manager.get(job_cfg.get("provider"))
            _dest = None
            if _prov is not None:
                from coderaven.ai.manager import _normalize_destination
                _dest = _normalize_destination(getattr(_prov.cfg, "base_url", "") or "")
            job_cfg.setdefault("model", None)
            if _dest:
                job_cfg["inference_destination"] = _dest
            # Record the operator's current trusted LAN allowlist on the job
            # so standalone verification/reproduction honor the same trust
            # decisions as in-audit inference (fail-closed when empty).
            job_cfg["inference_trusted_lan"] = list(
                getattr(self.manager.config.audit, "trusted_lan_endpoints", []) or [])
            # persist durably so standalone workflows can bind to the exact
            # authorized identity later (CR-064)
            self.db.update("jobs", job_id, {"config_json": json.dumps(job_cfg)})
        except Exception:
            pass
        mode = get_mode(job_cfg.get("mode") or job["mode"])
        if job_cfg.get("agents"):
            import dataclasses

            mode = dataclasses.replace(mode, agents=list(job_cfg["agents"]))
        snapshot_id = job["snapshot_id"]
        # CR-169: prepare owns snapshot CREATION for fresh dashboard/API
        # jobs (snapshot_id=None). Create or select the snapshot FIRST,
        # then validate its integrity — the previous order validated the
        # not-yet-existing snapshot and refused every fresh audit
        # (reproduced: "snapshot None failed integrity verification: no
        # file index rows"). Creation and validation failures fail the
        # job safely BEFORE any examination; the validation itself is
        # never skipped.
        if not snapshot_id:
            try:
                snapshot_id = self.snap.create(job["repo_id"],
                                               label=f"audit-{job_id}")
            except Exception as exc:
                self.events.publish(
                    job_id, "error",
                    f"REFUSED: snapshot creation failed for repository "
                    f"{job['repo_id']} ({exc}) — no audit is possible "
                    "without an integrity-verifiable snapshot",
                    stage="prepare")
                raise ValueError(
                    f"snapshot creation failed: {exc} — audit refused") from exc
            self.db.update("jobs", job_id, {"snapshot_id": snapshot_id})
            job["snapshot_id"] = snapshot_id
        # CR-161 defense in depth + CR-169: the integrity gate now runs on
        # the REAL snapshot for every caller (production, recovery tooling,
        # qualification harnesses) before examination
        _prep_integrity = self.snap.verify_snapshot_integrity(snapshot_id)
        if _prep_integrity is not None:
            self.events.publish(
                job_id, "error",
                f"REFUSED: snapshot {snapshot_id} integrity verification "
                f"FAILED ({_prep_integrity.get('reason')}) — examination "
                "not permitted on corrupted snapshots",
                stage="prepare")
            raise ValueError(
                f"snapshot {snapshot_id} failed integrity verification: "
                f"{_prep_integrity.get('reason')}")
        files = self.snap.indexable_files(snapshot_id)
        if not files:
            raise ValueError("snapshot has no indexable files")
        # CR-117: incremental-review experiment — equivalent base/head
        # revisions; the incremental arm targets ONLY changed paths vs the
        # baseline snapshot and declares the baseline for the historical
        # fingerprint stage. The full-rerun arm reviews the same head
        # snapshot completely.
        incremental = None
        if job_cfg.get("incremental_review"):
            if not job.get("baseline_snapshot_id"):
                prev = self.db.query_one(
                    "SELECT id FROM snapshots WHERE repo_id = ? AND id < ? "
                    "ORDER BY id DESC LIMIT 1",
                    (job["repo_id"], snapshot_id))
                if prev:
                    self.db.update("jobs", job_id,
                                   {"baseline_snapshot_id": prev["id"]})
                    job["baseline_snapshot_id"] = prev["id"]
            if job.get("baseline_snapshot_id"):
                changed = self._changed_paths(job, files)
                incremental = {"baseline_snapshot_id": job["baseline_snapshot_id"],
                               "changed_files": len(changed),
                               "total_files": len(files),
                               "historical_comparison": True}
                targets = changed
        if incremental is None:
            targets = self._select_targets(job, mode, job_cfg, files)
        self.coverage.initialize(job_id, snapshot_id, self.snap)
        stage_data = {
            "mode": mode.key, "mode_name": mode.name,
            "mode_description": mode.description,
            "agents": mode.agents, "analyzers": mode.analyzers,
            "targets": targets[:20000], "target_count": len(targets),
            "scope": mode.scope,
            "job_cfg": job_cfg,
            "provider": job_cfg.get("provider") or self.manager.default_provider_name(),
            "model": job_cfg.get("model"),
            "incremental": incremental,
        }
        self._checkpoint_set(job_id, checkpoint, "prepare", stage_data)
        self.events.publish(job_id, "info",
                            f"targets selected: {len(targets)} file(s) for mode '{mode.name}'",
                            stage="prepare", data={"target_count": len(targets)})

    def _select_targets(self, job: dict, mode, job_cfg: dict, files: list[dict]) -> list[str]:
        """Scope-driven target selection (mode.scope)."""
        all_paths = [f["path"] for f in files]
        limit = int(job_cfg.get("max_files") or 4000)
        scope = mode.scope

        def lang_filter(paths: list[str]) -> list[str]:
            langs = job_cfg.get("languages") or []
            if not langs:
                return paths
            wanted = {str(x).strip().lower() for x in langs if str(x).strip()}
            lang_by_path = {f["path"]: f.get("language") for f in files}
            return [p for p in paths
                    if str(lang_by_path.get(p) or "").strip().lower() in wanted]

        if scope == "changed":
            paths = self._changed_paths(job, files)
        elif scope == "tests":
            paths = [p for p in all_paths if self._is_test_path(p)]
            for p in paths[:200]:
                paths.extend(self.snap.related_files(job["snapshot_id"], p, 4))
            seen: set[str] = set()
            paths = [x for x in paths if not (x in seen or seen.add(x))]
        elif scope == "findings_files":
            prev_job_id = job_cfg.get("previous_job_id") or job.get("baseline_snapshot_id")
            rows = self.db.query(
                "SELECT DISTINCT file_path FROM findings WHERE job_id = ? AND file_path IS NOT NULL",
                (prev_job_id,))
            paths = [r["file_path"] for r in rows]
        else:
            paths = all_paths
        paths = lang_filter(paths)
        # P1.2: rank source ahead of metadata/docs ALWAYS — the 1.1.5 rule
        # ranked only when truncating, so a 34-file repository audited with
        # max_files=400 started its first AI batch on LICENSE/.gitignore and
        # spent its timeout on docs (job 65). Ordering here is the work-queue
        # order for every role.
        lang_by_path = {
            f["path"]: str(f.get("language") or "").strip().lower()
            for f in files}
        code = {
            "python", "javascript", "typescript", "go", "rust", "java",
            "c", "cpp", "c++", "ruby", "php", "csharp", "c#", "kotlin",
            "swift", "scala", "shell", "bash", "ts", "tsx", "jsx",
            "sql", "vue", "svelte", "dart", "lua", "perl", "r", "haskell",
            "elixir", "erlang", "groovy", "powershell", "batch",
        }
        # documentation / metadata that rarely carries functional defects
        low_value_ext = (".md", ".rst", ".txt", ".json", ".yml", ".yaml",
                         ".toml", ".ini", ".cfg", ".lock", ".svg", ".html",
                         ".css", ".xml")
        low_value_names = {"license", "license.txt", "license.md", "readme",
                           "readme.md", "changelog", "changelog.md",
                           "notice", "contributors", "authors",
                           "code_of_conduct.md", ".gitignore", ".gitattributes",
                           ".editorconfig", ".dockerignore"}
        def rank(path: str) -> tuple:
            lang = lang_by_path.get(path, "")
            dotted = path.startswith(".")
            name = path.rsplit("/", 1)[-1].lower()
            is_code = lang in code
            is_low = (dotted or name in low_value_names
                      or name.endswith(low_value_ext))
            # code first, then everything else by path; dotfiles/docs last
            return (0 if is_code else (2 if is_low else 1), path)
        paths = sorted(paths, key=rank)
        if len(paths) > limit:
            paths = paths[:limit]
        return paths

    @staticmethod
    def _is_test_path(path: str) -> bool:
        parts = path.lower().split("/")
        name = parts[-1]
        return ("test" in parts or name.startswith(("test_", "test-")) or name.endswith(("_test.py", ".test.js", ".test.ts", ".spec.ts", ".spec.js", "_test.go")))

    def _changed_paths(self, job: dict, files: list[dict]) -> list[str]:
        baseline = job.get("baseline_snapshot_id")
        if baseline:
            base_files = {f["path"]: f["content_hash"] for f in self.snap.files(baseline)}
            return [f["path"] for f in files if base_files.get(f["path"]) != f["content_hash"]]
        # fall back: git diff vs default branch; else most-recent snapshot; else all
        repo = self.db.query_one("SELECT * FROM repositories WHERE id = ?", (job["repo_id"],))
        from coderaven.repo.ingest import git_changed_files

        if repo and repo["default_branch"]:
            try:
                changed = git_changed_files(Path(repo["local_path"]), repo["default_branch"], "HEAD")
                changed_set = set(changed)
                return [f["path"] for f in files if f["path"] in changed_set]
            except Exception:
                pass
        return [f["path"] for f in files]

    # -------------------------------------------------- static analysis stage
    async def _stage_static_analysis(self, job_id: int, checkpoint: dict, cancel) -> None:
        prep = checkpoint["stage_data"]["prepare"]
        job = self._job(job_id)
        snapshot_id = job["snapshot_id"]
        analyzer_ids = (prep["job_cfg"].get("analyzers") or prep["analyzers"])[:]
        requested = prep["job_cfg"].get("requested_analyzers")
        if requested:
            analyzer_ids = requested
        root = self.snap.snapshot_dir(snapshot_id)
        files = self.snap.files(snapshot_id)
        consent = set(prep["job_cfg"].get("analyzer_consent") or [])
        results = await asyncio.to_thread(
            registry.run_selected, analyzer_ids, root, files, 600, consent)
        stage_results = []
        for analyzer_id, findings, result in results:
            stage_results.append(result.to_dict())
            # CR-041: durable execution provenance — verification corroboration
            # requires a recorded successful run of the identified analyzer
            # CR-127: the OBSERVED containment tier actually used for
            # THIS analyzer execution — derived from the same resolution
            # the executor applied, never from requested configuration.
            try:
                from coderaven.analyzers.registry import _resolve_containment, get as _get_analyzer

                allow_weak = bool(getattr(
                    self.cfg.testing, "allow_weak_sandbox", False))
                inst_cls = _get_analyzer(analyzer_id)
                tier = None
                if inst_cls is not None:
                    inst = inst_cls()
                    tier = _resolve_containment(inst, allow_weak)[0]
            except Exception:
                tier = None
            self.db.insert("analyzer_runs", {
                "job_id": job_id, "analyzer_id": analyzer_id,
                "status": result.status, "finding_count": result.finding_count,
                "containment": tier, "error": result.error,
                "ts": time.time()})
            if result.status == "completed":
                # IR-014 (1.1.17): the engine KNOWS the applicable analyzer
                # set — a path is only fully static-covered when EVERY
                # applicable selected analyzer completed over it. Paths
                # where some applicable analyzer did not complete stay
                # partially_examined.
                completed_ids = {aid for aid, _f, r in results
                                 if r.status == "completed"}
                full_paths, part_paths = [], []
                for f in files:
                    if not self._analyzer_covers(analyzer_id, f):
                        continue
                    applicable = [a for a in analyzer_ids
                                  if self._analyzer_covers(a, f)]
                    if all(a in completed_ids for a in applicable):
                        full_paths.append(f["path"])
                    else:
                        part_paths.append(f["path"])
                if full_paths:
                    self.coverage.record_analyzer(job_id, full_paths,
                                                  analyzer_id, complete=True)
                if part_paths:
                    self.coverage.record_analyzer(job_id, part_paths,
                                                  analyzer_id, complete=False)
            valid_files = {f["path"] for f in files}
            kept = 0
            for fnd in findings:
                loc_err = validate_location(fnd.to_dict(), valid_files)
                if loc_err:
                    result.error = (result.error or "") + f"\n[{fnd.uid}] dropped: {loc_err}"
                    continue
                # P1.4: style/hygiene vs defect taxonomy at ingest — Ruff
                # I001/UP*/F401 and Bandit B101/B110 are observations, not
                # defect claims; they must not enter the verification budget
                # as if they were (job 58: 859 style rows as suspected
                # defects; job 61: 14B arguing with import sorting).
                from coderaven.audit.classification import classify_analyzer_finding

                classify_analyzer_finding(fnd)
                fnd.dedup_key = finding_dedup_key(fnd)
                from coderaven.audit.findings import validate_finding_coordinates
                _coord_problem = validate_finding_coordinates(fnd.to_dict())
                if _coord_problem:
                    # IR-058 (1.1.17): invalid coordinates are NOT silently
                    # accepted — the finding is retained but marked
                    # location_valid=0 so no consumer grounds evidence in
                    # coordinates that cannot exist.
                    log.warning("finding %s has invalid coordinates: %s",
                                getattr(fnd, "uid", "?"), _coord_problem)
                self.db.insert("findings", {**finding_row(fnd), "job_id": job_id,
                                            "location_valid": 0 if _coord_problem else 1,
                                            "snapshot_id": snapshot_id,
                                            "finding_fingerprint": self.fingerprint_for(
                                                snapshot_id, fnd.to_dict()),
                                            "created_at": time.time(), "updated_at": time.time()})
                kept += 1
            if kept:
                self.events.publish(job_id, "warning",
                                    f"{analyzer_id}: {kept} finding(s)", stage="static_analysis",
                                    data={"analyzer": analyzer_id, "findings": kept, "kind": "findings"})
            self.events.publish(job_id, "info",
                                f"{analyzer_id}: status={result.status}, findings={result.finding_count}"
                                + (f" ({result.skipped_reason})" if result.skipped_reason else "")
                                + (f" error={result.error}" if result.error else ""),
                                stage="static_analysis", data={"analyzer": analyzer_id,
                                                               "result": result.to_dict()})
        self._checkpoint_set(job_id, checkpoint, "static_analysis", {"results": stage_results})
        self.db.update("jobs", job_id, {"progress": 0.35})

    @staticmethod
    def _analyzer_covers(analyzer_id: str, file_rec: dict) -> bool:
        inst = registry.instantiate(analyzer_id)
        if inst is None:
            return False
        try:
            return inst.applicable([file_rec])
        except Exception:
            return False

    def _enclosing_symbol(self, snapshot_id: int, finding: dict) -> dict | None:
        """Nearest enclosing indexed symbol for a finding location (CR-101):
        the fingerprint uses symbol identity, never absolute line numbers."""
        line = finding.get("line_start") or 0
        path = (finding.get("file_path") or "").replace("\\", "/")
        if not path:
            return None
        try:
            row = self.db.query_one(
                "SELECT name, qualified_name, kind, line_start, line_end FROM symbols "
                "WHERE snapshot_id = ? AND file_path = ? AND line_start IS NOT NULL "
                "AND line_start <= ? ORDER BY line_start DESC LIMIT 1",
                (snapshot_id, path, line if line else 10**9))
            return dict(row) if row else None
        except Exception:
            return None

    def fingerprint_for(self, snapshot_id: int, finding: dict) -> str | None:
        """CR-101: stable finding fingerprint (path + symbol + family + rule +
        normalized evidence); stored alongside the finding for cross-snapshot
        comparison and incremental review."""
        try:
            from coderaven.audit.fingerprint import finding_fingerprint

            return finding_fingerprint(finding, self._enclosing_symbol(snapshot_id, finding))
        except Exception:
            return None

    # ------------------------------------------------------- AI analysis stage
    async def _stage_ai_analysis(self, job_id: int, checkpoint: dict, cancel: asyncio.Event) -> None:
        prep = checkpoint["stage_data"]["prepare"]
        job = self._job(job_id)
        job_cfg = prep["job_cfg"]
        provider_name = prep.get("provider")
        model = prep.get("model")
        if not self.manager.providers:
            self.events.publish(job_id, "error",
                                "No AI provider is configured — AI analysis skipped. Findings from this "
                                "audit come only from deterministic analyzers.", stage="ai_analysis")
            self._checkpoint_set(job_id, checkpoint, "ai_analysis",
                                 {"skipped": "no provider configured", "roles": {}})
            return
        if not self.manager.has_usable_model() and not model:
            self.events.publish(job_id, "error",
                                f"Provider {provider_name!r} has no default_model configured — AI analysis "
                                "skipped. Configure a model in coderaven.yaml or via the New Audit form.",
                                stage="ai_analysis")
            self._checkpoint_set(job_id, checkpoint, "ai_analysis",
                                 {"skipped": "no model configured", "roles": {}})
            return
        # CR-012: verify model and endpoint identity BEFORE any source leaves
        # the machine; refuse on mismatch rather than transmitting anyway.
        try:
            check = await self.manager.verify_endpoint_model(
                provider_name, prep.get("model"),
                allow_unverified_discovery=bool(
                    job_cfg.get("allow_unverified_model_discovery")))
        except Exception as exc:
            check = {"ok": False, "status": "exception", "error": str(exc)}
        if check.get("ok") and not check.get("verified"):
            # CR-034: consented unverified endpoints proceed, but say so
            self.events.publish(job_id, "warning",
                                f"Model identity UNVERIFIED ({check.get('status')}): "
                                f"{check.get('note') or check.get('error')}",
                                stage="ai_analysis")
        if not check.get("ok"):
            self.events.publish(job_id, "error",
                                f"AI analysis refused: {check.get('error')} — no source was "
                                "transmitted.", stage="ai_analysis")
            self._checkpoint_set(job_id, checkpoint, "ai_analysis",
                                 {"skipped": "endpoint/model verification failed",
                                  "verification": check, "roles": {}})
            return
        # CR-012 / CR-032: external endpoints require explicit consent; RFC1918
        # LAN endpoints are permitted only when explicitly listed in
        # audit.trusted_lan_endpoints or authorized via allow_external_inference.
        from urllib.parse import urlparse as _urlparse
        from coderaven.ai.manager import classify_endpoint as _classify_endpoint

        trusted_lan = {
            str(h).strip().lower()
            for h in (getattr(self.manager.config.audit, "trusted_lan_endpoints", []) or [])
        }
        ep_url = check.get("endpoint") or ""
        ep_host = (_urlparse(ep_url).hostname or "").lower()
        lan_authorized = (_classify_endpoint(ep_url) == "lan" and ep_host in trusted_lan)
        if check.get("external") and not job_cfg.get("allow_external_inference") and not lan_authorized:
            self.events.publish(job_id, "error",
                                f"Provider {provider_name!r} is an EXTERNAL endpoint "
                                f"({check.get('endpoint')}) and this audit lacks "
                                "allow_external_inference consent — AI analysis skipped; no "
                                "source transmitted.", stage="ai_analysis")
            self._checkpoint_set(job_id, checkpoint, "ai_analysis",
                                 {"skipped": "external endpoint without consent",
                                  "roles": {}})
            return
        targets = prep["targets"]
        task_prompt = self._task_prompt(prep["mode_description"], job_cfg)
        # CR-106: adaptive planning is part of audit initialization — the
        # resolved profile and work plan are PERSISTED before any role runs.
        from coderaven.agents.profiles import production_plan, resolve_profile

        mode_key = prep.get("mode") or job.get("mode") or ""
        profile_key, profile = resolve_profile(job_cfg, self.cfg.audit, mode_key)
        operator_req = getattr(self.cfg.audit, "review_profile", "auto") or "auto"
        plan = production_plan(self.db, job["snapshot_id"], prep["agents"],
                               profile_key, job_cfg, targets,
                               operator_profile_request=operator_req)
        checkpoint.setdefault("stage_data", {})["adaptive_plan"] = plan
        self._checkpoint_set(job_id, checkpoint, "adaptive_plan", plan)
        self.events.publish(job_id, "info",
                            f"review profile {profile.title}: agents "
                            f"[{', '.join(plan['agents'])}] scope={plan['scope']}",
                            stage="ai_analysis",
                            data={"plan": plan})
        effective_agents = plan["agents"]
        per_role = self._per_role_paths(effective_agents, targets, job_id=job_id)
        # CR-039: persist the expected role-by-file work-unit matrix BEFORE
        # execution so qualification validates actual work against the plan
        expected_role_work = [{"role": r, "paths": list(ps)}
                              for r, ps in (per_role or {}).items()]
        self._checkpoint_set(job_id, checkpoint, "prepare", {
            **(checkpoint.get("stage_data", {}).get("prepare", {})),
            "expected_role_work": expected_role_work})
        # CR-018: durable per-role work queues persisted in the checkpoint
        work_state = checkpoint.setdefault("stage_data", {}).setdefault("ai_work", {})

        _persist_state = {"last": 0.0}

        def _persist_work(role_key: str, state: dict) -> None:
            # CR-131: debounced. The 1.1.9 code serialized the ENTIRE
            # checkpoint (multi-MB on large audits) under the global DB
            # lock once per batch and once per deferred item — seconds of
            # event-loop blocking in deferred-heavy runs. At most one dump
            # per 2s; the stage-end _checkpoint_set call below persists the
            # final state regardless, so a crash loses at most ~2s of
            # idempotent completion bookkeeping.
            _now = time.monotonic()
            if _now - _persist_state["last"] < 2.0:
                return
            _persist_state["last"] = _now
            self.db.update("jobs", job_id, {
                "checkpoint_json": json.dumps(checkpoint, default=str)})

        # CR-037: bind IMMUTABLE, JOB-SCOPED inference authorization to THIS
        # audit via the context manager — every task spawned inside inherits
        # exactly this job's authorization; no other job can overwrite or
        # clear it, and job completion/cancellation cannot either.
        # CR-106: declare the authorized model set BEFORE execution — the
        # configured same-provider classification model (task routing) is
        # pre-authorized here or routing is refused later, fail closed.
        _allowed_models = None
        if getattr(self.cfg.audit, "adaptive_routing", False):
            from coderaven.agents.profiles import declared_routing_models

            _pcfg = next((p for p in self.manager.config.providers
                          if p.name == provider_name), None)
            _job_model = prep.get("model")
            _declared = [m for m in declared_routing_models(_pcfg)
                         if m and m != _job_model]
            if _declared:
                _allowed_models = _declared
        with self.manager.inference_context(
                job_key=f"job:{job_id}", provider=provider_name,
                model=prep.get("model"),
                allow_external=bool(job_cfg.get("allow_external_inference")),
                trusted_lan=getattr(self.manager.config.audit, "trusted_lan_endpoints", []),
                scope="audit",
                allowed_models=_allowed_models):
            result = await self.orchestrator.run_roles(
                effective_agents, job_id, job["snapshot_id"], job["repo_id"], targets,
                prep["mode_description"], task_prompt, cancel,
                per_role_paths=per_role or None,
                provider_name=provider_name, model=prep.get("model"),
                work_state=work_state, checkpoint_cb=_persist_work,
                job_cfg=job_cfg)
        result["skipped"] = bool(result.get("roles") == {})
        result["work_state"] = {k: {"completed": len(v.get("completed", [])),
                                    "failed": v.get("failed", []),
                                    "deferred": len(v.get("deferred", [])),
                                    "total": len(v.get("items", []))}
                                for k, v in work_state.items()}
        self._checkpoint_set(job_id, checkpoint, "ai_analysis", result)
        # CR-134: 0.7 only when inspection actually happened — an AI stage
        # that examined nothing stays at its floor instead of manufacturing
        # the bar (the Job 66 false-progress class, at stage level)
        _examined = sum(v.get("completed", 0)
                        for v in (result.get("work_state") or {}).values())
        self.db.update("jobs", job_id, {
            "progress": 0.7 if _examined else 0.35})

    def _task_prompt(self, mode_description: str, job_cfg: dict) -> str:
        lines = [f"Audit mode: {mode_description}"]
        if job_cfg.get("objectives"):
            lines.append("User-specified objectives for this audit:\n" + "\n".join(
                f"- {o}" for o in job_cfg["objectives"]))
        lines.append(
            "Examine every file provided in your context. Report only defects you can "
            "ground in the shown code. If a file was only partially included, note it in "
            "'limitations' and mark examined.fully_examined=false.")
        return "\n".join(lines)

    # roles that review security-sensitive behavior; they receive the
    # analyzer-guided path union (P2.3) on top of their scoped targets
    _SECURITY_ROLES = {"security_reviewer", "database_reviewer",
                       "dependency_reviewer"}

    def _per_role_paths(self, agents: list[str], targets: list[str],
                        job_id: int | None = None) -> dict[str, list[str]]:
        per_role: dict[str, list[str]] = {}
        if "repository_architect" in agents:
            per_role["repository_architect"] = targets[:150]  # structural overview focus
        if "packaging_reviewer" in agents:
            packaging = [p for p in targets if self._is_packaging_path(p)]
            per_role["packaging_reviewer"] = (packaging + targets[:100])[:250]
        if "documentation_reviewer" in agents:
            docs = [p for p in targets if p.lower().endswith((".md", ".rst", ".txt"))]
            per_role["documentation_reviewer"] = (docs + targets[:100])[:250]
        if "test_reviewer" in agents:
            tests = [p for p in targets if self._is_test_path(p)]
            per_role["test_reviewer"] = (tests + targets[:150])[:300]
        # P2.3 (RUNTIME_FAILURE_ANALYSIS issue 8): security-family roles get
        # the files where THIS job's deterministic analyzers flagged
        # security-relevant rules, UNIONED with their scoped targets —
        # job 57 ran quick_review on changed docs while Bandit flagged
        # sql_vuln.py/subprocess_vuln.py outside the AI batch. Disclosed as
        # analyzer-guided targeting, never claimed as complete coverage.
        security_roles = [a for a in agents if a in self._SECURITY_ROLES]
        if security_roles and job_id:
            try:
                rows = self.db.query(
                    "SELECT DISTINCT file_path FROM findings WHERE job_id = ? "
                    "AND origin_type = 'analyzer' AND file_path IS NOT NULL "
                    "AND (category IN ('security', 'injection', 'xss', 'crypto', "
                    "'secrets', 'dangerous_api', 'code_execution') "
                    "OR status = 'suspected_defect')",
                    (job_id,))
                hit_paths = [r["file_path"] for r in rows or []]
            except Exception:
                hit_paths = []
            if hit_paths:
                for role in security_roles:
                    existing = per_role.get(role, targets[:400])
                    merged = list(dict.fromkeys([*hit_paths[:80], *existing]))
                    per_role[role] = merged[:500]
                self.events.publish(
                    job_id, "info",
                    f"analyzer-guided targeting: {len(hit_paths)} flagged "
                    f"path(s) unioned into {', '.join(security_roles)} targets "
                    "(analyzer-guided, not a completeness claim)",
                    stage="ai_analysis",
                    data={"analyzer_hit_paths": hit_paths[:40]})
        return per_role

    @staticmethod
    def _is_packaging_path(path: str) -> bool:
        name = path.rsplit("/", 1)[-1].lower()
        return name in {"setup.py", "pyproject.toml", "package.json", "requirements.txt",
                        "dockerfile", "cargo.toml", "go.mod", "pom.xml", "build.gradle",
                        "gemfile", "setup.cfg", "manifest.json", "makefile"} or name.startswith("dockerfile")

    # ------------------------------------------------------------- tests stage
    async def _stage_tests(self, job_id: int, checkpoint: dict, cancel) -> None:
        prep = checkpoint["stage_data"]["prepare"]
        job_cfg = prep["job_cfg"]
        mode_run_tests = prep.get("run_tests_hint", False)
        # CR-187: ONLY an explicitly recorded grant authorizes test
        # execution. `job_cfg["run_tests"]` alone is AMBIGUOUS for jobs
        # produced before CR-183 (the 1.1.13 route merged
        # `req.run_tests or mode.run_tests`, so a persisted true may be a
        # mode recommendation, not operator consent). Recovered/upgraded
        # legacy jobs therefore skip test execution with a durable
        # disclosure; explicit consent (`run_tests_explicit is True`)
        # still runs, and an explicit refusal is final.
        explicit = job_cfg.get("run_tests_explicit")
        legacy_flag = bool(job_cfg.get("run_tests"))
        legacy_unestablished = explicit is None and legacy_flag \
            and "run_tests_explicit" not in job_cfg
        authorized = explicit is True
        if legacy_unestablished:
            self.events.publish(
                job_id, "warning",
                "This job was created before explicit test-execution "
                "authorization was recorded; its legacy run_tests flag "
                "cannot be established as operator consent — tests skipped. "
                "Re-launch or re-authorize explicitly to run tests.",
                stage="tests")
            self._checkpoint_set(job_id, checkpoint, "tests", {
                "status": "not_authorized",
                "legacy_authorization_unestablished": True,
                "recommended_by_mode": bool(mode_run_tests),
                "disclosure": "legacy run_tests flag is ambiguous "
                              "consent — explicit authorization required"})
            return
        if not mode_run_tests and not authorized:
            self._checkpoint_set(job_id, checkpoint, "tests", {"status": "not_requested"})
            return
        if not authorized:
            self.events.publish(job_id, "warning",
                                "This mode benefits from test execution, but running repository tests was "
                                "not authorized for this job — tests skipped.",
                                stage="tests")
            # CR-183: the stage record carries the full authorization
            # provenance so the report can disclose mandatory tests that
            # were recommended by the mode but explicitly refused or
            # omitted (omission is NOT consent) — qualification must treat
            # this as insufficient evidence, not silent success.
            self._checkpoint_set(job_id, checkpoint, "tests", {
                "status": "not_authorized",
                "recommended_by_mode": bool(mode_run_tests),
                "explicit_authorization": job_cfg.get("run_tests_explicit"),
                "legacy_flag_ignored": legacy_flag and explicit is not True,
                "disclosure": "mandatory tests not authorized — "
                              "insufficient test evidence for qualification"})
            return
        job = self._job(job_id)
        results = await asyncio.to_thread(
            self.test_runner.run_all, job["snapshot_id"], job_id,
            bool(job_cfg.get("allow_network", False)), cancel)
        # CR-002: outcome classification travels with every run
        self._checkpoint_set(job_id, checkpoint, "tests", {"status": "completed",
                                                           "runs": [r.to_dict() for r in results]})

    # ------------------------------------------------------ verification stage
    async def _prefilter(self, job_id: int, checkpoint: dict,
                         candidates: list) -> dict:
        """Phase 4.2: run the staged filter over verification candidates.
        Returns the checkpoint record (without the full decision list, which
        stays in the checkpoint only) and publishes per-stage exclusion
        events so no filtering decision is silent."""
        from coderaven.audit.filtering import FindingFilterPipeline

        job = self._job(job_id)
        snapshot_id = job["snapshot_id"]
        valid_files = {f["path"] for f in self.snap.files(snapshot_id)}
        try:
            root = self.snap.snapshot_dir(snapshot_id)
        except Exception:
            root = None
        full_rows = [self.db.query_one(
            "SELECT * FROM findings WHERE id = ?", (r["id"],)) for r in candidates]
        pipeline = FindingFilterPipeline(
            valid_files, root,
            verification_budget=getattr(self.cfg.audit, "verification_budget", None))
        result = pipeline.run([dict(r) for r in full_rows if r])
        excluded_ids = sorted(result.excluded_ids)
        for decision in result.decisions:
            if not decision.passed:
                self.events.publish(
                    job_id, "info",
                    f"pre-filter [{decision.stage}]: {decision.finding_uid} "
                    f"excluded — {decision.reason}",
                    stage="prefilter", data={"decision": decision.to_dict()})
        record = {"excluded": len(excluded_ids),
                  "excluded_ids": excluded_ids,
                  "deferred": len(result.deferred_budget),
                  "deferred_ids": [d["id"] for d in result.deferred_budget],
                  "deferred_uids": [d["uid"] for d in result.deferred_budget],
                  "survivors": len(result.survivors),
                  "summary": result.summary(),
                  "decisions": [d.to_dict() for d in result.decisions]}
        self._checkpoint_set(job_id, checkpoint, "prefilter", record)
        return record

    async def _stage_verification(self, job_id: int, checkpoint: dict, cancel: asyncio.Event) -> None:
        prep = checkpoint["stage_data"]["prepare"]
        job_cfg = prep["job_cfg"]
        self._job(job_id)
        from coderaven.api.context import read_audit_settings

        live = read_audit_settings(self.cfg, self.db)
        if job_cfg.get("verification") is False or not live["enable_verification"]:
            self._checkpoint_set(job_id, checkpoint, "verification", {"skipped": "disabled by config"})
            return
        min_rank = SEVERITY_RANK.get(prep["job_cfg"].get("verify_min_severity")
                                     or live["verify_min_severity"], 2)
        # CR-161: verification compares claims against the pinned source —
        # a corrupted snapshot would manufacture false refutations. Skip
        # verification with disclosure (records stay retryable) rather
        # than verifying against untrustworthy content.
        _vi = self.snap.verify_snapshot_integrity(
            self._job(job_id)["snapshot_id"])
        if _vi is not None:
            self._checkpoint_set(job_id, checkpoint, "verification", {
                "skipped": "snapshot integrity verification failed",
                "stage_status": "skipped",
                "detail": str(_vi.get("reason"))[:200]})
            self.events.publish(
                job_id, "error",
                f"verification SKIPPED: snapshot "
                f"{self._job(job_id)['snapshot_id']} integrity check failed "
                f"({_vi.get('reason')}) — no verification records are "
                "written against corrupted source",
                stage="verification")
            return
        rows = self.db.query(
            "SELECT id, severity, origin_type, uid, status FROM findings "
            "WHERE job_id = ? AND (verification_json IS NULL OR "
            "json_extract(verification_json, '$.retryable') = 1)",
            (job_id,))
        # P1.4/P2.5: informational and tool-hygiene rows never consume the
        # verification budget — the budget exists for defect hypotheses
        # (security, logic, reliability, cross-file), not for import-sort
        # notes (job 65: all 8 verification slots went to Bandit/Ruff rows).
        from coderaven.audit.classification import NON_DEFECT_STATUSES

        severity_candidates = [
            r for r in rows
            if (r["status"] or "").lower() not in NON_DEFECT_STATUSES
            and (SEVERITY_RANK.get((r["severity"] or "low").lower(), 1) >= min_rank
                 or r["origin_type"] == "ai")]
        # Phase 4.2: staged pre-verification filter — auditable, non-destructive.
        # Excluded findings are never erased: they keep their stored status and
        # remain visible in the findings interface and in release qualification.
        prefilter = await self._prefilter(job_id, checkpoint, severity_candidates)
        skip_ids = set(prefilter.get("excluded_ids", [])) | set(
            prefilter.get("deferred_ids", []))
        targets = [r for r in severity_candidates if r["id"] not in skip_ids]
        self.events.publish(job_id, "info",
                            f"verification: {len(targets)} finding(s) queued "
                            f"after pre-filter "
                            f"({prefilter.get('excluded', 0)} excluded, "
                            f"{prefilter.get('deferred', 0)} deferred by budget) "
                            f"(provider available: {bool(self.manager.providers)})",
                            stage="verification",
                            data={"prefilter": {k: v for k, v in prefilter.items()
                                                if k != "decisions"}})
        verified = {"confirmed": 0, "refuted": 0, "inconclusive": 0, "unavailable": 0,
                    "pending": 0}
        # CR-117: the verification experiment changes ONLY the declared
        # variable — focused (investigation pack + adversarial critique)
        # vs flat (plain prompt over the same evidence) — both through the
        # real verifier and the same authorization.
        verification_mode = (job_cfg.get("verification_mode")
                             or getattr(self.cfg.audit, "verification_mode",
                                        "focused"))
        verified["mode"] = verification_mode
        # CR-037: verification inference runs under ITS OWN job-scoped context
        _authz_cm = self.manager.inference_context(
            job_key=f"job:{job_id}", scope="verification",
            allow_external=bool(prep.get("job_cfg", {}).get("allow_external_inference")),
            trusted_lan=getattr(self.manager.config.audit, "trusted_lan_endpoints", []))
        _authz_token = _authz_cm.__enter__()
        try:
            processed = 0
            for row in targets:
                if cancel.cancelled or self.db.query_one(
                        "SELECT pause_requested, cancel_requested FROM jobs WHERE id = ?", (job_id,))["pause_requested"]:
                    verified["pending"] = len(targets) - processed
                    break
                processed += 1
                try:
                    status = await self.verifier.verify_finding(
                        row["id"], cancel,
                        focused=(verification_mode != "flat"))
                    bucket = status if status in ("verified_defect", "false_positive", "disputed_finding",
                                                  "inconclusive", "requires_human_review") else "unavailable"
                    verified[bucket] = verified.get(bucket, 0) + 1
                except asyncio.CancelledError:
                    verified["pending"] = len(targets) - processed + 1
                    raise
                except Exception as exc:
                    log.warning("verification crashed for finding %s: %s", row["uid"], exc)
                    verified["unavailable"] += 1
        finally:
            # CR-037: the job-scoped context MUST close even when the
            # verification loop raises — a leaked context would let later
            # stages in this task run under verification authorization
            _authz_cm.__exit__(None, None, None)
        if verified.get("pending"):
            verified["stage_status"] = "partial"
        else:
            verified["stage_status"] = "completed"
        self._checkpoint_set(job_id, checkpoint, "verification", verified)
        # CR-145: a partially-verified stage (paused/cancelled mid-way)
        # must NOT be recorded as completed — unfinished targets persist
        # through the stage_status and resume re-runs only findings
        # without stored verification records
        if verified.get("stage_status") == "partial":
            completed_stages = self._stage_done(checkpoint)
            if "verification" in completed_stages:
                completed_stages.remove("verification")
            checkpoint["resume_targets"] = {
                "verification": {
                    "pending": verified.get("pending"),
                    "note": "paused before completion; resume re-verifies "
                            "only findings without stored verification "
                            "records"}}
        # CR-145: a partially-verified stage (paused/cancelled mid-way)
        # must NOT be recorded as completed — unfinished targets persist
        # through the stage_status and resume re-runs only findings
        # without stored verification records
        if verified.get("stage_status") == "partial":
            completed_stages = self._stage_done(checkpoint)
            if "verification" in completed_stages:
                completed_stages.remove("verification")
            checkpoint["resume_targets"] = {
                "verification": {
                    "pending": verified.get("pending"),
                    "note": "paused before completion; resume re-verifies "
                            "only findings without stored verification "
                            "records"}}

    # -------------------------------------------------------------- dedup stage
    async def _stage_dedup(self, job_id: int, checkpoint: dict, cancel) -> None:
        prep = (checkpoint.get("stage_data") or {}).get("prepare") or {}
        job_cfg = prep.get("job_cfg") or {}
        merge_strategy = (job_cfg.get("merge_strategy")
                          or getattr(self.cfg.audit, "merge_strategy", "layered"))
        rows = self.db.query(
            "SELECT * FROM findings WHERE job_id = ? ORDER BY "
            "CASE severity WHEN 'critical' THEN 0 WHEN 'high' THEN 1 WHEN 'medium' THEN 2 "
            "WHEN 'low' THEN 3 ELSE 4 END, id", (job_id,))
        seen: dict[str, dict] = {}
        # IR-060 (1.1.17): the similarity layer must compare across
        # DIFFERENT fingerprints — 1.1.16 only compared a finding against
        # the prior carrying the SAME dedup key, so the same defect
        # reported by two tools (different rule ids => different keys)
        # never reached the similarity comparison and survived as two
        # findings.
        all_priors: list[dict] = []
        merged = 0
        merged_by_key = 0
        merged_by_similarity = 0
        for row in rows:
            fnd = dict(row)
            key = fnd.get("dedup_key") or finding_dedup_key(_row_to_finding(fnd))
            prior = seen.get(key)
            if not prior and merge_strategy != "legacy":
                for cand in all_priors:
                    if merge_duplicate(cand, _row_to_finding(fnd)):
                        prior = cand
                        break
            if prior:
                exact_key = bool(prior.get("dedup_key") and fnd.get("dedup_key")
                                 and prior["dedup_key"] == fnd["dedup_key"]
                                 and prior.get("id") == prior.get("id"))
                if exact_key or (merge_strategy != "legacy"
                                 and merge_duplicate(prior, _row_to_finding(fnd))):
                    # CR-117: legacy arm merges on exact identity only; the
                    # layered arm uses the full conservative algorithm.
                    strategy = "exact_key" if exact_key else "similarity"
                    if strategy == "exact_key":
                        merged_by_key += 1
                    else:
                        merged_by_similarity += 1
                    # CR-102: merge provenance — the merged finding's origin
                    # (agent/tool/type) and evidence are retained in an
                    # append-only table; nothing about the merged report is
                    # silently lost
                    self.db.insert("finding_merges", {
                        "job_id": job_id, "survivor_uid": prior.get("uid"),
                        "merged_uid": fnd.get("uid"),
                        "origin_agent": fnd.get("origin_agent"),
                        "origin_tool": fnd.get("origin_tool"),
                        "origin_type": fnd.get("origin_type"),
                        "strategy": strategy,
                        "evidence": fnd.get("evidence"),
                        "merged_at": time.time()})
                    self.db.execute(
                        "DELETE FROM findings WHERE id = ?", (fnd["id"],))
                    # 1.1.6 (RUNTIME_FAILURE_ANALYSIS issue 14): the survivor's
                    # evidence stays EXACTLY what its analyzer/agent produced.
                    # The 1.1.5 COALESCE concatenation appended the duplicate's
                    # snippet to the survivor, so a later evidence_in_source
                    # check could no longer ground the survivor in source even
                    # when every line was real. Merge provenance — including
                    # the merged row's full evidence — lives in finding_merges
                    # (CR-102), which is read by the API and reports.
                    self.db.execute(
                        "UPDATE findings SET merged_count = merged_count + 1 "
                        "WHERE id = ?", (prior["id"],))
                    merged += 1
                    continue
            seen[key] = fnd
            all_priors.append(fnd)
        self._checkpoint_set(job_id, checkpoint, "dedup", {
            "merged": merged, "unique": len(seen),
            "strategy": merge_strategy,
            "merged_by_key": merged_by_key, "merged_by_similarity": merged_by_similarity})
        self.events.publish(job_id, "info",
                            f"deduplication: {merged} duplicate(s) merged "
                            f"({merged_by_key} exact-key, {merged_by_similarity} similarity-validated)",
                            stage="dedup")

    async def _stage_historical(self, job_id: int, checkpoint: dict, cancel) -> None:
        """CR-114: stable-fingerprint historical comparison against the
        baseline snapshot. Runs when the job declares baseline_snapshot_id;
        classifications are persisted in the checkpoint and surfaced via the
        API. Findings without fingerprints (pre-1.1.0 rows) are matched
        conservatively; none are silently resolved."""
        from coderaven.audit.historical import compare_findings

        job = self._job(job_id)
        baseline_id = job.get("baseline_snapshot_id")
        if not baseline_id:
            self._checkpoint_set(job_id, checkpoint, "historical",
                                 {"skipped": "no baseline snapshot"})
            return
        current = [dict(r) for r in self.db.query(
            "SELECT uid, title, severity, status, category, file_path, "
            "line_start, evidence, finding_fingerprint FROM findings "
            "WHERE snapshot_id = ?", (job["snapshot_id"],))]
        # IR-068 (1.1.17): the baseline comparison used to read ONLY the
        # newest 500 previous findings — older findings silently vanished
        # and were then reported as RESOLVED (they matched nothing). The
        # comparison reads every baseline finding.
        previous = [dict(r) for r in self.db.query(
            "SELECT uid, title, severity, status, category, file_path, "
            "line_start, evidence, finding_fingerprint FROM findings "
            "WHERE snapshot_id = ? ORDER BY id", (baseline_id,))]
        comparison = compare_findings(previous, current)
        self._checkpoint_set(job_id, checkpoint, "historical", comparison)
        self.events.publish(job_id, "info",
                            f"historical comparison vs snapshot {baseline_id}: "
                            + ", ".join(f"{k}={v}" for k, v in
                                        comparison["counts"].items()),
                            stage="historical", data={"counts": comparison["counts"]})

    # ------------------------------------------------- coverage finalize stage
    async def _stage_coverage_finalize(self, job_id: int, checkpoint: dict, cancel) -> None:
        checkpoint["stage_data"]["prepare"]
        self._job(job_id)
        checkpoint.get("stage_data", {}).get("static_analysis", {}).get("results", [])
        summary = self.coverage.summary(job_id)
        self._checkpoint_set(job_id, checkpoint, "coverage_finalize", summary)
        self.events.publish(job_id, "info",
                            f"coverage: AI {summary['ai'].get('fully_examined', 0)} fully / "
                            f"{summary['ai'].get('partially_examined', 0)} partially examined of "
                            f"{summary['total_files']} files; static {summary['static'].get('fully_examined', 0)}",
                            stage="coverage_finalize", data=summary)
        # store per-analyzer results into reports-visible storage
        self.db.update("jobs", job_id, {"progress": 0.92})

    # ------------------------------------------------------------ knowledge stage
    async def _stage_knowledge_update(self, job_id: int, checkpoint: dict, cancel) -> None:
        job = self._job(job_id)
        snapshot = self.snap.get(job["snapshot_id"])
        repo_id = job["repo_id"]
        manifest = snapshot["manifest_hash"] if snapshot else None
        # invalidate knowledge that predates this manifest (content changed)
        self.db.execute(
            "UPDATE knowledge SET invalidated_at = ? WHERE repo_id = ? AND snapshot_hash IS NOT NULL "
            "AND snapshot_hash != ? AND invalidated_at IS NULL",
            (time.time(), repo_id, manifest))
        arch = self.snap.architecture(job["snapshot_id"])
        comp_lines = [f"{name}: files={c['files']} edges_out={c['edges_out']} edges_in={c['edges_in']}"
                      for name, c in sorted(arch["components"].items(), key=lambda kv: -kv[1]["files"])[:25]]
        self.db.insert("knowledge", {
            "repo_id": repo_id, "kind": "architecture",
            "subject": f"snapshot {job['snapshot_id']}",
            "content": f"Components: {'; '.join(comp_lines)}. Edges: {arch['total_edges']}.",
            "snapshot_hash": manifest, "job_id": job_id, "created_at": time.time(),
        })
        counts = self.db.query_one(
            "SELECT COUNT(*) AS n, SUM(CASE WHEN status='verified_defect' THEN 1 ELSE 0 END) AS verified "
            "FROM findings WHERE job_id = ?", (job_id,))
        self.db.insert("knowledge", {
            "repo_id": repo_id, "kind": "finding_history",
            "subject": f"audit job {job_id}",
            "content": (f"audit produced {counts['n']} finding(s), {counts['verified'] or 0} verified; "
                        f"mode={checkpoint['stage_data']['prepare']['mode']}"),
            "snapshot_hash": manifest, "job_id": job_id, "created_at": time.time(),
        })
        self._checkpoint_set(job_id, checkpoint, "knowledge_update", {"updated": True})

    # ------------------------------------------------------------- compare stage
    async def _stage_compare(self, job_id: int, checkpoint: dict, cancel) -> None:
        job = self._job(job_id)
        baseline = job.get("baseline_snapshot_id")
        job_cfg = checkpoint["stage_data"]["prepare"]["job_cfg"]
        baseline_job_id = job_cfg.get("baseline_job_id")
        comparison = None
        if baseline_job_id:
            comparison = self.compare_findings(baseline_job_id, job_id)
        elif baseline:
            comparison = {"note": "baseline snapshot provided without a baseline job; "
                                  "file-level changes compared, findings comparison unavailable",
                          "changed_files": self._changed_paths(job, self.snap.indexable_files(job["snapshot_id"]))}
        self._checkpoint_set(job_id, checkpoint, "compare", comparison or {"note": "no baseline supplied"})

    def compare_findings(self, baseline_job_id: int, current_job_id: int) -> dict:
        # IR-069 (1.1.17): comparison identity is the AUTHORITATIVE finding
        # fingerprint (falling back to canonical path + category + evidence
        # prefix) — 1.1.16 matched on a TRUNCATED 60-character title, so
        # distinct defects sharing a title prefix cancelled each other and
        # renamed defects were counted as new+resolved pairs.
        # IR-070 (1.1.17): the silent [:200] caps on new/resolved
        # collections are removed — the comparison reports every finding.
        def _identity(row: dict) -> str:
            fp = row.get("finding_fingerprint")
            if fp:
                return f"fp:{fp}"
            from coderaven.audit.fingerprint import canonical_path
            return "raw:" + "|".join([
                canonical_path(row.get("file_path") or ""),
                (row.get("category") or "").strip().lower(),
                (row.get("evidence") or "")[:120]])

        def _load(job_id: int) -> dict:
            rows = [dict(r) for r in self.db.query(
                "SELECT title, severity, file_path, line_start, status, uid, "
                "category, evidence, finding_fingerprint "
                "FROM findings WHERE job_id = ?", (job_id,))]
            return {_identity(r) for r in rows}, rows
        base_keys, base_rows = _load(baseline_job_id)
        cur_keys, cur_rows = _load(current_job_id)
        return {
            "baseline_job": baseline_job_id,
            "new_findings": [dict(r) for r in cur_rows
                             if _identity(r) not in base_keys],
            "resolved_findings": [dict(r) for r in base_rows
                                  if _identity(r) not in cur_keys],
        }

    # -------------------------------------------------------- qualification stage
    async def _stage_qualification(self, job_id: int, checkpoint: dict, cancel) -> None:
        prep = checkpoint["stage_data"]["prepare"]
        if prep["mode"] != "release_qualification":
            self._checkpoint_set(job_id, checkpoint, "qualification", {"applicable": False})
            return
        job = self._job(job_id)
        from coderaven.audit.qualification import ReleaseQualification

        tests = checkpoint.get("stage_data", {}).get("tests", {})
        prep = checkpoint["stage_data"]["prepare"]
        quals = ReleaseQualification(self.db, self.snap)
        # CR-039: the expected matrix was PERSISTED at prepare time — recover
        # it from the checkpoint so re-qualification of resumed jobs validates
        # against the ORIGINAL plan, not a recomputed one
        expected_role_work = (checkpoint.get("stage_data", {}).get("prepare", {})
                              .get("expected_role_work"))
        result = quals.evaluate(job["snapshot_id"], job_id, tests,
                                targets=prep.get("targets"),
                                scope=prep.get("scope", "all"),
                                exclusions=prep.get("job_cfg", {}).get("coverage_exclusions"),
                                required_roles=prep.get("agents"),
                                optional_runners=prep.get("job_cfg", {}).get("optional_test_runners"),
                                expected_role_work=expected_role_work)
        self.db.insert("qualifications", {
            "job_id": job_id, "snapshot_id": job["snapshot_id"],
            "verdict": result["verdict"], "rationale": result["rationale"],
            "checks_json": json.dumps(result["checks"], default=str),
            "created_at": time.time(),
        })
        self._checkpoint_set(job_id, checkpoint, "qualification", result)

    # ------------------------------------------------------------ summarize stage
    async def _stage_summarize(self, job_id: int, checkpoint: dict, cancel) -> None:
        counts = {}
        rows = self.db.query(
            "SELECT status, severity, COUNT(*) AS n FROM findings WHERE job_id = ? "
            "GROUP BY status, severity", (job_id,))
        for r in rows:
            counts.setdefault(r["status"], {}).setdefault(r["severity"], 0)
            counts[r["status"]][r["severity"]] += 1
        total = self.db.query_one("SELECT COUNT(*) AS n FROM findings WHERE job_id = ?", (job_id,))["n"]
        cov = checkpoint.get("stage_data", {}).get("coverage_finalize", {})
        ai_cov = cov.get("ai", {})
        examined = ai_cov.get("fully_examined", 0) + ai_cov.get("partially_examined", 0)
        total_files = cov.get("total_files", 0)
        # CR-160: 1.1.11 counted a PARTIALLY examined file as examined — a
        # run with one partial file and zero full inspections reported
        # "complete" (reproduced). Completeness depends on the audit's
        # REQUIRED work: every in-scope, AI-inspectable file must carry a
        # FULL examination acknowledgement. Files the mode cannot inspect
        # with AI (excluded/unsupported) do not gate. Deferred work,
        # failed specialist roles and interrupted verification all leave
        # files outside fully_examined, so they force partial/incomplete.
        fully = ai_cov.get("fully_examined", 0)
        partially = ai_cov.get("partially_examined", 0)
        failed = ai_cov.get("analysis_failed", 0)
        unexamined = ai_cov.get("not_examined", 0)
        not_gateable = sum(v for k, v in ai_cov.items()
                           if k in ("excluded", "unsupported"))
        gateable = max(0, total_files - not_gateable)
        coverage_detail = {
            "fully_inspected": fully,
            "partially_inspected": partially,
            "unexamined_or_failed": unexamined + failed,
            "not_ai_inspectable": not_gateable,
            "touched": examined,
            "total_files": total_files,
        }
        # CR-173: aggregate file coverage is NOT the completeness verdict.
        # Mandatory inspection obligations gate independently: a failed or
        # deferred REQUIRED work item stays unfinished even when another
        # role's full pass marked the file fully_examined (reproduced:
        # security reviewer complete + logic reviewer failed/deferred →
        # summary claimed completeness=complete). Recovery may clear a
        # failure later — a work item both failed and completed counts as
        # COMPLETED (historical failure preserved in the event log, the
        # current state improved).
        ai_work_c = (checkpoint.get("stage_data", {}) or {}).get(
            "ai_work", {}) or {}
        failed_items: list[dict] = []
        deferred_items: list[dict] = []
        pending_items: list[dict] = []
        required_work_total = 0
        completed_work_total = 0
        for role, ws in (ai_work_c or {}).items():
            ws = ws or {}
            items = ws.get("items") or []
            completed_ids = set(ws.get("completed") or [])
            required_work_total += len(items)
            completed_work_total += len(completed_ids)
            index = {x.get("id"): x for x in items if isinstance(x, dict)}
            # CR-184: derive the terminal-state sets from the REQUIRED item
            # identities — a required item with NO recorded terminal state
            # is pending/running unfinished work. The 1.1.13 code checked
            # only the failed and deferred counts, so 2 required items with
            # 1 completed + 0 failed + 0 deferred produced
            # completeness=complete (reproduced through the summary stage).
            failed_ids = set()
            deferred_ids = set()
            for wid in ws.get("failed") or []:
                if wid in completed_ids:
                    continue  # recovered later — current state is completed
                failed_ids.add(wid)
                failed_items.append({"role": role, "id": wid,
                                     "path": (index.get(wid) or {}).get("path")})
            for wid in ws.get("deferred") or []:
                if wid in completed_ids:
                    continue
                deferred_ids.add(wid)
                deferred_items.append({"role": role, "id": wid,
                                       "path": (index.get(wid) or {}).get("path")})
            for x in items:
                if not isinstance(x, dict):
                    continue
                wid = x.get("id")
                if wid in completed_ids or wid in failed_ids \
                        or wid in deferred_ids:
                    continue
                pending_items.append({"role": role, "id": wid,
                                      "path": x.get("path"),
                                      "state": "pending"})
        # required specialist assignments (the plan) vs actual per-role work
        expected_roles = [w.get("role") for w in
                          ((checkpoint.get("stage_data", {}) or {})
                           .get("prepare", {}) or {}).get("expected_role_work", [])
                          if w.get("role")]
        roles_with_work = sorted({r for r in (ai_work_c or {})} )
        missing_role_work = [r for r in expected_roles
                             if r not in roles_with_work]
        # required verification work: the verification stage must have
        # COMPLETED (or been legitimately skipped/disabled) — a partial
        # verification is unfinished mandatory work
        verif = (checkpoint.get("stage_data", {}) or {}).get(
            "verification", {}) or {}
        verif_status = verif.get("stage_status") or verif.get("skipped") or \
            ("not_run" if not verif else None)
        verification_clean = verif_status in ("completed",) or \
            bool(verif.get("skipped"))
        coverage_complete = (gateable > 0 and fully >= gateable
                             and partially == 0 and unexamined == 0
                             and failed == 0)
        # CR-184: the absence of recorded failures is NOT proof of
        # completion — required items still pending/running block a
        # complete verdict on their own identity.
        obligations_clean = (not failed_items and not deferred_items
                             and not pending_items
                             and not missing_role_work)
        coverage_detail.update({
            "required_work_items": required_work_total,
            "completed_work_items": completed_work_total,
            "failed_work_items": len(failed_items),
            "deferred_work_items": len(deferred_items),
            "pending_work_items": len(pending_items),
            "required_specialist_roles": expected_roles,
            "roles_without_work": missing_role_work,
            "verification_stage_status": verif_status or "not_run",
        })
        if coverage_complete and obligations_clean and verification_clean:
            completeness = "complete"
        elif examined > 0 or fully > 0 or completed_work_total > 0:
            completeness = "partial"
        else:
            completeness = "incomplete"
        if completeness == "complete":
            note = ("Every in-scope file received a FULL AI inspection "
                    "acknowledgement and no mandatory work is unfinished.")
        else:
            _reasons = []
            if not coverage_complete:
                _reasons.append(f"{partially} file(s) partially inspected, "
                                f"{unexamined + failed} unexamined or failed")
            if failed_items or deferred_items or pending_items:
                _reasons.append(f"{len(failed_items)} failed, "
                                f"{len(deferred_items)} deferred and "
                                f"{len(pending_items)} pending mandatory "
                                "work item(s)")
            if missing_role_work:
                _reasons.append(f"required role(s) without any work: "
                                f"{', '.join(missing_role_work)}")
            if not verification_clean and verif_status:
                _reasons.append(f"verification stage {verif_status}")
            note = ("AI inspection is incomplete: " + "; ".join(_reasons) +
                    " — the audit is explicitly partial, not complete."
                    if _reasons else
                    "No file received a successful full AI inspection "
                    "acknowledgement — the audit is incomplete.")
        summary = {
            "total_findings": total,
            "by_status": {k: sum(v.values()) for k, v in counts.items()},
            "by_severity": _by_severity(counts),
            "status_severity_matrix": counts,
            "coverage": cov,
            "coverage_detail": coverage_detail,
            "completeness": completeness,
            "obligations": {
                "failed_work_items": failed_items[:20],
                "deferred_work_items": deferred_items[:20],
                "pending_work_items": pending_items[:20],
                "failed_work_count": len(failed_items),
                "deferred_work_count": len(deferred_items),
                "pending_work_count": len(pending_items),
                "required_work_items": required_work_total,
                "completed_work_items": completed_work_total,
                "required_specialist_roles": expected_roles,
                "roles_without_work": missing_role_work,
                "verification": {"stage_status": verif_status or "not_run",
                                 "pending": verif.get("pending"),
                                 "unavailable": verif.get("unavailable")},
            },
            "verifier_available": bool(self.manager.providers),
            "note": note,
        }
        # CA-Q6: the audit's own disclosed limitations (per-role, persisted
        # by the orchestrator) must reach the operator-facing report — the
        # report builders read summary["limitations"], which nothing wrote.
        ai_stage = (checkpoint.get("stage_data", {}) or {}).get("ai_analysis", {}) or {}
        limitations: list[str] = []
        for rd in (ai_stage.get("roles", {}) or {}).values():
            for lim in ((rd or {}).get("limitations") or []):
                lim = str(lim)[:300]
                if lim and lim not in limitations:
                    limitations.append(lim)
        summary["limitations"] = limitations[:10]
        self._checkpoint_set(job_id, checkpoint, "summarize", summary)
        self.events.publish(job_id, "info" if completeness == "complete"
                            else "warning",
                            f"summary: {total} finding(s), completeness={completeness}, "
                            f"fully={coverage_detail['fully_inspected']} "
                            f"partial={coverage_detail['partially_inspected']} "
                            f"unexamined_or_failed={coverage_detail['unexamined_or_failed']} "
                            f"of {total_files} files",
                            stage="summarize", data=summary)


def _by_severity(counts: dict) -> dict:
    out = {}
    for sev in ("critical", "high", "medium", "low", "info"):
        out[sev] = sum(v.get(sev, 0) for v in counts.values())
    return out


def _row_to_finding(row: dict):
    from coderaven.analyzers.base import Finding

    return Finding(
        uid=row["uid"], title=row["title"], severity=row["severity"],
        confidence=row["confidence"], status=row["status"], category=row["category"],
        file_path=row["file_path"], line_start=row["line_start"], line_end=row["line_end"],
        evidence=row["evidence"], origin_type=row["origin_type"], origin_tool=row["origin_tool"],
    )
