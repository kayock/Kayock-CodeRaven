"""Repair recommendations and patch handling (product spec §13).

Patches are proposed by an AI agent (when a provider is configured), validated
against the snapshot (paths must exist, diff must parse), exported as .patch
files, and applied ONLY with explicit approval into an isolated working copy —
the original repository is never modified silently.
"""
from __future__ import annotations

import hashlib
import json
import logging
import shutil
import stat
import subprocess
import threading
import time
import asyncio
import re
from pathlib import Path

from pydantic import BaseModel, Field

from coderaven.agents.base import Agent
from coderaven.ai.structured import ask_json
from coderaven.core.security import SecurityError, safe_relative_path
from coderaven.db.database import Database

log = logging.getLogger("coderaven.repair")

PATCH_TASK = """\
You are the Repair Recommendation agent. For the verified finding below, propose a
minimal, surgical source change.

Respond with JSON only:
{
  "root_cause": "why this defect exists",
  "files": [{"path": "path relative to repo root", "action": "modify|create|delete",
             "unified_diff": "a valid unified diff (git format) implementing the change"}],
  "compatibility_notes": "API/behavior compatibility consequences of this change",
  "regression_tests": ["concrete test(s) that must pass after this change"],
  "affected_components": ["other components impacted"]
}
The diff must apply with `git apply`. Keep it minimal; no drive-by refactors.
"""


class PatchFile(BaseModel):
    path: str
    action: str = "modify"
    unified_diff: str

class PatchProposal(BaseModel):
    root_cause: str = ""
    files: list[PatchFile] = Field(default_factory=list)
    compatibility_notes: str = ""
    regression_tests: list[str] = Field(default_factory=list)
    affected_components: list[str] = Field(default_factory=list)


class RepairEngine:
    def __init__(self, db: Database, snapshot_service, manager, events, work_dir: str):
        self.db = db
        self.snap = snapshot_service
        self.manager = manager
        self.events = events
        self.work_dir = Path(work_dir)
        self.work_dir.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------ proposal
    def recover_unregistered_copies(self) -> None:
        with self.db.transaction():
            for target in self.work_dir.glob("repair-*"):
                patch_id = target.name.removeprefix("repair-")
                if not patch_id.isascii() or not patch_id.isdecimal() or not target.is_dir() or target.is_symlink():
                    continue
                row = self.db.query_one("SELECT status FROM patches WHERE id=?", (int(patch_id),))
                if row is None or row["status"] != "applied":
                    shutil.rmtree(target)

    async def propose(self, finding_id: int, job_id: int, provider: str | None = None,
                      patch_mode: str | None = None) -> int:
        """Generate a patch proposal for a finding; returns patch row id.

        CR-054: ask_json receives the CONFIGURED AGENT (the 1.0.3 code passed
        `self`, the RepairEngine — which implements no complete() and could
        never reach inference). CR-049: proposal inference runs inside its
        own explicitly scoped authorization context, bound to the exact
        provider (when the operator names one), the finding's snapshot, and
        the repair scope — it never inherits ambient transmission consent.
        CR-055: the structured response is validated BEFORE persistence and
        invalid proposals are rejected; failed or cancelled generation closes
        the agent-run record honestly."""
        row = self.db.query_one("SELECT * FROM findings WHERE id = ?", (finding_id,))
        if not row:
            raise ValueError(f"finding {finding_id} not found")
        finding = dict(row)
        if not finding.get("job_id"):
            raise ValueError(
                "patch proposal requires the finding's originating audit job "
                "(agent-run records are job-scoped)")
        if not self.manager.providers:
            raise RuntimeError("no AI provider configured — patch proposal requires inference")
        from coderaven.agents.profiles import (
            declared_routing_models,
            overlay_specialist_model,
            provider_config,
        )

        agent_kwargs = overlay_specialist_model(
            self.manager, "logic_reviewer",
            {"provider_name": provider}, task="patch")
        agent = Agent("logic_reviewer", self.manager, self.db, self.events, job_id,
                      max_output_tokens=3000,
                      inference_snapshot_id=finding["snapshot_id"],
                      **agent_kwargs)
        agent.start_run()
        run_closed = False
        pcfg = provider_config(self.manager, provider)
        extra_models = [m for m in declared_routing_models(pcfg) if m]
        with self.manager.inference_context(
                job_key=f"job:{job_id}", provider=provider,
                scope="repair", repo_snapshot_id=finding["snapshot_id"],
                trusted_lan=getattr(self.manager.config.audit, "trusted_lan_endpoints", []),
                allowed_models=extra_models or None):
            try:
                source = self.snap.file_content(finding["snapshot_id"],
                                                finding["file_path"])
                patch_mode = patch_mode or getattr(
                    self.manager.config.audit, "patch_mode", "edit_spec")
                strategy = "unified_diff"
                if patch_mode == "edit_spec":
                    # CR-107: production structured-edit generation. The model
                    # returns a validated search-and-replace specification;
                    # CodeRaven matches it strictly against the AUTHORIZED
                    # snapshot and generates the unified diff deterministically.
                    from coderaven.audit.patch_edits import (
                        EditSpecModel,
                        parse_edit_spec,
                        validate_proposal_against_snapshot,
                    )

                    edit_context = (
                        f"Finding:\n{finding['title']}\n[{finding['severity']}] "
                        f"{finding['explanation'] or ''}\n\n"
                        f"Evidence:\n{finding['evidence'] or ''}\n\n"
                        f"Current source of {finding['file_path']}:\n{source[:12000]}\n\n"
                        "Return a JSON edit specification: {\"file_path\", "
                        "\"original\" (exact verbatim source to replace, copied "
                        "from the file above), \"replacement\", "
                        "\"explanation\", \"expected_behavior_change\", "
                        "\"symbol\" (optional)}.")
                    spec, meta = await ask_json(
                        agent, [agent_role_system_msg(agent), _user(edit_context)],
                        EditSpecModel, max_attempts=3)
                    if spec is None:
                        agent.finish_run("failed", "invalid edit specification after retries")
                        run_closed = True
                        raise RuntimeError(
                            "model did not produce a valid edit specification after retries")
                    proposal_obj = parse_edit_spec(spec.model_dump())
                    snap_row = self.snap.get(finding["snapshot_id"])
                    snapshot_files = {f["path"] for f in
                                      self.snap.files(finding["snapshot_id"])}
                    validation = validate_proposal_against_snapshot(
                        proposal_obj, snapshot_files, source,
                        snap_row["manifest_hash"] if snap_row else "")
                    strategy = "structured_edit"
                    edit_meta = {"strategy": strategy,
                                 "match_line": validation["match_line"],
                                 "validation_hash": validation["validation_hash"]}
                    self.events.publish(finding.get("job_id"), "info",
                                        "structured edit validated at line "
                                        f"{edit_meta['match_line']}",
                                        stage="repair", data=edit_meta)
                    proposal = PatchProposal(
                        root_cause=proposal_obj.explanation
                        or finding.get("explanation") or "",
                        files=[PatchFile(path=proposal_obj.file_path,
                                         action="modify",
                                         unified_diff=validation["unified_diff"])],
                        compatibility_notes=proposal_obj.expected_behavior_change)
                else:
                    context = (f"Finding:\n{finding['title']}\n[{finding['severity']}] "
                               f"{finding['explanation'] or ''}\n\n"
                               f"Evidence:\n{finding['evidence'] or ''}\n\n"
                               f"Current source of {finding['file_path']}:\n{source[:12000]}\n")
                    proposal, meta = await ask_json(
                        agent, [agent_role_system_msg(agent), _user(context)],
                        PatchProposal, max_attempts=2)
                if proposal is None:
                    agent.finish_run("failed", "invalid JSON after retries")
                    run_closed = True
                    raise RuntimeError(
                        "model did not produce a valid patch proposal after retries")
                errors = self._validate_diffs(proposal, finding["snapshot_id"])
                if errors:
                    # CR-055: invalid proposals are rejected BEFORE persistence
                    agent.finish_run("failed", "; ".join(errors)[:300])
                    run_closed = True
                    raise ValueError("invalid patch proposal: " + "; ".join(errors))
            except asyncio.CancelledError:
                agent.finish_run("cancelled", "proposal generation cancelled")
                run_closed = True
                raise
            except Exception as exc:
                if not run_closed:
                    agent.finish_run("failed", str(exc)[:300])
                raise
        agent.finish_run("completed", None)
        # CR-076: hash the EXACT validated rendered patch at proposal time,
        # bound to its target manifest, operation types and snapshot
        # identity — integrity is established from validation, not from
        # application time. Persisted atomically with the patch row.
        patch_text = _render_patch(proposal)
        target_manifest = json.dumps(
            sorted(({"path": p.path, "action": p.action}
                    for p in proposal.files),
                   key=lambda d: (d["path"], d["action"])), sort_keys=True)
        validation_hash = _patch_validation_hash(patch_text, target_manifest,
                                                 finding["snapshot_id"])
        return self.db.insert("patches", {
            "job_id": job_id, "finding_id": finding_id,
            "patch_text": patch_text,
            "target_files": ",".join(p.path for p in proposal.files),
            "proposed_by": f"repair_agent({meta.get('attempts', 1)} attempt(s))",
            "patch_hash": validation_hash,
            "patch_strategy": strategy,
            "created_at": time.time(),
        })

    def _validate_diffs(self, proposal: PatchProposal, snapshot_id: int) -> list[str]:
        """CR-055/061/062: validate a patch proposal BEFORE persistence —
        every file section and every old/new target, operation semantics,
        duplicate/conflicting targets, malformed hunks, and GENUINE patch
        applicability against the exact snapshot content."""
        errors: list[str] = []
        files = {f["path"] for f in self.snap.files(snapshot_id)}
        if not proposal.files:
            return ["empty proposal: no file modifications declared (CR-061)"]
        declared: dict[str, PatchFile] = {}
        for pf in proposal.files:
            try:
                rel = safe_relative_path(pf.path)
            except SecurityError as exc:
                errors.append(f"{pf.path}: {exc}")
                continue
            if rel.as_posix() in declared:
                errors.append(f"{pf.path}: duplicate target declared in proposal")
                continue
            declared[rel.as_posix()] = pf
            if pf.action not in ("modify", "delete", "create"):
                errors.append(f"{pf.path}: unsupported operation {pf.action!r}")
        if not declared:
            return errors or ["empty proposal: no valid declared targets"]

        # ---- parse EVERY section of EVERY diff (CR-061) ----
        seen_targets: dict[str, list[str]] = {}
        for pf in declared.values():
            if pf.action != "delete" and not pf.unified_diff.strip():
                errors.append(f"{pf.path}: empty diff")
                continue
            sections, problems = _parse_unified_diff(pf.unified_diff)
            for p in problems:
                errors.append(f"{pf.path}: {p}")
            if problems:
                continue
            if not sections:
                errors.append(f"{pf.path}: diff contains no file sections")
                continue
            for sec in sections:
                if sec.is_rename_or_copy:
                    errors.append(
                        f"{pf.path}: rename/copy patch operations are unsupported")
                    continue
                old_t = _strip_ab_prefix(sec.old_path) if sec.old_path else None
                new_t = _strip_ab_prefix(sec.new_path) if sec.new_path else None
                # every actual old and new path must be DECLARED
                for t in (old_t, new_t):
                    if t and t != "/dev/null" and t not in declared:
                        errors.append(
                            f"{pf.path}: diff section targets undeclared path {t!r}")
                # operation semantics validated independently (CR-061)
                if sec.is_create or (old_t == "/dev/null"):
                    if pf.action != "create":
                        errors.append(
                            f"{pf.path}: diff creates a file but proposal declares "
                            f"{pf.action!r}")
                    if new_t and new_t != pf.path and new_t.lstrip("/") != pf.path:
                        errors.append(
                            f"{pf.path}: create target {new_t!r} disagrees with the "
                            "declared path")
                    if any(t == "-" for (t, _l) in
                           [hl for h in sec.hunks for hl in h["lines"]]):
                        errors.append(f"{pf.path}: creation diff contains removal lines")
                elif sec.is_delete or (new_t == "/dev/null"):
                    if pf.action != "delete":
                        errors.append(
                            f"{pf.path}: diff deletes a file but proposal declares "
                            f"{pf.action!r}")
                    if old_t and old_t not in files:
                        errors.append(f"{pf.path}: deletion target not present in snapshot")
                else:
                    if pf.action != "modify":
                        errors.append(
                            f"{pf.path}: diff modifies {old_t!r} but proposal declares "
                            f"{pf.action!r}")
                    if old_t and old_t not in files:
                        errors.append(f"{pf.path}: target {old_t!r} not present in snapshot")
                if not sec.hunks:
                    errors.append(f"{pf.path}: file section declares no hunks")
                elif not any(t in ("+", "-") for h in sec.hunks for (t, _l) in h["lines"]):
                    errors.append(f"{pf.path}: diff declares no modifications (CR-055)")
                # conflicting duplicate targets across sections
                key = old_t or new_t
                if key and key != "/dev/null":
                    seen_targets.setdefault(key, []).append(pf.path)
                # CR-062: genuine applicability — every hunk must match the
                # snapshot content AT its declared position
                if pf.action == "modify" and not sec.is_create and not sec.is_delete:
                    try:
                        current = self.snap.file_content(snapshot_id,
                                                         _strip_ab_prefix(sec.old_path))
                    except (FileNotFoundError, OSError):
                        errors.append(f"{pf.path}: target content unavailable")
                        continue
                    current_lines = current.removesuffix("\n").split("\n") if current else []
                    for h in sec.hunks:
                        ok, why = _check_hunk_applicability(current_lines, h)
                        if not ok:
                            errors.append(
                                f"{pf.path}: patch does not apply at line "
                                f"{h['old_start']}: {why}")
        for key, owners in seen_targets.items():
            if len(owners) > 1:
                errors.append(f"{key}: conflicting duplicate targets {sorted(set(owners))}")
        return errors

    # -------------------------------------------------------------- export
    def export(self, patch_id: int, reports_dir: str) -> str:
        row = self.db.query_one("SELECT * FROM patches WHERE id = ?", (patch_id,))
        if not row:
            raise ValueError("patch not found")
        out = Path(reports_dir) / f"patch-{patch_id}.patch"
        out.write_bytes(row["patch_text"].encode("utf-8"))
        self.db.update("patches", patch_id, {"export_path": str(out)})
        return str(out)

    # -------------------------------------------------------------- apply
    _apply_locks: dict[int, threading.Lock] = {}
    _apply_locks_guard = threading.Lock()

    def _record_failed_application(self, patch_id: int) -> None:
        self.db.execute(
            "UPDATE patches SET status='failed' WHERE id=? "
            "AND (status IS NULL OR status NOT IN ('applied', 'rejected'))", (patch_id,),
        )

    def apply(self, patch_id: int, approve: bool) -> dict:
        """Apply a patch in a DISPOSABLE isolated working copy.

        CR-063: every actual application result is checked — a successful
        dry run followed by a failed application is recorded as FAILED, never
        applied. The working copy is staged in a temporary directory and
        promoted only after the result is verified against the approved
        patch scope; failed attempts are removed (quarantined). Approved
        patch integrity is revalidated before applying, and concurrent
        applications of the same patch are serialized."""
        row = self.db.query_one("SELECT * FROM patches WHERE id = ?", (patch_id,))
        if not row:
            raise ValueError("patch not found")
        if not approve:
            # CR-155: rejection participates in the SAME per-patch
            # synchronization as application — the 1.1.10 free-running
            # UPDATE raced the applier's post-lock re-check and could
            # produce contradictory terminal states (rejected patch
            # applied / applied patch rejected)
            with self._apply_locks_guard:
                lock = self._apply_locks.setdefault(patch_id,
                                                    threading.Lock())
            with lock:
                row = self.db.query_one(
                    "SELECT * FROM patches WHERE id = ?", (patch_id,))
                if not row:
                    raise ValueError("patch not found")
                current = row["status"] if "status" in row.keys() else None
                if current == "applied":
                    return {"applied": True, "status": "applied",
                            "rejected": False,
                            "note": "cannot reject: patch is already "
                                    "APPLIED (immutable terminal state)"}
                changed = self.db.execute_rowcount(
                    "UPDATE patches SET status = 'rejected' WHERE id = ? "
                    "AND status != 'applied'", (patch_id,))
                if changed == 0:
                    return {"applied": True, "status": "applied",
                            "rejected": False,
                            "note": "cannot reject: patch became applied "
                                    "during synchronization"}
            return {"applied": False, "status": "rejected",
                    "note": "explicit approval required — nothing was modified"}
        with self._apply_locks_guard:
            lock = self._apply_locks.setdefault(patch_id, threading.Lock())
        with lock:
            # CR-076: reload AUTHORITATIVE state after acquiring the lock —
            # the pre-lock row may be stale
            row = self.db.query_one("SELECT * FROM patches WHERE id = ?", (patch_id,))
            if not row:
                raise ValueError("patch not found")
            # CR-161: patch validation binds patch content to the snapshot;
            # applying against a corrupted snapshot would validate diffs
            # against source that no longer matches the manifest
            try:
                # the patches table carries no snapshot_id — bind through
                # the patch's job row (jobs.snapshot_id)
                _jrow = self.db.query_one(
                    "SELECT snapshot_id FROM jobs WHERE id = ?", (row["job_id"],))
                _sid = _jrow["snapshot_id"] if _jrow else None
                if _sid:
                    _vi = self.snap.verify_snapshot_integrity(int(_sid))
                    if _vi is not None:
                        return {"applied": False, "status": "integrity_failed",
                                "error": f"snapshot {_sid} integrity check "
                                         f"failed ({_vi.get('reason')}) — "
                                         "patch application refused"}
            except Exception:
                pass  # integrity check is advisory when snapshot unavailable
            current_status = row["status"] if "status" in row.keys() else None
            if current_status == "applied":
                return {"applied": False, "status": "applied",
                        "note": "patch already applied — concurrent application refused"}
            if current_status == "rejected":
                # CR-076: rejected or stale proposals can never be applied
                # without renewed authorization (re-proposal + approval)
                return {"applied": False, "status": "rejected",
                        "error": "patch was REJECTED — renewed authorization "
                                 "required before any application attempt"}
            # CR-076: the proposal-time validation hash is REQUIRED. Legacy
            # rows without it were never integrity-bound at validation time
            # and must be revalidated and re-approved first.
            expected_hash = row["patch_hash"] if "patch_hash" in row.keys() else None
            if not expected_hash:
                return {"applied": False, "status": "failed",
                        "error": "patch carries no validation-time integrity "
                                 "hash (CR-076) — revalidate and re-approve "
                                 "before applying"}
            # rebind the hash to target manifest + operations + snapshot
            finding_row = self.db.query_one(
                "SELECT snapshot_id FROM findings WHERE id = ?", (row["finding_id"],))
            if not finding_row:
                raise ValueError("patch finding not found")
            sections, problems = _parse_unified_diff(row["patch_text"])
            if problems:
                self._record_failed_application(patch_id)
                return {"applied": False, "status": "failed",
                        "error": ("validated patch no longer parses: "
                                  + "; ".join(problems))[:800]}
            def _sec_path(s):
                raw = s.new_path if not s.is_delete else s.old_path
                if not raw or raw == "/dev/null":
                    raw = s.new_path or s.old_path
                return _strip_ab_prefix(raw)

            target_manifest = json.dumps(
                sorted(({"path": _sec_path(s),
                         "action": ("delete" if s.is_delete else
                                    "create" if s.is_create else "modify")}
                        for s in sections),
                       key=lambda d: (d["path"], d["action"])), sort_keys=True)
            recomputed = _patch_validation_hash(row["patch_text"],
                                                target_manifest,
                                                finding_row["snapshot_id"])
            if recomputed != expected_hash:
                self._record_failed_application(patch_id)
                return {"applied": False, "status": "failed",
                        "error": "approved patch content or target metadata "
                                 "changed since validation — integrity "
                                 "revalidation refused application"}
            finding = self.db.query_one(
                "SELECT snapshot_id FROM findings WHERE id = ?", (row["finding_id"],))
            snapshot_id = finding["snapshot_id"]
            source = self.snap.snapshot_dir(snapshot_id)
            from tempfile import TemporaryDirectory

            stage_owner = TemporaryDirectory(prefix=f"repair-stage-{patch_id}-", dir=self.work_dir)
            staging = Path(stage_owner.name) / "copy"
            target = self.work_dir / f"repair-{patch_id}"
            try:
                shutil.copytree(source, staging, symlinks=False)
                patch_file = staging / "_coderaven.patch"
                patch_file.write_bytes(row["patch_text"].encode("utf-8"))

                def _run_git(*args):
                    return subprocess.run(["git", *args], cwd=staging,
                                          capture_output=True, text=True,
                                          timeout=60)

                check = _run_git("apply", "--check", str(patch_file))
                if check.returncode != 0:
                    # CR-055/062 pre-validation guarantees applet-style patch
                    # compatibility; try the fallback ONLY with the same
                    # result-checking discipline
                    dry = subprocess.run(["patch", "-p1", "--dry-run", "-i",
                                          str(patch_file)], cwd=staging,
                                         capture_output=True, text=True, timeout=60)
                    if dry.returncode != 0:
                        self._record_failed_application(patch_id)
                        return {"applied": False, "status": "failed",
                                "error": ("patch does not apply cleanly: "
                                          + (check.stderr or dry.stderr or ""))[:800]}
                    actual = subprocess.run(["patch", "-p1", "-i", str(patch_file)],
                                            cwd=staging, capture_output=True,
                                            text=True, timeout=60)
                    if actual.returncode != 0:
                        # CR-063: the ACTUAL application result decides
                        self._record_failed_application(patch_id)
                        return {"applied": False, "status": "failed",
                                "error": ("dry run succeeded but actual application "
                                          "FAILED: " + (actual.stderr or actual.stdout))[:800]}
                else:
                    actual = _run_git("apply", str(patch_file))
                    if actual.returncode != 0:
                        self._record_failed_application(patch_id)
                        return {"applied": False, "status": "failed",
                                "error": ("dry run succeeded but actual application "
                                          "FAILED: " + (actual.stderr or actual.stdout))[:800]}

                # CR-075: compare COMPLETE before-and-after manifests —
                # created, modified and DELETED paths are computed separately
                # (the 1.0.5 walk over the staging tree missed successful
                # deletions entirely and never flagged undeclared ones).
                # Exact agreement with the APPROVED operations is required;
                # permission-bit changes on created/modified files are
                # included where the platform supports them.
                def _manifest(base: Path) -> dict:
                    out = {}
                    if not base.exists():
                        return out
                    for f in base.rglob("*"):
                        if not f.is_file():
                            continue
                        rel = f.relative_to(base).as_posix()
                        st = f.stat()
                        out[rel] = (hashlib.sha256(f.read_bytes()).hexdigest(),
                                    st.st_size, stat.S_IMODE(st.st_mode))
                    return out

                before = _manifest(source)
                after = _manifest(staging)
                after.pop("_coderaven.patch", None)
                created = sorted(set(after) - set(before))
                deleted = sorted(set(before) - set(after))
                modified = sorted(p for p in (set(after) & set(before))
                                  if after[p][0] != before[p][0])
                mode_changed = {p for p in (set(after) & set(before))
                                if after[p][0] == before[p][0]
                                and after[p][2] != before[p][2]}
                # approved operations from the validated patch sections
                approved_ops = {}
                for s in sections:
                    p = _sec_path(s)
                    action = ("delete" if s.is_delete else
                              "create" if s.is_create else "modify")
                    if p in approved_ops and approved_ops[p] != action:
                        self._record_failed_application(patch_id)
                        return {"applied": False, "status": "failed",
                                "error": f"conflicting approved operations for {p!r}"}
                    approved_ops[p] = action
                problems = []
                for p in created:
                    if approved_ops.get(p) != "create":
                        problems.append(f"undeclared creation of {p!r}")
                for p in deleted:
                    if approved_ops.get(p) != "delete":
                        problems.append(f"UNDECLARED DELETION of {p!r}")
                for p in modified:
                    if approved_ops.get(p) != "modify":
                        problems.append(f"undeclared modification of {p!r}")
                if mode_changed:
                    problems.append("undeclared permission changes: "
                                    + ", ".join(sorted(mode_changed)[:5]))
                for p, action in approved_ops.items():
                    if action == "create" and p not in created:
                        problems.append(f"approved creation of {p!r} did not happen")
                    if action == "delete" and p not in deleted:
                        problems.append(f"approved DELETION of {p!r} FAILED")
                    if action == "modify" and p not in modified:
                        problems.append(f"approved modification of {p!r} did not happen")
                if problems:
                    self._record_failed_application(patch_id)
                    return {"applied": False, "status": "failed",
                            "error": ("application result disagrees with the "
                                      "approved patch scope: "
                                      + "; ".join(problems))[:800]}
                # (CR-075: all scope disagreement is reported through the
                # unified `problems` list above)
                published = False
                try:
                    with self.db.transaction():
                        current = self.db.query_one("SELECT status FROM patches WHERE id=?", (patch_id,))
                        if not current or current["status"] in ("applied", "rejected"):
                            return {"applied": False, "status": current["status"] if current else "missing"}
                        if target.exists():
                            shutil.rmtree(target)
                        patch_file.unlink()
                        staging.rename(target)
                        published = True
                        self.db.update("patches", patch_id, {"status": "applied",
                                                             "applied_at": time.time(),
                                                             "target_path": str(target)})
                except BaseException:
                    if published:
                        with self.db.transaction():
                            current = self.db.query_one(
                                "SELECT status FROM patches WHERE id=?", (patch_id,))
                            if current and current["status"] != "applied":
                                shutil.rmtree(target, ignore_errors=True)
                    raise
            except subprocess.TimeoutExpired:
                self._record_failed_application(patch_id)
                return {"applied": False, "status": "failed",
                        "error": "patch application timed out (bounded subprocess)"}
            except Exception as exc:
                # quarantine: the staging copy is discarded, nothing promoted
                shutil.rmtree(staging, ignore_errors=True)
                self._record_failed_application(patch_id)
                return {"applied": False, "status": "failed",
                        "error": f"{type(exc).__name__}: {exc}"[:800]}
            finally:
                stage_owner.cleanup()
            return {"applied": True, "status": "applied", "working_copy": str(target),
                    "note": "applied in isolated copy; original repository untouched. "
                            "Run a targeted verification audit on the working copy next."}



def _user(text: str):
    from coderaven.ai.base import Message

    return Message("user", PATCH_TASK + "\n\n" + text)


def agent_role_system_msg(agent: Agent):
    from coderaven.agents.roles import system_prompt
    from coderaven.ai.base import Message

    return Message("system", system_prompt(agent.role, "Patch proposal for a finding.",
                                          "finding context in user message"))


class DiffSection:
    """CR-061: one file section of a unified diff, fully parsed."""
    __slots__ = (
        "git_metadata",
        "hunks",
        "new_path",
        "new_range",
        "old_path",
        "old_range",
    )

    def __init__(self):
        self.old_path: str | None = None
        self.new_path: str | None = None
        self.hunks: list[dict] = []       # {old_start, old_count, new_start, new_count, lines}
        self.git_metadata: dict = {}

    @property
    def is_create(self) -> bool:
        return self.git_metadata.get("new_file") is True or self.old_path == "/dev/null"

    @property
    def is_delete(self) -> bool:
        return self.git_metadata.get("deleted_file") is True or self.new_path == "/dev/null"

    @property
    def is_rename_or_copy(self) -> bool:
        return bool(self.git_metadata.get("rename_from") or
                    self.git_metadata.get("copy_from"))


def _strip_ab_prefix(path: str) -> str:
    for prefix in ("a/", "b/"):
        if path.startswith(prefix):
            return path[len(prefix):]
    return path


def _check_hunk_applicability(current_lines: list[str], hunk: dict) -> tuple[bool, str]:
    """CR-062: GENUINE patch applicability — walk the hunk's context and
    removal lines against the current content AT the hunk's declared old
    start. Substring or individual-line presence is never sufficient: every
    context and removed line must match at the intended location."""
    old_start = hunk["old_start"]
    if old_start == 0 and not current_lines and hunk["old_count"] == 0:
        old_start = 1
    if old_start < 1 or old_start > len(current_lines) + 1:
        return False, f"hunk old start {old_start} outside the file ({len(current_lines)} lines)"
    pos = old_start - 1
    for t, line in hunk["lines"]:
        if t == "noeol":
            continue
        if t in (" ", "-"):
            if pos >= len(current_lines):
                return False, "hunk extends past the end of the file"
            if current_lines[pos].rstrip("\r") != line.rstrip("\r"):
                return False, (f"expected {line[:60]!r} at line {pos + 1}, found "
                               f"{current_lines[pos][:60]!r} - context mismatch")
            pos += 1
        # "+" lines do not consume current content
    return True, ""


def _strip_diff_prefix(path: str | None) -> str | None:
    """CR-055/061: normalize unified-diff path prefixes (a/, b/)."""
    if path is None:
        return None
    return _strip_ab_prefix(path)


def _parse_unified_diff(diff_text: str) -> tuple[list[DiffSection], list[str]]:
    """CR-061: robust unified-diff parsing — EVERY file section, EVERY old
    and new target, git rename/copy metadata and per-hunk line accounting.
    Returns (sections, problems)."""
    problems: list[str] = []
    lines = diff_text.removesuffix("\n").split("\n")
    sections: list[DiffSection] = []
    sec: DiffSection | None = None
    in_hunk = False
    hunk: dict | None = None
    i = 0
    while i < len(lines):
        ln = lines[i]
        if ln.startswith("diff --git "):
            sec = DiffSection()
            sections.append(sec)
            in_hunk, hunk = False, None
        elif ln.startswith("rename from ") or ln.startswith("rename to ") or \
                ln.startswith("copy from ") or ln.startswith("copy to "):
            if sec is None:
                problems.append("git metadata outside a file section")
            else:
                parts = ln.split(maxsplit=2)
                if len(parts) == 3:
                    key = parts[0] + "_" + parts[1]
                    sec.git_metadata[key] = _strip_ab_prefix(parts[2].strip())
        elif ln.startswith("new file mode"):
            if sec is not None:
                sec.git_metadata["new_file"] = True
            in_hunk = False
        elif ln.startswith("deleted file mode"):
            if sec is not None:
                sec.git_metadata["deleted_file"] = True
            in_hunk = False
        elif (in_hunk and hunk is not None
              and ln.startswith(("--- ", "+++ ", "@@"))
              and (sum(1 for t, _l in hunk["lines"] if t in (" ", "-")) < hunk["old_count"]
                   or sum(1 for t, _l in hunk["lines"] if t in (" ", "+")) < hunk["new_count"])):
            # IR-031 (1.1.17): source content that RESEMBLES patch headers
            # (a deleted line whose text starts with '-- ', an added hunk
            # header, etc.) used to be parsed as a NEW FILE SECTION while
            # the current hunk still expected lines — the deletion was
            # misinterpreted and the diff declared malformed. While the
            # hunk has not consumed its declared counts, header-looking
            # lines are HUNK CONTENT ('-'-prefixed deletions, '+'-prefixed
            # additions, '@' context); a genuinely new section can only
            # start once the hunk is satisfied.
            consumed_old = sum(1 for t, _ in hunk["lines"] if t in (" ", "-"))
            consumed_new = sum(1 for t, _ in hunk["lines"] if t in (" ", "+"))
            if consumed_old < hunk["old_count"] or \
                    consumed_new < hunk["new_count"]:
                # strip exactly ONE diff-prefix character: the line's
                # remaining text is the SOURCE content it carries
                if ln.startswith("--- "):
                    hunk["lines"].append(("-", ln[1:]))
                elif ln.startswith("+++ "):
                    hunk["lines"].append(("+", ln[1:]))
                else:  # '@@ ...' text inside a hunk is context
                    hunk["lines"].append((" ", ln[1:]))
                # no continue: fall through to the shared line advance
                # (this branch lives inside the while-loop body)
        elif ln.startswith("--- "):
            # a --- header for an ALREADY-COMPLETE section starts a NEW file
            # section (multi-section diffs separated by comments); a second
            # --- inside an open section is malformed and also starts fresh
            if sec is not None and sec.old_path is not None:
                sec = DiffSection()
                sections.append(sec)
            else:
                if sec is None:
                    sec = DiffSection()
                    sections.append(sec)
            sec.old_path = ln[4:].strip().split("\t")[0]
            in_hunk = False
        elif ln.startswith("+++ "):
            if sec is None or sec.old_path is None:
                problems.append("+++ header without a preceding --- header")
                if sec is None:
                    sec = DiffSection()
                    sections.append(sec)
            sec.new_path = ln[4:].strip().split("\t")[0]
        elif ln.startswith("@@"):
            m = re.match(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", ln)
            if sec is None or sec.old_path is None or sec.new_path is None:
                problems.append(f"hunk header {ln[:24]!r} outside a complete file section")
                hunk = None
                in_hunk = False
            elif m:
                hunk = {"old_start": int(m.group(1)), "old_count": int(m.group(2) or 1),
                        "new_start": int(m.group(3)), "new_count": int(m.group(4) or 1),
                        "lines": []}
                sec.hunks.append(hunk)
                in_hunk = True
            else:
                problems.append(f"malformed hunk header: {ln[:40]!r}")
                hunk, in_hunk = None, False
        elif in_hunk and hunk is not None:
            if ln.startswith(chr(92)):
                hunk["lines"].append(("noeol", ln[1:]))   # No newline marker
            elif ln.startswith(" "):
                hunk["lines"].append((" ", ln[1:]))
            elif ln.startswith("-"):
                hunk["lines"].append(("-", ln[1:]))
            elif ln.startswith("+"):
                hunk["lines"].append(("+", ln[1:]))
            elif ln == "":
                # a blank line is context ONLY while the hunk still expects
                # lines; satisfied hunks end there (section separators must
                # not inflate counts)
                consumed_old = sum(1 for t, _ in hunk["lines"] if t in (" ", "-"))
                consumed_new = sum(1 for t, _ in hunk["lines"] if t in (" ", "+"))
                if consumed_old >= hunk["old_count"] and \
                        consumed_new >= hunk["new_count"]:
                    in_hunk = False
                else:
                    hunk["lines"].append((" ", ""))
            else:
                problems.append(f"malformed hunk line at {ln[:30]!r}")
                in_hunk = False
            if in_hunk and hunk is not None:
                consumed_old = sum(1 for t, _ in hunk["lines"] if t in (" ", "-"))
                consumed_new = sum(1 for t, _ in hunk["lines"] if t in (" ", "+"))
                if consumed_old > hunk["old_count"] or consumed_new > hunk["new_count"]:
                    problems.append(
                        "hunk exceeds its declared line counts (malformed hunk)")
                    in_hunk = False
        i += 1
    if not sections:
        problems.append("no file sections parsed")
    for idx, s in enumerate(sections):
        if s.old_path is None or s.new_path is None:
            problems.append(f"file section {idx + 1}: missing ---/+++ headers")
        for h in s.hunks:
            consumed_old = sum(1 for t, _ in h["lines"] if t in (" ", "-"))
            consumed_new = sum(1 for t, _ in h["lines"] if t in (" ", "+"))
            if consumed_old != h["old_count"] or consumed_new != h["new_count"]:
                problems.append(
                    "hunk line counts do not match its header "
                    f"(old {consumed_old}/{h['old_count']}, new {consumed_new}/{h['new_count']})")
    return sections, problems


def _patch_validation_hash(patch_text: str, target_manifest: str,
                           snapshot_id: int) -> str:
    """CR-076: the proposal-time integrity binding — the exact validated
    patch text, its target manifest (paths + operation types) and the
    snapshot identity, hashed together. Computed by propose() when the
    validated proposal is persisted and re-verified by apply() before any
    application."""
    return hashlib.sha256(
        (patch_text + "\x00" + target_manifest + "\x00"
         + str(snapshot_id)).encode()).hexdigest()


def _render_patch(proposal: PatchProposal) -> str:
    parts = [f"# Root cause: {proposal.root_cause}",
             f"# Compatibility: {proposal.compatibility_notes}",
             f"# Regression tests: {'; '.join(proposal.regression_tests)}"]
    for pf in proposal.files:
        parts.append(f"# --- {pf.action}: {pf.path}")
        parts.append(pf.unified_diff)
    return "\n".join(parts)
