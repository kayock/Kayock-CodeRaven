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
        self.db.update("jobs", job_id, {"status": "running", "started_at": time.time()})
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
                    raise asyncio.CancelledError()
                if self.db.query_one("SELECT pause_requested FROM jobs WHERE id = ?", (job_id,))["pause_requested"]:
                    paused = True
                    break
                if stage in completed:
                    continue
                handler = getattr(self, f"_stage_{stage}", None)
                if handler is None:
                    continue
                self.events.publish(job_id, "info", f"stage: {stage}", stage=stage)
                await handler(job_id, checkpoint, cancel)
                completed.append(stage)
                checkpoint["completed_stages"] = completed
                self.db.update("jobs", job_id, {
                    "stage": stage, "checkpoint_json": json.dumps(checkpoint, default=str),
                })
            if paused:
                checkpoint.setdefault("completed_stages", completed)
                self.db.update("jobs", job_id, {"status": "paused",
                                                "checkpoint_json": json.dumps(checkpoint, default=str)})
                self.events.publish(job_id, "warning",
                                    f"job paused at stage boundary; resume continues from "
                                    f"'{completed[-1] if completed else 'start'}'",
                                    stage="paused")
                return
            status = "completed"
            self.db.update("jobs", job_id, {"status": status, "progress": 1.0,
                                            "finished_at": time.time()})
            self.events.publish(job_id, "info", "job completed", stage="done")
        except asyncio.CancelledError:
            self.db.update("jobs", job_id, {"status": "cancelled", "finished_at": time.time()})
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
        if not snapshot_id:
            snap = self.snap.create(job["repo_id"], label=f"audit-{job_id}")
            snapshot_id = snap
            self.db.update("jobs", job_id, {"snapshot_id": snap})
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
        if len(paths) > limit:
            lang_by_path = {
                f["path"]: str(f.get("language") or "").strip().lower()
                for f in files}
            code = {
                "python", "javascript", "typescript", "go", "rust", "java",
                "c", "cpp", "c++", "ruby", "php", "csharp", "c#", "kotlin",
                "swift", "scala", "shell", "bash", "ts", "tsx", "jsx",
            }
            def rank(path: str) -> tuple:
                lang = lang_by_path.get(path, "")
                dotted = path.startswith(".")
                return (1 if dotted else 0, 0 if lang in code else 1, path)
            paths = sorted(paths, key=rank)
        return paths[:limit]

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
                covered = [f["path"] for f in files if self._analyzer_covers(analyzer_id, f)]
                self.coverage.record_analyzer(job_id, covered, analyzer_id)
            valid_files = {f["path"] for f in files}
            kept = 0
            for fnd in findings:
                loc_err = validate_location(fnd.to_dict(), valid_files)
                if loc_err:
                    result.error = (result.error or "") + f"\n[{fnd.uid}] dropped: {loc_err}"
                    continue
                fnd.dedup_key = finding_dedup_key(fnd)
                self.db.insert("findings", {**finding_row(fnd), "job_id": job_id,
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

        profile_key, profile = resolve_profile(job_cfg, self.cfg.audit,
                                               prep.get("mode") or job.get("mode") or "")
        plan = production_plan(self.db, job["snapshot_id"], prep["agents"],
                               profile_key, job_cfg, targets)
        checkpoint.setdefault("stage_data", {})["adaptive_plan"] = plan
        self._checkpoint_set(job_id, checkpoint, "adaptive_plan", plan)
        self.events.publish(job_id, "info",
                            f"review profile {profile.title}: agents "
                            f"[{', '.join(plan['agents'])}] scope={plan['scope']}",
                            stage="ai_analysis",
                            data={"plan": plan})
        effective_agents = plan["agents"]
        per_role = self._per_role_paths(effective_agents, targets)
        # CR-039: persist the expected role-by-file work-unit matrix BEFORE
        # execution so qualification validates actual work against the plan
        expected_role_work = [{"role": r, "paths": list(ps)}
                              for r, ps in (per_role or {}).items()]
        self._checkpoint_set(job_id, checkpoint, "prepare", {
            **(checkpoint.get("stage_data", {}).get("prepare", {})),
            "expected_role_work": expected_role_work})
        # CR-018: durable per-role work queues persisted in the checkpoint
        work_state = checkpoint.setdefault("stage_data", {}).setdefault("ai_work", {})

        def _persist_work(role_key: str, state: dict) -> None:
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
                                    "total": len(v.get("items", []))}
                                for k, v in work_state.items()}
        self._checkpoint_set(job_id, checkpoint, "ai_analysis", result)
        self.db.update("jobs", job_id, {"progress": 0.7})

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

    def _per_role_paths(self, agents: list[str], targets: list[str]) -> dict[str, list[str]]:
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
        authorized = bool(job_cfg.get("run_tests"))
        if not mode_run_tests and not authorized:
            self._checkpoint_set(job_id, checkpoint, "tests", {"status": "not_requested"})
            return
        if not authorized:
            self.events.publish(job_id, "warning",
                                "This mode benefits from test execution, but running repository tests was "
                                "not authorized for this job — tests skipped.",
                                stage="tests")
            self._checkpoint_set(job_id, checkpoint, "tests", {"status": "not_authorized"})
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
        if job_cfg.get("verification") is False or not self.cfg.audit.enable_verification:
            self._checkpoint_set(job_id, checkpoint, "verification", {"skipped": "disabled by config"})
            return
        min_rank = SEVERITY_RANK.get(prep["job_cfg"].get("verify_min_severity")
                                     or self.cfg.audit.verify_min_severity, 2)
        rows = self.db.query(
            "SELECT id, severity, origin_type, uid FROM findings WHERE job_id = ? AND verification_json IS NULL",
            (job_id,))
        severity_candidates = [r for r in rows if SEVERITY_RANK.get((r["severity"] or "low").lower(), 1) >= min_rank
                               or r["origin_type"] == "ai"]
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
        merged = 0
        merged_by_key = 0
        merged_by_similarity = 0
        for row in rows:
            fnd = dict(row)
            key = fnd.get("dedup_key") or finding_dedup_key(_row_to_finding(fnd))
            prior = seen.get(key)
            if prior:
                exact_key = bool(prior.get("dedup_key") and fnd.get("dedup_key")
                                 and prior["dedup_key"] == fnd["dedup_key"])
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
                    self.db.execute(
                        "UPDATE findings SET merged_count = merged_count + 1, "
                        "evidence = COALESCE(evidence, '') || ? WHERE id = ?",
                        ("\n\n[Merged duplicate evidence from another report]\n" + (fnd.get("evidence") or ""), prior["id"]))
                    merged += 1
                    continue
            seen[key] = fnd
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
        previous = [dict(r) for r in self.db.query(
            "SELECT uid, title, severity, status, category, file_path, "
            "line_start, evidence, finding_fingerprint FROM findings "
            "WHERE snapshot_id = ? ORDER BY id DESC LIMIT 500", (baseline_id,))]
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
        def _load(job_id: int) -> dict:
            rows = self.db.query("SELECT title, severity, file_path, line_start, status, uid "
                                 "FROM findings WHERE job_id = ?", (job_id,))
            return {f"{r['file_path']}|{r['title'][:60]}" for r in rows}, rows
        base_keys, base_rows = _load(baseline_job_id)
        cur_keys, cur_rows = _load(current_job_id)
        return {
            "baseline_job": baseline_job_id,
            "new_findings": [dict(r) for r in cur_rows
                             if f"{r['file_path']}|{r['title'][:60]}" not in base_keys][:200],
            "resolved_findings": [dict(r) for r in base_rows
                                  if f"{r['file_path']}|{r['title'][:60]}" not in cur_keys][:200],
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
        completeness = "complete" if examined >= total_files > 0 else "incomplete"
        summary = {
            "total_findings": total,
            "by_status": {k: sum(v.values()) for k, v in counts.items()},
            "by_severity": _by_severity(counts),
            "status_severity_matrix": counts,
            "coverage": cov,
            "completeness": completeness,
            "verifier_available": bool(self.manager.providers),
            "note": ("AI inspection coverage is not complete for this repository; "
                     "the audit is explicitly partial." if completeness == "incomplete" else
                     "All files in scope received at least partial AI inspection."),
        }
        self._checkpoint_set(job_id, checkpoint, "summarize", summary)
        self.events.publish(job_id, "info",
                            f"summary: {total} finding(s), completeness={completeness}, "
                            f"examined {examined}/{total_files} files",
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
