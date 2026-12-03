"""Trusted evidence evaluation for reproduction executions (CR-056/058 and
the 1.0.6 conservative-classification correction: CR-067/068/069/071/072).

Trust boundaries enforced here (see docs/EVIDENCE_PROVENANCE.md and
docs/EVIDENCE_CLASSIFICATION.md):

- Untrusted: AI suggestions, repository contents, repository-produced
  execution output, and any caller-supplied assertion outcomes.
- Trusted: the persisted assertion specification (approved before
  execution, hash-pinned), the persisted execution plan, the runner's own
  durable execution record (test_runs row), and the application-controlled
  evaluators in THIS module.

CONSERVATIVE CLASSIFICATION POLICY (1.0.6): a generic output or exit-code
observation is an OBSERVED FACT, not a proof of the claimed defect.
Repository-controlled output can never certify its own correctness, so
generic assertions classify as ``behavior_observed`` — supporting evidence
that requires human adjudication. The ONLY automatic defect-proof path is
the ``analyzer_rule`` evaluator: an independently maintained, application-
controlled analyzer rule re-established against the exact immutable
snapshot. Executed evidence can never automatically REFUTE a claim either
(CR-068/069): ordinary non-reproduction is inconclusive, and refutation
requires explicit human adjudication.
"""
from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import stat
from pathlib import Path

EVALUATOR_ID = "coderaven.evidence.evaluator"
EVALUATOR_VERSION = "2"
SPEC_VERSION = "assertion_spec_v2"
EVIDENCE_SCHEMA = "reproduction_evidence_v4"

# assertion kinds (defect claim vs absence claim)
DEFECT_KINDS = {"defect_behavior"}
ABSENCE_KINDS = {"absence_proof"}
ALL_KINDS = DEFECT_KINDS | ABSENCE_KINDS

# trusted, application-controlled evaluators. Anything else is
# UNSUPPORTED and can never produce proof — it forces "inconclusive".
#
# exit_status / output_contains / output_not_contains produce OBSERVED
# FACTS only (CR-067/068). absence_symbol performs syntax-aware symbol
# resolution where the language allows it and still yields only an
# observed fact (CR-069). analyzer_rule is the trusted-harness evaluator:
# an independently maintained analyzer rule re-established against the
# exact snapshot (CR-067: the only automatic defect-proof path).
DEFECT_EVALUATORS = {"exit_status", "output_contains", "analyzer_rule"}
ABSENCE_EVALUATORS = {"absence_symbol", "output_not_contains"}
ALL_EVALUATORS = DEFECT_EVALUATORS | ABSENCE_EVALUATORS

# CR-071: only a COMPLETED harness run (process executed to completion with
# an observed exit, not killed/refused/cancelled) is suitable for evidence
# evaluation. A "failed" execution may have failed for unrelated
# infrastructure reasons (missing executable, dependency error, timeout,
# signal) and can never satisfy a generic assertion.
EXECUTION_STATUSES_SUITABLE = {"completed"}


def sha256_file(path: str | Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


# ---------------------------------------------------------------------
# CR-072/082: safe, race-resistant artifact access
# ---------------------------------------------------------------------
# CR-082: bounded artifact consumption — the manifest-recorded size is the
# trusted bound; reads never exceed it
MAX_ARTIFACT_BYTES = 512 * 1024 * 1024

_DIR_OPEN_FLAGS = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
_FILE_OPEN_FLAGS = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)


def _load_manifest(run_row) -> tuple[dict, str]:
    try:
        manifest = json.loads(run_row["artifact_hashes_json"] or "{}")
    except (ValueError, TypeError, KeyError):
        return {}, "runner artifact manifest missing (CR-058)"
    if not isinstance(manifest, dict):
        return {}, "runner artifact manifest malformed (CR-058)"
    return manifest, ""


def _descriptor_traversal_supported() -> bool:
    """CR-082: descriptor-relative (openat-style) traversal requires real
    dir_fd support. On platforms without it we FAIL CLOSED — artifact
    evidence is refused rather than read through a racy path-based
    mechanism."""
    return os.open in os.supports_dir_fd and os.stat in os.supports_follow_symlinks


def _open_artifact_fd(run_row, path_key: str):
    """CR-058/072/082: open a runner-captured artifact through a fully
    contained, race-resistant mechanism and return (fd, st, problem).

    Security properties enforced here:
    - The artifact ROOT is the runner-recorded, execution-owned directory,
      validated by device+inode identity recorded in the manifest at
      execution time (root substitution is rejected).
    - EVERY path component is opened descriptor-relative with O_NOFOLLOW |
      O_DIRECTORY (openat discipline): no symlink anywhere in the traversal
      is followed, not only the final component.
    - The final file is opened with O_NOFOLLOW relative to its parent
      descriptor; identity (regular file) and size are taken from the OPEN
      fd, and hash+content are consumed through the SAME descriptor.
    - Reads are bounded by the manifest-recorded size.
    Honest limitations (documented, not hidden): openat removes symlink
    following from the traversal, and the root identity check detects root
    substitution; a directory replaced *between two openat calls* remains a
    theoretical kernel-level race outside this layer's control. Where
    descriptor-relative traversal is unsupported, this function FAILS
    CLOSED instead of falling back to a racy mechanism.
    """
    path = run_row[path_key] if path_key in run_row.keys() else None
    if not path:
        return None, None, f"runner recorded no {path_key}"
    manifest, problem = _load_manifest(run_row)
    if problem:
        return None, None, problem
    artifact_dir = manifest.get("artifact_dir")
    if not artifact_dir:
        return None, None, ("runner manifest does not record the execution-owned "
                            "artifact directory (legacy record — CR-072/082)")
    root_identity = manifest.get("artifact_root_identity") or {}
    if not root_identity.get("dev") or root_identity.get("ino") is None:
        return None, None, ("runner manifest lacks the artifact-root identity "
                            "(legacy record — CR-082 fail closed)")
    entry = manifest.get("artifacts", {}).get(str(path))
    if entry is None:
        return None, None, f"artifact {path!r} is not in the runner's manifest (unowned)"
    if not _descriptor_traversal_supported():
        return None, None, ("descriptor-relative artifact containment "
                            "unsupported on this platform — refusing (CR-082 "
                            "fail closed)")
    try:
        root_fd = os.open(artifact_dir, _DIR_OPEN_FLAGS)
    except OSError as exc:
        return None, None, f"artifact root cannot be opened safely: {exc}"
    fds = [root_fd]
    try:
        st = os.fstat(root_fd)
        if (st.st_dev != int(root_identity["dev"])
                or st.st_ino != int(root_identity["ino"])):
            return None, None, ("artifact root was substituted after execution "
                                "(identity mismatch — CR-082)")
        # CR-082 (CI/overlayfs): inode reuse after rmtree+mkdir must still
        # fail closed — require the execution-time nonce file to match.
        expected_nonce = root_identity.get("nonce")
        if expected_nonce:
            try:
                nonce_fd = os.open(".coderaven-artifact-root",
                                   _FILE_OPEN_FLAGS, dir_fd=root_fd)
            except OSError:
                return None, None, ("artifact root was substituted after execution "
                                    "(missing root nonce — CR-082)")
            try:
                got = os.read(nonce_fd, 128).decode("utf-8", errors="replace").strip()
            finally:
                os.close(nonce_fd)
            if got != expected_nonce:
                return None, None, ("artifact root was substituted after execution "
                                    "(root nonce mismatch — CR-082)")
        # canonical relative path under the recorded root
        try:
            rel = Path(path).relative_to(Path(artifact_dir))
        except ValueError:
            return None, None, (f"artifact {path!r} is outside the recorded "
                                "execution-owned artifact directory")
        parts = rel.parts
        if not parts or any(p in ("..", "") for p in parts):
            return None, None, f"unsafe artifact path: {path!r}"
        cur = root_fd
        for component in parts[:-1]:
            try:
                nxt = os.open(component, _DIR_OPEN_FLAGS, dir_fd=cur)
            except OSError as exc:
                return None, None, (f"unsafe path component {component!r} "
                                    f"(symlink or missing): {exc}")
            fds.append(nxt)
            cur = nxt
        try:
            fd = os.open(parts[-1], _FILE_OPEN_FLAGS, dir_fd=cur)
        except OSError as exc:
            return None, None, (f"artifact cannot be opened safely "
                                f"(symlink or missing): {exc}")
        fds.append(fd)
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return None, None, f"artifact is not a regular file: {path!r}"
        if entry.get("size") is not None and st.st_size != int(entry["size"]):
            return None, None, f"artifact {path!r} size mismatch"
        if st.st_size > MAX_ARTIFACT_BYTES:
            return None, None, f"artifact {path!r} exceeds the bounded size limit"
        return fd, st, ""
    finally:
        # close every intermediate descriptor; the returned fd is the LAST
        # one and stays open for the caller (who closes it after reading)
        for fd in fds[:-1]:
            try:
                os.close(fd)
            except OSError:
                pass


def _read_artifact_content(run_row, path_key: str):
    """Read + hash an artifact through the safely opened descriptor and
    verify the digest against the runner-recorded manifest (CR-058/083).
    Returns (content_bytes, sha256, problem)."""
    fd, st, problem = _open_artifact_fd(run_row, path_key)
    if fd is None:
        return None, None, problem
    try:
        h = hashlib.sha256()
        chunks = []
        remaining = st.st_size
        while remaining > 0:
            chunk = os.read(fd, min(65536, remaining))
            if not chunk:
                break
            h.update(chunk)
            chunks.append(chunk)
            remaining -= len(chunk)
        digest = h.hexdigest()
        # CR-083: the computed digest MUST match the authoritative manifest —
        # a modified artifact is rejected (integrity re-verified through the
        # same descriptor that produced the content)
        manifest, mproblem = _load_manifest(run_row)
        if mproblem:
            return None, None, mproblem
        entry = manifest.get("artifacts", {}).get(str(run_row[path_key]))
        if entry is None or digest != entry.get("sha256"):
            return None, None, (f"artifact {run_row[path_key]!r} modified since "
                                "execution (hash mismatch)")
        return b"".join(chunks), digest, ""
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


def _open_artifact(run_row, path_key: str) -> tuple[bytes | None, list[dict], str]:
    """CR-058/072/082 entry point: verify ownership, containment and
    integrity, consuming hash AND content through one safely opened
    descriptor. Returns (content_or_None, hash_records, problem_detail)."""
    content, digest, problem = _read_artifact_content(run_row, path_key)
    if problem:
        return None, [], problem
    return content, [{"path": str(run_row[path_key]), "sha256": digest}], ""


def _artifact_hash(run_row, path_key: str) -> tuple[str | None, str]:
    """Return (sha256, detail) for a runner-captured output file (CR-058/
    072/082)."""
    _content, hashes, problem = _open_artifact(run_row, path_key)
    if problem:
        return None, problem
    return hashes[0]["sha256"], ""


def _read_captured(run_row, path_key: str) -> tuple[str | None, str, list[dict]]:
    """Read a runner-captured output through the safe descriptor path."""
    content, hashes, problem = _open_artifact(run_row, path_key)
    if content is None:
        return None, problem, []
    return content.decode("utf-8", errors="replace"), "", hashes


# ---------------------------------------------------------------------
# CR-069: syntax-aware symbol resolution (Python)
# ---------------------------------------------------------------------
def _python_defines_symbol(content: str, symbol: str) -> tuple[bool | None, str]:
    """Resolve whether ``symbol`` is defined by this module using the AST.

    Handles functions, async functions, classes, assignments (single and
    tuple targets), annotated assignments, imports and import aliases, and
    dotted names (``Class.method`` / ``Class.attr``). Returns
    (True/False/None, detail); None means the file could not be soundly
    resolved (syntax error) — the caller must treat that as inconclusive.
    Aliases and imported names count as defined (the name exists in this
    module's namespace); dynamic binding (getattr/setattr/attribute
    targets) is NOT tracked — but the RESULT is only ever an observed fact
    that can never auto-refute a claim (CR-069), so incomplete dynamism is
    conservative.
    """
    try:
        tree = ast.parse(content)
    except SyntaxError as exc:
        return None, f"source not parseable: {exc}"
    names: set[str] = set()

    def add_target(t):
        if isinstance(t, ast.Name):
            names.add(t.id)
        elif isinstance(t, (ast.Tuple, ast.List)):
            for e in t.elts:
                add_target(e)
        elif isinstance(t, ast.Starred):
            add_target(t.value)
        # attribute targets (obj.x = ...) are dynamic: not tracked

    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, ast.Assign):
            for t in node.targets:
                add_target(t)
        elif isinstance(node, ast.AnnAssign):
            add_target(node.target)
        elif isinstance(node, ast.Import):
            for a in node.names:
                names.add(a.asname or a.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            for a in node.names:
                names.add(a.asname or a.name)
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            names.update(node.names)
    if symbol in names:
        return True, "symbol defined at module scope (AST-resolved)"
    if "." in symbol:
        head, rest = symbol.split(".", 1)
        leaf = rest.split(".")[0]
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef) and node.name == head:
                for sub in node.body:
                    if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        if sub.name == leaf:
                            return True, "dotted symbol resolved on its class (AST)"
                    elif isinstance(sub, ast.Assign):
                        for t in sub.targets:
                            if isinstance(t, ast.Name) and t.id == leaf:
                                return True, "dotted attribute resolved on its class (AST)"
        return False, f"dotted symbol {symbol!r} not resolvable in this module (AST)"
    return False, f"symbol {symbol!r} is not defined by this module (AST-resolved)"


# ---------------------------------------------------------------------
# CR-067/078/079: trusted-harness evaluator (policy-bound, claim-bound)
# ---------------------------------------------------------------------
_RULE_TOKEN = re.compile(r"^\[([A-Za-z0-9._-]+)\]\s")


def _ranges_overlap(a_start, a_end, b_start, b_end) -> bool:
    """CR-079: the analyzer finding's source range must actually intersect
    the finding's cited range."""
    if a_start is None or b_start is None:
        return False
    a_end = a_end if a_end is not None else a_start
    b_end = b_end if b_end is not None else b_start
    return int(a_start) <= int(b_end) and int(b_start) <= int(a_end)


def _claim_is_harness_bound(finding, analyzer_id: str, rule_id: str) -> tuple[bool, str]:
    """CR-079: automatic defect proof is restricted to claims whose MEANING
    is established by the analyzer rule itself — i.e. the finding IS that
    analyzer's own deterministic finding (analyzer origin, same tool, same
    stable rule identity). Broader AI-generated claims keep supporting-
    evidence or human-review status: the application does not attempt to
    establish semantic equivalence between an arbitrary AI claim and a rule."""
    if not finding:
        return False, "no finding available for claim binding"
    origin_type = (finding.get("origin_type") or "").lower()
    origin_agent = (finding.get("origin_agent") or "")
    title = (finding.get("title") or "")
    token = _RULE_TOKEN.match(title)
    if origin_type != "analyzer":
        return False, (f"finding is {origin_type or 'untyped'}-origin — "
                       "rule semantics cannot establish an arbitrary claim "
                       "(CR-079)")
    if origin_agent != analyzer_id:
        return False, (f"finding originated from {origin_agent!r}, not "
                       f"{analyzer_id!r} (CR-079)")
    if not token or token.group(1) != rule_id:
        return False, (f"finding title does not carry the exact rule identity "
                       f"[{rule_id}] (CR-079)")
    if finding.get("file_path") is None or finding.get("line_start") is None:
        return False, "finding lacks the canonical path/range needed for binding"
    return True, "finding is the analyzer's own deterministic claim for this rule"


def _run_analyzer_rule(snapshot_service, snapshot_id: int, analyzer_id: str,
                       rule_id: str, rel_path: str, consent: set[str] | None,
                       finding=None,
                       expected_version: str | None = None) -> dict:
    """CR-067/078/079: re-establish an analyzer rule against the EXACT
    immutable snapshot THROUGH THE AUTHORITATIVE EXECUTION-POLICY BOUNDARY
    (registry.authorized_run — the same consent/execution-risk policy as
    ordinary audits, probes and benchmarks; never analyzer.run() directly).

    Returns {result, harness_bound, observed_fact, analyzer_identity,
    detail}: result matched/no_match/not_run; harness_bound=True only when
    the claim binding establishes that this rule's semantics ARE the
    finding's claim (CR-079). Unavailable, unconsented, non-allowlisted or
    not-completed executions are honest negatives (not_run) — never faked.
    """
    from coderaven.analyzers import registry as analyzer_registry

    identity = {"analyzer_id": analyzer_id, "rule_id": rule_id,
                "path": rel_path, "consent_basis": "recorded_audit_analyzer_consent"}
    cls = analyzer_registry.get(analyzer_id)
    if cls is None:
        return {"result": "not_run", "harness_bound": False,
                "observed_fact": None, "analyzer_identity": identity,
                "detail": f"analyzer {analyzer_id!r} is not registered"}
    if not getattr(cls, "evidence_safe", False):
        # CR-078: only the reviewed safe deterministic allowlist may be used
        # for automatic evidence verification — risky analyzers are NOT
        # executed merely because an approved assertion references them
        return {"result": "not_run", "harness_bound": False,
                "observed_fact": None, "analyzer_identity": identity,
                "detail": (f"analyzer {analyzer_id!r} is not on the "
                           "evidence-safe allowlist (execution risks: "
                           f"{getattr(cls, 'execution_risks', []) or 'none declared'}) "
                           "— trusted-harness evaluation refused (CR-078)")}
    try:
        source = snapshot_service.snapshot_dir(snapshot_id)
    except (KeyError, ValueError, OSError):
        source = None
    if source is None:
        return {"result": "not_run", "harness_bound": False,
                "observed_fact": None, "analyzer_identity": identity,
                "detail": f"snapshot {snapshot_id} not materialized"}
    files = snapshot_service.files(snapshot_id)
    findings, result = analyzer_registry.authorized_run(
        analyzer_id, source, files, consent=consent,
        purpose="trusted-harness evidence evaluation")
    identity["containment"] = getattr(result, "containment", None)
    identity["snapshot_fingerprint_valid"] = (result.status != "failed"
                                              or "snapshot modified" not in
                                              (result.error or ""))
    if result.status == "skipped":
        return {"result": "not_run", "harness_bound": False,
                "observed_fact": None, "analyzer_identity": identity,
                "detail": f"analyzer execution not authorized: "
                          f"{result.skipped_reason} (CR-078)"}
    if result.status != "completed":
        return {"result": "not_run", "harness_bound": False,
                "observed_fact": None, "analyzer_identity": identity,
                "detail": (f"analyzer {analyzer_id!r} did not complete "
                           f"({result.status}) — inconclusive")}
    identity["tool_version"] = getattr(result, "tool_version", None)
    if expected_version and identity["tool_version"] != expected_version:
        return {"result": "not_run", "harness_bound": False,
                "observed_fact": None, "analyzer_identity": identity,
                "detail": (f"analyzer tool version {identity['tool_version']!r} "
                           f"does not match the pinned {expected_version!r} "
                           "(CR-079)")}
    # CR-079: EXACT rule identity (full bracket token, not a prefix), EXACT
    # canonical path (an omitted path matches nothing), relevant range
    if not rel_path:
        return {"result": "not_run", "harness_bound": False,
                "observed_fact": None, "analyzer_identity": identity,
                "detail": "no canonical source path pinned in the assertion — "
                          "an omitted path matches nothing (CR-079)"}
    bound, why = _claim_is_harness_bound(finding, analyzer_id, rule_id)
    for f in findings:
        token = _RULE_TOKEN.match(f.title or "")
        if not token or token.group(1) != rule_id:
            continue
        if (f.file_path or "") != rel_path:
            continue
        if finding and not _ranges_overlap(f.line_start, f.line_end,
                                           finding.get("line_start"),
                                           finding.get("line_end")):
            continue
        fact = (f"analyzer {analyzer_id}"
                f"({identity.get('tool_version') or 'version unrecorded'}) "
                f"rule {rule_id} re-established on {rel_path}"
                f"{':' + str(f.line_start) if f.line_start else ''}")
        return {"result": "matched", "harness_bound": bound,
                "observed_fact": fact, "analyzer_identity": identity,
                "detail": (fact + " — rule semantics establish the claim "
                           "(trusted harness)") if bound else
                          (fact + " — OBSERVED FACT only: the rule's semantics "
                           "do not establish this finding's broader claim "
                           f"({why}) (CR-079)")}
    return {"result": "no_match", "harness_bound": False,
            "observed_fact": (f"analyzer {analyzer_id} rule {rule_id} did not "
                              f"fire on {rel_path} against this snapshot"),
            "analyzer_identity": identity,
            "detail": "analyzer rule did not re-establish on the pinned "
                      "path/range — honest negative"}

# ---------------------------------------------------------------------
# Per-assertion evaluation
# ---------------------------------------------------------------------
def evaluate_assertion(a: dict, run_row, snapshot_service,
                       analyzer_consent: set[str] | None = None,
                       finding=None) -> dict:
    """Evaluate ONE approved assertion with a trusted, application-
    controlled evaluator against GENUINE runner results. Every result is
    labelled as an observed fact or a harness-established signature — never
    as an automatic proof of the finding's claim beyond what the evaluator
    semantics actually establish (CR-067)."""
    aid = a.get("id")
    ev = a.get("evaluator")
    params = a.get("params") or {}
    base = {"id": aid, "kind": a.get("kind"), "evaluator": ev,
            "evaluator_identity": f"{EVALUATOR_ID}/{ev} v{EVALUATOR_VERSION}",
            "input_artifacts": [], "observed_fact": None}

    if ev == "exit_status":
        exit_code = run_row["exit_code"]
        expected = params.get("expected_exit")
        observed = exit_code if exit_code is not None else "no-exit"
        matched = exit_code is not None and int(exit_code) == int(expected)
        return {**base, "result": "matched" if matched else "no_match",
                "observed_fact": f"process exit code {observed} (expected {expected})",
                "detail": "observed execution fact only — not proof of the "
                          "claimed defect (CR-067)"}

    if ev in ("output_contains", "output_not_contains"):
        stream = params.get("stream", "stdout")
        path_key = "stdout_path" if stream != "stderr" else "stderr_path"
        content, integrity, hashes = _read_captured(run_row, path_key)
        if content is None:
            return {**base, "result": "not_run", "detail": f"integrity: {integrity}"}
        truncated = False
        try:
            truncated = bool(json.loads(run_row["artifact_hashes_json"] or "{}")
                             .get("truncated"))
        except (ValueError, TypeError):
            truncated = False
        needle = params.get("needle", "")
        present = needle in content
        base["capture_complete"] = not truncated
        if ev == "output_contains":
            if truncated and not present:
                return {**base, "result": "not_run", "input_artifacts": hashes,
                        "detail": "marker absent from captured prefix; full output unavailable"}
            capture = "truncated" if truncated else "complete"
            fact = (f"marker {needle[:60]!r} {'present' if present else 'absent'} "
                    f"in {capture} {stream} capture")
            return {**base, "result": "matched" if present else "no_match",
                    "input_artifacts": hashes, "observed_fact": fact,
                    "detail": "observed execution fact only — the marker's "
                              "presence does not establish the claimed defect "
                              "(CR-067)"}
        # output_not_contains: an observed absence from a COMPLETE capture.
        # It documents what a command emitted — it can never establish that
        # a defect cannot occur (CR-068).
        if truncated:
            return {**base, "result": "not_run", "input_artifacts": hashes,
                    "detail": "output capture incomplete — observation "
                              "unreliable (inconclusive)"}
        fact = f"marker {needle[:60]!r} absent from complete {stream} capture"
        return {**base, "result": "matched" if not present else "no_match",
                "input_artifacts": hashes, "observed_fact": fact,
                "detail": "observed fact only — absence of a marker from one "
                          "run never proves the defect impossible (CR-068)"}

    if ev == "absence_symbol":
        # CR-069: syntax-aware symbol resolution where the language allows
        # it; the RESULT is still only an observed fact — an absent symbol
        # never dismisses a finding by itself.
        path, symbol = params.get("path"), params.get("symbol")
        try:
            content = snapshot_service.file_content(run_row["snapshot_id"], path)
        except (FileNotFoundError, OSError, ValueError, KeyError) as exc:
            return {**base, "result": "not_run",
                    "detail": f"snapshot source unavailable: {exc}"}
        defined, detail = _python_defines_symbol(content, symbol)
        if defined is None:
            return {**base, "result": "not_run",
                    "detail": f"symbol resolution unsound: {detail} — inconclusive"}
        return {**base, "result": "matched" if not defined else "no_match",
                "observed_fact": detail,
                "detail": "observed fact only — symbol absence does not "
                          "establish that the reported defect is impossible "
                          "(aliases, dynamic dispatch, generated code and "
                          "cross-file references are not disproven) (CR-069)"}

    if ev == "analyzer_rule":
        # trusted harness: policy-bound, claim-bound re-establishment of an
        # independently maintained rule on the exact snapshot (CR-078/079)
        outcome = _run_analyzer_rule(
            snapshot_service, run_row["snapshot_id"],
            params.get("analyzer_id", ""), params.get("rule_id", ""),
            params.get("path", ""), consent=analyzer_consent,
            finding=finding, expected_version=params.get("expected_version"))
        return {**base, "result": outcome["result"],
                "harness_bound": outcome["harness_bound"],
                "analyzer_identity": outcome["analyzer_identity"],
                "observed_fact": outcome["observed_fact"],
                "detail": outcome["detail"]}

    # unknown evaluator — explicitly unsupported, never proof
    return {**base, "result": "unsupported",
            "detail": f"evaluator {ev!r} is not trusted — assertion inconclusive"}


def evaluate_spec(spec: dict, run_row, snapshot_service,
                  analyzer_consent: set[str] | None = None,
                  finding=None) -> dict:
    """Evaluate a full approved specification against a trusted runner
    record under the CONSERVATIVE CLASSIFICATION POLICY (1.0.6):

      harness_established  — an independently maintained analyzer rule
                             re-confirmed the deterministic defect signature
                             (the only automatic defect-proof path)
      behavior_observed    — generic output/exit assertions matched:
                             OBSERVED FACTS, supporting evidence requiring
                             human adjudication; never converts to a
                             verified defect by itself (CR-067)
      execution_incomplete — the harness did not complete (infrastructure
                             failure, refusal, cancellation) (CR-071)
      inconclusive         — nothing decisive observed, including ordinary
                             non-reproduction and absence observations
                             (CR-068/069: executed evidence never refutes)
      invalid              — contradictory results / unsuitable record
    """
    # CR-078: analyzer executions are authorized with the AUDIT JOB's
    # recorded analyzer consent — trusted-harness evaluations never bypass
    # the execution-risk policy and never run unauthorized tools repeatedly
    results = [evaluate_assertion(a, run_row, snapshot_service,
                                  analyzer_consent=analyzer_consent,
                                  finding=finding)
               for a in spec.get("assertions", [])]
    harness_bound = any(r["result"] == "matched"
                        and r["evaluator"] == "analyzer_rule"
                        and r.get("harness_bound") for r in results)
    harness_fired = any(r["result"] == "matched"
                        and r["evaluator"] == "analyzer_rule" for r in results)
    generic_matched = any(r["result"] == "matched"
                          and r["evaluator"] in ("exit_status", "output_contains")
                          for r in results)
    # CR-056 (preserved): contradictory simultaneous confirmation and
    # refutation results in one specification are invalid
    defect_matched = any(r["result"] == "matched" and r["kind"] in DEFECT_KINDS
                         for r in results)
    absence_matched = any(r["result"] == "matched" and r["kind"] in ABSENCE_KINDS
                          for r in results)
    # CR-084: every approved assertion is MANDATORY — the specification is
    # successfully evaluated only when EVERY assertion completed and matched
    all_matched = bool(results) and all(r["result"] == "matched" for r in results)
    any_unsupported = any(r["result"] == "unsupported" for r in results)
    any_not_run = any(r["result"] == "not_run" for r in results)
    execution_ok = (run_row["status"] in EXECUTION_STATUSES_SUITABLE)
    # CR-071: harness completion requires an OBSERVED exit — never inferred
    observed_exit = run_row["exit_code"] is not None

    if not execution_ok:
        return {"results": results, "classification": "execution_incomplete",
                "reasons": [f"execution status {run_row['status']!r} — the "
                            "evidence-collection process did not complete "
                            "successfully (infrastructure failures, missing "
                            "executables, timeouts and signals are never "
                            "suitable for generic assertions) (CR-071)"]}
    if not observed_exit:
        return {"results": results, "classification": "execution_incomplete",
                "reasons": ["execution record has no observed exit — evidence "
                            "collection incomplete (CR-071)"]}
    if defect_matched and absence_matched:
        return {"results": results, "classification": "invalid",
                "reasons": ["contradictory simultaneous confirmation and "
                            "refutation results in one specification (CR-056)"]}
    # CR-084: unsupported or unavailable assertions are checked BEFORE any
    # success classification — a successful analyzer assertion can never
    # declare the specification evaluated while other mandatory assertions
    # are unavailable or unsupported
    if any_unsupported:
        return {"results": results, "classification": "inconclusive",
                "reasons": ["unsupported mandatory assertion — the "
                            "specification is not successfully evaluated; "
                            "partial observations are recorded without "
                            "overstating completion (CR-084/CR-056)"]}
    if any_not_run:
        return {"results": results, "classification": "inconclusive",
                "reasons": ["not every mandatory assertion could be evaluated "
                            "against the recorded execution — the "
                            "specification is incomplete (CR-084)"]}
    if defect_matched and absence_matched:
        return {"results": results, "classification": "invalid",
                "reasons": ["contradictory simultaneous confirmation and "
                            "refutation results in one specification (CR-056)"]}
    if all_matched and harness_bound:
        return {"results": results, "classification": "harness_established",
                "reasons": ["EVERY mandatory assertion completed and matched; "
                            "an independently maintained analyzer rule whose "
                            "semantics establish this finding's own "
                            "deterministic claim re-fired on the pinned path "
                            "and range (trusted harness, CR-079)"]}
    if all_matched and (generic_matched or harness_fired):
        # fully evaluated: matched generic observations, or an analyzer rule
        # firing for a claim it does not semantically establish — supporting
        # facts only. Partial completion (some assertions matched, others
        # not) never reaches this branch — it stays inconclusive (CR-084)
        return {"results": results, "classification": "behavior_observed",
                "reasons": ["OBSERVED EXECUTION FACTS only — repository-"
                            "controlled output cannot certify the claimed "
                            "defect, and rule semantics do not establish an "
                            "unrelated AI claim (CR-067/079; human "
                            "adjudication required)"]}
    return {"results": results, "classification": "inconclusive",
            "reasons": ["no decisive observation for the claim — ordinary "
                        "non-reproduction and absence observations are "
                        "inconclusive, never refutation (CR-068/069)"]}


# ---------------------------------------------------------------------
# Specification validation
# ---------------------------------------------------------------------
def validate_assertion_spec(spec: dict) -> list[str]:
    """Validate an assertion specification BEFORE it can be approved and
    persisted (CR-056). Returns a list of problems (empty = valid)."""
    problems: list[str] = []
    if not isinstance(spec, dict) or spec.get("version") != SPEC_VERSION:
        problems.append(f"spec version must be {SPEC_VERSION!r}")
        return problems
    assertions = spec.get("assertions")
    if not isinstance(assertions, list) or not assertions:
        problems.append("spec requires at least one assertion")
        return problems
    seen_ids = set()
    for a in assertions:
        if not isinstance(a, dict):
            problems.append(f"assertion not an object: {a!r}")
            continue
        aid = a.get("id")
        if not aid or aid in seen_ids:
            problems.append(f"assertion id missing or duplicate: {aid!r}")
        seen_ids.add(aid)
        if a.get("kind") not in ALL_KINDS:
            problems.append(f"assertion {aid!r}: kind must be one of {sorted(ALL_KINDS)}")
        if a.get("evaluator") not in ALL_EVALUATORS:
            problems.append(
                f"assertion {aid!r}: evaluator {a.get('evaluator')!r} is not a "
                f"trusted evaluator ({sorted(ALL_EVALUATORS)})")
            continue
        kind, ev = a.get("kind"), a.get("evaluator")
        if kind in DEFECT_KINDS and ev not in DEFECT_EVALUATORS:
            problems.append(f"assertion {aid!r}: evaluator {ev!r} cannot establish a defect")
        if kind in ABSENCE_KINDS and ev not in ABSENCE_EVALUATORS:
            problems.append(f"assertion {aid!r}: evaluator {ev!r} cannot claim absence")
        params = a.get("params") or {}
        if not isinstance(params, dict):
            problems.append(f"assertion {aid!r}: params must be an object")
            continue
        if ev in ("output_contains", "output_not_contains"):
            if not isinstance(params.get("needle"), str) or not params.get("needle"):
                problems.append(f"assertion {aid!r}: needle required")
            if params.get("stream") not in ("stdout", "stderr"):
                problems.append(f"assertion {aid!r}: stream must be stdout|stderr")
        if ev == "exit_status":
            if not isinstance(params.get("expected_exit"), int):
                problems.append(f"assertion {aid!r}: expected_exit (int) required")
        if ev == "absence_symbol":
            if not params.get("path") or not params.get("symbol"):
                problems.append(f"assertion {aid!r}: path and symbol required")
        if ev == "analyzer_rule":
            if not params.get("analyzer_id") or not params.get("rule_id"):
                problems.append(f"assertion {aid!r}: analyzer_id and rule_id required")
            from coderaven.analyzers import registry as analyzer_registry
            cls = analyzer_registry.get(params.get("analyzer_id", ""))
            if not cls:
                problems.append(
                    f"assertion {aid!r}: analyzer {params.get('analyzer_id')!r} "
                    "is not registered")
            elif not getattr(cls, "evidence_safe", False):
                # CR-078: only the reviewed safe deterministic allowlist may
                # anchor automatic evidence — refuse at approval time
                problems.append(
                    f"assertion {aid!r}: analyzer {params.get('analyzer_id')!r} "
                    "is not on the evidence-safe allowlist (execution risks: "
                    f"{getattr(cls, 'execution_risks', []) or 'none declared'}) — "
                    "trusted-harness evaluation is refused (CR-078)")
            # CR-079: an omitted path matches nothing and is rejected
            if not params.get("path"):
                problems.append(
                    f"assertion {aid!r}: analyzer_rule requires the canonical "
                    "source path (an omitted path matches nothing — CR-079)")
    return problems
