"""Analyzer registry with tool detection and plugin registration."""
from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from coderaven.analyzers.base import (Analyzer, AnalyzerResult,
                                      Finding, containment_level_var)
from coderaven.analyzers.cli_tools import (
    BanditAnalyzer,
    EslintAnalyzer,
    GitleaksAnalyzer,
    HadolintAnalyzer,
    NpmAuditAnalyzer,
    OsVScannerAnalyzer,
    PipAuditAnalyzer,
    PyrightAnalyzer,
    RadonAnalyzer,
    RuffAnalyzer,
    SemgrepAnalyzer,
    ShellcheckAnalyzer,
    TscAnalyzer,
    VultureAnalyzer,
)
from coderaven.analyzers.native_tools import DebugStatementsAnalyzer, TaskMarkerAnalyzer

log = logging.getLogger("coderaven.analyzers.registry")

_REGISTRY: dict[str, type[Analyzer]] = {}


def register(analyzer_cls: type[Analyzer], override: bool = False) -> None:
    if analyzer_cls.id in _REGISTRY and not override:
        raise ValueError(f"analyzer id already registered: {analyzer_cls.id}")
    _REGISTRY[analyzer_cls.id] = analyzer_cls


def get(analyzer_id: str) -> type[Analyzer] | None:
    return _REGISTRY.get(analyzer_id)


def all_ids() -> list[str]:
    return sorted(_REGISTRY)


def instantiate(analyzer_id: str) -> Analyzer | None:
    cls = _REGISTRY.get(analyzer_id)
    return cls() if cls else None


def detect_all() -> list[dict]:
    """Detect installed tools and versions (parallel, bounded)."""
    def _one(analyzer_id: str) -> dict:
        cls = _REGISTRY[analyzer_id]
        inst = cls()
        try:
            installed, version = inst.detect()
        except Exception as exc:  # detection must never crash the registry
            installed, version = False, None
            log.debug("detection error for %s: %s", analyzer_id, exc)
        return {
            "id": analyzer_id, "name": cls.name, "languages": cls.languages,
            "installed": bool(installed), "version": version,
            "install_hint": cls.install_hint,
            "needs_network": cls.needs_network, "deterministic": cls.deterministic,
        }

    with ThreadPoolExecutor(max_workers=8) as pool:
        return list(pool.map(_one, sorted(_REGISTRY)))


def is_external(inst: "Analyzer") -> bool:
    """CR-086: distinguish external executable analysis (a subprocess
    binary, with containment requirements) from safe native in-process
    source inspection (pure-Python AST/regex over file bytes read by the
    application itself — no subprocess, no network, nothing executes)."""
    return bool(getattr(inst, "binary", None))


def _resolve_containment(inst: "Analyzer",
                         allow_weak: bool) -> tuple[str, str]:
    """CR-086: the containment tier REQUIRED for this analyzer. Tools whose
    declared risks include repository-code execution (repo_code) require
    STRONG isolation (bwrap) — weak network-only containment cannot protect
    against repository-controlled configuration execution. Others require
    at least network containment (or the weak tier with its disclosed
    compensating controls)."""
    from coderaven.testing.sandbox import analyzer_containment

    level, explanation = analyzer_containment(allow_weak)
    if level == "unshare" and "repo_code" in getattr(inst, "execution_risks", []):
        return ("none",
                "this analyzer executes repository-controlled code and "
                "requires STRONG isolation (bubblewrap); weak network-only "
                "containment is not sufficient (CR-086)")
    return level, explanation


def _tree_fingerprint(root) -> str:
    """CR-087: content fingerprint of the analyzed tree — every analyzer
    batch validates the snapshot manifest before AND after analysis; any
    analyzer-generated write into the immutable snapshot is detected and
    fails the batch (analyzer reports are written to execution-owned
    directories OUTSIDE the snapshot since CR-087)."""
    import hashlib as _hashlib

    h = _hashlib.sha256()
    count = 0
    for p in sorted(Path(root).rglob("*")):
        if p.is_symlink() or not p.is_file():
            continue
        rel = str(p.relative_to(root))
        h.update(rel.encode("utf-8", "surrogatepass"))
        try:
            h.update(_hashlib.sha256(p.read_bytes()).digest())
        except OSError:
            h.update(b"<unreadable>")
        count += 1
    h.update(str(count).encode())
    return h.hexdigest()


def authorize_analyzer(inst: "Analyzer", consent: set[str] | None) -> str | None:
    """CR-078: THE authoritative execution-policy boundary for analyzers.

    EVERY analyzer execution — ordinary audits, probes, benchmarks and
    trusted-harness evidence evaluations — must pass through this check (via
    run_selected or authorized_run). It enforces the analyzer's declared
    execution risks against the granted consent set: repository-controlled
    code execution and external transmission of repository information never
    run implicitly. Returns None when authorized, otherwise an explicit,
    honest reason (the analyzer is NOT executed)."""
    consent = consent or set()
    unconsented = [r for r in getattr(inst, "execution_risks", []) if r not in consent]
    if unconsented:
        return (
            f"consent required for {', '.join(unconsented)}: "
            f"{getattr(inst, 'risk_explanation', '') or 'repository-controlled code '
            'execution or external transmission of repository information'}; "
            "grant via the audit/probe 'analyzer_consent' option")
    return None


def authorized_run(analyzer_id: str, root: Path, files: list[dict],
                   timeout: int = 300, consent: set[str] | None = None,
                   purpose: str = "unspecified",
                   allow_weak_containment: bool = False
                   ) -> tuple[list[Finding], AnalyzerResult]:
    """CR-078: run ONE analyzer through the authoritative policy boundary —
    consent AND containment (CR-086) AND snapshot-immutability validation
    (CR-087).

    Used by the trusted-harness evidence evaluator (and any future single-
    analyzer caller) so no execution path can bypass the policy by calling
    analyzer.run() directly. Unavailable, unconsented, uncontained or
    failed executions are reported honestly — never faked."""
    inst = instantiate(analyzer_id)
    if inst is None:
        return [], AnalyzerResult(
            analyzer_id=analyzer_id, status="unknown_analyzer",
            error=f"no analyzer registered under id {analyzer_id!r}")
    problem = authorize_analyzer(inst, consent)
    if problem:
        return [], AnalyzerResult(
            analyzer_id=analyzer_id, status="skipped",
            skipped_reason=f"[{purpose}] {problem}")
    if not inst.applicable(files):
        return [], AnalyzerResult(
            analyzer_id=analyzer_id, status="skipped",
            skipped_reason=f"[{purpose}] not applicable to this file set")
    if is_external(inst):
        level, explanation = _resolve_containment(inst, allow_weak_containment)
        if level == "none":
            return [], AnalyzerResult(
                analyzer_id=analyzer_id, status="unavailable",
                error=f"[{purpose}] external analyzer execution refused: "
                      f"{explanation}")
    else:
        level = "native"
    fingerprint_before = _tree_fingerprint(root) if is_external(inst) else None
    try:
        findings, result = inst.run(root, files, timeout=timeout)
    finally:
        containment_level_var.set(None)
    if fingerprint_before is not None:
        if _tree_fingerprint(root) != fingerprint_before:
            # CR-087: the analyzer (or its children) wrote into the
            # immutable snapshot — the scan is invalid, fail closed
            result.status = "failed"
            result.error = ("snapshot modified during analysis — analyzer "
                            "writes into the immutable snapshot are "
                            "forbidden (CR-087); run invalidated")
            result.finding_count = 0
            return [], result
    result.containment = level
    return findings, result


def run_selected(analyzer_ids: list[str], root: Path, files: list[dict],
                 timeout: int = 300, consent: set[str] | None = None,
                 allow_weak_containment: bool = False,
                 ) -> list[tuple[str, list[Finding], AnalyzerResult]]:
    """Run the selected analyzers that apply to the file set. Tools that do not
    apply are reported as skipped; unavailable tools are reported, never faked.

    CR-009: analyzers whose execution_risks are not covered by ``consent``
    (e.g. {"repo_code", "external_network"}) are skipped with an explicit,
    honest reason — they never run implicitly.

    CR-086: every EXTERNAL analyzer runs under enforced containment (bwrap
    strong tier, or the weak unshare tier only with explicit authorization —
    repository-code-executing tools always require strong isolation); with
    no containment available the execution FAILS CLOSED (honest refusal, no
    unrestricted fallback). CR-087: the snapshot fingerprint is validated
    before AND after the batch — any analyzer write into the immutable
    snapshot invalidates the whole batch. Native in-process source
    inspection is unaffected.
    """
    consent = consent or set()
    out: list[tuple[str, list[Finding], AnalyzerResult]] = []
    runnable: list[Analyzer] = []
    for analyzer_id in analyzer_ids:
        inst = instantiate(analyzer_id)
        if inst is None:
            out.append((analyzer_id, [], AnalyzerResult(
                analyzer_id=analyzer_id, status="unknown_analyzer",
                error=f"no analyzer registered under id {analyzer_id!r}")))
            continue
        problem = authorize_analyzer(inst, consent)
        if problem:
            out.append((analyzer_id, [], AnalyzerResult(
                analyzer_id=analyzer_id, status="skipped",
                skipped_reason=problem)))
            continue
        if not inst.applicable(files):
            out.append((analyzer_id, [], AnalyzerResult(
                analyzer_id=analyzer_id, status="skipped",
                skipped_reason="not applicable to this repository's file set")))
            continue
        # CR-086: per-analyzer containment gate — EXTERNAL executable
        # analysis only; native in-process source inspection is unaffected
        if is_external(inst):
            level, explanation = _resolve_containment(inst, allow_weak_containment)
            if level == "none":
                out.append((analyzer_id, [], AnalyzerResult(
                    analyzer_id=analyzer_id, status="unavailable",
                    error="external analyzer execution refused: " + explanation)))
                continue
            runnable.append((inst, level))
        else:
            runnable.append((inst, "native"))

    # CR-087: snapshot manifest validation BEFORE and AFTER analysis
    fingerprint_before = None
    if any(is_external(inst) for inst, _lvl in runnable):
        fingerprint_before = _tree_fingerprint(root)

    def _run(inst: Analyzer, level: str):
        try:
            containment_level_var.set(level)
            findings, result = inst.run(root, files, timeout=timeout)
            for fnd in findings:
                fnd.origin_type = "analyzer"
                fnd.origin_tool = fnd.origin_tool or inst.id
            result.containment = level
            return inst.id, findings, result
        except Exception as exc:  # a crashing analyzer is a failed analyzer, not silent
            log.exception("analyzer %s crashed", inst.id)
            return inst.id, [], AnalyzerResult(
                analyzer_id=inst.id, status="failed", error=f"{type(exc).__name__}: {exc}")
        finally:
            containment_level_var.set(None)

    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(_run, inst, level) for inst, level in runnable]
        for fut in futures:
            out.append(fut.result())

    if fingerprint_before is not None and _tree_fingerprint(root) != fingerprint_before:
        # CR-087: an analyzer (or its children) wrote into the immutable
        # snapshot — every result of this batch is invalidated, fail closed
        log.error("snapshot modified during analyzer batch — invalidating "
                  "all results (CR-087)")
        out = [(aid, [], _invalidated_result(res))
               for aid, _fnd, res in out]
    return out


def _invalidated_result(res: AnalyzerResult) -> AnalyzerResult:
    """CR-087: honest invalidation marker for a batch that violated
    snapshot immutability."""
    return AnalyzerResult(
        analyzer_id=res.analyzer_id, status="failed",
        tool_version=res.tool_version, command=res.command,
        exit_code=res.exit_code, stdout="", stderr=res.stderr,
        duration_sec=res.duration_sec, finding_count=0,
        error=("snapshot modified during analysis — analyzer writes into "
               "the immutable snapshot are forbidden (CR-087); batch "
               "invalidated"),
        containment=res.containment)


# Built-in registrations (plugins may register more at runtime).
for _cls in (
    RuffAnalyzer, BanditAnalyzer, SemgrepAnalyzer, EslintAnalyzer, TscAnalyzer,
    PyrightAnalyzer, GitleaksAnalyzer, ShellcheckAnalyzer, HadolintAnalyzer,
    OsVScannerAnalyzer, PipAuditAnalyzer, NpmAuditAnalyzer, RadonAnalyzer,
    VultureAnalyzer, DebugStatementsAnalyzer, TaskMarkerAnalyzer,
):
    register(_cls)
