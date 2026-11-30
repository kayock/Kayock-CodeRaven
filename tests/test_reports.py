"""Reports: all six formats produce real, inspectable output."""
import json
import zipfile
from pathlib import Path


def _gen(ctx, sample_repo, tmp_path):
    import time

    from coderaven.reports.common import assemble_report, write_report_files

    job_id = ctx.db.insert("jobs", {
        "repo_id": sample_repo["repo_id"], "snapshot_id": sample_repo["snapshot_id"],
        "mode": "quick_review", "status": "queued",
        "config_json": json.dumps({"analyzers": ["ruff", "bandit"]}),
        "checkpoint_json": "{}", "created_at": time.time()})
    from tests.conftest import run_job_sync

    run_job_sync(ctx, job_id)
    out_dir = tmp_path / "reports"
    made = write_report_files(ctx.db, job_id, str(out_dir))
    return job_id, made, assemble_report(ctx.db, job_id)


def test_all_formats_generated(ctx, sample_repo, tmp_path):
    job_id, made, _data = _gen(ctx, sample_repo, tmp_path)
    by_format = {m["format"]: m for m in made}
    for fmt in ("markdown", "html", "json", "csv", "sarif", "pdf"):
        assert fmt in by_format, f"{fmt} missing"
        assert by_format[fmt].get("path"), f"{fmt} failed: {by_format[fmt].get('error')}"
        assert Path(by_format[fmt]["path"]).stat().st_size > 200


def test_markdown_contains_required_sections(ctx, sample_repo, tmp_path):
    job_id, made, _ = _gen(ctx, sample_repo, tmp_path)
    md = Path([m for m in made if m["format"] == "markdown"][0]["path"]).read_text()
    for section in ("Executive summary", "Repository identity and snapshot",
                    "Audit scope", "Exclusions and limitations", "Audit methodology",
                    "Agents and analyzers used", "Verified defects", "Unverified findings",
                    "Audit coverage", "Test results", "Independent verification evidence",
                    "Repair recommendations", "Release readiness assessment"):
        assert section in md, f"missing section: {section}"
    assert "manifest" in md and "Snapshot ID" in md


def test_json_report_valid(ctx, sample_repo, tmp_path):
    _job, made, _ = _gen(ctx, sample_repo, tmp_path)
    data = json.loads(Path([m for m in made if m["format"] == "json"][0]["path"]).read_text())
    assert data["report_meta"]["generator"].startswith("Kayock CodeRaven")
    assert isinstance(data["findings"], list) and data["findings"]
    assert data["snapshot"]["manifest_hash"]


def test_csv_rows_match_findings(ctx, sample_repo, tmp_path):
    _job, made, assembled = _gen(ctx, sample_repo, tmp_path)
    csv_path = Path([m for m in made if m["format"] == "csv"][0]["path"])
    lines = csv_path.read_text().strip().splitlines()
    assert len(lines) == len(assembled["findings"]) + 1


def test_sarif_valid_21(ctx, sample_repo, tmp_path):
    _job, made, _ = _gen(ctx, sample_repo, tmp_path)
    sarif = json.loads(Path([m for m in made if m["format"] == "sarif"][0]["path"]).read_text())
    assert sarif["version"] == "2.1.0"
    run = sarif["runs"][0]
    assert run["tool"]["driver"]["name"] == "Kayock CodeRaven"
    assert run["results"]
    for result in run["results"]:
        assert result["ruleId"] and result["message"]["text"]
        loc = result["locations"][0]["physicalLocation"]
        assert loc["artifactLocation"]["uri"]
        assert loc["region"]["startLine"] >= 1


def test_pdf_valid_zip_container(ctx, sample_repo, tmp_path):
    _job, made, _ = _gen(ctx, sample_repo, tmp_path)
    pdf_path = Path([m for m in made if m["format"] == "pdf"][0]["path"])
    raw = pdf_path.read_bytes()
    assert raw[:5] == b"%PDF-", "PDF magic header"
    # ReportLab output is a valid PDF; check page object present
    assert b"/Page" in raw


def test_html_report_escapes_findings(ctx, sample_repo, tmp_path):
    """A finding title containing HTML must not inject into the report."""
    import time

    from coderaven.reports.common import assemble_report
    from coderaven.reports.builders import export_html

    job_id, made, _ = _gen(ctx, sample_repo, tmp_path)
    data = assemble_report(ctx.db, job_id)
    data["findings"] = [dict(data["findings"][0], title="<script>alert(1)</script>")]
    out = tmp_path / "xss-test.html"
    export_html(data, out)
    html = out.read_text()
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;" in html


def test_report_download_route(ctx, sample_repo, tmp_path):
    from fastapi.testclient import TestClient

    _job, made, _ = _gen(ctx, sample_repo, tmp_path)
    from coderaven.api.context import set_context
    from coderaven.main import create_app

    set_context(ctx)
    app = create_app()
    with TestClient(app) as client:
        row_id = [m for m in made if m["format"] == "json"][0]["id"]
        resp = client.get(f"/api/reports/{row_id}/download")
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("application/json")
        assert resp.json()["findings"]
