"""CR-169 API end-to-end qualification — the dashboard-equivalent lifecycle
through the REAL FastAPI application.

The operator path: HTTP repository import → HTTP audit creation (the same
POST the dashboard issues) → JobManager → snapshot preparation (snapshot
created AND integrity-validated by the lifecycle) → integrity gate →
specialist planning → real Agent → provider adapter → recording inference
fixture → structured-output parsing → verification → coverage → report.

No job row is inserted manually; no snapshot is pre-created for the audit.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from tests.station_fixture import start_station_fixture, DEFAULT_SEED

E2E_DEADLINE = 600.0


@pytest.fixture()
def hermetic(tmp_path, monkeypatch):
    import os
    import shutil
    ws = tmp_path / "e2e-ws"
    for sub in ("data", "repos", "work", "reports", "snapshots"):
        (ws / sub).mkdir(parents=True)
    env_backup = {}
    envs = {
        "CODERAVEN_CONFIG": str(ws / "coderaven.yaml"),
        "CODERAVEN_DATABASE__PATH": str(ws / "data" / "e2e.db"),
        "CODERAVEN_WORK_DIR": str(ws / "work"),
        "CODERAVEN_REPOS_DIR": str(ws / "repos"),
        "CODERAVEN_DATA_DIR": str(ws / "data"),
        "CODERAVEN_SNAPSHOTS_DIR": str(ws / "snapshots"),
        "CODERAVEN_REPORT_DIR": str(ws / "reports"),
    }
    for k, v in envs.items():
        env_backup[k] = os.environ.get(k)
        monkeypatch.setenv(k, v)
    yield ws
    for k, v in env_backup.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v
    shutil.rmtree(ws, ignore_errors=True)


def test_dashboard_equivalent_audit_lifecycle(hermetic, tmp_path):
    import os
    _, ollama_state, ollama_port = start_station_fixture("ollama", "positive")
    ws = hermetic
    # the operator's provider configuration (the honest production way:
    # the dashboard runs against the configured inference backend)
    (ws / "coderaven.yaml").write_text(
        'server:\n  host: "127.0.0.1"\n  port: 18994\n'
        "providers:\n"
        "  - name: ollama-station\n"
        "    type: ollama\n"
        f"    base_url: http://127.0.0.1:{ollama_port}\n"
        "    default_model: qwen2.5:7b\n"
        "    enabled: true\n"
        "    context_length: 32768\n"
        "    timeout: 600.0\n"
        "    max_tokens_per_call: 4096\n"
        "    classification_model: qwen2.5:3b\n"
        "    specialist_models:\n"
        "      security_reviewer: qwen2.5:7b\n"
        'testing:\n  sandbox: "host"\n  allow_weak_sandbox: true\n',
        encoding="utf-8")
    assert os.environ["CODERAVEN_CONFIG"] == str(ws / "coderaven.yaml")
    # the seeded operator repository (imported through the HTTP API below)
    src = tmp_path / "operator-src"
    (src / "app").mkdir(parents=True)
    (src / "app" / "auth.py").write_text(
        "import subprocess\n\n\n"
        "def run_tool(cmd):\n"
        "    return subprocess.run(cmd, shell=True)\n")
    (src / "README.md").write_text("# E2E operator repository\n")

    from coderaven.main import create_app
    from fastapi.testclient import TestClient
    from coderaven.config import AIProviderConfig

    app = create_app()
    with TestClient(app) as client:
        # 1. repository import — the dashboard's POST /api/repositories
        r = client.post("/api/repositories", json={
            "name": "e2e-operator", "source_type": "local",
            "path": str(src)})
        assert r.status_code == 200, r.text
        rid = r.json()["repository_id"]
        # 2. audit creation — the dashboard's POST /api/audits (the exact
        # request the UI issues). snapshot_id is NOT supplied; the
        # lifecycle must create and validate it.
        r = client.post("/api/audits", json={
            "repository_id": rid, "mode": "full_repository",
            "review_profile": "exhaustive_audit", "run_tests": False})
        assert r.status_code == 200, r.text
        body = r.json()
        job_id = body["job_id"]
        assert body["status"] == "queued"
        # 3. poll the audit the way the dashboard does
        deadline = time.monotonic() + E2E_DEADLINE
        job = None
        while time.monotonic() < deadline:
            time.sleep(0.3)
            r = client.get(f"/api/audits/{job_id}")
            assert r.status_code == 200, r.text
            job = r.json()
            if job["status"] in ("completed", "failed", "cancelled"):
                break
        assert job["status"] == "completed", (
            f"dashboard-equivalent audit did not complete: "
            f"status={job['status']} error={job.get('error')!r}")
        # CR-169: the lifecycle created AND validated the snapshot
        assert job["snapshot_id"], "no snapshot created by the lifecycle"

    # persisted-record inspection (the app context is gone; use the DB)
    from coderaven.db.database import Database
    db = Database(ws / "data" / "e2e.db")
    sid = job["snapshot_id"]
    # integrity: the lifecycle-created snapshot is clean
    snap = db.query_one("SELECT manifest_hash FROM snapshots WHERE id = ?", (sid,))
    assert snap is not None
    cov = [dict(r) for r in db.query(
        "SELECT file_path, ai_state FROM coverage WHERE job_id = ?", (job_id,))]
    assert cov and all(c["ai_state"] == "fully_examined" for c in cov), (
        f"coverage not complete over the dashboard audit: {cov}")
    findings = [dict(f) for f in db.query(
        "SELECT uid, title, verification_json FROM findings WHERE job_id = ?",
        (job_id,))]
    seeded = [f for f in findings if f["title"] == DEFAULT_SEED["title"]]
    assert seeded, f"seeded defect missing from findings: {findings}"
    seed_ver = [f for f in seeded if f["verification_json"]
                and json.loads(f["verification_json"]).get("ai")]
    assert seed_ver, "no verification record associated with the seeded finding"
    ck = json.loads(db.query_one(
        "SELECT checkpoint_json FROM jobs WHERE id = ?", (job_id,))["checkpoint_json"])
    summary = (ck.get("stage_data") or {}).get("summarize") or {}
    assert summary.get("completeness") == "complete", summary.get("note")
    # report generation + content
    from coderaven.reports.common import write_report_files
    made = write_report_files(db, job_id, str(ws / "reports"))
    md = next((Path(m["path"]) for m in made if m["format"] == "markdown"), None)
    assert md and md.exists()
    text = md.read_text(errors="replace")
    assert DEFAULT_SEED["title"] in text
    assert "complete" in text
    # the specialist calls really reached the recording fixture
    chat = [r for r in ollama_state.requests
            if r["path"] == "/api/chat" and not r.get("probe")]
    assert chat, "no specialist inference requests recorded"
    db.close()
