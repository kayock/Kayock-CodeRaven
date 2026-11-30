"""Audit mode definitions (product spec §4).

Each mode selects: description shown to agents, agent roles, analyzer ids,
target-file selection strategy, and options (baseline requirement, test
execution, verification behavior). Modes are independently selectable.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass
class AuditMode:
    key: str
    name: str
    description: str
    agents: list[str]
    analyzers: list[str]
    scope: str = "all"        # all | changed | findings_files | tests | manifests
    requires_baseline: bool = False
    requires_previous_job: bool = False
    run_tests: bool = False
    verify_findings: bool = True
    custom: bool = False


MODES: dict[str, AuditMode] = {
    "quick_review": AuditMode(
        key="quick_review", name="Quick Review",
        description="Analyze changed files and their direct dependencies only. "
                    "Fast pass for recent modifications; not a full audit.",
        agents=["logic_reviewer", "security_reviewer"],
        analyzers=["ruff", "bandit", "debug-statements", "task-markers"],
        scope="changed",
    ),
    "full_repository": AuditMode(
        key="full_repository", name="Full Repository Audit",
        description="Examine the complete relevant source tree, including code "
                    "unrelated to recent changes. Slowest, most complete mode.",
        agents=["repository_architect", "logic_reviewer", "security_reviewer",
                "concurrency_reviewer", "dependency_reviewer", "test_reviewer",
                "performance_reviewer"],
        analyzers=["ruff", "bandit", "semgrep", "radon", "vulture", "gitleaks",
                   "debug-statements", "task-markers", "pip-audit", "npm-audit",
                   "osv-scanner"],
        scope="all",
    ),
    "security_audit": AuditMode(
        key="security_audit", name="Security Audit",
        description="Authentication, authorization, injection, credential exposure, "
                    "unsafe execution, filesystem, dependency and network security.",
        agents=["security_reviewer", "dependency_reviewer", "database_reviewer"],
        analyzers=["bandit", "semgrep", "gitleaks", "pip-audit", "npm-audit",
                   "osv-scanner", "task-markers"],
        scope="all",
    ),
    "logic_audit": AuditMode(
        key="logic_audit", name="Logic Audit",
        description="Incorrect behavior, edge cases, broken state transitions, "
                    "unreachable code, race conditions, resource leaks, error handling.",
        agents=["logic_reviewer", "concurrency_reviewer", "api_reviewer"],
        analyzers=["ruff", "radon", "debug-statements"],
        scope="all",
    ),
    "architecture_audit": AuditMode(
        key="architecture_audit", name="Architecture Audit",
        description="Component boundaries, dependency relationships, coupling, "
                    "circular dependencies, maintainability, inconsistencies.",
        agents=["repository_architect", "performance_reviewer"],
        analyzers=["radon", "ruff"],
        scope="all",
        verify_findings=True,
    ),
    "regression_audit": AuditMode(
        key="regression_audit", name="Regression Audit",
        description="Compare a previous version with the current one: broken "
                    "functionality, incomplete repairs, newly introduced defects.",
        agents=["regression_reviewer", "logic_reviewer", "test_reviewer"],
        analyzers=["ruff", "bandit"],
        scope="changed",
        requires_baseline=True,
    ),
    "test_coverage_audit": AuditMode(
        key="test_coverage_audit", name="Test Coverage Audit",
        description="Missing behavioral tests, misleading assertions, excessive "
                    "mocking, untested error paths, unverified functionality.",
        agents=["test_reviewer", "logic_reviewer"],
        analyzers=["debug-statements", "task-markers"],
        scope="tests",
        run_tests=False,
    ),
    "release_qualification": AuditMode(
        key="release_qualification", name="Release Qualification",
        description="Verify functionality, version consistency, dependencies, "
                    "packaging, installation, upgrades/migrations, documentation, "
                    "startup/shutdown and artifact integrity.",
        agents=["packaging_reviewer", "test_reviewer", "documentation_reviewer",
                "security_reviewer"],
        analyzers=["ruff", "bandit", "gitleaks", "task-markers"],
        scope="all",
        run_tests=True,
        verify_findings=True,
    ),
    "adversarial_audit": AuditMode(
        key="adversarial_audit", name="Adversarial Audit",
        description="Independently challenge a previous audit's conclusions and "
                    "attempt to demonstrate missed defects or unsupported claims.",
        agents=["adversarial_reviewer", "finding_verifier"],
        analyzers=["debug-statements", "task-markers"],
        scope="findings_files",
        requires_previous_job=True,
    ),
    "custom_audit": AuditMode(
        key="custom_audit", name="Custom Audit",
        description="User-configured objectives, languages, exclusions, agents, "
                    "analyzers and verification requirements.",
        agents=["logic_reviewer", "security_reviewer"],
        analyzers=["ruff", "bandit", "task-markers"],
        scope="all",
        custom=True,
    ),
}


def get_mode(key: str) -> AuditMode:
    if key not in MODES:
        raise ValueError(f"unknown audit mode: {key!r} (available: {sorted(MODES)})")
    return MODES[key]
