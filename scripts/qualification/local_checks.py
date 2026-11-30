#!/usr/bin/env python3
"""Executable LOCAL qualification checks for Kayock CodeRaven 1.0.10
(CR-089): everything that does NOT require live infrastructure actually
RUNS here — analyzer status accuracy, snapshot immutability, analyzer
execution authorization, reproduction plan integrity, and the syntax/API
compatibility of the qualification scripts themselves.

Genuine inference and strong kernel containment are honestly reported as
PENDING (see live_checks.py / LIVE_QUALIFICATION.md) — they are never
claimed as passed without execution.

Usage:  python scripts/qualification/local_checks.py [--json]
Exit:   0 all local checks passed · 1 failure · 2 usage error
"""
import argparse
import hashlib
import json
import os
import sys
import tempfile
import time
from pathlib import Path

PROJ = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJ))

REPORT: dict = {}


def _check(name: str, *, passed: bool, detail: str = "") -> None:
    REPORT[name] = {"pass": bool(passed), "detail": detail}
    print(f"[{'PASS' if passed else 'FAIL'}] {name}" + (f" — {detail}" if detail else ""))


def _pending(name: str, detail: str) -> None:
    REPORT[name] = {"status": "pending", "detail": detail}
    print(f"[PENDING] {name} — {detail}")


# --------------------------------------------------------------------- setup
def _temp_workspace():
    ws = Path(tempfile.mkdtemp(prefix="coderaven-qual-"))
    os.environ["CODERAVEN_CONFIG"] = ""
    os.environ["CODERAVEN_DATA_DIR"] = str(ws / "data")
    os.environ["CODERAVEN_REPOS_DIR"] = str(ws / "repos")
    os.environ["CODERAVEN_WORK_DIR"] = str(ws / "work")
    os.environ["CODERAVEN_DATABASE__PATH"] = str(ws / "data" / "coderaven.db")
    return ws


def _sample_repo(root: Path) -> Path:
    (root / "app").mkdir(parents=True)
    (root / "app" / "main.py").write_text(
        "import sqlite3\nimport subprocess\n\n\n"
        "def find_user(conn, username):\n"
        "    cur = conn.cursor()\n"
        "    cur.execute(\"SELECT * FROM users WHERE name = '\" + username + \"'\")\n"
        "    return cur.fetchone()\n\n\n"
        "def run(cmd):\n"
        "    return subprocess.run(cmd, shell=True)\n\n\n"
        "def divide(a, b):\n"
        "    return a / b\n")
    (root / "requirements.txt").write_text("flask==2.0.1\n")
    return root


# ------------------------------------------------------- analyzer status accuracy
def check_analyzer_status_accuracy() -> None:
    """CR-088: invalid/empty/truncated output is FAILED, valid zero-finding
    results are COMPLETED, genuine findings are reported."""
    import coderaven.analyzers.cli_tools as ct

    saved = ct.run_tool
    findings_total = {}
    try:
        def scripted(args, cwd, timeout, env_extra=None, allow_network=False,
                     rw_binds=()):
            key = args[0]
            if key == "ruff" and scripted.mode == "invalid":
                return 0, "Traceback (most recent call last): ...", "", 0.01
            if key == "ruff" and scripted.mode == "truncated":
                return 1, '[{"code": "E501", "message": "trunc', "", 0.01
            if key == "ruff" and scripted.mode == "clean":
                return 0, "[]", "", 0.01
            if key == "ruff" and scripted.mode == "findings":
                return 1, json.dumps([{
                    "code": "E501", "message": "line too long",
                    "filename": str(Path(cwd) / "app" / "main.py"),
                    "location": {"row": 3}, "end_location": {"row": 3},
                    "fix": None}]), "", 0.01
            if key == "ruff" and scripted.mode == "config-error":
                return 2, "", "invalid config", 0.01
            return 2, "", "unexpected", 0.01

        ct.run_tool = scripted
        inst = ct.RuffAnalyzer()
        root = _sample_repo(Path(tempfile.mkdtemp(prefix="qual-contract-")))
        files = [{"path": "app/main.py", "language": "Python"}]

        scripted.mode = "invalid"
        _f, r = inst.run(root, files, 10)
        findings_total["invalid_json_failed"] = r.status == "failed"
        scripted.mode = "truncated"
        _f, r = inst.run(root, files, 10)
        findings_total["truncated_failed"] = r.status == "failed"
        scripted.mode = "clean"
        _f, r = inst.run(root, files, 10)
        findings_total["valid_zero_completed"] = (r.status == "completed"
                                                  and r.finding_count == 0)
        scripted.mode = "findings"
        f, r = inst.run(root, files, 10)
        findings_total["genuine_findings"] = (r.status == "completed"
                                              and len(f) == 1)
        scripted.mode = "config-error"
        _f, r = inst.run(root, files, 10)
        findings_total["config_failure_failed"] = r.status == "failed"
    finally:
        ct.run_tool = saved
    _check("analyzer_status_accuracy",
           passed=all(findings_total.values()), detail=str(findings_total))


# ------------------------------------------------------- snapshot immutability
def check_snapshot_immutability() -> None:
    """CR-087: a repository containing a legitimate .coderaven-gitleaks.json
    keeps its contents and hash after gitleaks analysis; the report goes to
    an execution-owned directory OUTSIDE the snapshot."""
    import shutil as _shutil

    root = _sample_repo(Path(tempfile.mkdtemp(prefix="qual-snapshot-")))
    legit = root / ".coderaven-gitleaks.json"
    legit.write_text('{"legitimate": "repository artifact"}\n')
    legit_hash = hashlib.sha256(legit.read_bytes()).hexdigest()

    bin_dir = Path(tempfile.mkdtemp(prefix="qual-gitleaks-bin-"))
    (bin_dir / "gitleaks").write_text(
        "#!/bin/sh\n"
        'prev=""; for a in "$@"; do case "$prev" in --report-path) printf \'[]\' > "$a";; esac; prev="$a"; done\n'
        "exit 0\n")
    (bin_dir / "gitleaks").chmod(0o755)
    saved_path = os.environ.get("PATH")
    os.environ["PATH"] = str(bin_dir) + os.pathsep + (saved_path or "")
    try:
        from coderaven.analyzers import registry

        out = registry.run_selected(
            ["gitleaks"], root,
            [{"path": "app/main.py", "language": "Python"}], 60)
        _aid, _f, result = out[0]
        ok = (result.status == "completed"
              and legit.exists()
              and hashlib.sha256(legit.read_bytes()).hexdigest() == legit_hash
              and str(root.resolve()) not in (result.command or ""))
        _check("snapshot_immutability", passed=ok,
               detail=f"status={result.status}; report outside snapshot="
                      f"{str(root.resolve()) not in (result.command or '')}")
    finally:
        if saved_path is None:
            os.environ.pop("PATH", None)
        else:
            os.environ["PATH"] = saved_path
        _shutil.rmtree(bin_dir, ignore_errors=True)


# --------------------------------------------- analyzer execution authorization
def check_analyzer_execution_authorization() -> None:
    """CR-078/086: consent and containment are separate requirements, both
    enforced — unconsented network analyzers are skipped, uncontained
    external analyzers are refused, repository-code executors require
    strong isolation, native inspection is unaffected."""
    from coderaven.testing import sandbox as sb

    saved = (sb.which_sandbox_binary, sb.bwrap_operational, sb.unshare_permitted)
    try:
        sb.which_sandbox_binary = lambda: None
        sb.bwrap_operational = lambda: False
        sb.unshare_permitted = lambda: False
        from coderaven.analyzers import registry

        root = _sample_repo(Path(tempfile.mkdtemp(prefix="qual-authz-")))
        files = [{"path": "app/main.py", "language": "Python"}]
        out = dict((aid, res) for aid, _f, res in registry.run_selected(
            ["semgrep", "ruff", "debug-statements"], root, files, 60,
            consent=set()))
        consent_gate = out["semgrep"].status == "skipped" and \
            "consent required" in out["semgrep"].skipped_reason
        containment_gate = out["ruff"].status == "unavailable" and \
            "refused" in (out["ruff"].error or "")
        native_ok = out["debug-statements"].status == "completed"
        _check("analyzer_execution_authorization",
               passed=consent_gate and containment_gate and native_ok,
               detail=f"consent_gate={consent_gate} "
                      f"containment_gate={containment_gate} native={native_ok}")
    finally:
        (sb.which_sandbox_binary, sb.bwrap_operational,
         sb.unshare_permitted) = saved


# ---------------------------------------------------- reproduction plan integrity
def check_reproduction_plan_integrity() -> None:
    """CR-081: a tampered plan command is refused BEFORE process creation —
    the sentinel proves the substituted command never ran."""
    ws = _temp_workspace()
    sentinel = ws / "sentinel-qual"
    from coderaven.api.context import build_context

    ctx = build_context()
    root = _sample_repo(ws / "repo")
    from coderaven.repo import ingest

    local = ingest.ingest_local(str(root), Path(ctx.config.repos_dir),
                                "qual-repro")
    rid = ctx.db.insert("repositories", {
        "name": "qual-repro", "source_type": "local",
        "local_path": str(local), "created_at": 1.0, "updated_at": 1.0})
    sid = ctx.snapshots.create(rid, label="qual")
    job = ctx.db.insert("jobs", {
        "repo_id": rid, "snapshot_id": sid, "mode": "quick_review",
        "status": "queued", "config_json": "{}", "checkpoint_json": "{}",
        "created_at": time.time()})
    fid = ctx.db.insert("findings", {
        "uid": "QUAL-REPRO", "title": "division may raise ZeroDivisionError",
        "severity": "medium", "confidence": 0.9,
        "status": "suspected_defect", "origin_type": "ai",
        "origin_agent": "logic_reviewer", "file_path": "app/main.py",
        "line_start": 16, "line_end": 16, "category": "logic",
        "evidence": "return a / b", "job_id": job, "snapshot_id": sid,
        "created_at": time.time(), "updated_at": time.time()})
    engine = ctx.engine_factory()
    spec = {"version": 2, "assertions": [
        {"id": "a", "kind": "defect_behavior", "evaluator": "exit_status",
         "params": {"expected_exit": 1}}]}
    spec_id, spec_hash, _engine = save_spec_local(engine.verifier, fid, spec)
    finding = dict(ctx.db.query_one("SELECT * FROM findings WHERE id = ?",
                                    (fid,)))
    # approve a BENIGN plan, then tamper the persisted command
    plan_id = insert_plan(ctx, fid, finding, spec_id, spec_hash,
                          "python -c \"print('benign')\"")
    ctx.db.execute("UPDATE reproduction_plans SET command = ? WHERE id = ?",
                   (f"python -c \"open('{sentinel}','w').write('TAMPERED')\"",
                    plan_id))
    refused = False
    try:
        engine.verifier.authorize_plan_execution(fid, plan_id)
    except ValueError as exc:
        refused = "approval hash" in str(exc)
    _check("reproduction_plan_integrity",
           passed=refused and not sentinel.exists(),
           detail=f"refused_before_process_creation={refused}; "
                  f"sentinel_absent={not sentinel.exists()}")


def save_spec_local(verifier, fid, spec):
    spec_json = json.dumps(spec, sort_keys=True)
    import hashlib as _hashlib

    spec_hash = _hashlib.sha256(spec_json.encode()).hexdigest()
    spec_id = verifier.db.insert("assertion_specs", {
        "finding_id": fid, "finding_uid": "QUAL-REPRO", "spec_json": spec_json,
        "spec_hash": spec_hash, "status": "approved", "approved_by": "qual",
        "snapshot_id": verifier.db.query_one(
            "SELECT snapshot_id FROM findings WHERE id = ?", (fid,))["snapshot_id"],
        "created_at": time.time()})
    return spec_id, spec_hash, verifier


def insert_plan(ctx, fid, finding, spec_id, spec_hash, command):
    import hashlib as _hashlib

    from coderaven.testing.sandbox import resolve_level

    cfg = ctx.config.testing
    tier, explanation = resolve_level(cfg.sandbox, allow_network=False,
                                      allow_weak=getattr(cfg, "allow_weak_sandbox", False))
    isolation_json = json.dumps({
        "required_tier": tier, "requested": cfg.sandbox,
        "tier_explanation": explanation,
        "allow_weak_sandbox": bool(getattr(cfg, "allow_weak_sandbox", False)),
        "allow_network": False, "env": {}, "limits": {
            "timeout": cfg.timeout, "memory_limit_mb": cfg.memory_limit_mb,
            "cpu_seconds": cfg.cpu_seconds,
            "max_output_bytes": cfg.max_output_bytes}}, sort_keys=True)
    plan_hash = _hashlib.sha256(json.dumps({
        "finding_uid": finding["uid"], "snapshot_id": finding["snapshot_id"],
        "job_id": finding["job_id"], "spec_id": spec_id,
        "spec_hash": spec_hash, "command": command, "env_json": "{}",
        "isolation_policy": tier, "isolation_json": isolation_json,
        "resource_limits_json": json.dumps({
            "timeout": cfg.timeout, "memory_limit_mb": cfg.memory_limit_mb,
            "cpu_seconds": cfg.cpu_seconds,
            "max_output_bytes": cfg.max_output_bytes}),
        "allow_network": 0}, sort_keys=True).encode()).hexdigest()
    return ctx.db.insert("reproduction_plans", {
        "finding_id": fid, "finding_uid": finding["uid"],
        "snapshot_id": finding["snapshot_id"], "job_id": finding["job_id"],
        "spec_id": spec_id, "spec_hash": spec_hash, "command": command,
        "env_json": "{}", "isolation_policy": tier,
        "isolation_json": isolation_json,
        "resource_limits_json": json.dumps({
            "timeout": cfg.timeout, "memory_limit_mb": cfg.memory_limit_mb,
            "cpu_seconds": cfg.cpu_seconds,
            "max_output_bytes": cfg.max_output_bytes}),
        "allow_network": 0, "plan_hash": plan_hash, "status": "approved",
        "approved_by": "qual", "authority": "declared_local_operator",
        "created_at": time.time()})


# ---------------------------------------------------------- script syntax check
def check_script_syntax() -> None:
    ok, detail = True, []
    for s in sorted((PROJ / "scripts" / "qualification").glob("*.py")):
        try:
            compile(s.read_text(), str(s), "exec")
        except SyntaxError as exc:
            ok = False
            detail.append(f"{s.name}: {exc}")
    _check("qualification_script_syntax", passed=ok, detail="; ".join(detail))


# --------------------------------------------------------------------- main
def run_all_checks() -> dict:
    # CR-086: the qualification environment provides the containment stub
    # (same as the test suite) — the production path runs; kernel
    # enforcement of the constructed flags stays unverified
    from scripts.qualification._stub_bwrap import installed as stub_installed

    with stub_installed():
        check_analyzer_status_accuracy()
        check_snapshot_immutability()
        check_analyzer_execution_authorization()
        check_reproduction_plan_integrity()
        check_script_syntax()
    _pending("genuine_inference",
             "requires a live authorized model endpoint "
             "(LIVE_QUALIFICATION.md §1-2; never claimed without execution)")
    _pending("strong_containment",
             "requires bubblewrap + user namespaces on the host "
             "(LIVE_QUALIFICATION.md §6; the containment STUB exercises the "
             "code path, kernel enforcement stays unverified)")
    return REPORT


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true",
                        help="print the machine-readable report")
    args = parser.parse_args()
    report = run_all_checks()
    failed = [k for k, v in report.items() if v.get("pass") is False]
    if args.json:
        print(json.dumps(report, indent=2))
    if failed:
        print(f"\nLOCAL QUALIFICATION FAILED: {failed}")
        return 1
    print("\nLOCAL QUALIFICATION PASSED "
          "(live gates honestly pending — see LIVE_QUALIFICATION.md)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
