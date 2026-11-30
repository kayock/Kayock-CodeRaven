"""Native analyzers implemented inside CodeRaven (no external CLI required)."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Optional

from coderaven.analyzers.base import (
    STATUS_COMPLETED,
    Analyzer,
    AnalyzerResult,
    Finding,
)
from coderaven.analyzers.cli_tools import _mk_finding  # shared factory

__all__ = ["DebugStatementsAnalyzer", "TaskMarkerAnalyzer"]


class DebugStatementsAnalyzer(Analyzer):
    """Detect leftover debug statements (Python breakpoint/pdb, console.log,
    print-debugging in production paths)."""
    id = "debug-statements"
    evidence_safe = True
    name = "Debug statement detection (built-in)"
    languages = ["Python", "JavaScript", "TypeScript"]
    install_hint = "built-in"
    deterministic = True

    _PATTERNS = {
        "Python": [
            (re.compile(r"^\s*(breakpoint\(\)|import\s+pdb|pdb\.set_trace\(\))", re.MULTILINE), "Python debugger left in code", "medium"),
            (re.compile(r"^\s*print\(\s*['\"](DEBUG|DBG|debug|dbg|xxx|TODO)", re.MULTILINE), "Debug print statement", "low"),
        ],
        "JavaScript": [
            (re.compile(r"^\s*(//\s*)?(console\.log|console\.debug)\(", re.MULTILINE), "console debugging left in code", "low"),
            (re.compile(r"^\s*debugger;", re.MULTILINE), "debugger statement left in code", "medium"),
        ],
    }

    def detect(self) -> tuple[bool, Optional[str]]:
        return True, "built-in 1.0"

    def applicable(self, files: list[dict]) -> bool:
        return any(f.get("language") in self._PATTERNS for f in files)

    def run(self, root: Path, files: list[dict], timeout: int = 120):
        findings: list[Finding] = []
        scanned = 0
        for f in files:
            lang = f.get("language")
            if lang not in self._PATTERNS or scanned > 5000:
                continue
            scanned += 1
            try:
                source = (root / f["path"]).read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            for lineno, line in enumerate(source.splitlines(), 1):
                for pattern, msg, sev in self._PATTERNS[lang]:
                    if pattern.match(line):
                        findings.append(_mk_finding(
                            "debug-statements", msg, sev, 0.9,
                            file_path=f["path"], line_start=lineno,
                            evidence=line.strip()[:300], category="debug_code",
                            explanation=msg + " — likely leftover from debugging.",
                            impact="Debug output can leak internals and clutter logs; debugger statements halt production.",
                            repair_recommendation="Remove the debug statement or gate it behind a logging framework/feature flag."))
        result = AnalyzerResult(analyzer_id=self.id, status=STATUS_COMPLETED,
                                tool_version="built-in 1.0", command="internal scan",
                                exit_code=0, duration_sec=0.0, finding_count=len(findings))
        return findings, result


class TaskMarkerAnalyzer(Analyzer):
    """Enumerate TODO/FIXME/HACK/XXX markers so auditors can track debt."""
    id = "task-markers"
    evidence_safe = True
    name = "Task marker scan (built-in)"
    languages = []
    install_hint = "built-in"
    deterministic = True

    _MARKER = re.compile(r"\b(TODO|FIXME|HACK|XXX)\b(?::|\s)(.{0,160})", re.IGNORECASE)

    def detect(self) -> tuple[bool, Optional[str]]:
        return True, "built-in 1.0"

    def applicable(self, files: list[dict]) -> bool:
        return bool(files)

    def run(self, root: Path, files: list[dict], timeout: int = 120):
        findings: list[Finding] = []
        scanned = 0
        for f in files:
            if f.get("binary") or f.get("excluded") or scanned > 6000:
                continue
            scanned += 1
            try:
                source = (root / f["path"]).read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            for lineno, line in enumerate(source.splitlines(), 1):
                m = self._MARKER.search(line)
                if m:
                    findings.append(_mk_finding(
                        "task-markers", f"{m.group(1).upper()}: {m.group(2).strip()[:120]}",
                        "info", 1.0, file_path=f["path"], line_start=lineno,
                        evidence=line.strip()[:300], category="task_marker",
                        explanation=f"Task marker ({m.group(1).upper()}) found in source.",
                        impact=None,
                        repair_recommendation="Resolve the marked task or move it to the issue tracker."))
        result = AnalyzerResult(analyzer_id=self.id, status=STATUS_COMPLETED,
                                tool_version="built-in 1.0", command="internal scan",
                                exit_code=0, duration_sec=0.0, finding_count=len(findings))
        return findings, result


class RuffFallbackNote:
    """Marker class used by docs; no behavior."""
