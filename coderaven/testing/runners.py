"""Repository test runners: pytest, unittest, jest, vitest, playwright.

Framework detection is manifest-driven. Tests run on an isolated copy of the
snapshot inside the sandbox; results record the exact command, exit code,
counts, durations, environment and sandbox mode. Output files are persisted.

Honesty notes baked in:
  - "tests passed" never implies full functional correctness
  - tier (unit/integration/e2e) is derived from location/markers and recorded
    as a heuristic, not ground truth
  - mocked vs live integration distinction: pytest markers, file naming, and
    network sandbox mode are recorded so readers can judge
"""
from __future__ import annotations

import json
import os
import logging
import re
import sys
import shutil
import time
from tempfile import mkdtemp
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path

from coderaven.core.cancel import CancelToken, NullCancelToken
from coderaven.testing.sandbox import SandboxRefused, run_sandboxed

log = logging.getLogger("coderaven.testing.runners")

# CR-002: explicit execution outcomes. A nonzero exit code with missing or
# zero parsed failure counts is NOT success — every run is classified.
OUTCOME_PASSED = "passed"
OUTCOME_FAILED_TESTS = "failed_tests"
OUTCOME_COLLECTION_ERROR = "collection_error"
OUTCOME_MISSING_DEPENDENCY = "missing_dependency"
OUTCOME_NO_TESTS = "no_tests_collected"
OUTCOME_SKIPPED_TESTS = "skipped_tests_only"
OUTCOME_INTERRUPTED = "interrupted"
OUTCOME_INVALID_ARTIFACT = "invalid_result_artifact"
OUTCOME_UNAVAILABLE = "runner_unavailable"
OUTCOME_SKIPPED = "skipped"

_MISSING_DEP_RE = re.compile(
    r"(ModuleNotFoundError|ImportError|No module named|Cannot find module|"
    r"ERR_MODULE_NOT_FOUND|Cannot find package)", re.I)


@dataclass
class TestRunResult:
    framework: str
    tier: str
    command: str
    exit_code: int | None
    status: str                 # completed | skipped | failed | interrupted | cancelled
    total: int | None = None
    passed: int | None = None
    failed: int | None = None
    skipped: int | None = None
    duration_sec: float = 0.0
    sandbox_mode: str = ""
    sandbox_level: str = ""
    stdout_path: str | None = None
    stderr_path: str | None = None
    coverage_json: str | None = None
    env_json: str | None = None
    error: str | None = None
    outcome: str | None = None
    # CR-056..058/065: authoritative execution provenance
    output_truncated: bool = False
    snapshot_id: int | None = None
    runner_id: str | None = None
    artifact_hashes_json: str | None = None
    run_row_id: int | None = None
    # CR-070/077: approved-plan binding and execution chronology
    plan_id: int | None = None
    started_at: float | None = None
    completed_at: float | None = None

    def to_dict(self) -> dict:
        return self.__dict__.copy()


def classify_outcome(result: TestRunResult, stderr_tail: str = "") -> str:
    """CR-002: classify a run from exit code, counts, artifact validity and
    error signatures. Never treats a failed command as success."""
    if result.status in ("skipped", "cancelled"):
        if result.error and "cancel" in (result.error or "").lower():
            return OUTCOME_INTERRUPTED
        return (result.error and "unavailable" in (result.error or "").lower() \
            and OUTCOME_UNAVAILABLE) or OUTCOME_SKIPPED
    if result.status == "interrupted" or result.exit_code == 124:
        return OUTCOME_INTERRUPTED
    if result.error and ("SandboxRefused" in result.error or "sandbox policy" in result.error):
        return OUTCOME_UNAVAILABLE
    collected = result.total is not None and result.total > 0
    counts_valid = result.total is not None
    combined = (result.error or "") + stderr_tail
    if result.exit_code != 0 and _MISSING_DEP_RE.search(combined) and not collected:
        return OUTCOME_MISSING_DEPENDENCY
    if result.exit_code == 0 and counts_valid and collected and (result.failed or 0) == 0:
        if (result.skipped or 0) == result.total:
            return OUTCOME_SKIPPED_TESTS
        return OUTCOME_PASSED
    if result.exit_code == 0 and counts_valid and not collected:
        # exit 0 but zero tests collected — no evidence (CR-002)
        return OUTCOME_NO_TESTS
    if result.exit_code != 0 and counts_valid and collected and (result.failed or 0) == 0:
        # nonzero exit with parsed-but-zero failures: command failed in a way
        # the artifact did not capture (CR-002 core case) — treat as failed
        return OUTCOME_FAILED_TESTS if result.failed == 0 and result.error is None \
            else OUTCOME_COLLECTION_ERROR
    if result.exit_code != 0 and not counts_valid:
        # runner failed before producing a valid artifact
        if _MISSING_DEP_RE.search(combined):
            return OUTCOME_MISSING_DEPENDENCY
        if "no tests ran" in combined.lower() or "collected 0 items" in combined.lower():
            return OUTCOME_NO_TESTS
        return OUTCOME_COLLECTION_ERROR
    if result.exit_code != 0 and counts_valid and (result.failed or 0) > 0:
        return OUTCOME_FAILED_TESTS
    if result.exit_code == 0 and not counts_valid and result.stdout_path:
        # ran but artifact missing/unparseable
        return OUTCOME_INVALID_ARTIFACT
    return OUTCOME_COLLECTION_ERROR


_PLAYWRIGHT_CONFIG = re.compile(r"playwright\.config\.(?:js|ts|mjs|mts|cjs|cts)$")


def repository_test_files(root: Path):
    for cwd, dirs, files in os.walk(root):
        dirs[:] = sorted(name for name in dirs if name not in {
            ".git", "node_modules", "venv", ".venv", "__pycache__",
        })
        for filename in files:
            yield (Path(cwd) / filename).relative_to(root).as_posix()


def playwright_configs(paths):
    return sorted((path for path in paths if _PLAYWRIGHT_CONFIG.fullmatch(path.rsplit("/", 1)[-1])
                   and not {"node_modules", ".git", ".venv", "venv"}.intersection(path.split("/")[:-1])),
                  key=lambda path: (path.count("/"), path))


def frameworks_for_files(paths, read_file) -> list[str]:
    """Shared runner and qualification inventory contract."""
    paths = set(paths)
    filenames = {path.rsplit("/", 1)[-1] for path in paths}
    prefix_test = any(name.startswith("test_") and name.endswith(".py") for name in filenames)
    out = []
    if prefix_test or any(name.endswith("_test.py") for name in filenames) or paths & {
        "pytest.ini", "pyproject.toml",
    }:
        out.append("pytest")
    if prefix_test or "setup.py" in paths:
        out.append("unittest")
    deps = ""
    scripts = {}
    if "package.json" in paths:
        try:
            pkg = json.loads(read_file("package.json"))
            if isinstance(pkg, dict):
                scripts = pkg.get("scripts") or {}
                deps = json.dumps(pkg.get("devDependencies", {})) + json.dumps(pkg.get("dependencies", {}))
        except (ValueError, OSError):
            pass
    for framework in ("vitest", "jest"):
        if isinstance(scripts, dict) and "test" in scripts and framework in deps:
            out.append(framework)
    if "playwright" in deps or playwright_configs(paths):
        out.append("playwright")
    return out


def detect_frameworks(root: Path) -> list[str]:
    """Detect runnable frameworks from manifests present in the tree."""
    def read_file(path):
        with (root / path).open(encoding="utf-8", errors="replace") as stream:
            return stream.read(20_000)

    return frameworks_for_files(repository_test_files(root), read_file)


def classify_tier(path: str, framework: str) -> str:
    lowered = path.lower()
    if "e2e" in lowered or framework == "playwright":
        return "e2e"
    if "integration" in lowered:
        return "integration"
    return "unit"


def _persist_output(dir_path: Path, framework: str, stdout: str, stderr: str) -> tuple[str, str]:
    out_file = dir_path / f"{framework}-stdout.log"
    err_file = dir_path / f"{framework}-stderr.log"
    out_file.write_text(stdout, encoding="utf-8", errors="replace")
    err_file.write_text(stderr, encoding="utf-8", errors="replace")
    return str(out_file), str(err_file)


def _parse_pytest_counts(root: Path, framework: str) -> tuple[int | None, ...]:
    """Parse the pytest junit xml produced next to the run (aggregates all suites)."""
    xml_path = root / f".coderaven-{framework}-junit.xml"
    try:
        tree = ET.parse(xml_path)  # nosec B314 - junit xml produced by our own sandboxed run; modern expat blocks entity expansion
        root_el = tree.getroot()
        suites = [root_el] if root_el.tag == "testsuite" else list(root_el.iter("testsuite"))
        if not suites:
            return None, None, None, None
        tests = failures = skipped = 0
        for suite in suites:
            tests += int(float(suite.get("tests", 0) or 0))
            failures += int(float(suite.get("failures", 0) or 0)) + int(float(suite.get("errors", 0) or 0))
            skipped += int(float(suite.get("skipped", 0) or 0))
        passed = max(0, tests - failures - skipped)
        return tests, passed, failures, skipped
    except (ET.ParseError, OSError, ValueError):
        return None, None, None, None
    finally:
        xml_path.unlink(missing_ok=True)


def _parse_unittest_summary(stderr: str) -> tuple[int | None, int | None, int | None]:
    m = re.search(r"Ran (\d+) tests?\s+in ([\d.]+)s", stderr)
    if not m:
        return None, None, None
    total = int(m.group(1))
    ok = "OK" in stderr.splitlines()[-1] if stderr.splitlines() else False
    failed = 0 if ok else None
    if not ok:
        m2 = re.search(r"FAILED \(failures=(\d+)(?:, errors=(\d+))?\)", stderr)
        if m2:
            failed = int(m2.group(1)) + int(m2.group(2) or 0)
        else:
            failed = total
    return total, max(0, total - (failed or 0)), failed


class TestRunner:
    def __init__(self, cfg_testing, snapshots_root: str, work_dir: str, output_dir: str, db=None):
        self.cfg = cfg_testing
        self.snapshots_root = Path(snapshots_root)
        self.work_dir = Path(work_dir) / "test-runs"
        self.work_dir.mkdir(parents=True, exist_ok=True)
        self.output_dir = Path(output_dir)
        self.db = db

    def run_all(self, snapshot_id: int, job_id: int, allow_network: bool,
                cancel_token: CancelToken | None = None) -> list[TestRunResult]:
        """Run every detected framework once. Caller must have verified that
        test execution was authorized for this job. Cancellation is observed
        continuously via the token (CR-008): between frameworks, inside the
        sandbox supervisor, and it terminates the process group."""
        import shutil as _shutil

        token = cancel_token or NullCancelToken()
        source = self.snap_source(snapshot_id)
        if source is None:
            return [TestRunResult(framework="(none)", tier="unit", command="",
                                  exit_code=None, status="skipped",
                                  error=f"snapshot {snapshot_id} not materialized")]
        run_dir = Path(mkdtemp(prefix=f"job-{job_id}-", dir=self.work_dir))
        copy_dir = run_dir / "worktree"
        try:
            _shutil.copytree(source, copy_dir, symlinks=False)
        except BaseException:
            _shutil.rmtree(run_dir, ignore_errors=True)
            raise
        results = []
        frameworks = detect_frameworks(copy_dir)
        for framework in frameworks:
            if token.cancelled:
                result = TestRunResult(framework=framework, tier="unit", command="",
                                       exit_code=None, status="cancelled",
                                       error="job cancelled before execution")
                result.outcome = OUTCOME_INTERRUPTED
                results.append(result)
                self.persist(job_id, result)
                continue
            handler = getattr(self, f"_run_{framework}", None)
            if handler is None:
                continue
            try:
                result = handler(copy_dir, run_dir, allow_network, token)
                result.outcome = classify_outcome(result)
            except SandboxRefused as exc:
                result = TestRunResult(framework=framework, tier="unit", command="",
                                       exit_code=None, status="skipped", error=str(exc)[:400])
                result.outcome = OUTCOME_UNAVAILABLE
            except Exception as exc:  # runner crash must not kill the audit
                log.exception("test runner %s crashed", framework)
                result = TestRunResult(framework=framework, tier="unit", command="",
                                       exit_code=None, status="failed",
                                       error=f"{type(exc).__name__}: {exc}")
                result.outcome = OUTCOME_COLLECTION_ERROR
            results.append(result)
            self.persist(job_id, result)
        if token.cancelled:
            for framework in detect_frameworks(copy_dir)[len(results):]:
                result = TestRunResult(framework=framework, tier="unit", command="",
                                       exit_code=None, status="cancelled",
                                       error="job cancelled before execution")
                result.outcome = OUTCOME_INTERRUPTED
                results.append(result)
        if not results:
            results.append(TestRunResult(framework="(none)", tier="unit", command="",
                                         exit_code=None, status="skipped",
                                         error="no supported test framework detected in the repository"))
        return results

    def snap_source(self, snapshot_id: int) -> Path | None:
        candidate = self.snapshots_root / str(snapshot_id)
        return candidate if candidate.is_dir() else None

    # ------------------------------------------------------------ frameworks
    def _run_pytest(self, root: Path, run_dir: Path, allow_network: bool,
                    token=None) -> TestRunResult:
        tier_files = [p for p in root.rglob("test_*.py")] + list(root.rglob("*_test.py"))
        tier = classify_tier(",".join(str(p) for p in tier_files[:20]), "pytest")
        args = [sys.executable, "-m", "pytest", "--junitxml", ".coderaven-pytest-junit.xml",
                "-q", "--no-header", "--ignore=venv", "--ignore=.venv", "-p", "no:cacheprovider"]
        res = run_sandboxed(args, root, timeout=self.cfg.timeout,
                            memory_mb=self.cfg.memory_limit_mb, cpu_seconds=self.cfg.cpu_seconds,
                            mode=self.cfg.sandbox, allow_network=allow_network,
                            allow_weak=getattr(self.cfg, "allow_weak_sandbox", False),
                            cancel_token=token,
                            max_output=self.cfg.max_output_bytes)
        total, passed, failed, skipped = _parse_pytest_counts(root, "pytest")
        out_path, err_path = _persist_output(run_dir, "pytest", res.get("stdout", ""), res.get("stderr", ""))
        return TestRunResult(
            framework="pytest", tier=tier, command=res.get("command", ""),
            exit_code=res.get("exit_code"), status=res.get("status", "failed"),
            total=total, passed=passed, failed=failed, skipped=skipped,
            duration_sec=res.get("duration", 0.0), sandbox_mode=res.get("sandbox_mode", ""),
            stdout_path=out_path, stderr_path=err_path,
            coverage_json=json.dumps(res.get("limits", {})),
            env_json=json.dumps({"python": sys.version.split()[0]}),
            error=res.get("error"))

    def _run_unittest(self, root: Path, run_dir: Path, allow_network: bool,
                      token=None) -> TestRunResult:
        args = [sys.executable, "-m", "unittest", "discover", "-s", ".", "-v"]
        res = run_sandboxed(args, root, timeout=self.cfg.timeout,
                            memory_mb=self.cfg.memory_limit_mb, cpu_seconds=self.cfg.cpu_seconds,
                            mode=self.cfg.sandbox, allow_network=allow_network,
                            allow_weak=getattr(self.cfg, "allow_weak_sandbox", False),
                            cancel_token=token,
                            max_output=self.cfg.max_output_bytes)
        total, passed, failed = _parse_unittest_summary(res.get("stderr", "") + res.get("stdout", ""))
        out_path, err_path = _persist_output(run_dir, "unittest", res.get("stdout", ""), res.get("stderr", ""))
        return TestRunResult(
            framework="unittest", tier="unit", command=res.get("command", ""),
            exit_code=res.get("exit_code"), status=res.get("status", "failed"),
            total=total, passed=passed, failed=failed,
            duration_sec=res.get("duration", 0.0), sandbox_mode=res.get("sandbox_mode", ""),
            stdout_path=out_path, stderr_path=err_path, error=res.get("error"))

    def _run_node_framework(self, root: Path, run_dir: Path, allow_network: bool,
                            token, framework: str) -> TestRunResult:
        if not (root / "node_modules").exists():
            return TestRunResult(
                framework=framework, tier="unit", command="", exit_code=None,
                status="skipped",
                error="node_modules not present; 'npm install' requires network access which "
                      "is disabled by default — install dependencies first and re-run")
        args = ["npx", "--no-install", framework, "run", "--silent"] if framework == "vitest" else \
               ["npx", "--no-install", framework, "--ci", "--silent"]
        res = run_sandboxed(args, root, timeout=self.cfg.timeout,
                            memory_mb=self.cfg.memory_limit_mb, cpu_seconds=self.cfg.cpu_seconds,
                            mode=self.cfg.sandbox, allow_network=allow_network,
                            allow_weak=getattr(self.cfg, "allow_weak_sandbox", False),
                            cancel_token=token,
                            max_output=self.cfg.max_output_bytes)
        out_path, err_path = _persist_output(run_dir, framework, res.get("stdout", ""), res.get("stderr", ""))
        summary = res.get("stdout", "")[-3000:]
        m = re.search(r"(?:Tests|Test Files)\s*:?\s*(\d+)\s*(?:passed|failed)", summary)
        total = int(m.group(1)) if m else None
        m2 = re.search(r"(\d+)\s*failed", summary)
        failed = int(m2.group(1)) if m2 else (0 if "passed" in summary and "failed" not in summary else None)
        passed = None if (total is None or failed is None) else max(0, total - failed)
        return TestRunResult(
            framework=framework, tier="unit", command=res.get("command", ""),
            exit_code=res.get("exit_code"), status=res.get("status", "failed"),
            total=total, passed=passed, failed=failed,
            duration_sec=res.get("duration", 0.0), sandbox_mode=res.get("sandbox_mode", ""),
            stdout_path=out_path, stderr_path=err_path, error=res.get("error"))

    def _run_jest(self, root: Path, run_dir: Path, allow_network: bool, token=None) -> TestRunResult:
        return self._run_node_framework(root, run_dir, allow_network, token, "jest")

    def _run_vitest(self, root: Path, run_dir: Path, allow_network: bool, token=None) -> TestRunResult:
        return self._run_node_framework(root, run_dir, allow_network, token, "vitest")

    def _run_playwright(self, root: Path, run_dir: Path, allow_network: bool,
                        token=None) -> TestRunResult:
        configs = playwright_configs(repository_test_files(root))
        config = root / configs[0] if configs else None
        cwd = root
        if config is not None and (config.parent / "node_modules").is_dir():
            cwd = config.parent
        if not (cwd / "node_modules").is_dir():
            return TestRunResult(
                framework="playwright", tier="e2e", command="", exit_code=None,
                status="skipped", error="node_modules not present; playwright requires installed browsers")
        args = ["npx", "--no-install", "playwright", "test", "--reporter=list"]
        if config is not None:
            args.extend(["--config", config.relative_to(cwd).as_posix()])
        res = run_sandboxed(args, cwd, timeout=self.cfg.timeout,
                            memory_mb=self.cfg.memory_limit_mb, cpu_seconds=self.cfg.cpu_seconds,
                            mode=self.cfg.sandbox, allow_network=allow_network,
                            allow_weak=getattr(self.cfg, "allow_weak_sandbox", False),
                            cancel_token=token,
                            max_output=self.cfg.max_output_bytes)
        out_path, err_path = _persist_output(run_dir, "playwright", res.get("stdout", ""), res.get("stderr", ""))
        return TestRunResult(
            framework="playwright", tier="e2e", command=res.get("command", ""),
            exit_code=res.get("exit_code"), status=res.get("status", "failed"),
            duration_sec=res.get("duration", 0.0), sandbox_mode=res.get("sandbox_mode", ""),
            stdout_path=out_path, stderr_path=err_path, error=res.get("error"))

    # ------------------------------------------------------------- persistence
    def persist(self, job_id: int, result: TestRunResult,
                snapshot_id: int | None = None) -> int:
        """CR-065: persist the AUTHORITATIVE execution record — status,
        failure diagnostics, capture completeness and (for reproduction
        runs) the snapshot the command actually executed against. exit_code
        is stored verbatim: a NULL exit (interrupted/refused/unavailable)
        is never interpreted as a successful zero exit."""
        if self.db is None:
            return 0
        return self.db.insert("test_runs", {
            "job_id": job_id, "framework": result.framework, "tier": result.tier,
            "command": result.command, "exit_code": result.exit_code,
            "status": result.status,
            "error": result.error,
            "outcome": result.outcome,
            "output_truncated": 1 if getattr(result, "output_truncated", False) else 0,
            "snapshot_id": snapshot_id if snapshot_id is not None
            else getattr(result, "snapshot_id", None),
            "runner_id": getattr(result, "runner_id", None) or "coderaven.sandbox",
            "artifact_hashes_json": getattr(result, "artifact_hashes_json", None),
            "plan_id": getattr(result, "plan_id", None),
            "started_at": getattr(result, "started_at", None),
            "stdout_path": result.stdout_path, "stderr_path": result.stderr_path,
            "total": result.total, "passed": result.passed, "failed": result.failed,
            "skipped": result.skipped, "duration_sec": result.duration_sec,
            "coverage_json": result.coverage_json, "env_json": result.env_json,
            "sandbox_mode": result.sandbox_mode or result.sandbox_level,
            "created_at": time.time(),
        })

    @staticmethod
    def _record_artifacts(run_dir, paths, truncated: bool) -> str | None:
        """CR-058: record the runner's artifact manifest — sha256 + size of
        every captured output, written by the RUNNER at execution time so
        evidence validation can verify integrity and ownership later."""
        import hashlib as _hashlib

        manifest = {}
        for p in paths:
            if not p:
                continue
            f = Path(p)
            if not f.is_file():
                continue
            data = f.read_bytes()
            manifest[str(f)] = {"sha256": _hashlib.sha256(data).hexdigest(),
                                "size": len(data)}
        if not manifest:
            return None
        # CR-082: record the artifact ROOT identity (device + inode) AND a
        # random nonce file so substitution is detected even on filesystems
        # that reuse inodes after rmtree+mkdir (overlayfs / some CI runners).
        import secrets as _secrets
        root_nonce = _secrets.token_hex(16)
        nonce_path = Path(run_dir) / ".coderaven-artifact-root"
        nonce_path.write_text(root_nonce, encoding="utf-8")
        root_st = os.stat(run_dir)
        root_identity = {"dev": root_st.st_dev, "ino": root_st.st_ino,
                         "nonce": root_nonce}
        marker = Path(run_dir) / "artifact-manifest.json"
        marker.write_text(json.dumps({"truncated": bool(truncated),
                                      "artifact_dir": str(Path(run_dir).resolve()),
                                      "artifact_root_identity": root_identity,
                                      "artifacts": manifest}), encoding="utf-8")
        return json.dumps({"truncated": bool(truncated),
                           "artifact_dir": str(Path(run_dir).resolve()),
                           "artifact_root_identity": root_identity,
                           "artifacts": manifest})

    def run_command(self, snapshot_id: int, job_id: int, command: str,
                    allow_network: bool = False, plan_id: int | None = None,
                    resource_limits: dict | None = None,
                    approved_policy: dict | None = None,
                    cancel_token=None) -> TestRunResult:
        """CR-059: execute ONE authorized reproduction command against the
        EXACT snapshot in the strongest available sandbox tier. This is the
        trusted runner primitive behind the reproduction workflow: it
        materializes the snapshot copy, executes under run_sandboxed, writes
        outputs into the managed run directory, records the artifact
        manifest and persists the authoritative execution record."""
        import shlex as _shlex

        from coderaven.testing.sandbox import (LEVEL_BWRAP, LEVEL_UNSHARE,
                                               SandboxRefused, bwrap_operational,
                                               run_sandboxed, unshare_permitted)

        token = cancel_token
        source = self.snap_source(snapshot_id)
        if source is None:
            result = TestRunResult(framework="reproduction", tier="reproduction",
                                   command=command, exit_code=None, status="skipped",
                                   error=f"snapshot {snapshot_id} not materialized")
            result.outcome = "unavailable"
            result.plan_id = plan_id
            result.run_row_id = self.persist(job_id, result)
            return result
        run_dir = Path(mkdtemp(prefix=f"job-{job_id}-repro-", dir=self.work_dir))
        copy_dir = run_dir / "worktree"
        try:
            shutil.copytree(source, copy_dir, symlinks=False)
        except BaseException:
            shutil.rmtree(run_dir, ignore_errors=True)
            raise
        # CR-077: record the execution START identity before any work
        started_at = time.time()
        if token is not None and token.cancelled:
            result = TestRunResult(framework="reproduction", tier="reproduction",
                                   command=command, exit_code=None, status="cancelled",
                                   error="cancelled before execution")
            result.outcome = "interrupted"
            result.plan_id = plan_id
            result.run_row_id = self.persist(job_id, result, snapshot_id=snapshot_id)
            return result
        # CR-080: the APPROVED isolation policy governs the execution — the
        # runtime configuration can never weaken or change an approved
        # plan's tier. The required tier is REVALIDATED immediately before
        # process creation; a tier that cannot be delivered right now is an
        # honest refusal (recorded), never a silent downgrade.
        if approved_policy is not None:
            # an EXPLICITLY passed (possibly empty) policy is authoritative —
            # a plan without a frozen policy is refused, never defaulted
            required_tier = approved_policy.get("required_tier")
            if not required_tier:
                result = TestRunResult(
                    framework="reproduction", tier="reproduction",
                    command=command, exit_code=None, status="refused",
                    error="approved plan carries no frozen isolation policy "
                          "(CR-080) — refusing to execute")
                result.outcome = "unavailable"
                result.plan_id = plan_id
                result.run_row_id = self.persist(job_id, result,
                                                 snapshot_id=snapshot_id)
                return result
            if required_tier == LEVEL_BWRAP and not bwrap_operational():
                result = TestRunResult(
                    framework="reproduction", tier="reproduction",
                    command=command, exit_code=None, status="refused",
                    error="approved plan requires strong bubblewrap "
                          "isolation, which is not operational right now — "
                          "refusing rather than downgrading the approved "
                          "isolation tier (CR-080)")
                result.outcome = "unavailable"
                result.plan_id = plan_id
                result.run_row_id = self.persist(job_id, result,
                                                 snapshot_id=snapshot_id)
                return result
            if required_tier == LEVEL_UNSHARE:
                allow_weak_ok = bool(approved_policy.get("allow_weak_sandbox"))
                if (not allow_weak_ok or approved_policy.get("allow_network")
                        or not unshare_permitted()):
                    result = TestRunResult(
                        framework="reproduction", tier="reproduction",
                        command=command, exit_code=None, status="refused",
                        error="approved plan requires the weak unshare tier "
                              "under its frozen conditions, which cannot be "
                              "delivered right now — refusing rather than "
                              "downgrading (CR-080)")
                    result.outcome = "unavailable"
                    result.plan_id = plan_id
                    result.run_row_id = self.persist(job_id, result,
                                                     snapshot_id=snapshot_id)
                    return result
            sandbox_mode = required_tier
            allow_network = bool(approved_policy.get("allow_network"))
            allow_weak = bool(approved_policy.get("allow_weak_sandbox"))
        else:
            sandbox_mode = self.cfg.sandbox
            allow_weak = getattr(self.cfg, "allow_weak_sandbox", False)
        try:
            args = _shlex.split(command)
            if not args:
                raise ValueError("empty reproduction command")
            # CR-070: the APPROVED PLAN's resource limits govern the
            # execution (frozen at approval time); cfg values are only the
            # default when a plan carries none
            limits = {"timeout": self.cfg.timeout,
                      "memory_limit_mb": self.cfg.memory_limit_mb,
                      "cpu_seconds": self.cfg.cpu_seconds,
                      "max_output_bytes": self.cfg.max_output_bytes}
            limits.update(resource_limits or {})
            res = run_sandboxed(args, copy_dir, timeout=limits["timeout"],
                                memory_mb=limits["memory_limit_mb"],
                                cpu_seconds=limits["cpu_seconds"],
                                mode=sandbox_mode,
                                allow_network=allow_network,
                                allow_weak=allow_weak,
                                cancel_token=token,
                                max_output=limits["max_output_bytes"])
        except SandboxRefused as exc:
            result = TestRunResult(framework="reproduction", tier="reproduction",
                                   command=command, exit_code=None, status="refused",
                                   error=str(exc)[:400])
            result.outcome = "unavailable"
            result.plan_id = plan_id
            result.run_row_id = self.persist(job_id, result, snapshot_id=snapshot_id)
            return result
        except Exception as exc:  # runner crash must not kill the audit
            log.exception("reproduction runner crashed")
            result = TestRunResult(framework="reproduction", tier="reproduction",
                                   command=command, exit_code=None, status="failed",
                                   error=f"{type(exc).__name__}: {exc}"[:400])
            result.outcome = "collection_error"
            result.plan_id = plan_id
            result.run_row_id = self.persist(job_id, result, snapshot_id=snapshot_id)
            return result
        out_path, err_path = _persist_output(run_dir, "reproduction",
                                             res.get("stdout", ""),
                                             res.get("stderr", ""))
        truncated = bool(res.get("stdout_truncated") or res.get("stderr_truncated")
                         or res.get("capture_incomplete"))
        result = TestRunResult(
            framework="reproduction", tier="reproduction",
            command=res.get("command", command),
            exit_code=res.get("exit_code"), status=res.get("status", "failed"),
            duration_sec=res.get("duration", 0.0),
            sandbox_mode=res.get("sandbox_level", ""),
            stdout_path=out_path, stderr_path=err_path,
            coverage_json=json.dumps(res.get("limits", {})),
            env_json=json.dumps({"python": sys.version.split()[0]}),
            error=res.get("error"))
        # CR-080: validate the ACTUAL execution tier against the approved
        # policy — a downgrade or mismatch is recorded as a refusal, never
        # fabricated into success
        if approved_policy and required_tier:
            actual_level = res.get("sandbox_level")
            if actual_level and actual_level != required_tier:
                result.status = "refused"
                result.error = (f"actual execution tier {actual_level!r} does "
                                f"not match the approved tier "
                                f"{required_tier!r} (CR-080)")
        result.outcome = classify_outcome(result)
        result.output_truncated = truncated
        result.snapshot_id = snapshot_id
        result.runner_id = "coderaven.sandbox"
        result.plan_id = plan_id
        result.started_at = started_at
        result.completed_at = time.time()
        result.artifact_hashes_json = self._record_artifacts(
            run_dir, [out_path, err_path], truncated)
        result.run_row_id = self.persist(job_id, result, snapshot_id=snapshot_id)
        return result
