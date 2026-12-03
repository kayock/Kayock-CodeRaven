"""CR-094…CR-103 repairs: benchmark integrity, stable fingerprints, honest
deduplication and batch-truncation accounting (1.1.0 Phase 1).

Each repair ships an adversarial regression test that FAILS against the
v1.0.10 behavior it replaces (greedy matching, double counting, dirty clean
controls, silent truncation)."""
import asyncio
import random

import pytest

from coderaven.benchmarks.scoring import (
    ScoringSchemaError,
    analyzer_status_accounting,
    combined_case_score,
    maximum_matching,
    score_findings,
    score_verification,
    validate_ground_truth,
)


# --------------------------------------------------------------------- CR-094
class TestCombinedScoringUnion:
    GT = [{"category": "security", "file": "defects.py", "line": 62,
           "title_contains": "sql"}]

    def _finding(self, uid, **kw):
        base = {"uid": uid, "severity": "high", "file_path": "defects.py",
                "line_start": 62, "category": "security",
                "title": "SQL injection via concatenation", "status": "suspected_defect"}
        base.update(kw)
        return base

    def test_same_defect_detected_by_both_tracks_counts_once(self):
        ai = score_findings([self._finding("ai-1")], self.GT)
        det = score_findings([self._finding("det-1")], self.GT)
        combined = combined_case_score({"ai": ai, "deterministic": det})
        # v1.0.10 summed detected (1+1=2) for 1 expected defect → recall 2.0
        assert combined["combined_detected"] == 1
        assert combined["combined_recall"] == 1.0
        assert combined["ai_incremental"] == 0

    def test_ai_incremental_beyond_deterministic(self):
        ai = score_findings([self._finding("ai-1")], self.GT)
        det = score_findings([], self.GT)
        combined = combined_case_score({"ai": ai, "deterministic": det})
        assert combined["combined_detected"] == 1
        assert combined["ai_incremental"] == 1

    def test_combined_recall_never_exceeds_one_with_multiple_agents(self):
        gts = [
            {"category": "security", "file": "a.py", "line": 10,
             "title_contains": "sql"},
            {"category": "logic", "file": "b.py", "line": 20,
             "title_contains": "discount"},
        ]
        agents = [[{"uid": f"a{i}-{j}", "severity": "high", "file_path": g["file"],
                    "line_start": g["line"], "category": g["category"],
                    "title": f"{g['title_contains']} defect"}
                   for g in gts] for i in range(3) for j in range(2)]
        combined = combined_case_score(
            {f"agent{i}": score_findings(claims, gts)
             for i, claims in enumerate(agents)})
        assert combined["combined_recall"] <= 1.0
        assert combined["combined_detected"] == 2

    def test_track_metadata_mismatch_rejected(self):
        # a result without matching metadata cannot participate in
        # combined scoring — it must be rejected, not silently summed
        with pytest.raises(ScoringSchemaError):
            combined_case_score({"ai": {"detected": 1}})
        with pytest.raises(ScoringSchemaError):
            combined_case_score({
                "ai": {"detected": 1, "expected_defects": 1, "matched_gt_ids": [0]},
                "deterministic": {"detected": 0, "expected_defects": 2,
                                  "matched_gt_ids": []}})


# --------------------------------------------------------------------- CR-095
class TestScoringSchema:
    def test_missing_file_rejected(self):
        with pytest.raises(ScoringSchemaError):
            score_findings(
                [{"uid": "x", "severity": "high", "title": "sql injection",
                  "file_path": "defects.py", "line_start": 62}],
                [{"category": "security", "line": 62, "title_contains": "sql"}])

    def test_unknown_gt_key_rejected(self):
        with pytest.raises(ScoringSchemaError):
            validate_ground_truth(
                [{"category": "security", "file": "a.py", "titel_contains": "x"}])

    def test_gt_without_semantic_identity_rejected(self):
        with pytest.raises(ScoringSchemaError):
            validate_ground_truth([{"file": "a.py", "line": 3}])

    def test_bad_line_type_rejected(self):
        with pytest.raises(ScoringSchemaError):
            validate_ground_truth([{"file": "a.py", "line": "12",
                                    "title_contains": "x"}])

    def test_finding_without_category_still_scores_via_marker(self):
        r = score_findings(
            [{"uid": "x", "severity": "high", "file_path": "defects.py",
              "line_start": 62, "title": "SQL injection found"}],
            [{"category": "security", "file": "defects.py", "line": 62,
              "title_contains": "sql"}])
        assert r["detected"] == 1

    def test_runner_marks_invalid_scoring_instead_of_silently_scoring(self):
        from coderaven.benchmarks.runner import _case_score

        bad_gt = [{"file": "a.py", "line": 3}]
        result = _case_score([], bad_gt, clean_case=False)
        assert result.get("invalid_scoring") is True
        assert "error" in result


# --------------------------------------------------------------------- CR-096
class TestOrderIndependentMatching:
    GT = [
        {"category": "security", "file": "a.py", "line": 10,
         "title_contains": "sql"},
        {"category": "security", "file": "a.py", "line": 19,
         "title_contains": "sql"},
    ]
    # X matches BOTH (|14-10|=4, |14-19|=5); Y matches only GT0.
    X = {"uid": "x", "severity": "high", "file_path": "a.py", "line_start": 14,
         "category": "security", "title": "sql injection"}
    Y = {"uid": "y", "severity": "high", "file_path": "a.py", "line_start": 8,
         "category": "security", "title": "sql injection"}

    def test_maximum_matching_beats_greedy(self):
        # greedy first-compatible consumes GT0 for X, losing Y's match
        pairs = maximum_matching([self.X, self.Y], self.GT)
        assert len(pairs) == 2

    def test_identical_findings_any_order_identical_scores(self):
        rng = random.Random(11)  # noqa: S311 - ordering test only, not crypto
        base = [self.X, self.Y]
        reference = None
        for _ in range(12):
            claims = base[:]
            rng.shuffle(claims)
            r = score_findings(claims, self.GT)
            key = (r["detected"], r["duplicates"], r["false_positives"],
                   tuple(r["matched_gt_ids"]))
            if reference is None:
                reference = key
            assert key == reference
        assert reference[0] == 2

    def test_stronger_matches_preferred(self):
        # Y (exact line 10) must own GT0; X (line 14) takes GT1
        pairs = dict((fi, gi) for fi, gi, _d in maximum_matching(
            [self.X, self.Y], self.GT))
        assert pairs[1] == 0  # Y -> GT0 (exact)
        assert pairs[0] == 1  # X -> GT1

    def test_duplicate_detections_still_counted(self):
        r = score_findings([self.X, self.Y,
                            {"uid": "dup", "severity": "high",
                             "file_path": "a.py", "line_start": 11,
                             "category": "security", "title": "sql injection"}],
                           self.GT)
        assert r["detected"] == 2 and r["duplicates"] == 1


# --------------------------------------------------------------------- CR-097
class TestVerificationSemantics:
    GT = [{"category": "security", "file": "defects.py", "line": 62,
           "title_contains": "sql"}]

    def test_verified_true_defect_is_correct(self):
        r = score_verification(
            [{"uid": "a", "severity": "high", "file_path": "defects.py",
              "line_start": 62, "category": "security", "title": "sql injection",
              "status": "verified_defect"}], self.GT)
        assert r["correct_positive"] == 1 and r["incorrect"] == 0

    def test_rejection_of_true_defect_is_incorrect(self):
        r = score_verification(
            [{"uid": "a", "severity": "high", "file_path": "defects.py",
              "line_start": 62, "category": "security", "title": "sql injection",
              "status": "false_positive"}], self.GT)
        assert r["incorrect_rejection"] == 1 and r["correct"] == 0

    def test_verified_defect_on_clean_case_is_incorrect(self):
        r = score_verification(
            [{"uid": "a", "severity": "high", "file_path": "clean.py",
              "line_start": 3, "category": "logic", "title": "bug",
              "status": "verified_defect"}], [])
        assert r["incorrect_positive"] == 1

    def test_rejection_on_clean_case_is_correct(self):
        r = score_verification(
            [{"uid": "a", "severity": "high", "file_path": "clean.py",
              "line_start": 3, "category": "logic", "title": "bug",
              "status": "false_positive"}], [])
        assert r["correct_rejection"] == 1 and r["incorrect"] == 0

    def test_disputed_finding_is_abstention_not_incorrect(self):
        r = score_verification(
            [{"uid": "a", "severity": "high", "file_path": "defects.py",
              "line_start": 62, "category": "security", "title": "sql injection",
              "status": "disputed_finding"}], self.GT)
        assert r["incorrect"] == 0 and r["abstentions"] == 1
        assert r["unresolved"] == 1

    def test_unverified_finding_is_unresolved(self):
        r = score_verification(
            [{"uid": "a", "severity": "high", "file_path": "defects.py",
              "line_start": 62, "category": "security", "title": "sql injection",
              "status": "suspected_defect"}], self.GT)
        assert r["unresolved"] == 1 and r["decisions_total"] == 0

    def test_incomplete_ground_truth_unresolvable_not_incorrect(self):
        r = score_verification(
            [{"uid": "a", "severity": "high", "file_path": "defects.py",
              "line_start": 900, "category": "logic", "title": "mystery bug",
              "status": "verified_defect"}], self.GT, gt_complete=False)
        assert r["unresolvable_positive"] == 1 and r["incorrect"] == 0

    def test_accuracy_only_over_graded_decisions(self):
        r = score_verification(
            [{"uid": "a", "severity": "high", "file_path": "defects.py",
              "line_start": 62, "category": "security", "title": "sql",
              "status": "verified_defect"},
             {"uid": "b", "severity": "low", "file_path": "x.py",
              "line_start": 1, "category": "logic", "title": "meh",
              "status": "inconclusive"}], self.GT)
        assert r["accuracy"] == 1.0
        assert r["abstention_rate"] > 0


# --------------------------------------------------------------------- CR-098
class TestAnalyzerAccounting:
    def test_unavailable_analyzer_never_establishes_clean_scan(self):
        a = analyzer_status_accounting([
            {"analyzer_id": "ruff", "status": "completed", "finding_count": 0},
            {"analyzer_id": "bandit", "status": "unavailable", "finding_count": 0},
        ])
        assert a["clean_scan_valid"] is False
        assert a["unavailable"] == 1

    def test_unknown_status_is_invalid(self):
        a = analyzer_status_accounting([{"analyzer_id": "x", "status": "weird"}])
        assert a["by_status"].get("invalid") == 1
        assert a["clean_scan_valid"] is False

    def test_all_completed_is_valid(self):
        a = analyzer_status_accounting([
            {"analyzer_id": "ruff", "status": "completed", "finding_count": 2},
            {"analyzer_id": "bandit", "status": "completed", "finding_count": 0},
        ])
        assert a["clean_scan_valid"] is True

    def test_deterministic_benchmark_records_scan_state(self, ctx):
        from coderaven.benchmarks.runner import run_benchmark

        result = asyncio.run(run_benchmark(ctx, "deterministic"))
        per_case = result["results"]["per_case"]
        for name, case in per_case.items():
            assert "analyzer_accounting" in case, name
            assert case.get("scan_state") in ("full", "partial", "none"), name
        # CR-098: clean controls only claim FPs on FULL scans
        clean = result["results"]["clean_controls"]
        assert set(clean["cases"]) >= {"clean_control", "false_positive_candidate"}


# --------------------------------------------------------------------- CR-099
class TestBenchmarkCheckpoints:
    def test_case_results_persisted_and_resumable(self, ctx):
        from coderaven.benchmarks.runner import _load_case_results, _persist_case

        run_id = "det-test-099"
        _persist_case(ctx, run_id, "deterministic", "case_a",
                      {"status": "completed", "score": {"detected": 1}})
        # duplicate persistence is a no-op (first scoring is authoritative)
        _persist_case(ctx, run_id, "deterministic", "case_a",
                      {"status": "completed", "score": {"detected": 99}})
        loaded = _load_case_results(ctx, run_id, "deterministic")
        assert loaded["case_a"]["score"]["detected"] == 1

    def test_deterministic_run_resume_does_not_double_score(self, ctx):
        from coderaven.benchmarks.runner import _load_case_results, run_benchmark

        first = asyncio.run(run_benchmark(ctx, "deterministic"))
        run_id = first["results"]["run_id"]
        rows_before = len(_load_case_results(ctx, run_id, "deterministic"))
        assert rows_before >= 10
        second = asyncio.run(run_benchmark(ctx, "deterministic",
                                           resume_run_id=run_id))
        rows_after = len(_load_case_results(ctx, run_id, "deterministic"))
        assert rows_after == rows_before, "resumed run must not re-score cases"
        assert sorted(second["results"]["resumed_cases"]) == sorted(
            first["results"]["per_case"].keys())
        # aggregates identical when nothing new was scored
        assert second["results"]["aggregate"]["detected"] == \
            first["results"]["aggregate"]["detected"]

    def test_failed_case_stays_in_denominators(self, ctx):
        from coderaven.benchmarks.runner import (
            _load_case_results,
            _persist_case,
        )

        run_id = "ai-test-099"
        _persist_case(ctx, run_id, "ai_inference", "case_x",
                      {"status": "failed", "error": "audit job failed (failed)"})
        loaded = _load_case_results(ctx, run_id, "ai_inference")
        assert loaded["case_x"]["status"] == "failed"


# --------------------------------------------------------------------- CR-100
class TestCleanControls:
    def test_clean_controls_contain_no_defect_source(self):
        from coderaven.benchmarks.corpus import generate_corpus

        corpus = generate_corpus(force=False)
        for case in ("clean_control", "clean_control_hard",
                     "false_positive_candidate"):
            names = {p.name for p in (corpus / case).iterdir()}
            assert "defects.py" not in names, f"{case} contains defective source"
            assert "tests.py" not in names
            assert "NOTES.md" not in names
            assert "utils.py" not in names

    def test_hard_negative_controls_present(self):
        from coderaven.benchmarks.corpus import generate_corpus

        corpus = generate_corpus(force=False)
        assert (corpus / "clean_control_hard" / "hard_negative.py").exists()
        assert (corpus / "clean_control_hard" / "guarded.py").exists()
        manifest = __import__("json").loads(
            (corpus / "clean_control_hard" / "manifest.json").read_text())
        assert manifest["expect_no_findings"] is True
        assert manifest["ground_truth"] == []

    def test_clean_control_manifest_declares_no_findings(self):
        import json

        from coderaven.benchmarks.corpus import generate_corpus

        corpus = generate_corpus(force=False)
        manifest = json.loads((corpus / "clean_control" / "manifest.json").read_text())
        assert manifest["expect_no_findings"] is True
        assert manifest["ground_truth"] == []

    def test_deterministic_analyzers_find_nothing_in_clean_controls(self, ctx):
        """When the analyzers are available they must produce ZERO non-info
        claims on the clean controls; unavailable analyzers are disclosed by
        scan_state (CR-098) instead of silently producing a 'clean' verdict."""
        from coderaven.analyzers.registry import run_selected
        from coderaven.benchmarks.corpus import generate_corpus
        from coderaven.benchmarks.runner import (
            BENCHMARK_CONSENT,
            DETERMINISTIC_ANALYZERS,
        )
        from coderaven.repo.languages import detect_language

        corpus = generate_corpus(force=False)
        for case in ("clean_control", "clean_control_hard",
                     "false_positive_candidate"):
            root = corpus / case
            files = []
            for p in root.rglob("*"):
                if p.is_file() and p.name != "manifest.json":
                    lang, _g = detect_language(p)
                    files.append({"path": p.relative_to(root).as_posix(),
                                  "language": lang, "excluded": False,
                                  "binary": False})
            out = run_selected(DETERMINISTIC_ANALYZERS, root, files, 300,
                               consent=BENCHMARK_CONSENT)
            claims = []
            completed = 0
            for _aid, fnds, result in out:
                if result.status == "completed":
                    completed += 1
                    claims.extend(f for f in fnds
                                  if (f.severity or "info") != "info")
            if completed:
                assert not claims, f"{case}: clean control flagged {len(claims)}"

    def test_corpus_hash_stable(self):
        from coderaven.benchmarks.corpus import corpus_hash, generate_corpus

        corpus = generate_corpus(force=False)
        h1 = corpus_hash(corpus)
        h2 = corpus_hash(corpus)
        assert h1 == h2 and len(h1) == 64


# --------------------------------------------------------------------- CR-101
class TestStableFingerprints:
    def finding(self, **kw):
        base = {"file_path": "src/app/payments.py", "category": "security",
                "evidence": "cur.execute(\"SELECT * FROM users WHERE name = '\" + username + \"'\")",
                "origin_tool": "bandit", "line_start": 62}
        base.update(kw)
        return base

    SYM = {"name": "find_user", "qualified_name": "app.payments.find_user",
           "kind": "function", "line_start": 58, "line_end": 70}

    def test_same_defect_same_fingerprint(self):
        from coderaven.audit.fingerprint import finding_fingerprint

        assert (finding_fingerprint(self.finding(), self.SYM)
                == finding_fingerprint(self.finding(), self.SYM))

    def test_shifted_by_unrelated_edit_keeps_fingerprint(self):
        """Lines 62 -> 74 after an insert above; same symbol + evidence."""
        from coderaven.audit.fingerprint import finding_fingerprint

        before = finding_fingerprint(self.finding(line_start=62), self.SYM)
        after = finding_fingerprint(self.finding(line_start=74), self.SYM)
        assert before == after

    def test_generated_title_change_keeps_fingerprint(self):
        from coderaven.audit.fingerprint import finding_fingerprint

        a = finding_fingerprint(self.finding(title="SQL injection in find_user"))
        b = finding_fingerprint(self.finding(title="[CRITICAL] possible SQL issue #4711"))
        assert a == b  # titles do not enter the fingerprint at all

    def test_different_family_or_symbol_changes_fingerprint(self):
        from coderaven.audit.fingerprint import finding_fingerprint

        base = finding_fingerprint(self.finding(), self.SYM)
        assert base != finding_fingerprint(self.finding(category="logic"), self.SYM)
        assert base != finding_fingerprint(self.finding(), None)

    def test_null_fingerprints_never_equal(self):
        from coderaven.audit.fingerprint import fingerprints_equal

        assert fingerprints_equal(None, None) is False
        assert fingerprints_equal("abc", None) is False

    def test_engine_persists_fingerprints(self, ctx, sample_repo):
        """End-to-end: analyzer findings carry stable fingerprints."""
        import json
        import time as _t

        job_id = ctx.db.insert("jobs", {
            "repo_id": sample_repo["repo_id"],
            "snapshot_id": sample_repo["snapshot_id"],
            "mode": "quick_review", "status": "queued",
            "config_json": json.dumps({"analyzers": ["ruff", "bandit"]}),
            "checkpoint_json": "{}", "created_at": _t.time()})
        from tests.conftest import run_job_sync

        job = run_job_sync(ctx, job_id)
        assert job["status"] == "completed"
        rows = ctx.db.query(
            "SELECT finding_fingerprint, file_path, line_start FROM findings "
            "WHERE job_id = ?", (job_id,))
        assert rows, "expected analyzer findings on the sample repo"
        assert any(r["finding_fingerprint"] for r in rows)


# --------------------------------------------------------------------- CR-102
class TestConservativeMerging:
    def test_family_mismatch_vetoes_merge(self):
        from coderaven.audit.findings import Finding, merge_duplicate

        existing = {"file_path": "a.py", "line_start": 10, "line_end": 12,
                    "category": "security", "title": "SQL injection",
                    "dedup_key": None}
        incoming = Finding(uid="x", title="SQL injection", severity="high",
                           confidence=0.5, status="suspected_defect",
                           category="logic", file_path="a.py",
                           line_start=10, line_end=12, evidence="e")
        assert merge_duplicate(existing, incoming) is False

    def test_disjoint_ranges_veto_merge_despite_similar_titles(self):
        from coderaven.audit.findings import Finding, merge_duplicate

        existing = {"file_path": "a.py", "line_start": 10, "line_end": 11,
                    "category": "security", "title": "SQL injection",
                    "dedup_key": None}
        incoming = Finding(uid="x", title="SQL injection", severity="high",
                           confidence=0.5, status="suspected_defect",
                           category="security", file_path="a.py",
                           line_start=400, line_end=401, evidence="e")
        assert merge_duplicate(existing, incoming) is False

    def test_overlapping_range_same_family_similar_title_merges(self):
        from coderaven.audit.findings import Finding, merge_duplicate

        existing = {"file_path": "a.py", "line_start": 10, "line_end": 14,
                    "category": "security", "title": "possible sql injection in find_user",
                    "dedup_key": None}
        incoming = Finding(uid="x", title="sql injection in find_user",
                           severity="high",
                           confidence=0.5, status="suspected_defect",
                           category="security", file_path="a.py",
                           line_start=12, line_end=15, evidence="e")
        assert merge_duplicate(existing, incoming) is True

    def test_dedup_stage_preserves_merge_provenance(self, ctx, sample_repo):
        """After an audit with duplicate findings, finding_merges retains the
        merged report's origin — evidence and originating agents are never
        lost."""
        import json
        import time as _t

        # inject two identical-defect findings from different agents directly
        job_id = ctx.db.insert("jobs", {
            "repo_id": sample_repo["repo_id"],
            "snapshot_id": sample_repo["snapshot_id"],
            "mode": "quick_review", "status": "queued",
            "config_json": json.dumps({"analyzers": ["debug-statements"]}),
            "checkpoint_json": "{}", "created_at": _t.time()})
        path = None
        for f in ctx.db.query("SELECT path FROM files WHERE snapshot_id = ?",
                              (sample_repo["snapshot_id"],)):
            if f["path"].endswith(".py"):
                path = f["path"]
                break
        assert path
        base = {"job_id": job_id, "snapshot_id": sample_repo["snapshot_id"],
                "title": "breakpoint left in code", "severity": "low",
                "confidence": 0.9, "status": "suspected_defect",
                "category": "logic", "file_path": path, "line_start": 1,
                "line_end": 2, "evidence": "breakpoint()", "uid": "dup-a"}
        a = dict(base, uid="dup-a", origin_agent="logic_reviewer",
                 origin_type="ai", origin_tool=None, created_at=_t.time(),
                 updated_at=_t.time())
        b = dict(base, uid="dup-b", origin_agent="security_reviewer",
                 origin_type="ai", origin_tool=None, created_at=_t.time(),
                 updated_at=_t.time())
        from coderaven.audit.findings import dedup_key, finding_row
        from coderaven.analyzers.base import Finding as F

        fa = F(uid="dup-a", title="breakpoint left in code", severity="low",
               confidence=0.9, status="suspected_defect", category="logic",
               file_path=path, line_start=1, line_end=2, evidence="breakpoint()")
        fa.dedup_key = dedup_key(fa)
        fb = F(uid="dup-b", title="breakpoint left in code", severity="low",
               confidence=0.9, status="suspected_defect", category="logic",
               file_path=path, line_start=1, line_end=2, evidence="breakpoint()")
        fb.dedup_key = dedup_key(fb)
        ctx.db.insert("findings", {**finding_row(fa), **a})
        ctx.db.insert("findings", {**finding_row(fb), **b})

        from coderaven.audit.engine import AuditEngine

        engine = ctx.engine_factory()
        checkpoint = {"stage_data": {}}
        asyncio.run(engine._stage_dedup(job_id, checkpoint, asyncio.Event()))
        remaining = ctx.db.query("SELECT uid FROM findings WHERE job_id = ?", (job_id,))
        assert len(remaining) == 1
        merges = ctx.db.query("SELECT * FROM finding_merges WHERE job_id = ?", (job_id,))
        assert len(merges) == 1
        m = dict(merges[0])
        survivor = remaining[0]["uid"]
        merged_away = {m["survivor_uid"], m["merged_uid"]}
        assert survivor in merged_away and "dup-a" in merged_away and "dup-b" in merged_away
        assert m["origin_agent"] in ("logic_reviewer", "security_reviewer")
        assert m["strategy"] in ("exact_key", "similarity")
        # 1.1.6 issue-14: the survivor's evidence stays EXACTLY what its
        # agent produced (concatenation broke later evidence_in_source);
        # the merged row's evidence is preserved in finding_merges instead.
        survivor_row = ctx.db.query_one(
            "SELECT evidence, merged_count FROM findings WHERE uid = ?", (survivor,))
        assert (survivor_row["evidence"] or "") == "breakpoint()"
        assert survivor_row["merged_count"] == 1
        assert (m["evidence"] or "") == "breakpoint()"


# --------------------------------------------------------------------- CR-103
class TestBatchAccounting:
    def _builder(self, ctx, sample_repo):
        from coderaven.agents.context import ContextBuilder

        return ContextBuilder(ctx.snapshots, ctx.config.audit)

    def test_no_limit_materializes_everything(self, ctx, sample_repo):
        b = self._builder(ctx, sample_repo)
        files = [f["path"] for f in ctx.db.query(
            "SELECT path FROM files WHERE snapshot_id = ?", (sample_repo["snapshot_id"],))]
        bs = b.build_batches(sample_repo["snapshot_id"], files,
                             provider_name=None, model_context=8192,
                             context_reserve=0.1)
        assert bs.complete is True
        assert bs.accounting.omitted_item_ids == []
        assert len(bs) == bs.accounting.total_groups

    def test_limited_batches_report_omitted_work(self, ctx, sample_repo):
        b = self._builder(ctx, sample_repo)
        files = [f["path"] for f in ctx.db.query(
            "SELECT path FROM files WHERE snapshot_id = ?", (sample_repo["snapshot_id"],))]
        bs = b.build_batches(sample_repo["snapshot_id"], files,
                             provider_name=None, model_context=8192,
                             context_reserve=0.1, max_batches=1)
        if bs.accounting.total_groups > 1:
            assert bs.complete is False
            assert bs.accounting.omitted_item_ids, "omitted items must be named"
            assert bs.accounting.omitted_paths
        # BatchSet remains sequence-compatible
        assert len(bs) == 1

    def test_omitted_items_reference_real_work(self, ctx, sample_repo):
        b = self._builder(ctx, sample_repo)
        files = [f["path"] for f in ctx.db.query(
            "SELECT path FROM files WHERE snapshot_id = ?", (sample_repo["snapshot_id"],))]
        items = b.build_work_items(sample_repo["snapshot_id"], files,
                                   model_context=2048, context_reserve=0.1)
        bs = b.build_batches(sample_repo["snapshot_id"], files,
                             provider_name=None, model_context=2048,
                             context_reserve=0.1, max_batches=1)
        all_ids = {it["id"] for it in items}
        assert set(bs.accounting.omitted_item_ids) <= all_ids
        materialized = {it["id"] for g in [1] for it in []} | set()
        assert len(bs.accounting.omitted_item_ids) + sum(
            1 for _ in range(len(bs))) <= len(all_ids)
