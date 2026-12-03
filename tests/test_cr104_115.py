"""CR-104…CR-115 — production-integration and correctness release tests.

Integration-first: the CR-104/105/106/108 tests run REAL audits through the
production engine against a protocol-conformant Ollama-style HTTP fixture
(genuine request path: authorization, provider selection, constrained
generation, routing, retrieval context). CR-107 exercises the REAL
RepairEngine.propose() and apply() flow. No RepairEngine mocking.
"""
import asyncio
import copy
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from coderaven.ai.base import ProviderError

# ---------------------------------------------------------------------------
# Ollama-protocol fixture server (genuine HTTP; records every request)
# ---------------------------------------------------------------------------
FIXTURE_MODEL = "fixture:latest"
FIXTURE_SMALL = "fixture-small:latest"


class FixtureState:
    def __init__(self):
        self.requests = []
        self.lock = threading.Lock()
        self.reject_constrained = False
        self.unauthorized = False
        self.edit_spec = None
        self.port = None

    def record(self, payload):
        with self.lock:
            self.requests.append(payload)

    def filtered(self):
        with self.lock:
            return list(self.requests)


def _ollama_content(content, prompt_tokens=12, completion_tokens=8):
    return {"model": "x", "created_at": "", "message": {"role": "assistant",
            "content": content}, "done": True,
            "prompt_eval_count": prompt_tokens, "eval_count": completion_tokens}


def make_handler(state: FixtureState):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _json(self, obj, status=200):
            body = json.dumps(obj).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path == "/api/tags":
                self._json({"models": [{"name": FIXTURE_MODEL},
                                       {"name": FIXTURE_SMALL}]})
            else:
                self._json({"error": "not found"}, 404)

        def do_POST(self):
            length = int(self.headers.get("Content-Length", 0))
            body = json.loads(self.rfile.read(length) or b"{}")
            if self.path != "/api/chat":
                self._json({"error": "not found"}, 404)
                return
            if state.unauthorized:
                self._json({"error": "forbidden"}, 403)
                return
            constrained = isinstance(body.get("format"), dict)
            if constrained and state.reject_constrained:
                self._json({"error": "response_format unsupported"}, 400)
                return
            prompts = [m.get("content", "") for m in body.get("messages", [])]
            joined = "\n".join(prompts)
            system = next((m.get("content", "") for m in body.get("messages", [])
                           if m.get("role") == "system"), "")
            record = {"model": body.get("model"),
                      "constrained": constrained,
                      "format_keys": sorted(body["format"].keys())
                      if constrained else None,
                      "system_excerpt": system[:80],
                      "prompt_excerpt": joined}
            state.record(record)
            if "capability probe" in system:
                content = json.dumps({"ok": True})
            elif "edit specification" in joined:
                content = json.dumps(state.edit_spec)
            elif "Examination acknowledgement task" in joined:
                paths = [ln.strip() for ln in joined.splitlines()
                         if ln and not ln.startswith(("Examination", "Report",
                                                      "with notes", "You were"))
                         and "/" in ln or "." in ln]
                target = self._first_path(joined)
                content = json.dumps({"examined": [
                    {"path": target, "fully_examined": True,
                     "notes": "fixture ack"}] if target else []})
            else:
                target = self._first_path(joined)
                f1 = {
                    "title": "Fixture: unsafe string-built SQL",
                    "severity": "high", "confidence": 0.8,
                    "category": "security", "file_path": target,
                    "line_start": 3, "line_end": 3,
                    "evidence": "cur.execute(\"SELECT * FROM users WHERE name = '\" + username + \"'\")",
                    "explanation": "fixture-observed concatenation"}
                findings = [f1] if target else []
                if getattr(state, "dup_mode", False) and target:
                    # CR-117 dedup experiment: same family + overlapping
                    # range + similar title, DIFFERENT evidence (distinct
                    # dedup key) - only the layered algorithm merges this.
                    f2 = dict(f1)
                    f2["title"] = "Fixture: unsafe string-built SQL query"
                    f2["evidence"] = "second observation of the same call"
                    f2["line_start"] = 3
                    f2["line_end"] = 4
                    findings = findings + [f2]
                content = json.dumps({
                    "findings": findings
                    if target else [],
                    "examined": [{"path": target, "fully_examined": True}]
                    if target else [],
                    "summary": "fixture analysis", "limitations": []})
            self._json(_ollama_content(content))

        @staticmethod
        def _first_path(prompt: str):
            for ln in prompt.splitlines():
                if ln.startswith("path: "):
                    return ln[len("path: "):].strip().split(" ")[0]
            return None

    return Handler


@pytest.fixture(scope="module")
def fixture_server():
    state = FixtureState()
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(state))
    state.port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    yield state
    server.shutdown()


@pytest.fixture(scope="module")
def harness(ctx, fixture_server):
    """Swap the session context's manager for one bound to the fixture
    provider (real ProviderManager, real HTTP, real authorization)."""
    from coderaven.ai.manager import ProviderManager
    from coderaven.config import AIProviderConfig

    old_manager = ctx.manager
    old_config = ctx.config
    cfg = copy.deepcopy(ctx.config)
    # 1.1.12: pin the provider set — upstream suite leaks must not decide
    # the default provider for this module's audits
    cfg.providers = [AIProviderConfig(
        name="fixture", type="ollama", enabled=True,
        base_url=f"http://127.0.0.1:{fixture_server.port}",
        default_model=FIXTURE_MODEL, context_length=32768,
        classification_model=FIXTURE_SMALL)]
    ctx.config = cfg
    ctx.manager = ProviderManager(cfg, ctx.db, ctx.events)
    old_repair_manager = ctx.repair.manager
    ctx.repair.manager = ctx.manager   # CR-107: repair uses the authorized manager
    yield {"ctx": ctx, "state": fixture_server}
    # CR-189 (order hygiene): finalize non-terminal jobs this module's
    # tests leave behind. run_job_sync starts the shared job manager whose
    # CR-144 recovery dispatches EVERY queued row — a stale queued job
    # from an earlier test then runs its audit DURING a later test's
    # capture window and its requests are attributed to that test's arm
    # (reproduced: the disabled constrained arm captured the enabled
    # arm's schema-bearing requests under shuffled order).
    try:
        ctx.db.execute("UPDATE jobs SET status='failed', "
                       "error='test isolation: finalized residue' "
                       "WHERE status IN ('queued', 'running', 'paused', "
                       "'cancelling')")
    except Exception:
        pass
    ctx.repair.manager = old_repair_manager
    ctx.manager = old_manager
    ctx.config = old_config


def _make_audit(harness, tmp_repo, *, response_mode="compact",
                agents=None, review_profile=None, retrieval=False,
                classification_model=None, extra_cfg=None):
    from coderaven.repo import ingest

    ctx = harness["ctx"]
    local = ingest.ingest_local(str(tmp_repo), Path(ctx.config.repos_dir),
                                f"cr111x-{time.time_ns()}")
    import time as _t

    rid = ctx.db.insert("repositories", {
        "name": f"cr111x-{time.time_ns()}", "source_type": "local",
        "local_path": str(local), "created_at": _t.time(),
        "updated_at": _t.time()})
    snap_id = ctx.snapshots.create(rid, label="cr111x")
    cfg = {"provider": "fixture", "model": FIXTURE_MODEL,
           "analyzers": [], "max_files": 50,
           "response_mode": response_mode}
    if agents:
        cfg["agents"] = agents
    if review_profile:
        cfg["review_profile"] = review_profile
    if retrieval:
        cfg["retrieval_context"] = True
    if extra_cfg:
        cfg.update(extra_cfg)
    job_id = ctx.db.insert("jobs", {
        "repo_id": rid, "snapshot_id": snap_id, "mode": "quick_review",
        "status": "queued", "config_json": json.dumps(cfg),
        "checkpoint_json": "{}", "created_at": _t.time()})
    from tests.conftest import run_job_sync

    job = run_job_sync(ctx, job_id)
    return job_id, snap_id, dict(ctx.db.query_one(
        "SELECT checkpoint_json FROM jobs WHERE id = ?", (job_id,)),
        )["checkpoint_json"] and json.loads(ctx.db.query_one(
            "SELECT checkpoint_json FROM jobs WHERE id = ?",
            (job_id,))["checkpoint_json"])


CROSS_REPO_FILES = {
    "db.py": ("import sqlite3\n\n\n"
              "def find_user(conn, username):\n"
              "    cur = conn.cursor()\n"
              "    cur.execute(\"SELECT * FROM users WHERE name = '\" + username + \"'\")\n"
              "    return cur.fetchone()\n"),
    "api.py": ("import db\n\n\n"
              "def handle(conn, username):\n"
              "    # handler passes raw input to the lookup\n"
              "    return db.find_user(conn, username)\n"),
    "guard.py": ("import re\n\n\ndef valid_username(username):\n"
                 "    return bool(re.fullmatch(r\"[a-z0-9_]{1,32}\", username))\n"),
}


@pytest.fixture()
def cross_repo(tmp_path):
    (tmp_path / "app").mkdir(parents=True)
    for name, content in CROSS_REPO_FILES.items():
        (tmp_path / "app" / name).write_text(content)
    return tmp_path / "app"


# ------------------------------------------------------------------- CR-104
class TestCR104CapabilityAuthorization:
    def test_probe_without_job_identity_refused_under_job_scope(self, ctx,
                                                                fixture_server):
        """Reproduces the inspector's finding: a probe inside job-scoped
        authorization WITHOUT the job identity is refused as
        unauthorized — never silently 'unsupported'."""
        from coderaven.ai.capabilities import REGISTRY
        from coderaven.ai.manager import ProviderManager
        from coderaven.config import AIProviderConfig
        import copy as _copy

        cfg = _copy.deepcopy(ctx.config)
        cfg.providers.append(AIProviderConfig(
            name="fixture-authz", type="ollama", enabled=True,
            base_url=f"http://127.0.0.1:{fixture_server.port}",
            default_model=FIXTURE_MODEL))
        mgr = ProviderManager(cfg, ctx.db, ctx.events)
        with mgr.inference_context(job_key="job:999", scope="probe-test"):
            cap = asyncio.run(REGISTRY.probe(mgr, "fixture-authz",
                                             FIXTURE_MODEL, job_key=None))
            assert cap.state == "unauthorized", cap
            assert "identity binding missing" in (cap.probe_error or "")
            assert REGISTRY.get_cached(mgr, "fixture-authz", FIXTURE_MODEL) is None, \
                "authorization failures are never cached as capability facts"
            cap2 = asyncio.run(REGISTRY.probe(mgr, "fixture-authz",
                                              FIXTURE_MODEL,
                                              job_key="job:999"))
            assert cap2.state == "supported"

    def test_capability_probe_and_constrained_generation_in_real_audit(
            self, harness, cross_repo):
        """MANDATORY integration: a genuine audit against the protocol
        fixture; probing passes authorization; constrained generation is
        selected; the schema is transmitted in the actual provider request."""
        harness["state"].requests.clear()
        # 1.1.13: the capability REGISTRY caches probes per identity across
        # the session (production behavior — probe once per provider+model).
        # A shuffled-order sibling test that probed the same fixture model
        # left a warm cache, so this audit legitimately skipped the wire
        # probe and the recorded-HTTP assertion saw an empty list. The
        # fresh-probe path is what this test exercises: invalidate the
        # identity first (the cached-capability assertion below still
        # proves the registry binding after the run).
        from coderaven.ai.capabilities import REGISTRY as _REG

        _REG.invalidate("fixture", FIXTURE_MODEL)
        job_id, snap_id, checkpoint = _make_audit(harness, cross_repo,
                                                  response_mode="batch")
        reqs = [r for r in harness["state"].filtered() if r["constrained"]]
        assert reqs, "no constrained request reached the provider"
        probes = [r for r in reqs if r["system_excerpt"].startswith("capability probe")]
        assert probes, "capability probe never reached the provider"
        schema_reqs = [r for r in reqs if "batch_report" in str(r["format_keys"])
                       + str(r["prompt_excerpt"]) or
                       "properties" in str(r["format_keys"])]
        assert schema_reqs, "no schema-bearing analysis request reached the provider"
        # supported + cached against identity
        from coderaven.ai.capabilities import REGISTRY

        assert REGISTRY.get_cached(harness["ctx"].manager, "fixture", FIXTURE_MODEL) is not None

    def test_unsupported_capability_falls_back_honestly(self, harness,
                                                        cross_repo):
        harness["state"].reject_constrained = True
        try:
            from coderaven.ai.capabilities import REGISTRY

            REGISTRY.invalidate()
            job_id, snap_id, checkpoint = _make_audit(harness, cross_repo,
                                                      response_mode="batch")
            cap = REGISTRY.get_cached(harness["ctx"].manager, "fixture", FIXTURE_MODEL)
            assert cap is not None and cap.state == "unsupported"
        finally:
            harness["state"].reject_constrained = False
            from coderaven.ai.capabilities import REGISTRY

            REGISTRY.invalidate()

    def test_config_change_invalidates_cache(self, harness, cross_repo):
        """1.1.12: this test mutates the SHARED harness provider config —
        the mutation MUST be restored, or every later audit in the module
        inherits a 4096-token context (item_budget collapses to the 800
        floor and the AI stage honestly reports the workload infeasible —
        the 1.1.11 quartet's order-dependence)."""
        from coderaven.ai.capabilities import REGISTRY

        REGISTRY.invalidate()
        job_id, snap_id, _ = _make_audit(harness, cross_repo,
                                         response_mode="batch")
        assert REGISTRY.get_cached(harness["ctx"].manager, "fixture", FIXTURE_MODEL) is not None
        # mutate the provider config that affects constrained output
        original_ctx_len = {}
        try:
            for p in harness["ctx"].manager.config.providers:
                if p.name == "fixture":
                    original_ctx_len[id(p)] = p.context_length
                    p.context_length = 4096
            assert REGISTRY.get_cached(harness["ctx"].manager, "fixture", FIXTURE_MODEL) is None, \
                "capability cache must be invalidated by configuration change"
        finally:
            for p in harness["ctx"].manager.config.providers:
                if id(p) in original_ctx_len:
                    p.context_length = original_ctx_len[id(p)]
            REGISTRY.invalidate()


# ------------------------------------------------------------------- CR-105
class TestCR105CompactSchemasProduction:
    def test_compact_audit_end_to_end(self, harness, cross_repo):
        """MANDATORY integration: compact schemas reach the provider through
        the real engine; findings persist; coverage reflects acknowledgements."""
        ctx = harness["ctx"]
        harness["state"].requests.clear()
        job_id, snap_id, checkpoint = _make_audit(harness, cross_repo,
                                                  response_mode="compact")
        assert job_id
        # the provider saw the narrow compact contract and the ack task
        reqs = harness["state"].filtered()
        if not reqs:
            import json as _j
            _row = ctx.db.query_one(
                "SELECT status, error, checkpoint_json FROM jobs ORDER BY id "
                "DESC LIMIT 1")
            _mgr = harness["ctx"].manager
            print("DEBUG compact-audit: ZERO provider requests; last job:",
                  _row["status"] if _row else None,
                  str(_row["error"])[:200] if _row else None)
            print("DEBUG manager providers:", list(_mgr._providers))
            print("DEBUG default provider:", _mgr.default_provider_name())
            print("DEBUG cfg providers:", [pc.name for pc in
                                           _mgr.config.providers])
            _ck = _j.loads(_row["checkpoint_json"]) if _row else {}
            print("DEBUG completed_stages:", _ck.get("completed_stages"))
            print("DEBUG ai stage:", str((_ck.get("stage_data") or {})
                                         .get("ai_analysis"))[:400])
        acks = [r for r in reqs
                if "Examination acknowledgement task" in r["prompt_excerpt"]]
        assert acks, "compact examination-ack request never reached the provider"
        # routed to the configured classification model (CR-106 integration)
        assert all(r["model"] == FIXTURE_SMALL for r in acks), \
            "acknowledgement request was not routed to the classification model"
        # findings persisted (fixture finding is delivered-path valid)
        rows = ctx.db.query("SELECT * FROM findings WHERE job_id = ?", (job_id,))
        titles = [r["title"] for r in rows]
        assert any("Fixture" in t for t in titles), titles
        # coverage reflects actual acknowledgements (role_states / coverage row)
        cov = ctx.db.query("SELECT * FROM coverage WHERE job_id = ?", (job_id,))
        assert any((c["role_states_json"] or c["agents_json"])
                   for c in cov), "no coverage acknowledgement recorded"
        # reliability events recorded (schema selection + outcome)
        ev = ctx.db.query(
            "SELECT * FROM structured_events WHERE job_id = ?", (job_id,))
        assert ev, "structured-output reliability not recorded"

    def test_batch_mode_preserved(self, harness, cross_repo):
        harness["state"].requests.clear()
        job_id, snap_id, _ = _make_audit(harness, cross_repo,
                                         response_mode="batch")
        reqs = harness["state"].filtered()
        assert reqs and all("Examination acknowledgement task"
                            not in r["prompt_excerpt"] for r in reqs), \
            "batch mode must keep the single comprehensive response contract"


# ------------------------------------------------------------------- CR-106
class TestCR106AdaptiveOrchestration:
    def test_plan_persisted_and_risk_based(self, harness, cross_repo):
        job_id, snap_id, checkpoint = _make_audit(
            harness, cross_repo, review_profile="intelligent_audit")
        plan = checkpoint.get("adaptive_plan") or \
            checkpoint.get("stage_data", {}).get("adaptive_plan")
        assert plan, "adaptive plan not persisted"
        assert plan["profile"] == "intelligent_audit"
        assert plan["scope"] == "risk_targeted"
        assert plan["agents"], "plan selected no agents"
        assert all(plan["reasons"].get(a) or plan["reasons"].get("_constraint")
                   for a in plan["agents"])

    def test_exhaustive_retains_complete_scope(self, harness, cross_repo):
        job_id, snap_id, checkpoint = _make_audit(
            harness, cross_repo, review_profile="exhaustive_audit")
        plan = checkpoint.get("adaptive_plan") or \
            checkpoint.get("stage_data", {}).get("adaptive_plan")
        assert plan["scope"] == "complete_queue"
        assert plan["profile"] == "exhaustive_audit"
        assert "never silently reduced" in " ".join(plan["scope_disclosure"])

    def test_explicit_agents_preserved(self, harness, cross_repo):
        job_id, snap_id, checkpoint = _make_audit(
            harness, cross_repo, review_profile="intelligent_audit",
            agents=["security_reviewer"])
        plan = checkpoint.get("adaptive_plan") or \
            checkpoint.get("stage_data", {}).get("adaptive_plan")
        assert plan["explicit_agents_preserved"] is True
        assert "security_reviewer" in plan["explicit_agents"]

    def test_risk_plans_differ_by_signals(self, ctx):
        from coderaven.agents.profiles import production_plan

        files = [{"path": "x.py", "excluded": False, "binary": False}]
        plan_full = production_plan(ctx.db, 1, ["architect",
                                                "api_reviewer",
                                                "database_reviewer",
                                                "security_reviewer"],
                                    "exhaustive_audit", {})
        assert plan_full["scope"] == "complete_queue"
        # a snapshot with routes+models yields more specialists than bare logic
        ctx.db.execute(
            "INSERT OR IGNORE INTO repo_graph_edges (snapshot_id, src_path, "
            "src_symbol, dst_path, dst_symbol, kind, certainty, created_at) "
            "VALUES (778, 'a.py', NULL, 'a.py', NULL, 'route', 'exact', 1)")
        ctx.db.execute(
            "INSERT OR IGNORE INTO repo_graph_edges (snapshot_id, src_path, "
            "src_symbol, dst_path, dst_symbol, kind, certainty, created_at) "
            "VALUES (778, 'm.py', NULL, 'm.py', 'User', 'model', 'exact', 1)")
        plan_risk = production_plan(ctx.db, 778, ["architect", "api_reviewer",
                                                  "database_reviewer",
                                                  "security_reviewer",
                                                  "logic_reviewer"],
                                    "intelligent_audit", {})
        assert "api_reviewer" in plan_risk["agents"]
        assert "database_reviewer" in plan_risk["agents"]
        ctx.db.execute("DELETE FROM repo_graph_edges WHERE snapshot_id = 778")

    def test_unauthorized_routing_refused(self, ctx):
        """Routing never changes provider; an unauthorized target is refused
        before any source transmission."""
        from coderaven.agents.profiles import route_task_for_agent

        class NoCfgManager:
            config = None

            def get(self, name):
                raise ProviderError("unknown provider")

        out = route_task_for_agent(NoCfgManager(), "ghost", "classification")
        assert out["model"] is None
        assert "unavailable" in out["reason"] or "disabled" in out["reason"]


# ------------------------------------------------------------------- CR-107
class TestCR107StructuredPatchGeneration:
    def test_propose_apply_full_workflow(self, harness, cross_repo):
        """MANDATORY integration: REAL RepairEngine.propose() with a
        structured edit specification; diff generated in-application;
        validated; persisted; authorized approval; applied to an isolated
        working copy. The original repository stays unchanged."""
        from tests.conftest import run_job_sync

        ctx = harness["ctx"]
        harness["state"].requests.clear()
        # 1. run a real audit so the finding belongs to a real job
        job_id, snap_id, _ = _make_audit(harness, cross_repo,
                                         response_mode="batch")
        # IR-009 (1.1.17): the regression harness used to take whatever
        # row implicit database ordering returned first — pytest-randomly
        # or multi-analyzer insertion order could hand it a DIFFERENT
        # finding than the one the test reasons about. Selection is now
        # deterministic: ordered explicitly and pinned to the SQLi file.
        finding = ctx.db.query_one(
            "SELECT * FROM findings WHERE job_id = ? AND file_path = 'db.py' AND evidence LIKE "
            "'%SELECT * FROM users%' ORDER BY id LIMIT 1", (job_id,))
        assert finding, "audit produced no SQLi finding to repair"
        assert "SELECT * FROM users" in (finding["evidence"] or ""), (
            "harness selected a non-SQLi finding — IR-009 deterministic "
            "selection violated")
        original_content = ctx.snapshots.file_content(
            finding["snapshot_id"], finding["file_path"])
        original_lines = original_content.splitlines()
        target_line = next(ln for ln in original_lines
                           if "SELECT * FROM users" in ln)
        harness["state"].edit_spec = {
            "file_path": finding["file_path"],
            "original": target_line,
            "replacement": "    cur.execute(\"SELECT * FROM users WHERE name = ?\", (username,))",
            "explanation": "parameterize the lookup",
            "expected_behavior_change": "input no longer interpolated into SQL"}
        # 2. REAL propose() through the structured-edit path
        patch_id = asyncio.run(ctx.repair.propose(finding["id"], job_id))
        row = ctx.db.query_one("SELECT * FROM patches WHERE id = ?", (patch_id,))
        assert row is not None
        assert row["patch_strategy"] == "structured_edit"
        # patch_text is the rendered proposal: header + in-application unified diff
        assert row["patch_text"].startswith("# Root cause")
        assert "-    cur.execute(" in row["patch_text"]
        assert "+    cur.execute(\"SELECT * FROM users WHERE name = ?\"" in row["patch_text"]
        assert row["patch_hash"]
        # 3. authorized approval + application (real apply path)
        result = ctx.repair.apply(patch_id, True)  # sync by design (CR-063)
        assert result.get("applied") in (True, "True", 1) or result.get("status") in (
            "applied", "ok"), result
        # 4. the ORIGINAL repository content is unchanged
        assert ctx.snapshots.file_content(finding["snapshot_id"],
                                          finding["file_path"]) == original_content

    def test_ambiguous_edit_rejected(self, harness, cross_repo):
        ctx = harness["ctx"]
        job_id, snap_id, _ = _make_audit(harness, cross_repo,
                                         response_mode="batch")
        # IR-009: deterministic selection (ordered + identity filter)
        finding = ctx.db.query_one(
            "SELECT * FROM findings WHERE job_id = ? AND file_path = 'db.py' AND evidence LIKE "
            "'%SELECT * FROM users%' ORDER BY id LIMIT 1", (job_id,))
        assert finding, "no SQLi finding for the ambiguity case"
        original = ctx.snapshots.file_content(finding["snapshot_id"],
                                              finding["file_path"])
        duplicated = original.replace("\n", "\n\n\n", 1)
        # make the target line appear twice via a second identical statement
        dup_line = next(ln for ln in original.splitlines()
                        if "SELECT * FROM users" in ln)
        # "cur" occurs twice in db.py (cursor assignment + execute call):
        # an ambiguous match must be REJECTED, never applied
        harness["state"].edit_spec = {
            "file_path": finding["file_path"],
            "original": "cur",
            "replacement": "cursor"}
        ctx.repair.__class__  # real engine
        with pytest.raises(Exception):
            asyncio.run(ctx.repair.propose(finding["id"], job_id))


# ------------------------------------------------------------------- CR-108
class TestCR108RetrievalInReview:
    def test_retrieval_delivers_cross_file_evidence(self, harness, cross_repo):
        """MANDATORY integration: a cross-file defect whose guard/caller lives
        in another file — retrieval-enhanced review delivers the relevant
        cross-file evidence to the model in the ACTUAL request."""
        ctx = harness["ctx"]
        ctx.manager.config.audit.retrieval_context = True
        harness["state"].requests.clear()
        try:
            job_id, snap_id, _ = _make_audit(
                harness, cross_repo, response_mode="compact",
                retrieval=True, agents=["logic_reviewer"])
            prompts = [r["prompt_excerpt"] for r in harness["state"].filtered()]
            assert any("FOCUSED EVIDENCE" in p for p in prompts), \
                "retrieval context was not delivered to the model"
            assert any("api.py" in p or "guard.py" in p for p in prompts), \
                "cross-file evidence missing from delivered context"
        finally:
            ctx.manager.config.audit.retrieval_context = False

    def test_sequential_path_unchanged_when_disabled(self, harness, cross_repo):
        harness["state"].requests.clear()
        job_id, snap_id, _ = _make_audit(harness, cross_repo,
                                         response_mode="compact",
                                         agents=["logic_reviewer"])
        prompts = [r["prompt_excerpt"] for r in harness["state"].filtered()]
        assert not any("FOCUSED EVIDENCE" in p for p in prompts)

    def test_investigation_recorded(self, harness, cross_repo):
        ctx = harness["ctx"]
        job_id, snap_id, _ = _make_audit(harness, cross_repo,
                                         response_mode="compact",
                                         agents=["logic_reviewer"])
        checkpoint = json.loads(ctx.db.query_one(
            "SELECT checkpoint_json FROM jobs WHERE id = ?",
            (job_id,))["checkpoint_json"])
        result = checkpoint.get("stage_data", {}).get("ai_analysis", {})
        inv = None
        for role, stats in (result.get("roles") or {}).items():
            if stats.get("investigations"):
                inv = stats["investigations"]
        assert inv is not None, "no bounded investigation recorded"


# ------------------------------------------------------------------- CR-109
class TestCR109UnionAggregate:
    def test_union_semantics_in_runner(self):
        from coderaven.benchmarks.scoring import (
            combined_case_score,
            score_findings,
        )

        GT = [{"category": "security", "file": "a.py", "line": 10,
               "title_contains": "sql"}]
        ai = score_findings([{"uid": "a1", "severity": "high",
                              "file_path": "a.py", "line_start": 10,
                              "category": "security", "title": "sql"}], GT)
        det = score_findings([{"uid": "d1", "severity": "high",
                               "file_path": "a.py", "line_start": 10,
                               "category": "security", "title": "sql"}], GT)
        combined = combined_case_score({"ai": ai, "deterministic": det})
        # the aggregate detection count must be the UNION (1), never the sum (2)
        assert combined["combined_detected"] == 1
        assert combined["combined_recall"] == 1.0

    def test_runner_no_legacy_double_counting(self):
        """Source-level regression: the legacy sum must be gone."""
        src = Path("coderaven/benchmarks/runner.py").read_text()
        assert 'ai_score["detected"] + det_score["detected"]' not in src
        assert "totals[\"detected\"] += combined_n" in src

    def test_resumed_run_aggregate_matches(self, ctx):
        import asyncio

        from coderaven.benchmarks.runner import run_benchmark

        first = asyncio.run(run_benchmark(ctx, "deterministic"))
        agg1 = first["results"]["aggregate"]
        second = asyncio.run(run_benchmark(ctx, "deterministic",
                                           resume_run_id=first["results"]["run_id"]))
        agg2 = second["results"]["aggregate"]
        assert agg2["detected"] == agg1["detected"]
        assert (agg2.get("combined_recall") or 0) <= 1.0


# ------------------------------------------------------------------- CR-110
class TestCR110Leakage:
    def test_no_leakage_in_staged_corpora(self):
        from coderaven.benchmarks.corpus import generate_corpus
        from coderaven.benchmarks.corpus_expanded import (
            generate_expanded_corpus,
            validate_no_answer_leakage,
        )

        assert validate_no_answer_leakage(generate_corpus(force=False)) == []
        assert validate_no_answer_leakage(generate_expanded_corpus(force=False)) == []

    def test_defects_survive_sanitization(self):
        from coderaven.benchmarks.corpus_expanded import (
            seeded_defect_count,
            validate_case_definitions,
        )

        assert validate_case_definitions() == []
        assert seeded_defect_count() >= 52

    def test_hint_comments_absent(self):
        from coderaven.benchmarks.corpus_expanded import generate_expanded_corpus

        d = generate_expanded_corpus(force=False)
        for f in d.rglob("*.py"):
            text = f.read_text(encoding="utf-8")
            assert "seeded" not in text.lower(), f
            assert "do not edit" not in text.lower(), f


# ------------------------------------------------------------------- CR-111
class TestCR111GenuineAblations:
    def _fixture_executor(self, records_by_side):
        def executor(ablation, side, spec, trial):
            return records_by_side[side][trial]
        return executor

    def test_both_configurations_execute_and_differ(self):
        from scripts.ablation import run_ablation

        def rec(run_id, recall, side):
            # CR-119: full effective provenance; CR-124: activation
            # evidence + the declared variable (normalized overrides)
            return {"run_id": run_id,
                    "execution_tier": "fixture",
                    "experimental_overrides": {"constrained_output":
                                               side == "b"},
                    "provenance": {"coderaven_version": "1.1.3",
                                   "corpus_hash": "c" * 64,
                                   "corpus_version": "1.1.1-expanded-v2",
                                   "scorer_version": "scoring-2",
                                   "prompt_template_hash": "ph1",
                                   "provider": "p", "provider_backend": "ollama",
                                   "endpoint": "http://127.0.0.1:11434",
                                   "model": "m", "model_digest": "d" * 12,
                                   "model_quantization": "q4",
                                   "temperature": 0.2,
                                   "sampling": {"temperature": 0.2},
                                   "context_length": 8192,
                                   "output_limit": 2048,
                                   "review_profile": "exhaustive_audit",
                                   "retrieval_strategy": "sequential",
                                   "verification_config": "focused",
                                   "containment_tier": "host",
                                   "analyzers": [{"analyzer_id": "ruff",
                                                  "available": True}]},
                    "corpus_cases": ["case_a"],
                    "results": {"aggregate": {"combined_recall": recall,
                                              "completeness": 1.0,
                                              "activation_summary": {
                                                  "constrained_requests": {
                                                      "min": 1 if side == "b" else 0,
                                                      "max": 1 if side == "b" else 0},
                                                  "bound_jobs": [1]}},
                                "partial_run": False}}
        records = {"a": [rec("ra1", 0.4, "a"), rec("ra2", 0.42, "a")],
                   "b": [rec("rb1", 0.7, "b"), rec("rb2", 0.68, "b")]}
        ctx = type("C", (), {"config": type("K", (), {"work_dir": "/tmp"})(),
                             "manager": type("M", (), {"providers": {"p": 1}})()})()
        out = run_ablation(ctx, provider="p", model="m", corpus="expanded",
                           trials=2,
                           executor=self._fixture_executor(records))
        entry = [e for e in out["ablations"] if e["capability"] == "constrained_generation"][0]
        assert entry["status"] == "completed_comparable"  # authoritative
        assert entry["runs"]["a"] == ["ra1", "ra2"]
        assert entry["runs"]["b"] == ["rb1", "rb2"]
        assert entry["improvement"] == pytest.approx(0.28)
        assert entry["qualified_measurements"]["a"]["n"] == 2
        assert not entry["excluded_trials"]["a"]
        assert entry["capability_activation_evidence"]

    def test_failed_arm_is_not_measured(self):
        from scripts.ablation import run_ablation

        def executor(ablation, side, spec, trial):
            if side == "b":
                raise RuntimeError("arm b crashed")
            return {"run_id": "ra", "execution_tier": "fixture",
                    "experimental_overrides": {"constrained_output": False},
                    "provenance": {"corpus_hash": "c" * 64,
                                   "scorer_version": "scoring-2",
                                   "corpus_version": "v",
                                   "provider": "p", "model": "m",
                                   "containment_tier": "host",
                                   "analyzers": [{"analyzer_id": "ruff",
                                                  "available": True}]},
                    "corpus_cases": ["case_a"],
                    "results": {"aggregate": {"combined_recall": 0.4,
                                              "completeness": 1.0,
                                              "activation_summary": {"x": 1}},
                                "partial_run": False}}
        ctx = type("C", (), {"config": type("K", (), {"work_dir": "/tmp"})(),
                             "manager": type("M", (), {"providers": {"p": 1}})()})()
        out = run_ablation(ctx, provider="p", model="m",
                           executor=executor, only="constrained_generation")
        entry = [e for e in out["ablations"] if e["capability"] == "constrained_generation"][0]
        assert entry["status"] == "failed"
        assert entry["improvement"] is None

    def test_without_inference_pending_not_measured(self, ctx):
        from scripts.ablation import run_ablation

        old = ctx.manager
        try:
            ctx.manager = type("M", (), {"providers": {}})()
            out = run_ablation(ctx, provider=None, model=None,
                               corpus="expanded", only="retrieval")
            entry = [e for e in out["ablations"]
                     if e["capability"] == "retrieval"][0]
            assert entry["status"] == "pending_live_model"
            assert entry["improvement"] is None
            assert entry["execution_tier"] == "genuine"
        finally:
            ctx.manager = old

class TestCR112ComparisonStrictness:
    """CR-112/CR-119/CR-126: comparison strictness via the authoritative
    validator; records carry the full effective provenance."""

    def _record(self, run_id, *, corpus="c" * 64, scorer="scoring-2",
                model="m1", complete=True, analyzers=None, cases=("case_a",),
                temperature=0.2, prompt_hash="ph1", context_length=8192):
        return {"run_id": run_id,
                "execution_tier": "genuine",
                "provenance": {"coderaven_version": "1.1.4",
                               "corpus_hash": corpus, "scorer_version": scorer,
                               "corpus_version": "1.1.1-expanded-v2",
                               "prompt_template_hash": prompt_hash,
                               "provider": "p", "provider_backend": "ollama",
                               "endpoint": "http://127.0.0.1:11434",
                               "model": model,
                               "model_digest": "d" * 12,
                               "model_quantization": "q4",
                               "temperature": temperature,
                               "sampling": {"temperature": temperature},
                               "context_length": context_length,
                               "output_limit": 2048,
                               "review_profile": "exhaustive_audit",
                               "retrieval_strategy": "sequential",
                               "verification_config": "focused",
                               "containment_tier": "host",
                               "analyzers": analyzers or [
                                   {"analyzer_id": "ruff", "available": True}]},
                "corpus_cases": list(cases),
                "results": {"aggregate": {"combined_recall": 0.5,
                                          "completeness": 1.0 if complete else 0.5},
                            "partial_run": not complete}}

    def test_mismatched_corpus_refused_with_reason(self):
        from coderaven.benchmarks.comparison import ComparisonError, compare_runs

        with pytest.raises(ComparisonError) as e:
            compare_runs(self._record("a"), self._record("b", corpus="d" * 64),
                         label_a="a", label_b="b")
        assert "corpus hash" in str(e.value)

    def test_incomplete_run_refused(self):
        from coderaven.benchmarks.comparison import ComparisonError, compare_runs

        with pytest.raises(ComparisonError) as e:
            compare_runs(self._record("a"), self._record("b", complete=False),
                         label_a="a", label_b="b")
        assert "complete" in str(e.value)

    def test_analyzer_mismatch_refused(self):
        from coderaven.benchmarks.comparison import ComparisonError, compare_runs

        with pytest.raises(ComparisonError) as e:
            compare_runs(self._record("a"),
                         self._record("b", analyzers=[
                             {"analyzer_id": "ruff", "available": False}]),
                         label_a="a", label_b="b")
        assert "analyzer identity/availability" in str(e.value)

    def test_case_identity_mismatch_refused(self):
        from coderaven.benchmarks.comparison import ComparisonError, compare_runs

        with pytest.raises(ComparisonError) as e:
            compare_runs(self._record("a"), self._record("b", cases=("x",)),
                         label_a="a", label_b="b")
        assert "case identities" in str(e.value)

    def test_declared_variable_allowed(self):
        from coderaven.benchmarks.comparison import compare_runs

        out = compare_runs(self._record("a"), self._record("b", model="m2"),
                           label_a="a", label_b="b",
                           allowed_differences={"model"})
        assert out["metrics"]["recall"]["delta_b_minus_a"] == 0

    def test_exploratory_comparison_labeled(self):
        from coderaven.benchmarks.comparison import compare_runs

        a = self._record("a", corpus="c" * 64)
        b = self._record("b", corpus="d" * 64)
        a["comparison_kind"] = "exploratory"
        out = compare_runs(a, b, label_a="a", label_b="b")
        assert out["comparison"]["kind"] == "exploratory"
        assert out["equivalence"] == "refused"
        assert "corpus hash" in out["refusal_reason"]


# ------------------------------------------------------------------- CR-113
class TestCR113ResumeBinding:
    def test_resume_same_configuration_accepted(self, ctx):
        import asyncio

        from coderaven.benchmarks.runner import run_benchmark

        first = asyncio.run(run_benchmark(ctx, "deterministic"))
        row = ctx.db.query_one("SELECT * FROM benchmark_runs WHERE run_id = ?",
                               (first["results"]["run_id"],))
        assert row is not None and row["config_hash"]
        second = asyncio.run(run_benchmark(ctx, "deterministic",
                                           resume_run_id=first["results"]["run_id"]))
        assert second["results"]["resumed_cases"]

    def test_resume_with_changed_model_refused(self, ctx):
        import asyncio

        from coderaven.benchmarks.runner import (
            BenchmarkResumeError,
            run_benchmark,
        )

        first = asyncio.run(run_benchmark(ctx, "deterministic"))
        with pytest.raises(BenchmarkResumeError) as e:
            asyncio.run(run_benchmark(ctx, "ai_inference",
                                      provider="fixture", model="other:latest",
                                      resume_run_id=first["results"]["run_id"]))
        assert "configured differently" in str(e.value) or "kind" in str(e.value)

    def test_resume_with_unknown_run_refused(self, ctx):
        import asyncio

        from coderaven.benchmarks.runner import (
            BenchmarkResumeError,
            run_benchmark,
        )

        with pytest.raises(BenchmarkResumeError):
            asyncio.run(run_benchmark(ctx, "deterministic",
                                      resume_run_id="nonexistent-run"))


# ------------------------------------------------------------------- CR-114
class TestCR114HistoricalFingerprints:
    def prev(self, **kw):
        base = {"uid": "P1", "file_path": "a.py", "line_start": 10,
                "category": "security", "status": "verified_defect",
                "evidence": "cur.execute(sql + name)",
                "finding_fingerprint": "fp-1"}
        base.update(kw)
        return base

    def cur(self, **kw):
        base = {"uid": "C1", "file_path": "a.py", "line_start": 10,
                "category": "security", "status": "suspected_defect",
                "evidence": "cur.execute(sql + name)",
                "finding_fingerprint": "fp-1"}
        base.update(kw)
        return base

    def test_moved_finding_recognized(self):
        from coderaven.audit.historical import compare_findings

        out = compare_findings([self.prev()], [self.cur(line_start=25)])
        assert out["counts"]["moved"] == 1
        assert out["counts"]["resolved"] == 0
        assert out["counts"]["new"] == 0
        assert out["classifications"][0]["basis"] == "stable_fingerprint"

    def test_resolved_and_new(self):
        from coderaven.audit.historical import compare_findings

        out = compare_findings([self.prev()], [self.cur(finding_fingerprint="fp-9")])
        assert out["counts"]["resolved"] == 1
        assert out["counts"]["new"] == 1

    def test_recurring_after_repair(self):
        from coderaven.audit.historical import compare_findings

        out = compare_findings([self.prev(status="verified_repair")],
                               [self.cur()])
        assert out["counts"]["recurring"] == 1

    def test_distinct_defects_not_merged(self):
        from coderaven.audit.historical import compare_findings

        out = compare_findings(
            [self.prev()],
            [self.cur(finding_fingerprint="fp-1"),
             self.cur(uid="C2", finding_fingerprint="fp-2",
                      evidence="different evidence entirely")])
        assert out["counts"]["existing"] == 1
        assert out["counts"]["new"] == 1

    def test_legacy_conservative_match(self):
        from coderaven.audit.historical import compare_findings

        legacy = dict(self.prev(finding_fingerprint=None))
        legacy_cur = dict(self.cur(finding_fingerprint=None))
        out = compare_findings([legacy], [legacy_cur])
        assert out["classifications"][0]["basis"] == "legacy_conservative"
        assert out["counts"]["existing"] == 1


# ------------------------------------------------------------------- CR-115
class TestCR115Checkpoints:
    def test_checkpoint_documents_integration_state(self):
        text = Path("CONTINUE-FROM-HERE.md").read_text()
        assert "CR-104" in text and "CR-115" in text
        assert "production integration" in text.lower()
        progress = Path("DEVELOPMENT_PROGRESS.md").read_text()
        assert "PRODUCTION-INTEGRATED" in progress


class TestScoringMatcherInvariant:
    """1.1.1 independent-audit finding: one claim must never satisfy two
    ground-truth defects (Kuhn's used-left invariant)."""

    def test_single_claim_cannot_match_two_defects(self):
        from coderaven.benchmarks.scoring import maximum_matching, score_findings

        GT = [
            {"category": "security", "file": "a.py", "line": 62,
             "title_contains": "sql"},
            {"category": "security", "file": "a.py", "line": 68,
             "title_contains": "path"},
        ]
        claims = [{"uid": "b1", "severity": "medium", "file_path": "a.py",
                   "line_start": 63, "category": "security",
                   "title": "possible sql injection vector"}]
        pairs = maximum_matching(claims, GT)
        assert len(pairs) <= 1, "one claim must not be assigned twice"
        r = score_findings(claims, GT)
        assert r["detected"] == 1
        assert r["recall"] == 0.5
        assert r["matched_gt_ids"] == [0]  # strongest distance wins
