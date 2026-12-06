"""CLI-based static analyzer integrations.

Each analyzer wraps a third-party tool through a bounded subprocess (argument
list, never a shell), parses its output into the common finding schema, and
reports honest status when the tool is missing, fails, or is interrupted.
"""
from __future__ import annotations

import re
from pathlib import Path
import uuid

from coderaven.analyzers.base import (
    STATUS_COMPLETED,
    STATUS_FAILED,
    STATUS_SKIPPED,
    STATUS_UNAVAILABLE,
    Analyzer,
    AnalyzerResult,
    Finding,
    parse_json_output,
    rel_path,
    run_tool,
    which_version,
)


def _mk_finding(tool: str, title: str, severity: str, confidence: float, **kw) -> Finding:
    return Finding(
        uid=f"{tool}-{uuid.uuid4().hex[:12]}", title=title[:300],
        severity=Finding.coerce_severity(severity), confidence=Finding.clamp_confidence(confidence),
        origin_type="analyzer", origin_tool=tool, **kw,
    )


class _CliAnalyzer(Analyzer):
    binary: list[str] = []
    default_timeout: int = 300

    def detect(self) -> tuple[bool, str | None]:
        return which_version(self.binary)

    def _unavailable(self) -> tuple[list[Finding], AnalyzerResult]:
        return [], AnalyzerResult(
            analyzer_id=self.id, status=STATUS_UNAVAILABLE,
            error=(f"{self.binary[0]} not found in the application environment "
                   f"or on PATH. Install: {self.install_hint}"))

    def _finish(self, findings: list[Finding], status: str, exit_code: int,
                stdout: str, stderr: str, duration: float, version: str | None,
                command: str) -> tuple[list[Finding], AnalyzerResult]:
        return findings, AnalyzerResult(
            analyzer_id=self.id, status=status, tool_version=version, command=command,
            exit_code=exit_code, stdout=stdout[-100_000:], stderr=stderr[-50_000:],
            duration_sec=duration, finding_count=len(findings))

    def _output_problem(self, data: object, container: type, code: int,
                        valid_codes: tuple[int, ...]) -> str | None:
        """CR-088: a tool run may only report `completed` when BOTH the exit
        code and the structured output honor the tool's documented contract.
        Malformed, missing or truncated output can NEVER establish a clean
        result or complete coverage — it is a FAILED run, honestly surfaced
        (propagated into qualification and evidence verification, where
        non-completed analyzers are inconclusive, never clean)."""
        if code not in valid_codes:
            return (f"exit code {code} violates the tool contract "
                    f"(valid: {list(valid_codes)})")
        if data is None:
            return ("structured output missing, malformed, truncated or "
                    "incomplete — a clean result cannot be established "
                    "(CR-088)")
        if not isinstance(data, container):
            return (f"unexpected output schema: expected {container.__name__}, "
                    f"got {type(data).__name__} (CR-088)")
        return None

    def _finish_failed(self, problem: str, code: int, stdout: str,
                       stderr: str, duration: float, version: str | None,
                       command: str) -> tuple[list[Finding], AnalyzerResult]:
        """CR-088: a contract violation is a FAILED run whose `error` field
        carries the accurate, surfaceable reason (propagated into
        qualification and evidence verification)."""
        return [], AnalyzerResult(
            analyzer_id=self.id, status=STATUS_FAILED, tool_version=version,
            command=command, exit_code=code, stdout=stdout[-100_000:],
            stderr=(stderr + "\n" + problem)[-50_000:],
            duration_sec=duration, finding_count=0, error=problem)

    def _tool_reported_errors(self, data: object) -> str:
        """CR-088: surface analyzer-reported scan errors (bandit `errors`,
        semgrep `errors`, pyright `summary` errors) without failing valid
        results."""
        if isinstance(data, dict) and data.get("errors"):
            return "\nanalyzer-reported errors: " + str(data["errors"])[:1500]
        return ""


class RuffAnalyzer(_CliAnalyzer):
    evidence_safe = True
    id = "ruff"
    name = "Ruff (Python lint/format)"
    languages = ["Python"]
    binary = ["ruff"]
    install_hint = "pip install ruff"

    def applicable(self, files: list[dict]) -> bool:
        return any(f.get("language") == "Python" for f in files)

    def run(self, root, files, timeout=None):
        timeout = timeout or self.default_timeout
        installed, version = self.detect()
        if not installed:
            return self._unavailable()
        code, stdout, stderr, dur = run_tool(
            ["ruff", "check", "--output-format", "json", "--no-cache", "."],
            root, timeout)
        findings: list[Finding] = []
        data = parse_json_output(stdout)
        # CR-088: ruff contract — exit 0 clean / 1 findings, ALWAYS a JSON
        # array (at least []); a parse failure is never a clean result
        problem = self._output_problem(data, list, code, (0, 1))
        if problem:
            return self._finish_failed(problem, code, stdout, stderr,
                                dur, version,
                                "ruff check --output-format json .")
        status = STATUS_COMPLETED
        if isinstance(data, list):
            for item in data:
                if not isinstance(item, dict):
                    continue
                findings.append(_mk_finding(
                    "ruff",
                    f"[{item.get('code')}] {item.get('message', '')}",
                    "low" if str(item.get("code", "")).startswith(("E", "W")) else "medium",
                    1.0,
                    file_path=rel_path(item.get("filename", ""), root),
                    line_start=item.get("location", {}).get("row") if isinstance(item.get("location"), dict) else None,
                    line_end=item.get("end_location", {}).get("row") if isinstance(item.get("end_location"), dict) else None,
                    evidence=None, category="lint",
                    explanation=str(item.get("message", "")),
                    repair_recommendation=((item.get("fix") or {}).get("applicability") and "Auto-fixable by ruff (--fix)") or None,
                ))
        return self._finish(findings, status, code, stdout, stderr, dur, version,
                            "ruff check --output-format json .")


class BanditAnalyzer(_CliAnalyzer):
    evidence_safe = True
    id = "bandit"
    name = "Bandit (Python security)"
    languages = ["Python"]
    binary = ["bandit"]
    install_hint = "pip install bandit"

    def applicable(self, files: list[dict]) -> bool:
        return any(f.get("language") == "Python" for f in files)

    def run(self, root, files, timeout=None):
        timeout = timeout or self.default_timeout
        installed, version = self.detect()
        if not installed:
            return self._unavailable()
        code, stdout, stderr, dur = run_tool(
            ["bandit", "-r", ".", "-f", "json", "-q", "-x", "venv,.venv,node_modules"],
            root, timeout)
        data = parse_json_output(stdout)
        findings: list[Finding] = []
        # CR-088: bandit contract — exit 0 clean / 1 findings; the JSON
        # object MUST carry the `results` key
        if isinstance(data, dict) and "results" not in data:
            data = None
        problem = self._output_problem(data, dict, code, (0, 1))
        if problem:
            return self._finish_failed(problem, code, stdout, stderr,
                                dur, version,
                                "bandit -r . -f json -q")
        status = STATUS_COMPLETED
        if isinstance(data, dict):
            sev_map = {"LOW": "low", "MEDIUM": "medium", "HIGH": "high"}
            conf_map = {"LOW": 0.4, "MEDIUM": 0.7, "HIGH": 0.9}
            for item in data.get("results", []):
                if not isinstance(item, dict):
                    continue
                snippet = str(item.get("code", "")).strip()
                findings.append(_mk_finding(
                    "bandit",
                    f"[{item.get('test_id')}] {item.get('issue_text', '')}",
                    sev_map.get(str(item.get("issue_severity", "")).upper(), "medium"),
                    conf_map.get(str(item.get("issue_confidence", "")).upper(), 0.5),
                    file_path=rel_path(item.get("filename", ""), root),
                    line_start=item.get("line_number"),
                    evidence=snippet[:2000], category="security",
                    explanation=f"Bandit test {item.get('test_id')}: {item.get('issue_text')}",
                    impact="See Bandit plugin documentation for this rule class.",
                ))
            tool_errors = self._tool_reported_errors(data)
            if tool_errors:
                stderr += "\n" + tool_errors
        return self._finish(findings, status, code, stdout, stderr, dur, version,
                            "bandit -r . -f json -q")


class SemgrepAnalyzer(_CliAnalyzer):
    evidence_safe = False
    id = "semgrep"
    name = "Semgrep (multi-language rules)"
    languages = ["Python", "JavaScript", "TypeScript", "Go", "Java", "Ruby", "PHP", "C"]
    binary = ["semgrep"]
    install_hint = "pip install semgrep; rules via 'semgrep --config <ruleset>'"
    needs_network = True   # default rulesets are fetched from the registry
    # CR-009: --config auto downloads rules from the semgrep registry and the
    # scan reveals repository file structure to the service.
    execution_risks = ["external_network"]
    risk_explanation = ("semgrep --config auto fetches rules from the external "
                        "registry and exposes repository structure to it")

    def applicable(self, files: list[dict]) -> bool:
        return any(f.get("language") in self.languages for f in files)

    def run(self, root, files, timeout=None):
        timeout = timeout or 600
        installed, version = self.detect()
        if not installed:
            return self._unavailable()
        code, stdout, stderr, dur = run_tool(
            ["semgrep", "scan", "--json", "--config", "auto", "--quiet", "--timeout", "30"],
            root, timeout, env_extra={"SEMGREP_SEND_METRICS": "off"})
        data = parse_json_output(stdout)
        findings: list[Finding] = []
        # CR-088: semgrep contract — exit 0/1 with a JSON object carrying
        # `results`; exit 2 is an ERROR (config/runtime), never completed;
        # analyzer-reported scan errors are surfaced
        if isinstance(data, dict) and "results" not in data:
            data = None
        problem = self._output_problem(data, dict, code, (0, 1))
        if problem:
            return self._finish_failed(problem, code, stdout, stderr,
                                dur, version,
                                "semgrep scan --json --config auto")
        status = STATUS_COMPLETED
        if isinstance(data, dict):
            sev_map = {"INFO": "info", "WARNING": "medium", "ERROR": "high"}
            for item in data.get("results", []):
                if not isinstance(item, dict):
                    continue
                check = item.get("check_id", "")
                extra = item.get("extra", {})
                lines = (item.get("start", {}) or {}).get("line")
                findings.append(_mk_finding(
                    "semgrep", f"[{check}] {extra.get('message', '')[:200]}",
                    sev_map.get(str(extra.get("severity", "")).upper(), "medium"), 0.8,
                    file_path=rel_path(item.get("path", ""), root),
                    line_start=lines,
                    line_end=(item.get("end", {}) or {}).get("line"),
                    evidence=str(extra.get("lines", ""))[:2000], category="security",
                    explanation=str(extra.get("message", "")),
                ))
            tool_errors = self._tool_reported_errors(data)
            if tool_errors:
                stderr += "\n" + tool_errors
        return self._finish(findings, status, code, stdout, stderr, dur, version,
                            "semgrep scan --json --config auto")


class EslintAnalyzer(_CliAnalyzer):
    evidence_safe = False
    id = "eslint"
    name = "ESLint (JavaScript/TypeScript lint)"
    languages = ["JavaScript", "TypeScript", "JavaScriptReact", "TypeScriptReact"]
    binary = ["eslint"]
    install_hint = "npm install --save-dev eslint (repo-local) or npm install -g eslint"
    # CR-009: ESLint loads and EXECUTES repository-controlled JS configuration
    # (eslint.config.js / .eslintrc, plugins from node_modules).
    execution_risks = ["repo_code"]
    risk_explanation = ("ESLint executes repository-controlled configuration and "
                        "plugins (eslint.config.js, node_modules) before linting")

    def applicable(self, files: list[dict]) -> bool:
        return any(f.get("language") in self.languages for f in files)

    def run(self, root, files, timeout=None):
        timeout = timeout or 300
        installed, version = self.detect()
        if not installed:
            return self._unavailable()
        code, stdout, stderr, dur = run_tool(
            ["eslint", ".", "--format", "json", "--no-error-on-unmatched-pattern"],
            root, timeout)
        data = parse_json_output(stdout)
        findings: list[Finding] = []
        # CR-088: eslint contract — exit 0 clean / 1 findings; JSON array
        problem = self._output_problem(data, list, code, (0, 1))
        if problem:
            return self._finish_failed(problem, code, stdout, stderr,
                                dur, version,
                                "eslint . --format json")
        status = STATUS_COMPLETED
        if isinstance(data, list):
            sev_map = {1: "low", 2: "medium"}
            for file_entry in data:
                if not isinstance(file_entry, dict):
                    continue
                for msg in file_entry.get("messages", []):
                    findings.append(_mk_finding(
                        "eslint", f"[{msg.get('ruleId')}] {msg.get('message', '')[:200]}",
                        sev_map.get(msg.get("severity", 1), "low"), 1.0,
                        file_path=rel_path(file_entry.get("filePath", ""), root),
                        line_start=msg.get("line"), line_end=msg.get("endLine"),
                        evidence=None, category="lint",
                        explanation=str(msg.get("message", "")),
                    ))
        return self._finish(findings, status, code, stdout, stderr, dur, version,
                            "eslint . --format json")


class TscAnalyzer(_CliAnalyzer):
    evidence_safe = True
    id = "tsc"
    name = "TypeScript compiler (type check)"
    languages = ["TypeScript", "TypeScriptReact"]
    binary = ["tsc"]
    install_hint = "npm install -g typescript (or repo-local devDependency)"

    def applicable(self, files: list[dict]) -> bool:
        return any(f.get("language") in self.languages for f in files)

    def run(self, root, files, timeout=None):
        timeout = timeout or 600
        if not (root / "tsconfig.json").exists():
            return [], AnalyzerResult(analyzer_id=self.id, status=STATUS_SKIPPED,
                                      skipped_reason="no tsconfig.json in repository")
        installed, version = self.detect()
        if not installed:
            return self._unavailable()
        code, stdout, stderr, dur = run_tool(
            ["tsc", "--noEmit", "--pretty", "false"], root, timeout)
        findings: list[Finding] = []
        # CR-088: tsc text contract — exit 0 clean / 1+ diagnostics; exit 2
        # (config/not-found errors) is a FAILURE; exit 1 REQUIRES at least
        # one parseable diagnostic line (an empty or garbled diagnostic
        # stream is an incomplete result, never a clean one)
        problem = self._output_problem(
            [] if code == 0 else findings, list, code, (0, 1))
        if code not in (0, 1):
            problem = (f"exit code {code} violates the tool contract "
                       "(valid: [0, 1])")
        pattern = re.compile(r"^(.+?)\((\d+),(\d+)\):\s+(error|warning)\s+(TS\d+):\s+(.*)$")
        matched_any = False
        for line in (stdout or "").splitlines()[:2000]:
            m = pattern.match(line.strip())
            if m:
                matched_any = True
                findings.append(_mk_finding(
                    "tsc", f"[{m.group(5)}] {m.group(6)[:200]}",
                    "medium" if m.group(4) == "error" else "low", 1.0,
                    file_path=rel_path(m.group(1), root), line_start=int(m.group(2)),
                    evidence=None, category="type_check", explanation=m.group(6)))
        if code == 1 and not matched_any:
            problem = ("exit code 1 (diagnostics) but no parseable diagnostic "
                       "lines — malformed, truncated or incomplete output "
                       "(CR-088)")
        if problem:
            return self._finish_failed(problem, code, stdout, stderr,
                                       dur, version,
                                       "tsc --noEmit --pretty false")
        status = STATUS_COMPLETED
        return self._finish(findings, status, code, stdout, stderr, dur, version,
                            "tsc --noEmit --pretty false")


class PyrightAnalyzer(_CliAnalyzer):
    evidence_safe = True
    id = "pyright"
    name = "Pyright (Python type check)"
    languages = ["Python"]
    binary = ["pyright"]
    install_hint = "npm install -g pyright or pip install pyright"

    def applicable(self, files: list[dict]) -> bool:
        return any(f.get("language") == "Python" for f in files)

    def run(self, root, files, timeout=None):
        timeout = timeout or 600
        installed, version = self.detect()
        if not installed:
            return self._unavailable()
        code, stdout, stderr, dur = run_tool(
            ["pyright", "--outputjson", "--level", "warning"], root, timeout)
        data = parse_json_output(stdout)
        findings: list[Finding] = []
        # CR-088: pyright contract — exit codes 0..7 (bit flags for
        # errors/warnings/information) with a JSON object carrying
        # generalDiagnostics + summary
        if isinstance(data, dict) and ("generalDiagnostics" not in data
                                       or "summary" not in data):
            data = None
        problem = self._output_problem(data, dict, code, tuple(range(8)))
        if problem:
            return self._finish_failed(problem, code, stdout, stderr,
                                dur, version,
                                "pyright --outputjson")
        status = STATUS_COMPLETED
        if isinstance(data, dict):
            sev_map = {"error": "medium", "warning": "low", "information": "info"}
            for diag in data.get("generalDiagnostics", []):
                findings.append(_mk_finding(
                    "pyright", f"[{diag.get('rule', 'pyright')}] {diag.get('message', '')[:200]}",
                    sev_map.get(str(diag.get("severity", "warning")).lower(), "low"), 1.0,
                    file_path=rel_path(diag.get("file", ""), root),
                    line_start=((diag.get("range", {}) or {}).get("start", {}) or {}).get("line", 0) + 1
                        if isinstance(diag.get("range"), dict) else None,
                    evidence=None, category="type_check",
                    explanation=str(diag.get("message", ""))[:1000]))
        return self._finish(findings, status, code, stdout, stderr, dur, version,
                            "pyright --outputjson")


class GitleaksAnalyzer(_CliAnalyzer):
    evidence_safe = True
    id = "gitleaks"
    name = "Gitleaks (credential detection)"
    languages = []
    binary = ["gitleaks"]
    install_hint = "https://github.com/gitleaks/gitleaks#installing (prebuilt binary)"

    def applicable(self, files: list[dict]) -> bool:
        return True  # secrets can appear in any file type

    def run(self, root, files, timeout=None):
        timeout = timeout or 600
        installed, version = self.detect()
        if not installed:
            return self._unavailable()
        # CR-087: the report is written to an EXECUTION-OWNED temporary
        # directory OUTSIDE the immutable snapshot — a unique, safe path that
        # can never overwrite or delete a legitimate repository file (1.0.7
        # wrote .coderaven-gitleaks.json INSIDE the analyzed repository and
        # deleted it afterwards). Nothing analyzer-generated can enter the
        # snapshot; the registry additionally validates the snapshot
        # fingerprint before and after analysis.
        import tempfile as _tempfile

        report_dir = Path(_tempfile.mkdtemp(prefix="coderaven-gitleaks-report-"))
        report = report_dir / "gitleaks-report.json"
        try:
            code, stdout, stderr, dur = run_tool(
                ["gitleaks", "detect", "--source", ".", "--report-format", "json",
                 "--report-path", str(report), "--no-git", "--redact", "-q"],
                root, timeout)
            data_text = ""
            try:
                data_text = report.read_text(encoding="utf-8", errors="replace") if report.exists() else ""
            finally:
                pass
        finally:
            import shutil as _shutil

            _shutil.rmtree(report_dir, ignore_errors=True)
        findings: list[Finding] = []
        # CR-088: gitleaks contract — exit 0 clean (with or without an
        # empty report), exit 1 leaks found (the JSON report list is then
        # REQUIRED evidence of a completed scan)
        data = parse_json_output(data_text or stdout)
        if code == 0 and data is None:
            data = []          # documented clean result: exit 0, no report
        problem = self._output_problem(data, list, code, (0, 1))
        if problem:
            return self._finish_failed(problem, code, stdout, stderr,
                                dur, version,
                                "gitleaks detect --no-git --redact")
        status = STATUS_COMPLETED
        if isinstance(data, list):
            for item in data:
                if not isinstance(item, dict):
                    continue
                rule = item.get("RuleID", "secret")
                findings.append(_mk_finding(
                    "gitleaks", f"Credential exposure: {rule}",
                    "critical", 0.95,
                    file_path=rel_path(str(item.get("File", "")), root),
                    line_start=item.get("StartLine"),
                    evidence="(redacted by gitleaks --redact)" if item.get("Secret") else None,
                    category="credential_exposure",
                    explanation=f"Gitleaks rule {rule}: {item.get('Description', '')}",
                    impact="Committed credentials can be harvested and abused.",
                    repair_recommendation="Rotate the credential immediately, purge it from history, and move secrets to environment variables or a secret manager."))
        return self._finish(findings, status, code, stdout, stderr, dur, version,
                            "gitleaks detect --no-git --redact")


class ShellcheckAnalyzer(_CliAnalyzer):
    evidence_safe = True
    id = "shellcheck"
    name = "ShellCheck (shell script lint)"
    languages = ["Shell"]
    binary = ["shellcheck"]
    install_hint = "apt install shellcheck / brew install shellcheck / choco install shellcheck"

    def applicable(self, files: list[dict]) -> bool:
        return any(f.get("language") == "Shell" for f in files)

    def run(self, root, files, timeout=None):
        timeout = timeout or 300
        installed, version = self.detect()
        if not installed:
            return self._unavailable()
        shell_files = [f["path"] for f in files if f.get("language") == "Shell"][:400]
        if not shell_files:
            return [], AnalyzerResult(analyzer_id=self.id, status=STATUS_SKIPPED,
                                      skipped_reason="no shell scripts")
        args = ["shellcheck", "-f", "json", "-x", *shell_files]
        code, stdout, stderr, dur = run_tool(args, root, timeout)
        data = parse_json_output(stdout)
        findings: list[Finding] = []
        # CR-088: shellcheck contract — exit 0 clean / 1 issues; exit 2/3
        # (syntax error, no files) are FAILURES, never completed
        problem = self._output_problem(data, list, code, (0, 1))
        if problem:
            return self._finish_failed(problem, code, stdout, stderr,
                                dur, version,
                                "shellcheck -f json -x <scripts>")
        status = STATUS_COMPLETED
        sev_map = {"style": "info", "info": "info", "warning": "low", "error": "medium"}
        if isinstance(data, list):
            for item in data:
                if isinstance(item, dict):
                    findings.append(_mk_finding(
                        "shellcheck", f"[SC{item.get('code')}] {item.get('message', '')[:200]}",
                        sev_map.get(str(item.get("level", "warning")), "low"), 1.0,
                        file_path=rel_path(str(item.get("file", "")), root),
                        line_start=item.get("line"), line_end=item.get("endLine"),
                        category="lint", explanation=str(item.get("message", ""))[:1000]))
        return self._finish(findings, status, code, stdout, stderr, dur, version,
                            "shellcheck -f json -x <scripts>")


class HadolintAnalyzer(_CliAnalyzer):
    evidence_safe = True
    id = "hadolint"
    name = "Hadolint (Dockerfile lint)"
    languages = ["Dockerfile"]
    binary = ["hadolint"]
    install_hint = "https://github.com/hadolint/hadolint#install (prebuilt binary)"

    def applicable(self, files: list[dict]) -> bool:
        return any((f.get("path").rsplit("/", 1)[-1].lower().startswith("dockerfile"))
                   for f in files)

    def run(self, root, files, timeout=None):
        timeout = timeout or 120
        installed, version = self.detect()
        if not installed:
            return self._unavailable()
        dockerfiles = [f["path"] for f in files
                       if f["path"].rsplit("/", 1)[-1].lower().startswith("dockerfile")][:50]
        if not dockerfiles:
            return [], AnalyzerResult(analyzer_id=self.id, status=STATUS_SKIPPED,
                                      skipped_reason="no Dockerfiles")
        code, stdout, stderr, dur = run_tool(["hadolint", "--format", "json", *dockerfiles], root, timeout)
        data = parse_json_output(stdout)
        findings: list[Finding] = []
        # CR-088: hadolint contract — exit 0 clean / 1 findings; JSON list
        problem = self._output_problem(data, list, code, (0, 1))
        if problem:
            return self._finish_failed(problem, code, stdout, stderr,
                                dur, version,
                                "hadolint --format json <Dockerfiles>")
        status = STATUS_COMPLETED
        sev_map = {"info": "info", "warning": "low", "error": "medium", "style": "info"}
        if isinstance(data, list):
            for item in data:
                if isinstance(item, dict):
                    findings.append(_mk_finding(
                        "hadolint", f"[DL{item.get('code')}] {item.get('message', '')[:200]}",
                        sev_map.get(str(item.get("level", "warning")), "low"), 1.0,
                        file_path=rel_path(str(item.get("file", "")), root),
                        line_start=item.get("line"), category="lint",
                        explanation=str(item.get("message", ""))[:1000]))
        return self._finish(findings, status, code, stdout, stderr, dur, version,
                            "hadolint --format json <Dockerfiles>")


class OsVScannerAnalyzer(_CliAnalyzer):
    id = "osv-scanner"
    name = "OSV-Scanner (dependency vulnerabilities)"
    languages = []
    binary = ["osv-scanner"]
    install_hint = "https://google.github.io/osv-scanner/installation/ (prebuilt binary)"
    needs_network = True
    execution_risks = ["external_network"]
    risk_explanation = ("OSV-Scanner queries the public OSV.dev service with "
                        "repository dependency names and versions")

    def applicable(self, files: list[dict]) -> bool:
        names = {f["path"].rsplit("/", 1)[-1] for f in files}
        return bool(names & {"package-lock.json", "yarn.lock", "pnpm-lock.yaml",
                             "requirements.txt", "poetry.lock", "Pipfile.lock",
                             "go.mod", "Cargo.lock", "pom.xml"})

    def run(self, root, files, timeout=None):
        timeout = timeout or 600
        installed, version = self.detect()
        if not installed:
            return self._unavailable()
        code, stdout, stderr, dur = run_tool(
            ["osv-scanner", "--format", "json", "--recursive", str(root)],
            root, timeout)
        data = parse_json_output(stdout)
        findings: list[Finding] = []
        # CR-088: osv-scanner contract — exit 0 clean / 1 vulnerabilities;
        # the JSON object MUST carry `results`
        if isinstance(data, dict) and "results" not in data:
            data = None
        problem = self._output_problem(data, dict, code, (0, 1))
        if problem:
            return self._finish_failed(problem, code, stdout, stderr,
                                dur, version,
                                "osv-scanner --format json --recursive")
        status = STATUS_COMPLETED
        if isinstance(data, dict):
            for result in data.get("results", []):
                for pkg in result.get("packages", []):
                    package = pkg.get("package", {})
                    for vuln in pkg.get("vulnerabilities", []):
                        severity = "high"
                        for sev in vuln.get("severity", []):
                            if "9" in str(sev.get("score", "")) or "critical" in str(sev.get("type", "")).lower():
                                severity = "critical"
                        findings.append(_mk_finding(
                            "osv-scanner",
                            f"Vulnerable dependency {package.get('name', '?')}@{package.get('version', '?')}: {vuln.get('id')}",
                            severity, 1.0,
                            file_path=result.get("source", {}).get("path"),
                            category="dependency_vulnerability",
                            explanation=str(vuln.get("summary", ""))[:1000] or vuln.get("id", ""),
                            impact=f"Known vulnerability {vuln.get('id')} affects {package.get('name')} {package.get('version')}.",
                            repair_recommendation=f"Upgrade {package.get('name')} to a fixed version (see https://osv.dev/vulnerability/{vuln.get('id')})."))
        return self._finish(findings, status, code, stdout, stderr, dur, version,
                            "osv-scanner --format json --recursive")


class PipAuditAnalyzer(_CliAnalyzer):
    evidence_safe = False
    id = "pip-audit"
    name = "pip-audit (Python dependency vulnerabilities)"
    languages = ["Python"]
    binary = ["pip-audit"]
    install_hint = "pip install pip-audit"
    needs_network = True
    execution_risks = ["external_network"]
    risk_explanation = ("pip-audit queries PyPI with repository dependency "
                        "names and versions")

    def applicable(self, files: list[dict]) -> bool:
        names = {f["path"].rsplit("/", 1)[-1] for f in files}
        return bool(names & {"requirements.txt", "requirements-dev.txt", "pyproject.toml", "Pipfile.lock"})

    def run(self, root, files, timeout=None):
        timeout = timeout or 600
        installed, version = self.detect()
        if not installed:
            return self._unavailable()
        req_files = [f["path"] for f in files
                     if f["path"].rsplit("/", 1)[-1].startswith("requirements")] or []
        if not req_files:
            return [], AnalyzerResult(analyzer_id=self.id, status=STATUS_SKIPPED,
                                      skipped_reason="no requirements*.txt manifest (pyproject-only projects unsupported by pip-audit without -r)")
        findings: list[Finding] = []
        all_stdout = ""
        all_stderr = ""
        status = STATUS_COMPLETED
        for req in req_files[:4]:
            code, stdout, _stderr, _dur = run_tool(
                ["pip-audit", "-r", req, "--format", "json", "--no-deps"], root, timeout)
            all_stdout += stdout[:50_000]
            all_stderr += _stderr[:20_000]
            data = parse_json_output(stdout)
            # CR-088: pip-audit contract — exit 0 clean / 1 vulnerabilities;
            # a JSON list is REQUIRED per manifest scan
            problem = self._output_problem(data, list, code, (0, 1))
            if problem:
                return self._finish_failed(problem, code, all_stdout,
                                           all_stderr, _dur, version,
                                           "pip-audit -r <requirements.txt> --format json")
            if isinstance(data, list):
                for item in data:
                    if not isinstance(item, dict) or not item.get("vulns"):
                        continue
                    for vuln in item["vulns"]:
                        fixes = vuln.get("fix_versions", [])
                        findings.append(_mk_finding(
                            "pip-audit",
                            f"Vulnerable dependency {item.get('name')}@{item.get('version')}: {vuln.get('id')}",
                            "high", 1.0,
                            file_path=req, category="dependency_vulnerability",
                            explanation=str(vuln.get("description", ""))[:1000] or vuln.get("id"),
                            impact=f"Known vulnerability {vuln.get('id')} in {item.get('name')} {item.get('version')}.",
                            repair_recommendation=f"Upgrade {item.get('name')} to {', '.join(map(str, fixes)) or 'a fixed version'} ({vuln.get('id')})."))
        return self._finish(findings, status, 0, all_stdout, all_stderr, 0, version,
                            "pip-audit -r <requirements.txt> --format json")


class NpmAuditAnalyzer(_CliAnalyzer):
    evidence_safe = False
    id = "npm-audit"
    name = "npm audit (Node dependency vulnerabilities)"
    languages = ["JavaScript", "TypeScript"]
    binary = ["npm"]
    install_hint = "install Node.js/npm (https://nodejs.org)"
    needs_network = True
    execution_risks = ["external_network"]
    risk_explanation = ("npm audit queries the public npm registry with "
                        "repository dependency names and versions")

    def applicable(self, files: list[dict]) -> bool:
        names = {f["path"].rsplit("/", 1)[-1] for f in files}
        return "package-lock.json" in names or "npm-shrinkwrap.json" in names

    def run(self, root, files, timeout=None):
        timeout = timeout or 600
        installed, version = self.detect()
        if not installed:
            return self._unavailable()
        code, stdout, stderr, dur = run_tool(
            ["npm", "audit", "--json", "--ignore-scripts"], root, timeout,
            env_extra={"npm_config_audit_level": "none"})
        data = parse_json_output(stdout)
        findings: list[Finding] = []
        # CR-088: npm audit contract — exit 0 clean / 1 vulnerabilities;
        # the JSON object MUST carry `vulnerabilities`
        if isinstance(data, dict) and "vulnerabilities" not in data:
            data = None
        problem = self._output_problem(data, dict, code, (0, 1))
        if problem:
            return self._finish_failed(problem, code, stdout, stderr,
                                dur, version,
                                "npm audit --json")
        status = STATUS_COMPLETED
        if isinstance(data, dict):
            vulns = data.get("vulnerabilities", {})
            sev_map = {"low": "low", "moderate": "medium", "high": "high", "critical": "critical", "info": "info"}
            if isinstance(vulns, dict):
                for name, info in vulns.items():
                    if not isinstance(info, dict):
                        continue
                    findings.append(_mk_finding(
                        "npm-audit",
                        f"Vulnerable npm package {name}: {', '.join(info.get('via', [])[:3]) if isinstance(info.get('via'), list) else info.get('via')}",
                        sev_map.get(str(info.get("severity", "moderate")), "medium"), 1.0,
                        file_path="package-lock.json", category="dependency_vulnerability",
                        explanation=f"npm audit severity={info.get('severity')}; fixAvailable={info.get('fixAvailable')}",
                        repair_recommendation="Run 'npm audit fix' (review the diff) or bump the affected packages to patched versions."))
        return self._finish(findings, status, code, stdout, stderr, dur, version,
                            "npm audit --json")


class RadonAnalyzer(_CliAnalyzer):
    evidence_safe = True
    id = "radon"
    name = "Radon (cyclomatic complexity)"
    languages = ["Python"]
    binary = ["radon"]
    install_hint = "pip install radon"

    def applicable(self, files: list[dict]) -> bool:
        return any(f.get("language") == "Python" for f in files)

    def run(self, root, files, timeout=None):
        timeout = timeout or 300
        installed, version = self.detect()
        if not installed:
            return self._unavailable()
        code, stdout, stderr, dur = run_tool(["radon", "cc", "-s", "-n", "C", "-j", "."], root, timeout)
        data = parse_json_output(stdout)
        findings: list[Finding] = []
        rank_sev = {"C": "low", "D": "medium", "E": "high", "F": "high"}
        if isinstance(data, dict):
            for path, blocks in data.items():
                for block in blocks:
                    rank = str(block.get("rank", ""))
                    if rank in rank_sev:
                        findings.append(_mk_finding(
                            "radon",
                            f"High cyclomatic complexity ({block.get('rank')}, score {block.get('complexity')}): {block.get('name')}",
                            rank_sev[rank], 1.0,
                            file_path=rel_path(path, root), line_start=block.get("lineno"),
                            line_end=block.get("endline"), category="complexity",
                            explanation=f"{block.get('type')} '{block.get('name')}' has cyclomatic complexity {block.get('complexity')}.",
                            impact="High complexity correlates with defect density and hampers maintainability.",
                            repair_recommendation="Split the function into smaller units; extract branches into helpers."))
        status = STATUS_COMPLETED if code == 0 else STATUS_FAILED
        return self._finish(findings, status, code, stdout, stderr, dur, version,
                            "radon cc -s -n C -j .")


class VultureAnalyzer(_CliAnalyzer):
    evidence_safe = True
    id = "vulture"
    name = "Vulture (dead code detection)"
    languages = ["Python"]
    binary = ["vulture"]
    install_hint = "pip install vulture"

    def applicable(self, files: list[dict]) -> bool:
        return any(f.get("language") == "Python" for f in files)

    def run(self, root, files, timeout=None):
        timeout = timeout or 300
        installed, version = self.detect()
        if not installed:
            return self._unavailable()
        code, stdout, stderr, dur = run_tool(["vulture", ".", "--min-confidence", "80"], root, timeout)
        findings: list[Finding] = []
        status = STATUS_COMPLETED if code in (0, 3) else STATUS_FAILED
        pattern = re.compile(r"^(.+?):(\d+):\s+(.*)\s+\((\d+)% confidence\)$")
        for line in stdout.splitlines()[:2000]:
            m = pattern.match(line.strip())
            if m:
                findings.append(_mk_finding(
                    "vulture", f"Unused code: {m.group(3)[:150]}",
                    "info", int(m.group(4)) / 100,
                    file_path=rel_path(m.group(1), root), line_start=int(m.group(2)),
                    category="dead_code", explanation=f"Vulture: {m.group(3)}",
                    impact="Dead code inflates maintenance cost and can hide defects.",
                    repair_recommendation="Remove the unused code or wire it into the intended path; keep API surface intentional."))
        return self._finish(findings, status, code, stdout, stderr, dur, version,
                            "vulture . --min-confidence 80")
