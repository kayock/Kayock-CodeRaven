"""Analyzer plugin interface.

Every analyzer produces findings in the common schema (``audit.findings.Finding``)
and reports honest execution status: ``completed``, ``unavailable`` (tool not
installed), ``skipped`` (not applicable to this repository), ``failed`` or
``interrupted``. A tool that did not run is never reported as executed.

Third-party analyzers plug in by subclassing :class:`Analyzer` and registering
with :func:`coderaven.analyzers.registry.register`. See docs/ANALYZER_PLUGINS.md.
"""
from __future__ import annotations

import json
import logging
import os
import re
from contextvars import ContextVar
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

log = logging.getLogger("coderaven.analyzers")

STATUS_COMPLETED = "completed"
STATUS_UNAVAILABLE = "unavailable"
STATUS_SKIPPED = "skipped"
STATUS_FAILED = "failed"
STATUS_INTERRUPTED = "interrupted"

SEVERITY_ORDER = {"info": 0, "low": 1, "medium": 2, "high": 3, "critical": 4}
VALID_SEVERITIES = tuple(SEVERITY_ORDER)


@dataclass
class AnalyzerResult:
    analyzer_id: str
    status: str
    tool_version: str | None = None
    command: str | None = None
    exit_code: int | None = None
    stdout: str = ""
    stderr: str = ""
    duration_sec: float = 0.0
    finding_count: int = 0
    error: str | None = None
    skipped_reason: str | None = None
    containment: str | None = None    # CR-086: enforced containment tier

    def to_dict(self) -> dict:
        return {
            "analyzer_id": self.analyzer_id, "status": self.status,
            "tool_version": self.tool_version, "command": self.command,
            "exit_code": self.exit_code, "duration_sec": round(self.duration_sec, 2),
            "finding_count": self.finding_count, "error": self.error,
            "skipped_reason": self.skipped_reason,
            "containment": self.containment,
        }


@dataclass
class Finding:
    """The common finding schema (section 7 of the product spec)."""
    uid: str
    title: str
    severity: str                 # critical|high|medium|low|info
    confidence: float             # 0.0-1.0
    status: str = "suspected_defect"
    category: str | None = None
    file_path: str | None = None
    line_start: int | None = None
    line_end: int | None = None
    evidence: str | None = None
    explanation: str | None = None
    impact: str | None = None
    reproduction: str | None = None
    repair_recommendation: str | None = None
    regression_test: str | None = None
    origin_agent: str | None = None
    origin_type: str = "analyzer"     # ai | analyzer | test | verifier
    origin_tool: str | None = None
    dedup_key: str | None = None
    verification: dict | None = None
    merged_count: int = 0

    def to_dict(self) -> dict:
        return {k: v for k, v in self.__dict__.items()}

    @staticmethod
    def coerce_severity(value) -> str:
        v = str(value or "").lower()
        if v in SEVERITY_ORDER:
            return v
        aliases = {
            "error": "high", "fatal": "critical", "warning": "low", "warn": "low",
            "notice": "info", "refactor": "info", "convention": "info", "suggestion": "info",
        }
        return aliases.get(v, "medium")

    @staticmethod
    def clamp_confidence(value) -> float:
        try:
            return max(0.0, min(1.0, float(value)))
        except (TypeError, ValueError):
            return 0.5


class Analyzer:
    """Base class. Subclasses implement detect() and run().

    CR-009 execution-risk metadata: some tools execute repository-controlled
    code (ESLint loads repo JS config) or transmit repository information
    externally (dependency scanners upload manifests to vulnerability DBs).
    Such analyzers are consent-gated: audits/probes skip them with an honest
    status unless the operator explicitly granted the matching consent.
    """
    # CR-078: trusted-harness eligibility. DEFAULT FALSE (fail closed):
    # only analyzers explicitly reviewed as deterministic, local-only tools
    # (no repository-controlled code execution, no external transmission,
    # no repository-controlled configuration execution) may be used for
    # automatic evidence verification.
    evidence_safe = False

    id: str = "base"
    name: str = "Base analyzer"
    languages: list[str] = []
    install_hint: str = ""
    needs_network: bool = False
    deterministic: bool = True
    # risk classes: subset of {"repo_code", "external_network"}
    execution_risks: list[str] = []
    risk_explanation: str = ""

    def detect(self) -> tuple[bool, str | None]:
        """Return (installed, version)."""
        raise NotImplementedError

    def applicable(self, files: list[dict]) -> bool:
        """Whether this analyzer should run for this file set."""
        return True

    def run(self, root: Path, files: list[dict], timeout: int = 300) -> tuple[list[Finding], AnalyzerResult]:
        """Execute; returns (findings, result). Never raises — failures become status."""
        raise NotImplementedError


def interpreter_bin_dir() -> str:
    """Directory holding the interpreter running this application."""
    return str(Path(sys.executable).parent)


def tool_search_path() -> str:
    """PATH used to locate and run analyzer CLIs.

    Analyzers are installed into THIS application's virtualenv, and the
    process can be started several ways: the systemd unit, a bare
    ``.venv/bin/python -m coderaven.main``, or an activated shell. Ambient
    PATH is therefore not authoritative. The running interpreter's own bin
    directory is searched first, so a tool the installation provides is never
    reported ``unavailable`` (and never fails to execute) merely because the
    caller did not activate the virtualenv.
    """
    entries: list[str] = []
    for part in (interpreter_bin_dir(),
                 *(os.environ.get("PATH") or "").split(os.pathsep)):
        if part and part not in entries:
            entries.append(part)
    return os.pathsep.join(entries)


def which_version(cmd: list[str], version_flag: str = "--version",
                  timeout: int = 30) -> tuple[bool, str | None]:
    """Detect a CLI tool and capture its version string."""
    binary = shutil.which(cmd[0], path=tool_search_path())
    if not binary:
        return False, None
    try:
        # Execute the binary that was just resolved: re-resolving `cmd[0]`
        # against ambient PATH would fail for a venv-provided tool whenever the
        # caller did not activate the virtualenv, reporting "installed (version
        # unknown)" (or, worse, probing a different installation).
        proc = subprocess.run([binary, *cmd[1:], version_flag], capture_output=True,
                              text=True, timeout=timeout,
                              env={**os.environ, "PATH": tool_search_path()})
        out = (proc.stdout or proc.stderr or "").strip().splitlines()
        return True, (out[0][:120] if out else "unknown version")
    except (subprocess.SubprocessError, OSError):
        return True, "installed (version unknown)"


# CR-086: the registry resolves the containment tier ONCE per analyzer
# batch (with the operator's weak-tier authorization) and pins it here, so
# every external execution inside the batch runs under the SAME enforced
# containment. Unset → the default strict policy applies.
containment_level_var: "ContextVar[str | None]" = ContextVar(
    "coderaven_analyzer_containment", default=None)


def run_tool(args: list[str], cwd: Path, timeout: int,
             env_extra: dict | None = None,
             allow_network: bool = False,
             rw_binds: tuple["Path", ...] = ()) -> tuple[int, str, str, float]:
    """Run an analyzer CLI with an argument list (never a shell) and bounded
    time — under ENFORCED CONTAINMENT (CR-086).

    Containment and consent are separate requirements: the registry's
    consent policy decides WHETHER an analyzer may run; this boundary
    decides WHERE it can run. External analyzer binaries process untrusted
    repositories, so they execute under bubblewrap (read-only snapshot bind,
    tmpfs scratch, network denied unless explicitly authorized) or — with
    explicit weak-tier authorization — unshare network-only containment.
    When no containment can be established this FAILS CLOSED (no
    unrestricted execution fallback)."""
    import tempfile as _tempfile

    from coderaven.testing.sandbox import (ContainmentUnavailable,
                                           analyzer_containment,
                                           run_analyzer_command)

    level = containment_level_var.get()
    if level is None:
        level, _ = analyzer_containment(False)
    # CR (follow-up): analyzers are trusted binaries, but they must never see
    # the operator's environment or real $HOME, and their output/descendants
    # must be bounded. HOME points at a throwaway scratch dir.
    scratch = _tempfile.mkdtemp(prefix="coderaven-analyzer-env-")
    env = {
        "PATH": tool_search_path(),
        "HOME": scratch,
        "TMPDIR": scratch,
        "NO_COLOR": "1", "CI": "1", "LC_ALL": "C",
    }
    if env_extra:
        env.update(env_extra)
    try:
        code, stdout, stderr, dur = run_analyzer_command(
            args, cwd, timeout=timeout, env=env,
            allow_network=allow_network, containment=level,
            rw_binds=(Path(scratch), *rw_binds))
        return code, stdout, stderr, dur
    except ContainmentUnavailable as exc:
        # honest refusal surfaced as exit code 143 with the reason on
        # stderr; the registry converts this into an honest `unavailable`
        # result (never a clean scan, never fabricated findings)
        return 143, "", f"[containment refused] {exc}", 0.0
    finally:
        import shutil as _shutil

        _shutil.rmtree(scratch, ignore_errors=True)


def parse_json_output(text: str) -> object | None:
    """Parse tool JSON tolerating log noise before/after the payload."""
    text = text.strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        # A line-leading delimiter denotes the outer payload, including
        # malformed arrays. Known bracketed log levels are ordinary noise.
        diagnostic = re.compile(r"\s*\[(?:debug|info|warn(?:ing)?|error|trace|notice)\]\s*",
                                re.IGNORECASE)
        inline = re.compile(r'\{|\[(?=\s*(?:[{"\[\]\-0-9]|true|false|null))')
        decoder = json.JSONDecoder()
        offset = 0
        for line in text.splitlines(keepends=True):
            prefix = diagnostic.match(line)
            body = line[prefix.end():] if prefix else line
            stripped = body.lstrip()
            match = inline.search(body) if not stripped.startswith(("{", "[")) else None
            if stripped.startswith(("{", "[")) or match:
                index = len(line) - len(body)
                index += match.start() if match else len(body) - len(stripped)
                try:
                    return decoder.raw_decode(text, offset + index)[0]
                except json.JSONDecodeError:
                    return None
            offset += len(line)
        return None


def rel_path(raw: str, root: Path) -> str | None:
    """Normalize a tool-reported path to a repo-relative POSIX path."""
    try:
        normalized = raw.replace("\\", "/")
        # A POSIX-rooted analyzer result is absolute even on Windows, where
        # Path('/x').is_absolute() is false without a drive letter.
        posix_absolute = PurePosixPath(normalized).is_absolute()
        p = Path(normalized)
        if posix_absolute and not p.is_absolute():
            return None
        if p.is_absolute():
            p_res = p.resolve()
            r_res = root.resolve()
            try:
                return p_res.relative_to(r_res).as_posix()
            except ValueError:
                return None
        return p.as_posix()
    except (ValueError, OSError):
        return None
