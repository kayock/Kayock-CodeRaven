"""Finding classification: tool hygiene vs defect hypothesis (1.1.6 P1.4).

The 1.1.5 analyzer path stored EVERY analyzer row as ``suspected_defect`` —
859 Ruff import-sort / pyupgrade notes on job 58 entered the dashboard and
the verification budget as if they were functional or security defects, and
the adversarial verifier spent 14B inference arguing with ``I001``.

This module applies an explicit, auditable taxonomy AT INGEST:

  suspected_defect — the analyzer rule targets a plausible functional or
      security defect (Bandit B602 subprocess-with-shell, B608 SQL
      assembly, F821 undefined name, ...). Eligible for AI verification.
  tool_warning    — real tool output that describes code hygiene or a
      heuristic smell, not a defect claim (Ruff BLE001 blind except,
      Bandit B101 assert-used, B110 try-except-pass, leftover debug
      statements). Kept visible; never consumes verification budget.
  informational   — formatting, modernization, complexity, dead-code and
      documentation observations (Ruff I001/UP*/ANN*/COM*, radon
      complexity, vulture, task markers). Kept visible; never consumes
      verification budget.

Rules are conservative: anything not explicitly listed keeps the analyzer's
original ``suspected_defect`` status. Analyzer provenance, evidence and the
original severity live on unchanged; classification adds status only (plus
an honest severity floor for style rows), and the decision reason is
recorded in the finding explanation so no reclassification is silent.
"""
from __future__ import annotations

import re

# statuses that must never enter AI verification (P2.5 / P1.4)
NON_DEFECT_STATUSES = {"informational", "tool_warning"}

# Ruff rule prefixes that are formatting / modernization / import hygiene
RUFF_INFORMATIONAL_PREFIXES = (
    "I",      # isort import sorting (I001 ...)
    "UP",     # pyupgrade modernization (UP006, UP045 ...)
    "ANN",    # missing type annotations
    "COM",    # trailing commas
    "EM",     # exception message construction style
    "EXE",    # executable shebang style
    "ICN",    # import conventions
    "ISC",    # implicit string concatenation on one line
    "Q",      # quoting style
    "T10",    # debugger import
    "T20",    # print/pprint (leftover debugging output — hygiene)
    "RUF",    # ruff-specific style rules (RUF059 unused unpacked variable ...)
    "YTT",    # sys.version checks modernization
    "PYI",    # typing stub style
)
# Ruff rules that look like style but can hide real breakage stay defects:
# F821 undefined-name, F811 redefinition, F601/632 etc. — F401 (unused
# import) and F841 (unused variable) are code hygiene, not defects.
RUFF_INFORMATIONAL_RULES = {"F401", "F841", "E501", "W291", "W292", "W293",
                            "E712", "E711", "E741", "E731", "E722", "E402",
                            "BLE001", "S101"}
# Bandit rules that are heuristic smells / hygiene rather than defect claims
BANDIT_TOOL_WARNINGS = {
    "B101",  # assert_used — asserts are stripped under optimization; not a defect
    "B110",  # try_except_pass — smell, usually deliberate; visible, unverified
    "B112",  # try_except_continue — same family as B110
}
# Native analyzers whose entire output is informational
INFORMATIONAL_TOOLS = {"radon", "vulture", "task-markers"}
TOOL_WARNING_TOOLS = {"debug-statements"}

_SEV_RANK = {"info": 0, "low": 1, "medium": 2, "high": 3, "critical": 4}
_RUFF_CODE_RE = re.compile(r"^([A-Z]+)\d+")


def _ruff_code(title: str) -> str | None:
    """Ruff titles are ``[CODE] message`` (cli_tools.RuffAnalyzer)."""
    m = re.match(r"^\[([A-Z]+\d+)\]", title or "")
    return m.group(1) if m else None


def _bandit_rule(title: str) -> str | None:
    """Bandit titles are ``[Bxxx] issue_text``."""
    m = re.match(r"^\[(B\d+)\]", title or "")
    return m.group(1) if m else None


def classify_status(origin_tool: str | None, title: str) -> tuple[str, str]:
    """Return (status, reason) for an analyzer finding. Never raises.

    Default is ``suspected_defect`` — an unlisted rule keeps the analyzer's
    original claim strength (conservative fail-closed taxonomy)."""
    tool = (origin_tool or "").strip().lower()
    if tool in INFORMATIONAL_TOOLS:
        return "informational", (f"{tool} output is maintainability/"
                                 "informational observation, not a defect claim")
    if tool in TOOL_WARNING_TOOLS:
        return "tool_warning", f"{tool} output is code hygiene, not a defect claim"
    if tool == "ruff":
        code = _ruff_code(title)
        if code:
            if code in RUFF_INFORMATIONAL_RULES:
                return "informational", (f"ruff {code} is formatting/modernization/"
                                         "hygiene, not a defect claim")
            prefix = _RUFF_CODE_RE.match(code).group(1) if _RUFF_CODE_RE.match(code) else ""
            if prefix in RUFF_INFORMATIONAL_PREFIXES:
                return "informational", (f"ruff {code} ({prefix}*) is style/"
                                         "modernization, not a defect claim")
        return "suspected_defect", "ruff rule not in the style taxonomy"
    if tool == "bandit":
        rule = _bandit_rule(title)
        if rule in BANDIT_TOOL_WARNINGS:
            return "tool_warning", (f"bandit {rule} is a heuristic smell "
                                    "(kept visible; not AI-verified as a defect)")
        return "suspected_defect", "bandit rule targets a plausible defect"
    return "suspected_defect", "analyzer rule not in the style taxonomy"


def style_severity_floor(status: str, severity: str) -> str:
    """Style/informational rows are not defects: medium/high style severity
    would mislead severity-ordered reports, so informational rows report at
    info/low. Only LOWERS severity, never raises it."""
    if status == "informational" and _SEV_RANK.get(severity, 1) >= 2:
        return "info"
    if status == "tool_warning" and _SEV_RANK.get(severity, 1) >= 2:
        return "low"
    return severity


def classify_analyzer_finding(fnd) -> None:
    """Apply the taxonomy to an analyzer Finding IN PLACE at ingest."""
    status, reason = classify_status(getattr(fnd, "origin_tool", None),
                                     getattr(fnd, "title", "") or "")
    if status == getattr(fnd, "status", "suspected_defect"):
        return
    fnd.status = status
    fnd.severity = style_severity_floor(status, getattr(fnd, "severity", "low"))
    note = f"[classified {status}: {reason}]"
    fnd.explanation = (note + " " + (fnd.explanation or "")).strip()
