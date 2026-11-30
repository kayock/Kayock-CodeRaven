"""Release qualification (product spec §4/§15).

Checklist-based evaluation producing one of four verdicts:
  qualified | qualified_with_limitations | not_qualified | insufficient_evidence

The rule table below is published verbatim in docs/USER_MANUAL.md. No numeric
quality score is manufactured.
"""
from __future__ import annotations

import json
import re


class ReleaseQualification:
    def __init__(self, db, snapshot_service):
        self.db = db
        self.snap = snapshot_service

    def _detected_frameworks(self, snapshot_id: int) -> set[str]:
        """CR-029: mandatory runners = frameworks detectable from the immutable
        snapshot (manifest-driven, mirroring testing.runners.detect_frameworks)."""
        out: set[str] = set()
        paths = {f["path"] for f in self.snap.files(snapshot_id)}
        names = {p.rsplit("/", 1)[-1] for p in paths}
        if any(p.lower().endswith("test_*.py") or p.lower().endswith("_test.py")
               for p in paths) or {"pytest.ini", "pyproject.toml"} & {n.lower() for n in names}:
            out.add("pytest")
        if "setup.py" in names or any(p.lower().endswith("test_*.py") for p in paths):
            out.add("unittest")
        if "package.json" in names:
            try:
                pkg = json.loads(self._read(snapshot_id, "package.json", 20000) or "{}")
                deps = json.dumps(pkg.get("devDependencies", {})) + json.dumps(pkg.get("dependencies", {}))
                scripts = pkg.get("scripts", {}) or {}
                if "test" in scripts and "vitest" in deps:
                    out.add("vitest")
                if "test" in scripts and "jest" in deps:
                    out.add("jest")
                if "playwright" in deps:
                    out.add("playwright")
            except (ValueError, TypeError):
                pass
        return out

    # ------------------------------------------------------------- detection
    def _find(self, snapshot_id: int, names: tuple) -> list[str]:
        files = self.snap.files(snapshot_id)
        out = []
        for f in files:
            name = f["path"].rsplit("/", 1)[-1].lower()
            if name in names:
                out.append(f["path"])
        return out

    def _read(self, snapshot_id: int, path: str, limit: int = 8000) -> str:
        try:
            return self.snap.file_content(snapshot_id, path, max_bytes=limit)
        except (FileNotFoundError, OSError):
            return ""

    # ---------------------------------------------------------------- checks
    def evaluate(self, snapshot_id: int, job_id: int, tests_result: dict,
                 targets: list[str] | None = None, scope: str = "all",
                 exclusions: list[dict] | None = None,
                 required_roles: list[str] | None = None,
                 optional_runners: list[str] | None = None,
                 expected_role_work: list[dict] | None = None) -> dict:
        checks: list[dict] = []

        def add(cid: str, title: str, status: str, evidence: str = "") -> None:
            checks.append({"id": cid, "title": title, "status": status, "evidence": evidence[:500]})

        files = {f["path"] for f in self.snap.files(snapshot_id)}

        # 1. Version consistency
        version_files = {}
        for path, pattern in (
            ("VERSION", None), ("pyproject.toml", r'version\s*=\s*["\']([^"\']+)["\']'),
            ("package.json", r'"version"\s*:\s*"([^"]+)"'), ("setup.py", r'version\s*=\s*["\']([^"\']+)["\']'),
            ("Cargo.toml", r'version\s*=\s*["\']([^"\']+)["\']'),
        ):
            if path in files:
                content = self._read(snapshot_id, path)
                if pattern:
                    m = re.search(pattern, content)
                    if m:
                        version_files[path] = m.group(1)
                else:
                    version_files[path] = content.strip()[:40]
        if version_files:
            unique = set(version_files.values())
            if len(unique) == 1:
                add("version_consistency", "Version consistency across manifests", "pass",
                    f"{version_files}")
            else:
                add("version_consistency", "Version consistency across manifests", "fail",
                    f"conflicting versions: {version_files}")
        else:
            add("version_consistency", "Version declaration found", "warn",
                "no VERSION/pyproject/package.json version found")

        # 2. Dependency manifests
        manifests = self._find(snapshot_id, {"requirements.txt", "pyproject.toml", "package.json",
                                             "go.mod", "cargo.toml", "pom.xml", "gemfile"})
        add("dependency_manifest", "Dependency manifest present", "pass" if manifests else "fail",
            f"found: {manifests}" if manifests else "no dependency manifest detected")

        # 3. Packaging metadata
        packaging = self._find(snapshot_id, {"setup.py", "pyproject.toml", "package.json",
                                             "makefile", "cargo.toml"})
        docker = [p for p in files if p.lower().endswith("dockerfile") or
                  p.rsplit("/", 1)[-1].lower().startswith("dockerfile")]
        add("packaging", "Packaging/installation metadata", "pass" if (packaging or docker) else "warn",
            f"manifests={packaging} dockerfiles={docker}")

        # 4. Documentation
        docs = [p for p in files if p.lower() in ("readme.md", "readme", "readme.txt", "readme.rst")]
        add("documentation", "README / user documentation", "pass" if docs else "warn",
            f"found: {docs}" if docs else "no README found")

        # 5. Migrations (when a DB-backed project)
        migrations = [p for p in files if "migrations/" in p.lower() or "alembic" in p.lower()]
        add("migrations", "Database migration scripts present", "info",
            f"{len(migrations)} migration file(s)" if migrations else
            "none found (not applicable if the project has no database)")

        # 6. Entry point / startup
        startup = [p for p in files if p.lower() in ("main.py", "app.py", "server.py", "manage.py", "run.py")
                   or p.lower() == "package.json"]
        add("startup_entry", "Application entry point", "pass" if startup else "warn",
            f"candidates: {startup[:5]}")

        # 7. Test execution evidence — CR-002: exit codes, valid artifacts and
        # nonzero executed-test counts are all required; a successful secondary
        # runner must not conceal a failed required runner.
        runs = tests_result.get("runs", []) if isinstance(tests_result, dict) else []
        # CR-029: explicit mandatory/optional runner policy. Mandatory runners
        # are the frameworks DETECTED in the repository (manifest-driven) — a
        # passing secondary runner never compensates for a missing mandatory
        # one. Optional runners (operator-configured) generate limitations.
        KNOWN_OUTCOMES = {
            "passed", "failed_tests", "collection_error", "missing_dependency",
            "no_tests_collected", "skipped_tests_only", "interrupted",
            "invalid_result_artifact", "runner_unavailable", "skipped"}
        mandatory = set(self._detected_frameworks(snapshot_id))
        optional = set(optional_runners or []) - mandatory
        outcomes = []
        for r in runs:
            outcome = r.get("outcome")
            if not outcome:
                from coderaven.testing.runners import TestRunResult, classify_outcome
                outcome = classify_outcome(TestRunResult(
                    framework=r.get("framework", "?"), tier=r.get("tier", "unit"),
                    command=r.get("command", ""), exit_code=r.get("exit_code"),
                    status=r.get("status", "failed"), total=r.get("total"),
                    passed=r.get("passed"), failed=r.get("failed"),
                    skipped=r.get("skipped"), error=r.get("error")))
            if outcome not in KNOWN_OUTCOMES:
                # CR-029: unknown or inconsistent outcomes are rejected outright
                outcome = "invalid_result_artifact"
            # count consistency: exit 0 with failed>0, or counts not summing
            # to total, contradict the artifact
            total = r.get("total")
            if total is not None:
                s = (r.get("passed") or 0) + (r.get("failed") or 0) + (r.get("skipped") or 0)
                if s != total and outcome == "passed":
                    outcome = "invalid_result_artifact"
            if r.get("exit_code") == 0 and (r.get("failed") or 0) > 0 and outcome == "passed":
                outcome = "invalid_result_artifact"
            outcomes.append((r, outcome))
        ran_frameworks = {r.get("framework") for r, _o in outcomes}
        hard_failures = []
        evidence_runs = []
        limitations = []
        # mandatory runners that never produced a run at all
        for fw in sorted(mandatory - ran_frameworks):
            hard_failures.append(f"{fw}: mandatory runner produced NO run")
        for fw in sorted(optional - ran_frameworks):
            limitations.append(f"{fw}: optional runner not run — documented limitation")
        for r, outcome in outcomes:
            fw = r.get("framework", "?")
            if outcome == "runner_unavailable" or outcome == "skipped":
                if fw in mandatory:
                    hard_failures.append(
                        f"{fw}: MANDATORY runner unavailable/skipped ({(r.get('error') or 'no evidence')[:120]})")
                elif fw in optional:
                    limitations.append(f"{fw}: optional runner unavailable — documented limitation")
                continue
            if outcome == "passed":
                evidence_runs.append(f"{fw}: {r.get('passed')} passed / {r.get('total')} total")
            elif outcome == "failed_tests":
                hard_failures.append(f"{fw}: {r.get('failed')} test(s) FAILED (exit={r.get('exit_code')})")
            elif outcome == "collection_error":
                hard_failures.append(f"{fw}: collection/execution error (exit={r.get('exit_code')})")
            elif outcome == "missing_dependency":
                hard_failures.append(f"{fw}: missing dependency — tests could not run")
            elif outcome == "invalid_result_artifact":
                hard_failures.append(f"{fw}: invalid/inconsistent result artifact (exit={r.get('exit_code')})")
            elif outcome == "interrupted":
                hard_failures.append(f"{fw}: interrupted (timeout/cancel)")
            elif outcome == "no_tests_collected":
                hard_failures.append(f"{fw}: exit {r.get('exit_code')} but ZERO tests collected — no evidence")
            elif outcome == "skipped_tests_only":
                hard_failures.append(f"{fw}: all {r.get('total')} tests skipped — no evidence")
        # CR-029: unconditional qualification requires EVERY mandatory runner
        # to have produced genuine passing evidence
        passed_frameworks = {r.get("framework") for r, o in outcomes if o == "passed"}
        mandatory_ok = mandatory <= passed_frameworks
        if limitations:
            add("runner_limitations", "Optional runner limitations", "warn",
                "; ".join(limitations))
        if mandatory and not mandatory_ok:
            missing_ev = sorted(mandatory - passed_frameworks)
            add("tests", "Mandatory runner evidence", "fail",
                f"mandatory runner(s) without genuine passing evidence: {', '.join(missing_ev)}")
            fw = r.get("framework", "?")
            if outcome == "passed":
                evidence_runs.append(f"{fw}: {r.get('passed')} passed / {r.get('total')} total")
            elif outcome == "failed_tests":
                hard_failures.append(f"{fw}: {r.get('failed')} test(s) FAILED (exit={r.get('exit_code')})")
            elif outcome == "collection_error":
                hard_failures.append(f"{fw}: collection/execution error (exit={r.get('exit_code')})")
            elif outcome == "missing_dependency":
                hard_failures.append(f"{fw}: missing dependency — tests could not run")
            elif outcome == "invalid_result_artifact":
                hard_failures.append(f"{fw}: exit {r.get('exit_code')} but result artifact invalid/missing")
            elif outcome == "interrupted":
                hard_failures.append(f"{fw}: interrupted (timeout/cancel)")
            elif outcome == "no_tests_collected":
                hard_failures.append(f"{fw}: exit {r.get('exit_code')} but ZERO tests collected — no evidence")
            elif outcome == "skipped_tests_only":
                hard_failures.append(f"{fw}: all {r.get('total')} tests skipped — no evidence")
            # runner_unavailable / skipped → warn, not fail (tool absent ≠ repo failed)
        if tests_result.get("status") == "not_authorized":
            add("tests", "Test execution authorized and completed", "fail",
                "repository tests were NOT authorized for this job — functional behavior is unverified")
        elif not outcomes:
            add("tests", "Test execution evidence", "fail",
                f"no test run recorded (status={tests_result.get('status')})")
        elif hard_failures:
            add("tests", "Executed test runs", "fail", "; ".join(hard_failures))
        elif evidence_runs and mandatory_ok:
            add("tests", "Executed test runs", "pass",
                "; ".join(evidence_runs)
                + " — exit code 0, valid artifacts, nonzero executed counts; passing tests are "
                  "NOT proof of full functionality")
        else:
            add("tests", "Test execution evidence", "fail",
                "no run produced genuine passing-test evidence "
                "(all unavailable/skipped or mandatory runners without evidence)")

        # 8. Findings gate — CR-031/050: explicit risk-aware policy tested
        # across EVERY status in the authoritative vocabulary. Unresolved =
        # blocking for critical/high: verified and suspected defects,
        # human-review items, disputed, inconclusive AND unverified repairs
        # (a patch proposal is not a verified fix). accepted_risk counts as
        # resolved ONLY with recorded authority (CR-046: no anonymous
        # authority). verified_repair counts as resolved only with recorded
        # repair evidence; false_positive resolves the finding.
        gate_rows = self.db.query(
            "SELECT severity, status, COUNT(*) AS n FROM findings WHERE job_id = ? "
            "GROUP BY severity, status", (job_id,))
        blocking = []
        risk_authority = []
        for r in gate_rows:
            sev = (r["severity"] or "").lower()
            if sev not in ("critical", "high"):
                continue
            status = r["status"] or "suspected_defect"
            if status == "false_positive":
                continue
            if status == "verified_repair":
                # CR-050: a verified repair resolves the finding only with
                # recorded repair evidence
                rows_rep = self.db.query(
                    "SELECT verification_json, uid FROM findings WHERE job_id = ? "
                    "AND severity = ? AND status = 'verified_repair'", (job_id, sev))
                unevidenced = []
                for rr in rows_rep:
                    try:
                        vj = json.loads(rr["verification_json"] or "{}")
                    except (ValueError, TypeError):
                        vj = {}
                    adj = vj.get("manual_adjudication") or {}
                    if not (adj.get("evidence_note") or adj.get("justification")):
                        unevidenced.append(rr["uid"])
                if unevidenced:
                    blocking.append(
                        f"{sev}/verified_repair WITHOUT recorded evidence: {len(unevidenced)}")
                continue
            if status == "accepted_risk":
                rows_risk = self.db.query(
                    "SELECT verification_json, uid FROM findings WHERE job_id = ? "
                    "AND severity = ? AND status = 'accepted_risk'", (job_id, sev))
                missing_authority = []
                for rr in rows_risk:
                    try:
                        vj = json.loads(rr["verification_json"] or "{}")
                    except (ValueError, TypeError):
                        vj = {}
                    risk = vj.get("risk_acceptance") or {}
                    if not (risk.get("authorized_by") and risk.get("justification")):
                        missing_authority.append(rr["uid"])
                if missing_authority:
                    blocking.append(
                        f"{sev}/accepted_risk WITHOUT recorded authority: {len(missing_authority)}")
                else:
                    risk_authority.append(f"{sev}: {r['n']} accepted with recorded authority")
                continue
            # every other status on critical/high is unresolved → blocking
            blocking.append(f"{sev}/{status}: {r['n']}")
        if blocking:
            add("findings_gate", "Open critical/high findings", "fail", "; ".join(blocking))
        elif risk_authority:
            add("findings_gate", "Open critical/high findings", "warn",
                "accepted risks with recorded authority: " + "; ".join(risk_authority))
        else:
            add("findings_gate", "Open critical/high findings", "pass", "none blocking")

        # 9. Coverage honesty — CR-030: POSITIVE validation. Only explicitly
        # acceptable states qualify as complete; every other state (including
        # unknown/future states, 'excluded', 'unsupported') escapes nothing.
        # Expected scope derives from the immutable SNAPSHOT and the audit
        # policy — never merely from existing coverage records. Exclusions
        # require documented authorization; required role coverage is checked
        # separately from aggregate file coverage.
        # CR-052: verification_completed is VERIFICATION PROGRESS, never
        # inspection completeness — verifying a finding on a partially
        # examined file must not convert it into complete AI coverage
        COMPLETE_STATES = {"fully_examined"}
        authorized_exclusions = set()
        unauthorized_exclusion_reasons = []
        for exc in (exclusions or []):
            if exc.get("reason") and exc.get("authorized_by"):
                authorized_exclusions.add(exc.get("path_pattern"))
            else:
                unauthorized_exclusion_reasons.append(
                    f"{exc.get('path_pattern')}: missing reason/authorized_by")
        if targets:
            scope_paths = list(dict.fromkeys(targets))
        else:
            # snapshot-derived scope (immutable input), not coverage rows
            scope_paths = [f["path"] for f in self.snap.files(snapshot_id)]
        import fnmatch as _fnmatch

        def _excluded(path: str) -> bool:
            return any(_fnmatch.fnmatch(path, pat) or path == pat
                       for pat in authorized_exclusions)
        scope_paths = [p for p in scope_paths if not _excluded(p)]
        if not scope_paths:
            # CR-030: empty scope must never produce a vacuous success
            add("coverage", "AI inspection coverage", "fail",
                "EMPTY in-scope file set (or all files excluded) — coverage "
                "cannot be vacuously accepted")
            return self._verdict(checks)
        state_rows = self.db.query(
            "SELECT file_path, ai_state, agents_json, role_states_json "
                "FROM coverage WHERE job_id = ?", (job_id,))
        state_by_path = {r["file_path"]: r["ai_state"] for r in state_rows}
        missing_records = [p for p in scope_paths if p not in state_by_path]
        incomplete = [p for p in scope_paths
                      if state_by_path.get(p) not in COMPLETE_STATES]
        unsupported_states = sorted({
            state_by_path[p] for p in scope_paths
            if p in state_by_path and state_by_path[p] not in COMPLETE_STATES
            and state_by_path[p] not in ("not_examined", "analysis_failed",
                                         "partially_examined", "awaiting_verification",
                                         "excluded", "unsupported")})
        # CR-030: required role coverage, separate from file aggregation
        # (legacy check when no work matrix is supplied)
        role_gaps = []
        if required_roles and not expected_role_work:
            for role in required_roles:
                rows_role = [r for r in state_rows
                             if role in json.loads(r["agents_json"] or "[]")]
                if not rows_role:
                    role_gaps.append(f"role '{role}' recorded no file reviews")
        if unauthorized_exclusion_reasons:
            add("coverage", "Coverage exclusions", "fail",
                "unauthorized exclusions: " + "; ".join(unauthorized_exclusion_reasons))
        elif missing_records:
            add("coverage", "AI inspection coverage", "fail",
                f"{len(missing_records)} in-scope file(s) have NO coverage record "
                "(missing records are never interpreted as complete coverage)")
        elif unsupported_states:
            add("coverage", "AI inspection coverage", "fail",
                f"unsupported coverage state(s) present: {', '.join(unsupported_states)} "
                "— only explicitly validated complete states are accepted")
        elif incomplete:
            status_word = "fail" if scope == "all" else "warn"
            add("coverage", "AI inspection coverage", status_word,
                f"{len(incomplete)}/{len(scope_paths)} in-scope file(s) not fully examined "
                f"(scope='{scope}') — the audit is explicitly partial")
        elif role_gaps:
            add("coverage", "Required role coverage", "fail",
                "; ".join(role_gaps) + " — aggregate file coverage does not "
                "establish per-role inspection")
        else:
            add("coverage", "AI inspection coverage", "pass",
                f"all {len(scope_paths)} in-scope file(s) in an explicitly accepted "
                "complete state"
                + (f"; required roles covered: {', '.join(required_roles)}"
                   if required_roles else ""))

        # CR-039: the role work matrix is an INDEPENDENT check evaluated
        # whenever a persisted plan exists — aggregate file completeness (or
        # its absence) must never conceal missing specialist coverage.
        # CR-066: derive expected work from the immutable audit plan when the
        # caller did not supply it; a plan with assigned roles but NO persisted
        # work matrix must BLOCK qualification rather than skip the check
        if not expected_role_work:
            try:
                cp = json.loads((self.db.query_one(
                    "SELECT checkpoint_json FROM jobs WHERE id = ?",
                    (job_id,)) or {"checkpoint_json": "{}"})["checkpoint_json"] or "{}")
                planned_roles = ((cp.get("prepare") or {}).get("agents")) or []
                if planned_roles:
                    expected_role_work = [
                        {"role": rk, "paths": None} for rk in planned_roles]
                else:
                    # no roles planned for this audit — there is no mandatory
                    # matrix to verify (explicitly nothing planned)
                    expected_role_work = []
            except (ValueError, TypeError, KeyError):
                pass
        if expected_role_work is None:
            add("role_work_matrix", "Mandatory role work matrix", "fail",
                "expected role work matrix missing — mandatory inspection "
                "cannot be verified, qualification blocked (CR-066)")
        elif expected_role_work:
            # validate ACTUAL work against the PERSISTED role-by-file
            # work-unit matrix derived from the audit plan. A role assigned
            # 100 files that inspected 1 has 99 MISSING units — aggregate
            # completion by other roles conceals nothing. Failed or partial
            # agent activity records no review for the path, so it counts as
            # missing (it can never satisfy completion). Authorized
            # exclusions and specialist sub-scopes are legitimately absent.
            agents_by_path, roles_by_path = {}, {}
            for r in state_rows:
                try:
                    agents_by_path[r["file_path"]] = set(
                        json.loads(r["agents_json"] or "[]"))
                except (ValueError, TypeError):
                    agents_by_path[r["file_path"]] = set()
                try:
                    rs = json.loads(r["role_states_json"] or "{}") \
                        if "role_states_json" in r.keys() else {}
                    roles_by_path[r["file_path"]] = rs if isinstance(rs, dict) else {}
                except (ValueError, TypeError):
                    roles_by_path[r["file_path"]] = {}

            def _role_done(path: str, role: str) -> bool:
                """CR-051/066: THIS role's completion for THIS file, from its
                own independently recorded per-role state ONLY. Missing role
                evidence stays unverified — the aggregate membership signal
                (agents_json + file state) is NEVER consulted, so migration,
                recovery or legacy rows cannot manufacture completion."""
                rs = roles_by_path.get(path) or {}
                if role in rs:
                    return bool(rs[role].get("fully"))
                return False

            matrix_gaps = []
            matrix_ok = []
            scope_paths_for_matrix = list(scope_paths)
            for unit in expected_role_work:
                role = unit.get("role")
                # CR-066: units derived from the immutable audit plan without
                # an explicit path list cover the ENTIRE in-scope target set —
                # an empty path list must never pass vacuously
                expected_paths = sorted(set(unit.get("paths")
                                            or scope_paths_for_matrix))
                if not expected_paths:
                    continue
                missing = []
                for p in expected_paths:
                    if _excluded(p):
                        # authorized exclusion (documented reason + authority):
                        # never expected work, regardless of coverage state
                        continue
                    state = state_by_path.get(p)
                    if state is None:
                        missing.append(p)
                        continue
                    if state in ("excluded", "unsupported"):
                        missing.append(p)
                        continue
                    if _role_done(p, role):
                        continue
                    missing.append(p)
                if missing:
                    matrix_gaps.append(
                        f"role '{role}': {len(missing)}/{len(expected_paths)} "
                        f"assigned file(s) NOT inspected by this role "
                        f"(e.g. {missing[0]})")
                else:
                    matrix_ok.append(
                        f"{role}: {len(expected_paths)} unit(s) completed")
            if matrix_gaps:
                add("role_work_matrix", "Required role work matrix", "fail",
                    "; ".join(matrix_gaps) + " — the audit must not qualify "
                    "unconditionally with missing specialist work")
            else:
                add("role_work_matrix", "Required role work matrix", "pass",
                    "; ".join(matrix_ok) + " — every persisted work unit completed")

        return self._verdict(checks)

    @staticmethod
    def _verdict(checks: list[dict]) -> dict:
        failed = [c["id"] for c in checks if c["status"] == "fail"]
        warned = [c["id"] for c in checks if c["status"] == "warn"]
        non_test_fails = [f for f in failed if f != "tests"]
        if failed and non_test_fails:
            # CR-005: actual failed mandatory checks always win — an unrelated
            # missing test authorization cannot conceal them.
            verdict = "not_qualified"
            rationale = f"Failed checks: {', '.join(failed)}."
        elif failed and "tests" in failed and tests_unauthorized(checks):
            verdict = "insufficient_evidence"
            rationale = ("Functional verification could not be performed because repository test "
                         "execution was not authorized; qualification cannot be decided from "
                         "static evidence alone.")
        elif failed:
            verdict = "not_qualified"
            rationale = f"Failed checks: {', '.join(failed)}."
        elif warned:
            verdict = "qualified_with_limitations"
            rationale = f"All mandatory checks passed with limitations: {', '.join(warned)}."
        else:
            verdict = "qualified"
            rationale = "All qualification checks passed. Passing tests are not proof of complete functionality; see the audit report for residual risk."
        return {"verdict": verdict, "rationale": rationale, "checks": checks}


def tests_unauthorized(checks: list[dict]) -> bool:
    for c in checks:
        if c["id"] == "tests" and "NOT authorized" in (c.get("evidence") or ""):
            return True
    return False
