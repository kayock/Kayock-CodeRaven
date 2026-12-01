"""Phases 7/8 — adaptive orchestration profiles and structured patch edits."""
import pytest

from coderaven.agents.profiles import (
    PROFILES,
    agent_contribution,
    risk_based_plan,
    route_task,
)
from coderaven.audit.patch_edits import (
    EditSpecError,
    EditProposal,
    apply_edit,
    generate_unified_diff,
    match_edit,
    parse_edit_spec,
    validate_proposal_against_snapshot,
)


class TestReviewProfiles:
    def test_all_profiles_disclose_scope(self):
        for key, p in PROFILES.items():
            assert p.scope_disclosure, key
        assert "never silently reduced" in " ".join(
            PROFILES["exhaustive_audit"].scope_disclosure)

    def test_risk_plan_selects_from_signals(self, ctx, sample_repo):
        plan = risk_based_plan(ctx.db, sample_repo["snapshot_id"], [])
        assert plan["agents"]
        assert all(plan["reasons"].get(a) for a in plan["agents"])

    def test_route_task_uses_configured_models_only(self):
        models = [{"model": "big:32b", "params_b": 32},
                  {"model": "small:3b", "params_b": 3}]
        r1 = route_task("intelligent_audit", "classification", models)
        assert r1["model"] == "small:3b"
        r2 = route_task("intelligent_audit", "hard_reasoning", models)
        assert r2["model"] == "big:32b"
        r3 = route_task("intelligent_audit", "hard_reasoning", [])
        assert r3["model"] is None

    def test_agent_contribution_measured(self, ctx, sample_repo):
        import time as _t

        job_id = ctx.db.insert("jobs", {
            "repo_id": sample_repo["repo_id"], "mode": "quick_review",
            "status": "completed", "config_json": "{}",
            "created_at": _t.time()})
        ctx.db.insert("agent_runs", {
            "job_id": job_id, "agent_role": "logic_reviewer", "status": "completed",
            "calls": 3, "prompt_tokens": 100, "completion_tokens": 50,
            "started_at": _t.time(), "finished_at": _t.time() + 10})
        ctx.db.insert("findings", {
            "uid": "AI-c1", "title": "t", "severity": "high", "confidence": 0.5,
            "status": "verified_defect", "origin_type": "ai",
            "origin_agent": "logic_reviewer", "merged_count": 2,
            "job_id": job_id, "created_at": _t.time(), "updated_at": _t.time()})
        contrib = agent_contribution(ctx.db, job_id)
        entry = contrib["logic_reviewer"]
        assert entry["runs"] == 1 and entry["calls"] == 3
        assert entry["findings"] == 1 and entry["merged"] == 2
        assert entry["verified"] == 1


class TestStructuredPatchEdits:
    SPEC = {"file_path": "app/main.py",
            "original": "def divide(a, b):\n    return a / b\n",
            "replacement": "def divide(a, b):\n    if b == 0:\n        raise ValueError('b is zero')\n    return a / b\n",
            "explanation": "guard division by zero"}

    def test_parse_rejects_unsafe_paths(self):
        with pytest.raises(EditSpecError):
            parse_edit_spec({**self.SPEC, "file_path": "../../etc/passwd"})
        with pytest.raises(EditSpecError):
            parse_edit_spec({**self.SPEC, "file_path": "/abs/path.py"})
        with pytest.raises(EditSpecError):
            parse_edit_spec({**self.SPEC, "original": "x", "replacement": "x"})

    def test_ambiguous_match_rejected(self):
        proposal = parse_edit_spec({"file_path": "a.py", "original": "x = 1\n",
                                    "replacement": "x = 2\n"})
        content = "x = 1\ny = 2\nx = 1\n"
        result = match_edit(content, proposal)
        assert not result.matched and result.count == 2

    def test_missing_match_rejected_with_diagnostic(self):
        proposal = parse_edit_spec({"file_path": "a.py", "original": "z = 9\n",
                                    "replacement": "z = 10\n"})
        result = match_edit("x = 1\n", proposal)
        assert not result.matched and result.reason

    def test_apply_and_diff(self):
        proposal = parse_edit_spec(self.SPEC)
        before = "def divide(a, b):\n    return a / b\n"
        after = apply_edit(before, proposal)
        assert "raise ValueError" in after
        diff = generate_unified_diff("app/main.py", before, after)
        assert diff.startswith("---") and "+    if b == 0:" in diff

    def test_validation_binds_snapshot_identity(self, ctx, sample_repo):
        proposal = parse_edit_spec(self.SPEC)
        content = ctx.snapshots.file_content(sample_repo["snapshot_id"],
                                             "app/main.py")
        snap = ctx.snapshots.get(sample_repo["snapshot_id"])
        files = {f["path"] for f in ctx.snapshots.files(sample_repo["snapshot_id"])}
        result = validate_proposal_against_snapshot(
            proposal, files, content, snap["manifest_hash"])
        assert result["validated"] is True
        assert result["match_line"] >= 1
        assert len(result["validation_hash"]) == 64
        assert result["unified_diff"].startswith("---")

    def test_out_of_snapshot_path_rejected(self, ctx, sample_repo):
        proposal = parse_edit_spec({"file_path": "missing.py",
                                    "original": "a\n", "replacement": "b\n"})
        files = {f["path"] for f in ctx.snapshots.files(sample_repo["snapshot_id"])}
        with pytest.raises(EditSpecError):
            validate_proposal_against_snapshot(proposal, files, "a\n", "mh")
