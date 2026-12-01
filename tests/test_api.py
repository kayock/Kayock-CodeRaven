"""API endpoint tests via the ASGI transport (no network socket)."""
import json

from tests.conftest import run_job_sync

import pytest
from fastapi.testclient import TestClient


@pytest.fixture(scope="module")
def client(ctx):
    from coderaven.api.context import set_context
    from coderaven.main import create_app

    set_context(ctx)
    app = create_app()
    with TestClient(app) as c:
        yield c


def test_health(client):
    r = client.get("/api/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"
    assert "counts" in r.json()


def test_system_status(client):
    from coderaven import __version__

    r = client.get("/api/system/status")
    assert r.status_code == 200
    data = r.json()
    # the API must report the application version constant, never a
    # stale pinned literal (this test previously hard-coded "1.0.10")
    assert data["version"] == __version__
    assert "disk" in data and "providers" in data


def test_settings_roundtrip(client):
    r = client.put("/api/settings", json={"max_concurrent_agents": 1, "enable_verification": True})
    assert r.status_code == 200
    assert "audit.max_concurrent_agents" in r.json()["updated"]
    s = client.get("/api/settings").json()
    assert s["audit"]["max_concurrent_agents"] == 1
    # invalid input rejected
    assert client.put("/api/settings", json={"max_concurrent_agents": 0}).status_code == 400


def test_audit_modes_endpoint(client):
    data = client.get("/api/audit-modes").json()
    keys = [m["key"] for m in data["modes"]]
    assert set(keys) == {"quick_review", "full_repository", "security_audit", "logic_audit",
                         "architecture_audit", "regression_audit", "test_coverage_audit",
                         "release_qualification", "adversarial_audit", "custom_audit"}
    assert len(data["roles"]) == 16


def test_repository_import_and_listing(client, tmp_path):
    src = tmp_path / "api-src"
    src.mkdir()
    (src / "mod.py").write_text("def f():\n    return 1\n")
    r = client.post("/api/repositories", json={"name": "api-repo", "source_type": "local",
                                          "path": str(src)})
    assert r.status_code == 200
    body = r.json()
    assert body["snapshot_id"] > 0
    rid = body["repository_id"]
    repos = client.get("/api/repositories").json()
    assert any(x["name"] == "api-repo" for x in repos)
    files = client.get(f"/api/repositories/{rid}/files").json()
    assert any(f["path"] == "mod.py" for f in files["files"])
    # file read endpoint validates containment
    ok = client.get(f"/api/repositories/{rid}/file", params={"path": "mod.py"})
    assert ok.status_code == 200 and "def f" in ok.json()["content"]
    bad = client.get(f"/api/repositories/{rid}/file", params={"path": "../../etc/passwd"})
    assert bad.status_code == 400


def test_import_rejects_bad_name(client, tmp_path):
    r = client.post("/api/repositories", json={"name": "../evil", "source_type": "local",
                                          "path": str(tmp_path)})
    assert r.status_code == 400


def test_import_rejects_missing_path(client):
    r = client.post("/api/repositories", json={"name": "ghost", "source_type": "local",
                                          "path": "/nonexistent/path/xyz"})
    assert r.status_code == 400


def test_create_audit_unknown_mode(client):
    r = client.post("/api/audits", json={"repository_id": 999999, "mode": "nonexistent"})
    assert r.status_code == 400
    r2 = client.post("/api/audits", json={"repository_id": 999999, "mode": "quick_review"})
    assert r2.status_code == 404


def test_create_audit_unknown_agent_rejected(client):
    r = client.post("/api/audits", json={"repository_id": 1, "mode": "quick_review",
                                         "agents": ["not_a_role"]})
    assert r.status_code == 400


def test_analyzer_endpoints(client):
    data = client.get("/api/analyzers").json()
    ids = [a["id"] for a in data["analyzers"]]
    for expected in ("ruff", "bandit", "debug-statements", "semgrep", "gitleaks"):
        assert expected in ids
    installed = [a for a in data["analyzers"] if a["installed"]]
    assert all(a["version"] for a in installed), "installed tools report versions"


def test_models_endpoints(client):
    providers = client.get("/api/models/providers").json()["providers"]
    assert isinstance(providers, list)
    usage = client.get("/api/models/usage").json()
    assert "by_model" in usage and "by_day" in usage


def test_findings_filters(client, ctx, sample_repo):
    import time

    job_id = ctx.db.insert("jobs", {
        "repo_id": sample_repo["repo_id"], "snapshot_id": sample_repo["snapshot_id"],
        "mode": "quick_review", "status": "queued",
        "config_json": json.dumps({"analyzers": ["ruff", "bandit"]}),
        "checkpoint_json": "{}", "created_at": time.time()})
    run_job_sync(ctx, job_id)
    r = client.get("/api/findings", params={"job_id": job_id}).json()
    assert r["total"] > 0
    r2 = client.get("/api/findings", params={"severity": "high"}).json()
    assert all(f["severity"] == "high" for f in r2["findings"])
    r3 = client.get("/api/findings", params={"origin_type": "analyzer"}).json()
    assert all(f["origin_type"] == "analyzer" for f in r3["findings"])
    single = client.get(f"/api/findings/{r['findings'][0]['id']}")
    assert single.status_code == 200
    assert "source_excerpt" in single.json()


def test_finding_status_adjudication(client, ctx, sample_repo):
    import time

    job_id = ctx.db.insert("jobs", {
        "repo_id": sample_repo["repo_id"], "snapshot_id": sample_repo["snapshot_id"],
        "mode": "quick_review", "status": "queued",
        "config_json": json.dumps({"analyzers": ["ruff"]}),
        "checkpoint_json": "{}", "created_at": time.time()})
    run_job_sync(ctx, job_id)
    f = client.get(f"/api/findings?job_id={job_id}").json()["findings"][0]
    # CR-046: gate-relevant decisions require identity, declared authority
    # and a meaningful justification — the old anonymous "reason" only
    # request is now rejected (422)
    r0 = client.post(f"/api/findings/{f['id']}/status", json={
        "status": "accepted_risk", "reason": "documented decision"})
    assert r0.status_code == 422
    r = client.post(f"/api/findings/{f['id']}/status", json={
        "status": "accepted_risk", "adjudicator": "release-manager",
        "authority": "declared_local_operator",
        "reason": "documented compensating control, reviewed and signed off"})
    assert r.status_code == 200
    updated = client.get(f"/api/findings/{f['id']}").json()
    assert updated["status"] == "accepted_risk"
    bad = client.post(f"/api/findings/{f['id']}/status", json={"status": "bogus"})
    assert bad.status_code == 400


def test_github_status_and_consent(client):
    st = client.get("/api/github/status").json()
    assert "token_present" in st and "write_consent_required" in st
    # preview works, execute without authorization declines
    preview = client.post("/api/github/preview-action", json={
        "job_id": None, "kind": "pr_summary", "target": "owner/repo",
        "payload": {"pull_number": 1, "body": "summary text"}})
    assert preview.status_code == 200
    aid = preview.json()["action_id"]
    exe = client.post(f"/api/github/actions/{aid}/execute", params={"authorized": False})
    assert exe.status_code == 200 and exe.json()["executed"] is False
    assert exe.json()["status"] == "declined"


def test_github_action_rejects_unknown_kind(client):
    r = client.post("/api/github/preview-action", json={"kind": "delete_repo",
                                                        "target": "x/y", "payload": {}})
    assert r.status_code == 400


def test_events_recent(client, ctx, sample_repo):
    import time

    job_id = ctx.db.insert("jobs", {
        "repo_id": sample_repo["repo_id"], "snapshot_id": sample_repo["snapshot_id"],
        "mode": "quick_review", "status": "queued",
        "config_json": json.dumps({"analyzers": ["debug-statements"]}),
        "checkpoint_json": "{}", "created_at": time.time()})
    run_job_sync(ctx, job_id)
    events = client.get(f"/api/audits/{job_id}/events/recent").json()["events"]
    assert events and events[0]["message"]
    assert any("stage" in e for e in events)


def test_openapi_documented(client):
    spec = client.get("/api/openapi.json").json()
    paths = set(spec["paths"])
    for expected in ("/api/health", "/api/repositories", "/api/audits",
                     "/api/findings", "/api/analyzers", "/api/models/providers"):
        assert expected in paths
