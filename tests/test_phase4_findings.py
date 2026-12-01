"""Phase 4 — finding precision and intelligent noise reduction (1.1.0).

Covers: category-appropriate evidence requirements, staged pre-verification
filtering with auditable decisions and honest budget deferral, presentation
tiers without invented confidence scores, and provenance inspection via the
findings API."""
import json

import pytest

from coderaven.audit.filtering import (
    FindingFilterPipeline,
    evidence_requirement,
)
from coderaven.audit.presentation import present_tier


def _finding(**kw):
    base = {"id": 1, "uid": "AI-abc123", "title": "Possible SQL injection",
            "severity": "high", "status": "suspected_defect",
            "category": "security", "file_path": "app/db.py",
            "line_start": 10, "line_end": 12,
            "evidence": "cur.execute(\"SELECT ... \" + name)",
            "explanation": "user input concatenated into SQL",
            "origin_type": "ai", "merged_count": 0}
    base.update(kw)
    return base


class TestEvidenceRequirements:
    def test_logic_defect_needs_no_security_fields(self):
        f = _finding(category="logic", evidence="x - y instead of x + y",
                     explanation=None, impact=None)
        assert evidence_requirement(f) == []

    def test_security_claim_lacking_context_flagged(self):
        f = _finding(evidence=None, explanation="looks wrong", impact=None)
        problems = evidence_requirement(f)
        assert any("substantive context" in p for p in problems)

    def test_missing_location_flagged(self):
        f = _finding(file_path=None)
        assert any("location" in p for p in evidence_requirement(f))

    def test_silent_claim_flagged(self):
        f = _finding(evidence=None, explanation=None)
        assert any("neither evidence nor explanation" in p
                   for p in evidence_requirement(f))


class TestFilterPipeline:
    def _snapshot(self, tmp_path, lines=30):
        (tmp_path / "app").mkdir(parents=True, exist_ok=True)
        (tmp_path / "app" / "db.py").write_text("x = 1\n" * lines)
        return {"app/db.py"}, tmp_path

    def test_invalid_location_excluded_and_auditable(self, tmp_path):
        files, root = self._snapshot(tmp_path, lines=1)
        pipeline = FindingFilterPipeline(files, root)
        result = pipeline.run([_finding(file_path="nope/missing.py")])
        assert result.survivors == []
        decisions = [d for d in result.decisions if not d.passed]
        assert decisions and decisions[0].stage == "location"
        assert decisions[0].reason

    def test_line_beyond_file_excluded(self, tmp_path):
        files, root = self._snapshot(tmp_path, lines=1)
        pipeline = FindingFilterPipeline(files, root)
        result = pipeline.run([_finding(line_start=9999)])
        assert result.survivors == []
        assert result.decisions and not result.decisions[-1].passed

    def test_valid_finding_survives_all_stages(self, tmp_path):
        files, root = self._snapshot(tmp_path)
        pipeline = FindingFilterPipeline(files, root)
        result = pipeline.run([_finding(line_start=5)])
        assert len(result.survivors) == 1
        stages = [d.stage for d in result.decisions]
        assert stages == ["location", "evidence", "malformed", "duplicate"]

    def test_duplicate_fingerprint_excluded_second_time(self, tmp_path):
        files, root = self._snapshot(tmp_path)
        pipeline = FindingFilterPipeline(files, root)
        f1 = _finding(id=1, uid="AI-1", finding_fingerprint="fp-same")
        f2 = _finding(id=2, uid="AI-2", finding_fingerprint="fp-same")
        result = pipeline.run([f1, f2])
        assert len(result.survivors) == 1
        dup = [d for d in result.decisions if d.stage == "duplicate" and not d.passed]
        assert dup and "fp-same" in dup[0].reason or "fingerprint" in dup[0].reason

    def test_budget_defers_without_erasing(self, tmp_path):
        files, root = self._snapshot(tmp_path)
        pipeline = FindingFilterPipeline(files, root, verification_budget=1)
        f1 = _finding(id=1, uid="AI-1", severity="critical")
        f2 = _finding(id=2, uid="AI-2", severity="medium")
        result = pipeline.run([f1, f2])
        assert len(result.survivors) == 1
        assert result.deferred_budget and result.deferred_budget[0]["uid"] == "AI-2"
        # deferred findings are NOT in excluded_ids — they stay in the findings table
        assert 2 not in result.excluded_ids
        deferred_decision = [d for d in result.decisions if d.stage == "priority"
                             and not d.passed]
        assert deferred_decision and "retained" in deferred_decision[0].reason

    def test_higher_severity_verified_first(self, tmp_path):
        files, root = self._snapshot(tmp_path)
        pipeline = FindingFilterPipeline(files, root, verification_budget=1)
        low = _finding(id=1, uid="AI-low", severity="low", evidence="e")
        crit = _finding(id=2, uid="AI-crit", severity="critical", evidence="e")
        result = pipeline.run([low, crit])
        assert result.survivors[0]["uid"] == "AI-crit"


class TestPresentationTiers:
    def test_verified_defect_is_blocking(self):
        pres = present_tier(_finding(status="verified_defect"))
        assert pres.tier == "verified_blocking"

    def test_evidence_backed_suspected_is_review_worthy(self):
        pres = present_tier(_finding())
        assert pres.tier == "review_worthy"
        assert any("human review" in r for r in pres.reasons)

    def test_unverified_low_severity_is_suspected(self):
        pres = present_tier(_finding(severity="low"))
        assert pres.tier == "suspected"

    def test_disputed_is_inconclusive_and_visible(self):
        pres = present_tier(_finding(status="disputed_finding"))
        assert pres.tier == "inconclusive"
        assert any("visible" in r for r in pres.reasons)

    def test_lint_is_informational_not_defect(self):
        pres = present_tier(_finding(category="lint", severity="info"))
        assert pres.tier == "informational"

    def test_merged_count_reason(self):
        pres = present_tier(_finding(severity="low", merged_count=3))
        assert any("3 duplicate" in r for r in pres.reasons)

    def test_no_numeric_confidence_invented(self):
        pres = present_tier(_finding())
        assert not any(ch.isdigit() for r in pres.reasons for ch in r[:1])


class TestFindingsAPI:
    def test_list_findings_exposes_presentation_tier(self, ctx, sample_repo):
        from fastapi.testclient import TestClient

        from coderaven.main import app

        # Drive the real lifespan: earlier tests that entered the app
        # lifespan leave the global context closed on shutdown, so a
        # bare TestClient would serve from a stale connection. Entering
        # the lifespan is the actual production startup path and builds
        # a fresh context over the same env-configured database.
        with TestClient(app) as client:
            resp = client.get("/api/findings?limit=5")
        assert resp.status_code == 200
        body = resp.json()
        for f in body["findings"]:
            assert "presentation" in f
            assert f["presentation"]["tier"] in (
                "verified_blocking", "review_worthy", "suspected",
                "inconclusive", "informational", "recommendation",
                "duplicate_absorbed")

    def test_provenance_endpoint_reports_origin_and_merges(self, ctx, sample_repo):
        import time as _t

        from fastapi.testclient import TestClient

        from coderaven.main import app

        # seed one finding + a merge provenance row
        job_id = ctx.db.insert("jobs", {
            "repo_id": sample_repo["repo_id"],
            "snapshot_id": sample_repo["snapshot_id"],
            "mode": "quick_review", "status": "completed",
            "config_json": "{}", "checkpoint_json": json.dumps({
                "stage_data": {"prefilter": {"decisions": [
                    {"uid": "AI-prov1", "stage": "evidence", "passed": True,
                     "reason": "ok"}]}}}),
            "created_at": _t.time()})
        fid = ctx.db.insert("findings", {
            "uid": "AI-prov1", "title": "test finding", "severity": "high",
            "confidence": 0.5, "status": "suspected_defect", "category": "logic",
            "file_path": "app/main.py", "line_start": 4, "origin_type": "ai",
            "origin_agent": "logic_reviewer", "job_id": job_id,
            "snapshot_id": sample_repo["snapshot_id"],
            "finding_fingerprint": "fp-test", "merged_count": 1,
            "created_at": _t.time(), "updated_at": _t.time()})
        ctx.db.insert("finding_merges", {
            "job_id": job_id, "survivor_uid": "AI-prov1", "merged_uid": "AI-prov2",
            "origin_agent": "security_reviewer", "origin_tool": None,
            "origin_type": "ai", "strategy": "exact_key",
            "evidence": "same", "merged_at": _t.time()})
        with TestClient(app) as client:
            resp = client.get(f"/api/findings/{fid}/provenance")
        assert resp.status_code == 200
        body = resp.json()
        assert body["finding_fingerprint"] == "fp-test"
        assert body["origin"]["agent"] == "logic_reviewer"
        assert body["merged_count"] == 1
        assert len(body["merges"]) == 1
        assert body["merges"][0]["origin_agent"] == "security_reviewer"
        assert body["prefilter_decisions"] == [
            {"uid": "AI-prov1", "stage": "evidence", "passed": True,
             "reason": "ok"}]

    def test_tier_filter(self, ctx, sample_repo):
        from fastapi.testclient import TestClient

        from coderaven.main import app

        with TestClient(app) as client:
            resp = client.get("/api/findings?tier=informational")
        assert resp.status_code == 200
        body = resp.json()
        for f in body["findings"]:
            assert f["presentation"]["tier"] == "informational"
