"""Independent Verification Engine (product spec §8).

Every significant AI finding is re-examined independently:
  1. Deterministic checks first: file/line exist in the snapshot; evidence text
     actually appears in the file; a bounded guard-pattern search looks for
     existing protections; relevant tests are located.
  2. AI verification (only when a provider is configured): an Independent
     Finding Verifier agent re-inspects the actual source, callers and tests,
     challenges the original claim, and returns confirmed/refuted/inconclusive
     with verbatim evidence.

Agreement between AI agents is never treated as proof. Findings that cannot be
verified keep their suspected status; high-severity unverified AI findings are
explicitly flagged for human review.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time

from pydantic import BaseModel, Field, field_validator

from coderaven.repo.languages import physical_lines
from coderaven.agents.base import Agent
from coderaven.ai.base import Message, ProviderError, estimate_tokens
from coderaven.ai.structured import ask_json
from coderaven.verification.investigation import build_investigation_pack
from coderaven.core.events import EventBus

log = logging.getLogger("coderaven.verification")

GUARD_PATTERNS = [
    (re.compile(r"isinstance\s*\("), "type check"),
    (re.compile(r"if\s+not\s+\w+"), "guard clause"),
    (re.compile(r"try\s*:"), "exception guard"),
    (re.compile(r"@\w*require"), "auth decorator"),
    (re.compile(r"current_user|g\.user|session\[.user.\]|verify|authoriz|permission", re.IGNORECASE), "authorization reference"),
    (re.compile(r"parametrize?\b|escape|sanitize|validate|redact|allowlist|whitelist", re.IGNORECASE), "validation/sanitization"),
    (re.compile(r"asyncio\.(Lock|Semaphore)|threading\.(Lock|RLock|Semaphore)"), "synchronization primitive"),
    (re.compile(r"with\s+\w+:|closing\("), "resource context manager"),
]

VERIFIER_TASK = """\
You are the Independent Finding Verifier. A previous agent reported the finding below.
Your job is to CHALLENGE it against the actual source provided.

Steps:
1. Re-read the cited file and lines in the provided source.
2. Check whether the claimed execution path is actually reachable.
3. Look for existing protections (validation, guards, try/except, locking, auth checks) near the cited code or in callers.
4. Check the tests you were shown: does any test already cover this behavior?
5. Decide.

Respond with JSON only:
{
  "verdict": "confirmed|refuted|inconclusive",
  "confidence": 0.0-1.0,
  "reasoning": "step-by-step reasoning grounded in the code you saw",
  "evidence": "verbatim code lines supporting your verdict (quote real code)",
  "execution_path_possible": true|false|null,
  "protections_found": "protections that mitigate or defeat the claim, else null",
  "tests_checked": "what the tests show about this behavior, else null"
}
Adversarial challenge checklist — actively try to DISPROVE the claim by
investigating each of these; record what you found in reasoning:
- existing protections (validation, guards, try/except, locking, auth checks)
- unreachable code paths (dead code, feature flags, config that prevents the path)
- incorrect assumptions in the claim (wrong types, wrong state, wrong caller)
- state constraints that prevent the state the claim requires
- contradictory tests (tests that pin the behavior the claim says is broken)
- alternate execution paths that reach the same sink safely
- incorrect source interpretation (misread logic, macros, framework behavior)
- duplicate findings (is this the same defect as something already verified?)
- missing environmental prerequisites (the defect needs a configuration or
  dependency that this repository does not have)

Rules of evidence (violating these makes your verdict unreliable):
- Quote code you actually saw. Refutation evidence MUST be verbatim lines
  from the provided source — invented "evidence" is worse than
  inconclusive, and ungrounded refutations are auto-disputed.
- NEVER assert standard-library or framework behavior from memory. If your
  refutation depends on what a library function "does" (e.g. which URL
  schemes it accepts, what it returns, when it raises), you must either
  (a) show library code or documentation present in the evidence you were
  given, or (b) phrase the claim narrowly about THIS call site — e.g.
  "the scheme is not constrained in this call, so the claimed risk is not
  excluded" — instead of a general claim like "urlopen cannot open file
  URLs". A wrong general fact is a straw man and will not dismiss anything.
- If the finding cites an ANALYZER rule (e.g. [B310] [B602] [I001]), judge
  whether the rule's specific concern applies at THIS call site: what is
  the tainted value, what is the sink, what constraint is missing. Do not
  debate the rule's usefulness in general.
- Do not equate the other agent's confidence with evidence — you are NOT
  told their confidence or verdict, only the claim itself. If you cannot
  decide, verdict must be "inconclusive" and reasoning must say exactly
  what is missing.
"""

# CR-117: the FLAT experimental arm's prompt — plain adjudication of the
# claim against the file, without the investigation pack, de-anchored claim
# discipline or the adversarial critique checklist of the focused workflow.
FLAT_VERIFIER_TASK = """You are a code-verification assistant. Given a finding claim, the
deterministic pre-check results and the current source, decide whether the
claim is a real defect in THIS snapshot. Answer with JSON matching the
verification schema. Be concise."""


class VerificationInfeasible(Exception):
    """1.1.12: verification cannot run for this configuration — the computed
    request budget is below the MEASURED minimal request. Disclosed skip,
    never a manufactured verdict and never a silent uniform failure."""


class VerificationVerdict(BaseModel):
    verdict: str
    confidence: float = Field(ge=0.0, le=1.0, default=0.5)
    reasoning: str = ""
    evidence: str | None = None
    execution_path_possible: bool | None = None
    protections_found: str | None = None
    tests_checked: str | None = None

    @field_validator("verdict")
    @classmethod
    def _v(cls, val: str) -> str:
        val = val.strip().lower()
        if val not in ("confirmed", "refuted", "inconclusive"):
            raise ValueError("verdict must be confirmed|refuted|inconclusive")
        return val


def _normalize_code(text: str) -> str:
    """Whitespace-insensitive code normalization for evidence matching:
    strip each line, drop empty lines, join with single spaces."""
    return " ".join(line.strip() for line in text.splitlines() if line.strip())


_GUTTER_RE = re.compile(r"^\s*\d+\s?")


def _strip_line_number_gutter(text: str) -> str:
    """P1.5: analyzer tools (Bandit) emit evidence WITH line-number gutters —
    ``124     try:\\n125         with urllib.request.urlopen(`` — while the
    snapshot source has no gutter, so the 1.1.5 matcher failed
    ``evidence_in_source`` on perfectly grounded analyzer evidence (finding
    6309, job 65). For analyzer-origin findings the gutter is stripped per
    line BEFORE normalization. AI-origin evidence is never gutter-stripped:
    a fabricated model excerpt claiming to be source must still match the
    file verbatim (CR-025 unchanged)."""
    return "\n".join(_GUTTER_RE.sub("", line) for line in text.splitlines())


def _cited_range(finding: dict, total_lines: int) -> tuple[int, int] | None:
    """Parse and validate the cited 1-based inclusive range; None if invalid."""
    try:
        ls = int(finding.get("line_start"))
        le = int(finding.get("line_end") or finding.get("line_start"))
    except (TypeError, ValueError):
        return None
    if ls < 1 or le < ls or le > total_lines:
        return None
    return (ls, le)


class VerificationEngine:
    def __init__(self, db, events: EventBus, snapshot_service, manager,
                 cfg_audit, coverage):
        self.db = db
        self.events = events
        self.snap = snapshot_service
        self.manager = manager
        self.cfg = cfg_audit
        self.coverage = coverage

    def _job_provider_kwargs(self, job_id: int | None) -> dict:
        """Prefer the audit job's provider/model for verification inference
        so LAN/portable jobs do not silently fall back to the default
        Station provider. Provider/model live in jobs.config_json."""
        if not job_id:
            return {}
        row = self.db.query_one(
            "SELECT config_json FROM jobs WHERE id = ?", (job_id,))
        if not row:
            return {}
        try:
            cfg = json.loads(row["config_json"] or "{}")
        except (TypeError, ValueError, json.JSONDecodeError):
            return {}
        out: dict = {}
        if cfg.get("provider"):
            out["provider_name"] = cfg["provider"]
        if cfg.get("model"):
            out["model"] = cfg["model"]
        return out

    # ------------------------------------------------- deterministic checks
    def deterministic_checks(self, snapshot_id: int, finding: dict) -> dict:
        result = {"location_valid": None, "evidence_in_source": None,
                  "guards_found": [], "tests_found": [], "error": None}
        from coderaven.audit.findings import validate_finding_coordinates

        coordinate_error = validate_finding_coordinates(finding)
        if finding.get("location_valid") == 0 or coordinate_error:
            result.update(location_valid=False, range_valid=False,
                          error=coordinate_error or "invalid stored finding location")
            return result
        path = finding.get("file_path")
        if not path:
            result["location_valid"] = False
            result["error"] = "no file_path"
            return result
        try:
            source = self.snap.file_content(snapshot_id, path)
        except (FileNotFoundError, OSError) as exc:
            result["location_valid"] = False
            result["error"] = f"file not in snapshot: {exc}"
            return result
        result["location_valid"] = True
        lines = physical_lines(source)
        ls = finding.get("line_start")
        le = finding.get("line_end")
        # CR-025: strict range validation — reversed, missing, malformed and
        # out-of-bounds ranges are rejected wherever precise locations matter.
        if ls is None or str(ls).strip() == "":
            result["location_valid"] = False
            result["range_valid"] = False
            result["error"] = "missing line_start — precise location required"
        else:
            try:
                ls_i = int(ls)
                le_i = int(le) if le not in (None, "") else ls_i
            except (TypeError, ValueError):
                result["location_valid"] = False
                result["range_valid"] = False
                result["error"] = f"malformed range values: {ls!r}, {le!r}"
            else:
                if ls_i < 1 or ls_i > len(lines):
                    result["location_valid"] = False
                    result["range_valid"] = False
                    result["error"] = f"line {ls_i} beyond file length {len(lines)}"
                elif le_i < ls_i:
                    result["location_valid"] = False
                    result["range_valid"] = False
                    result["error"] = f"reversed range {ls_i}-{le_i}"
                elif le_i > len(lines):
                    result["location_valid"] = False
                    result["range_valid"] = False
                    result["error"] = f"line_end {le_i} beyond file length {len(lines)}"
                else:
                    result["location_valid"] = True
                    result["range_valid"] = True
                    result["range"] = [ls_i, le_i]
        evidence = finding.get("evidence") or ""
        result["evidence_in_source"] = False
        result["evidence_in_range"] = False
        if evidence.strip():
            # P1.5: analyzer evidence carries line-number gutters produced by
            # the tool; strip them for analyzer-origin findings before the
            # CR-025 full-string match. AI-origin evidence keeps the strict
            # verbatim requirement.
            ev_text = evidence
            if finding.get("origin_type") == "analyzer":
                ev_text = _strip_line_number_gutter(ev_text)
            # CR-025: the FULL evidence string (whitespace-normalized) must be
            # found in the source — not a truncated 80-character prefix of the
            # first line, which matches almost any code excerpt.
            ev_norm = _normalize_code(ev_text)
            src_norm = _normalize_code(source)
            # IR-063 (1.1.16->1.1.17): a bare substring match credited
            # PARTIAL token matches — e.g. evidence "for i in range(n)"
            # matched inside source "for item in range(nums)" because the
            # text spans token boundaries. Grounding requires the match to
            # start and end at token boundaries.
            ev_in_source = False
            if ev_norm:
                pattern = re.compile(r"(?<![\w])" + re.escape(ev_norm) +
                                     r"(?![\w])")
                ev_in_source = bool(pattern.search(src_norm))
            if ev_in_source:
                result["evidence_in_source"] = True
                # verification-grade evidence must ground inside the exact
                # cited range; a small ±3-line window is loose grounding only.
                rng = _cited_range(finding, len(lines))
                if rng is not None:
                    lo, hi = rng
                    range_text = _normalize_code("\n".join(lines[lo - 1:hi]))
                    window_text = _normalize_code(
                        "\n".join(lines[max(0, lo - 4):hi + 3]))
                    result["evidence_in_range"] = bool(range_text) and ev_norm in range_text
                    result["evidence_in_window"] = ev_norm in window_text
                else:
                    result["range_required_but_invalid"] = True
        try:
            ls_safe = int(ls) if ls is not None and str(ls).strip().lstrip("-").isdigit() else 1
        except (TypeError, ValueError):
            ls_safe = 1
        start = max(0, ls_safe - 20)
        window = "\n".join(lines[start:ls_safe + 20]) if ls_safe else source[:5000]
        for pattern, label in GUARD_PATTERNS:
            if pattern.search(window):
                result["guards_found"].append(label)
        # P1.4/issue-12: deterministic advisory notes for known analyzer
        # families, so the verifier argues the actual call site instead of
        # a remembered library fact (job 65: 14B refuted B310 with the
        # false claim that urlopen cannot open file: URLs).
        notes: list[str] = []
        window_text = window if ls_safe else source[:5000]
        if re.search(r"urllib\.request\.urlopen|requests\.get|http\.client", window_text):
            notes.append(
                "urlopen/request call present in the cited window: for "
                "[B310]-family claims the deciding factor is whether the URL "
                "SCHEME is constrained at THIS call site (allowlist, literal "
                "https input, validated host) — not a general statement "
                "about which schemes the library supports.")
        if notes:
            result["deterministic_notes"] = notes
        # CR-007: the files table column is `path` (not file_path). Relevance:
        # tests whose path mentions the target module name rank first.
        try:
            module_stem = (finding.get("file_path") or "").rsplit("/", 1)[-1].rsplit(".", 1)[0]
            test_rows = self.db.query(
                "SELECT path FROM files WHERE snapshot_id = ? "
                "AND (path LIKE ? OR path LIKE ?) ORDER BY CASE WHEN path LIKE ? THEN 0 ELSE 1 END, path",
                (snapshot_id, "%test%", "%tests/%", f"%{module_stem}%"))
            result["tests_found"] = [r["path"] for r in test_rows[:10]]
        except Exception as exc:
            # silent swallowing hid this defect for the entire 1.0.0 release
            result["error"] = (result.get("error") or "") + f"test discovery failed: {exc}"
            result["tests_found"] = []
        return result

    # ------------------------------------------------------ status mapping
    def apply_verdict(self, finding_id: int, finding: dict, det: dict,
                      ai_verdict: VerificationVerdict | None,
                      human_adjudicated: bool = False,
                      adjudicator: str | None = None,
                      mode: str = "focused") -> str:
        """Compute the new finding status and write verification JSON.

        AI findings are never marked verified_defect unless the verifier
        confirmed them AND deterministic location checks passed.
        """
        severity = (finding.get("severity") or "medium").lower()
        verification = {
            "mode": mode,  # CR-117: actual verification workflow used
            "deterministic": {k: v for k, v in det.items() if k != "error"} | {"error": det.get("error")},
            "ai": ai_verdict.model_dump() if ai_verdict else None,
            "ai_reasoning_only": (ai_verdict.execution_path_possible
                                  if ai_verdict else None),
            "verification_available": ai_verdict is not None,
            "independent_proof": None,
            "evidence_standard": (
                "verified_defect requires: strictly valid cited range, FULL "
                "evidence grounded inside the EXACT cited range (CR-025), AI "
                "confirmation, AND independent proof: deterministic analyzer "
                "corroboration, a provided reproduction, or documented human "
                "adjudication. AI-supplied booleans (e.g. "
                "execution_path_possible) are reasoning, not evidence."),
            "verified_at": time.time(),
        }
        if human_adjudicated:
            verification["independent_proof"] = {
                "kind": "human_adjudication",
                "authority": adjudicator or "unrecorded",
                "note": "status set by explicit human adjudication via API",
            }
        new_status = finding.get("status") or "suspected_defect"
        if not det.get("location_valid", False):
            new_status = "requires_human_review"
            verification["conclusion"] = "invalid location — finding could not be grounded in the snapshot"
        elif not self._range_valid(det, finding):
            new_status = "requires_human_review"
            verification["conclusion"] = ("incomplete source range — line_end beyond the file or "
                                          "invalid; the cited range could not be validated")
        elif ai_verdict is None:
            # 1.1.11 audit: an outage must not permanently consume the
            # finding's verification slot — these records are marked
            # retryable (the CR-148 safeguard is untouched: REAL verdicts
            # are never re-verified)
            if severity in ("critical", "high"):
                new_status = "requires_human_review"
                verification["conclusion"] = "verification engine unavailable (no model configured); high severity requires human review"
                verification["retryable"] = 1
            else:
                new_status = "suspected_defect"
                verification["conclusion"] = "verification engine unavailable; finding remains unverified"
                verification["retryable"] = 1
        elif ai_verdict.verdict == "confirmed":
            # CR-025: the AI-supplied execution_path_possible boolean is
            # reasoning, not evidence. Verification requires the FULL evidence
            # grounded in the EXACT cited range plus INDEPENDENT proof.
            strict_range = det.get("evidence_in_range") is True
            proof = verification["independent_proof"] or self._independent_proof(finding, det)
            if proof and not human_adjudicated:
                verification["independent_proof"] = proof
            supporting = None
            if not verification["independent_proof"]:
                supporting = self._executed_supporting_evidence(finding)
            if strict_range and verification["independent_proof"]:
                new_status = "verified_defect"
                verification["conclusion"] = (
                    "verified: evidence grounded in the exact cited range with "
                    f"independent proof ({verification['independent_proof']['kind']})")
            elif supporting:
                # CR-067: generic observed facts SUPPORT the claim but can
                # never verify it — surface for human adjudication instead
                # of silently downgrading to plain suspected
                verification["supporting_evidence"] = supporting
                new_status = "requires_human_review"
                verification["conclusion"] = (
                    "AI confirmed and reproduction executed, but the evidence "
                    "establishes observed execution FACTS only — the specific "
                    "defect claim requires human adjudication (CR-067)")
            else:
                new_status = "suspected_defect"
                missing = []
                if not strict_range:
                    missing.append("evidence not grounded in the exact cited range")
                if not verification["independent_proof"]:
                    missing.append("no independent proof (trusted-harness "
                                   "analyzer rule, or human adjudication)")
                verification["conclusion"] = (
                    "AI confirmed but verification withheld: " + "; ".join(missing)
                    + " — finding stays suspected")
        elif ai_verdict.verdict == "refuted":
            # CR-036: the REFUTATION evidence itself must be independently
            # validated — the 1.0.2 branch checked the ORIGINAL finding's
            # evidence_in_source flag, so an AI could dismiss a genuine
            # finding with invented evidence and a high confidence value.
            # Confidence scores and AI agreement NEVER establish
            # false_positive status: only recorded human adjudication can
            # (CR-068/069 — executed evidence never refutes); everything
            # else stays disputed.
            ref_grounding = self._refutation_grounding(finding, ai_verdict.evidence)
            verification["refutation_grounding"] = ref_grounding
            ref_proof = (verification["independent_proof"]
                         or self._refutation_proof(finding))
            if ref_proof and not human_adjudicated:
                verification["independent_proof"] = ref_proof
            if verification["independent_proof"]:
                new_status = "false_positive"
                verification["conclusion"] = (
                    "refutation accepted: "
                    f"{verification['independent_proof']['kind']} establishes the "
                    "alleged defect cannot occur as claimed")
            elif ref_grounding["grounded"] and ref_grounding["in_range"]:
                new_status = "disputed_finding"
                verification["conclusion"] = (
                    "verifier refuted the claim with grounded evidence, but without "
                    "deterministic refutation, executed reproduction or human "
                    "adjudication — disputed, NOT dismissed (CR-036)")
            else:
                new_status = "disputed_finding"
                why = ("refutation evidence is NOT grounded in the snapshot"
                       if not ref_grounding["grounded"] else
                       "refutation evidence is grounded but outside the cited range")
                verification["conclusion"] = (
                    f"verifier refuted the claim but {why} — disputed, not dismissed")
        else:
            new_status = "inconclusive"
            verification["conclusion"] = "verifier could not decide: " + (ai_verdict.reasoning[:200] or "no reasoning given")
        self.db.update("findings", finding_id, {
            "status": new_status,
            "verification_json": json.dumps(verification, default=str),
            "updated_at": time.time(),
        })
        return new_status

    # rule→category semantics: a corroboration counts ONLY when the analyzer
    # rule actually establishes what the AI finding claims (CR-041). Static
    # analyzer output never proves claims beyond what its rule establishes.
    RULE_CATEGORY_MAP = {
        "bandit": {"security", "injection", "xss", "crypto", "secrets",
                   "dangerous_api", "code_execution"},
        "semgrep": {"security", "injection", "xss", "dangerous_api",
                    "code_execution"},
        "ruff": {"code_quality", "lint", "unused_code", "style", "import"},
        "radon": {"complexity", "maintainability"},
        "vulture": {"unused_code", "dead_code"},
        "debug-statements": {"debug_artifact", "debugging", "leftover_debug"},
        "task-markers": {"task_marker", "incomplete_work", "todo"},
        "shellcheck": {"shell", "code_quality", "lint"},
        "eslint": {"code_quality", "lint", "security"},
    }

    # CR-044/056/067: outcome vocabulary for executed reproduction evidence
    # under the CONSERVATIVE CLASSIFICATION POLICY — generic output/exit
    # observations are supporting facts (behavior_observed), never automatic
    # defect proof; only the trusted-harness analyzer rule establishes a
    # defect automatically; executed evidence NEVER refutes (CR-068/069)
    EXEC_OUTCOMES = ("harness_established", "behavior_observed",
                     "execution_incomplete", "inconclusive", "invalid")
    TRUSTED_RUNNER = "coderaven.sandbox"

    @staticmethod
    def _plan_row_hash(plan) -> str:
        """CR-081/083: THE plan-integrity derivation — recomputed from the
        PERSISTED ROW at pre-execution authorization, at evidence recording
        and at proof-time revalidation. Any change to the frozen command,
        environment, isolation policy (including the CR-080 frozen tier),
        limits, network authorization or bindings breaks the hash."""
        return hashlib.sha256(json.dumps({
            "finding_uid": plan["finding_uid"], "snapshot_id": plan["snapshot_id"],
            "job_id": plan["job_id"], "spec_id": plan["spec_id"],
            "spec_hash": plan["spec_hash"], "command": plan["command"],
            "env_json": plan["env_json"], "isolation_policy": plan["isolation_policy"],
            "isolation_json": plan["isolation_json"] if "isolation_json" in plan.keys() else None,
            "resource_limits_json": plan["resource_limits_json"],
            "allow_network": plan["allow_network"]}, sort_keys=True).encode()
        ).hexdigest()

    def _job_analyzer_consent(self, job_id) -> set:
        """CR-078: the analyzer consent granted by the finding's audit job —
        trusted-harness evaluations run ONLY under this recorded consent."""
        if job_id is None:
            return set()
        job = self.db.query_one("SELECT config_json FROM jobs WHERE id = ?",
                                (job_id,))
        try:
            cfg = json.loads(job["config_json"] or "{}") if job else {}
        except (ValueError, TypeError):
            cfg = {}
        return set(cfg.get("analyzer_consent") or [])

    def authorize_plan_execution(self, finding_id: int, plan_id: int) -> dict:
        """CR-081: PRE-EXECUTION plan authorization — validate COMPLETE plan
        integrity BEFORE any side effect. Checks specification approval and
        pinned hash, plan/finding/snapshot/job identity, the plan content
        hash recomputed from the persisted row, approval chronology
        (specification approval predates plan approval) and plan status.
        Returns the validated plan dict (an immutable copy) for the runner;
        the endpoint must claim the plan atomically in the SAME transaction
        as this validation. Proof-time revalidation (record_reproduction_
        execution / _validate_execution_evidence_v4) remains an ADDITIONAL
        integrity check — never a substitute for this gate."""
        row = self.db.query_one("SELECT uid, snapshot_id, job_id FROM findings "
                                "WHERE id = ?", (finding_id,))
        if not row:
            raise ValueError(f"finding {finding_id} not found")
        plan = self.db.query_one("SELECT * FROM reproduction_plans WHERE id = ?",
                                 (plan_id,))
        if not plan:
            raise ValueError(
                f"execution plan {plan_id} not found — approve a plan first (CR-070)")
        if (int(plan["finding_id"]) != finding_id
                or plan["finding_uid"] != row["uid"]):
            raise ValueError("execution plan is bound to a different finding (CR-070)")
        if int(plan["snapshot_id"]) != int(row["snapshot_id"]):
            raise ValueError(
                "execution plan snapshot binding changed after approval (CR-081)")
        if int(plan["job_id"]) != int(row["job_id"] or -2):
            raise ValueError(
                "execution plan audit-job binding changed after approval (CR-081)")
        if plan["status"] == "executed":
            raise ValueError(
                "execution plan already consumed — replay refused (CR-070); "
                "approve a new plan to re-run")
        if plan["status"] != "approved":
            raise ValueError(
                f"execution plan is {plan['status']!r} — only an approved plan "
                "can execute (CR-070)")
        spec = self.db.query_one("SELECT * FROM assertion_specs WHERE id = ?",
                                 (plan["spec_id"],))
        if not spec:
            raise ValueError("plan references a missing specification (CR-081)")
        spec_status = spec["status"] if "status" in spec.keys() else None
        if spec_status != "approved":
            raise ValueError(
                f"assertion specification is {spec_status!r} — revoked or "
                "unpinned specifications cannot authorize execution (CR-081)")
        pinned_hash = spec["spec_hash"] if "spec_hash" in spec.keys() else None
        if not pinned_hash:
            raise ValueError(
                "specification carries no approval-time hash (CR-077) — "
                "re-approve the specification before execution")
        recomputed_spec = hashlib.sha256(spec["spec_json"].encode()).hexdigest()
        if recomputed_spec != pinned_hash:
            raise ValueError(
                "specification content does not match its approval-time hash "
                "(CR-081) — modified specifications cannot authorize execution")
        if plan["spec_hash"] != pinned_hash:
            raise ValueError(
                "execution plan was approved against a different specification "
                "revision (CR-077/081)")
        # CR-081: plan content integrity — BEFORE claiming or executing
        if self._plan_row_hash(plan) != plan["plan_hash"]:
            raise ValueError(
                "execution plan content does not match its approval hash "
                "(CR-081) — a modified plan is refused BEFORE any process "
                "creation")
        # chronology: specification approval predates plan approval
        if not (float(spec["created_at"]) <= float(plan["created_at"])):
            raise ValueError(
                "approval chronology violated: plan approval must postdate "
                "specification approval (CR-077/081)")
        return dict(plan)


    # ------------------------------------------------------------------
    # CR-056: approved assertion specifications (persisted BEFORE execution)
    # ------------------------------------------------------------------
    def save_assertion_spec(self, finding_id: int, spec: dict,
                            approved_by: str, authority: str | None = None) -> dict:
        """Persist an immutable, defect-specific assertion specification
        BEFORE the reproduction runs (workflow step 2-3). The spec is
        validated with the trusted-evidence rules; anything that would rely
        on an untrusted evaluator is rejected up front. The approved spec —
        never a caller-supplied result — is what the evaluator later
        consumes."""
        from coderaven.agents.evidence import (
            SPEC_VERSION, validate_assertion_spec)
        row = self.db.query_one("SELECT uid, snapshot_id, job_id FROM findings "
                                "WHERE id = ?", (finding_id,))
        if not row:
            raise ValueError(f"finding {finding_id} not found")
        if not (approved_by or "").strip():
            raise ValueError("assertion specification approval requires a recorded approver")
        problems = validate_assertion_spec(spec)
        if problems:
            raise ValueError("invalid assertion specification: " + "; ".join(problems))
        if spec.get("version") != SPEC_VERSION:
            raise ValueError("unsupported specification version")
        spec_json = json.dumps(spec, sort_keys=True)
        # CR-077: the specification hash is pinned AT APPROVAL TIME and
        # stored immutably with the row — evidence recording verifies the
        # pinned hash instead of re-deriving it from mutable state
        spec_hash = hashlib.sha256(spec_json.encode()).hexdigest()
        spec_id = self.db.insert("assertion_specs", {
            "finding_id": finding_id, "finding_uid": row["uid"],
            "snapshot_id": row["snapshot_id"], "job_id": row["job_id"],
            "spec_json": spec_json, "spec_hash": spec_hash,
            "approved_by": approved_by.strip(), "authority": authority,
            "status": "approved", "created_at": time.time()})
        return {"spec_id": spec_id, "finding_uid": row["uid"],
                "spec_hash": spec_hash,
                "assertions": spec.get("assertions", []),
                "preview": {"snapshot_id": row["snapshot_id"],
                            "job_id": row["job_id"],
                            "evaluators": sorted({a.get("evaluator")
                                                  for a in spec["assertions"]})}}

    # ------------------------------------------------------------------
    # CR-056/057/058: record EXECUTED reproduction evidence, evaluated
    # independently from trusted runner results
    # ------------------------------------------------------------------
    def record_reproduction_execution(self, finding_id: int, spec_id: int,
                                      run_id: int, authorized_by: str,
                                      authority: str | None = None) -> dict:
        """CR-035/044/056/057/058/070/071/077: record an executed
        reproduction result under the conservative classification policy.

        Contract (trust boundaries enforced):
        - `spec_id` references an APPROVED specification pinned at approval
          time (`spec_hash`); revoked or unpinned legacy specifications
          cannot anchor new evidence (CR-077).
        - `run_id` references a trusted runner execution whose durable
          record binds the SAME job and snapshot, was run by the trusted
          runner, and is bound to an APPROVED EXECUTION PLAN for this exact
          specification (CR-070) — arbitrary execution records can never be
          retroactively attached to approved specifications, and unrelated
          historical records are rejected even when they share the audit
          job and snapshot (CR-077).
        - Chronology is validated: specification approval predates plan
          approval, which predates execution start and completion (CR-077).
        - The execution must have COMPLETED with an observed exit (CR-071).
        - Artifacts are the runner's own captured outputs, verified against
          the runner-recorded manifest with full containment discipline
          (CR-058/072); every problem is disclosed.
        - Outcomes are COMPUTED by the trusted evaluators under the
          conservative policy: generic matches are supporting facts
          (behavior_observed), only the trusted harness establishes a
          defect (CR-067); nothing here refutes (CR-068/069).
        """
        from coderaven.agents.evidence import (
            EVIDENCE_SCHEMA, evaluate_spec)
        full_row = dict(self.db.query_one("SELECT * FROM findings WHERE id = ?",
                                          (finding_id,)))
        row = self.db.query_one("SELECT uid, snapshot_id, job_id FROM findings "
                                "WHERE id = ?", (finding_id,))
        if not row:
            raise ValueError(f"finding {finding_id} not found")
        if not (authorized_by or "").strip():
            raise ValueError("reproduction evidence requires recorded authorization")
        spec = self.db.query_one("SELECT * FROM assertion_specs WHERE id = ?", (spec_id,))
        if not spec:
            raise ValueError(
                f"assertion specification {spec_id} not found — evidence "
                "requires an approved, pre-execution specification (CR-056)")
        if spec["finding_id"] != finding_id or spec["finding_uid"] != row["uid"]:
            raise ValueError(
                "assertion specification is bound to a different finding — "
                "cross-finding evidence reuse is rejected (CR-057)")
        if int(spec["snapshot_id"]) != int(row["snapshot_id"]):
            raise ValueError("assertion specification snapshot binding mismatch")
        # CR-077: approval status and the PINNED approval-time hash
        spec_status = spec["status"] if "status" in spec.keys() else None
        if spec_status != "approved":
            raise ValueError(
                f"assertion specification is {spec_status!r} — only an "
                "approved specification can anchor evidence (revoked or "
                "legacy unpinned specifications must be re-approved)")
        pinned_hash = spec["spec_hash"] if "spec_hash" in spec.keys() else None
        if not pinned_hash:
            raise ValueError(
                "specification carries no approval-time hash (CR-077) — "
                "re-approve the specification to anchor evidence")
        recomputed = hashlib.sha256(spec["spec_json"].encode()).hexdigest()
        if recomputed != pinned_hash:
            raise ValueError(
                "specification content does not match its approval-time hash "
                "(CR-077) — modified specifications are rejected")
        run = self.db.query_one("SELECT * FROM test_runs WHERE id = ?", (run_id,))
        if not run:
            raise ValueError(
                f"execution identity {run_id!r} not found in the durable "
                "test_runs store (fabricated metadata is rejected)")
        # CR-057: job + snapshot bindings recorded by the RUNNER
        if run["job_id"] is None or int(run["job_id"]) != int(row["job_id"] or -1):
            raise ValueError(
                "execution does not belong to the finding's originating audit "
                "job — cross-audit evidence is rejected (CR-057)")
        if run["snapshot_id"] is None or int(run["snapshot_id"]) != int(row["snapshot_id"]):
            raise ValueError(
                "execution was not run against the finding's exact snapshot — "
                "cross-snapshot evidence is rejected (CR-057)")
        runner_id = run["runner_id"] if "runner_id" in run.keys() else None
        if runner_id != self.TRUSTED_RUNNER:
            raise ValueError(
                f"persisted runner provenance {runner_id!r} is not the trusted "
                f"runner ({self.TRUSTED_RUNNER!r}) — provenance comes from the "
                "execution record, not the caller")
        # CR-071: harness completion only (execution-level facts first, so a
        # refused/failed run reports its own status)
        from coderaven.agents.evidence import EXECUTION_STATUSES_SUITABLE
        if (run["status"] or "") not in EXECUTION_STATUSES_SUITABLE:
            raise ValueError(
                f"execution status {run['status']!r} cannot produce evidence "
                "under the conservative policy — infrastructure failures, "
                "refusals and cancellations are never suitable for generic "
                "assertions (CR-071)")
        if run["exit_code"] is None:
            raise ValueError(
                "execution record has no observed exit — a NULL exit is never "
                "interpreted as success (CR-065/071)")
        # CR-070: the execution must be bound to the APPROVED PLAN of THIS
        # specification — retroactive attachment of arbitrary records and
        # same-job/same-snapshot substitution are both rejected (CR-077)
        plan_id = run["plan_id"] if "plan_id" in run.keys() else None
        if not plan_id:
            raise ValueError(
                "execution record is not bound to an approved reproduction "
                "plan (CR-070) — unattached execution records cannot anchor "
                "evidence")
        plan = self.db.query_one("SELECT * FROM reproduction_plans WHERE id = ?",
                                 (plan_id,))
        if not plan:
            raise ValueError(
                f"execution plan {plan_id} not found (fabricated binding)")
        if (int(plan["finding_id"]) != finding_id
                or plan["finding_uid"] != row["uid"]
                or int(plan["spec_id"]) != int(spec_id)
                or int(plan["snapshot_id"]) != int(row["snapshot_id"])
                or int(plan["job_id"]) != int(row["job_id"] or -2)):
            raise ValueError(
                "execution plan is bound to a different finding/specification/"
                "snapshot/job — plan substitution rejected (CR-070/077)")
        if plan["status"] not in ("claimed", "executed"):
            raise ValueError(
                f"execution plan is {plan['status']!r} — only a claimed "
                "approved plan can produce evidence (CR-070)")
        plan_hash = self._plan_row_hash(plan)
        if plan_hash != plan["plan_hash"]:
            raise ValueError(
                "execution plan content does not match its approval hash "
                "(CR-070) — modified plans are rejected")
        if plan["spec_hash"] != pinned_hash:
            raise ValueError(
                "execution plan was approved against a different specification "
                "revision (CR-077)")
        # CR-077: chronology — approval predates plan predates execution
        run_started = run["started_at"] if "started_at" in run.keys() else None
        run_created = run["created_at"]
        if not run_started or not run_created:
            raise ValueError(
                "execution record lacks start/completion identities (CR-077)")
        if not (float(spec["created_at"]) <= float(plan["created_at"])
                <= float(run_started) <= float(run_created)):
            raise ValueError(
                "approval chronology violated: specification approval, plan "
                "approval, execution start and completion must be ordered "
                "(CR-077) — retroactively approved assertions applied to "
                "earlier executions are rejected")
        # CR-058/072/082/083: artifacts = the runner's OWN captured outputs;
        # BOTH stdout and stderr captures are MANDATORY and each is fully
        # verified (root identity, descriptor-relative containment, regular
        # file, manifest integrity); EVERY problem is disclosed
        from coderaven.agents.evidence import _artifact_hash
        artifacts, artifact_problems = [], []
        for key in ("stdout_path", "stderr_path"):
            if not run[key]:
                artifact_problems.append(f"mandatory capture {key} missing")
                continue
            h, problem = _artifact_hash(run, key)
            if h is None:
                artifact_problems.append(problem)
            else:
                artifacts.append({"path": run[key], "sha256": h})
        if artifact_problems:
            raise ValueError(
                "artifact integrity failure — evidence requires genuine, "
                "intact runner outputs; problems: " + "; ".join(artifact_problems))
        # CR-056/067/078: independent evaluation of the APPROVED
        # specification under the conservative classification policy —
        # analyzer executions run under the audit job's recorded consent
        evaluation = evaluate_spec(json.loads(spec["spec_json"]), run,
                                   self.snap,
                                   analyzer_consent=self._job_analyzer_consent(
                                       row["job_id"]),
                                   finding=full_row)
        record = {
            "schema": EVIDENCE_SCHEMA,
            "snapshot_id": row["snapshot_id"],
            "finding_uid": row["uid"],
            "job_id": row["job_id"],
            "spec_id": spec_id,
            "spec_hash": pinned_hash,
            "plan_id": plan_id,
            "plan_hash": plan["plan_hash"],
            "runner": self.TRUSTED_RUNNER,
            "runner_record_id": int(run_id),
            "execution_id": int(run_id),
            "command": plan["command"],
            "environment": "sandboxed",
            "isolation": run["sandbox_mode"] or plan["isolation_policy"],
            "execution_status": run["status"],
            "exit_code": int(run["exit_code"]),
            "assertions": json.loads(spec["spec_json"]).get("assertions", []),
            "assertion_results": evaluation["results"],
            "artifacts": artifacts,
            "classification": evaluation["classification"],
            "classification_reasons": evaluation["reasons"],
            "executed_at": run["created_at"],
            "execution_started_at": run_started,
            "authorized_by": authorized_by,
            "authority": authority,
        }
        self.db.update("findings", finding_id, {
            "reproduction_evidence_json": json.dumps(record, default=str),
            "updated_at": time.time()})
        # CR-070: mark the plan executed (consumed) with its run identity
        self.db.update("reproduction_plans", plan_id, {
            "status": "executed", "executed_run_id": int(run_id),
            "completed_at": time.time()})
        return record

    def _validate_execution_evidence_v4(self, finding: dict,
                                        ev: dict) -> tuple[str, list[str]]:
        """CR-056/057/058/070/071/077: re-validate recorded evidence AT
        PROOF TIME — schema, pinned specification hash, approval status,
        plan binding, chronology, execution suitability, artifact integrity
        (every recorded artifact re-verified unconditionally), and an
        INDEPENDENT re-evaluation of the approved specification under the
        conservative classification policy. Stored results are advisory;
        the proof path always recomputes. Legacy v3/v2 records and anything
        with insufficient provenance are unverified (invalid)."""
        from coderaven.agents.evidence import (
            EVIDENCE_SCHEMA, evaluate_spec, EXECUTION_STATUSES_SUITABLE)
        if not isinstance(ev, dict) or ev.get("schema") != EVIDENCE_SCHEMA:
            return "invalid", ["legacy or malformed evidence record — records "
                               "without v4 provenance remain unverified (CR-057)"]
        spec_id = ev.get("spec_id")
        run_id = ev.get("execution_id")
        plan_id = ev.get("plan_id")
        if not spec_id or not run_id or not plan_id:
            return "invalid", ["evidence lacks specification/plan/execution binding"]
        spec = self.db.query_one("SELECT * FROM assertion_specs WHERE id = ?",
                                 (spec_id,))
        if not spec or spec["finding_uid"] != ev.get("finding_uid"):
            return "invalid", ["specification binding mismatch"]
        spec_status = spec["status"] if "status" in spec.keys() else None
        if spec_status != "approved":
            return "invalid", [f"specification is {spec_status!r} — revoked or "
                               "unpinned specifications cannot anchor proof"]
        # immutable spec check against the APPROVAL-TIME pinned hash (CR-077)
        pinned = spec["spec_hash"] if "spec_hash" in spec.keys() else None
        if not pinned or ev.get("spec_hash") != pinned:
            return "invalid", ["specification approval hash missing or changed "
                               "— evidence invalid (CR-077)"]
        recomputed = hashlib.sha256(spec["spec_json"].encode()).hexdigest()
        if recomputed != pinned:
            return "invalid", ["specification content changed after approval — "
                               "evidence invalid (CR-077)"]
        run = self.db.query_one("SELECT * FROM test_runs WHERE id = ?", (run_id,))
        if not run:
            return "invalid", ["execution record not found (fabricated metadata)"]
        if run["job_id"] is None or int(run["job_id"]) != int(finding.get("job_id") or -2):
            return "invalid", ["execution does not belong to the finding's audit job"]
        if run["snapshot_id"] is None or int(run["snapshot_id"]) != int(finding.get("snapshot_id") or -3):
            return "invalid", ["execution snapshot binding mismatch"]
        if (run["runner_id"] if "runner_id" in run.keys() else None) != self.TRUSTED_RUNNER:
            return "invalid", ["runner provenance not trusted"]
        # CR-070/077: plan binding re-validated at proof time
        row_plan_id = run["plan_id"] if "plan_id" in run.keys() else None
        if not row_plan_id or int(row_plan_id) != int(plan_id):
            return "invalid", ["execution is not bound to the evidence's "
                               "approved plan (CR-070)"]
        plan = self.db.query_one("SELECT * FROM reproduction_plans WHERE id = ?",
                                 (plan_id,))
        if not plan:
            return "invalid", ["approved plan not found (fabricated binding)"]
        if plan["status"] not in ("claimed", "executed"):
            return "invalid", [f"plan is {plan['status']!r} — not an executed "
                               "approved plan (CR-070)"]
        if int(plan["spec_id"]) != int(spec_id) or plan["spec_hash"] != pinned:
            return "invalid", ["plan/specification revision mismatch (CR-077)"]
        # CR-083: the COMPLETE plan content hash is revalidated at proof time
        if self._plan_row_hash(plan) != plan["plan_hash"]:
            return "invalid", ["execution plan content no longer matches its "
                               "approval hash — verified status cannot rest "
                               "on it (CR-083)"]
        # chronology re-validated at proof time (CR-077)
        run_started = run["started_at"] if "started_at" in run.keys() else None
        if not run_started:
            return "invalid", ["execution lacks its start identity (CR-077)"]
        if not (float(spec["created_at"]) <= float(plan["created_at"])
                <= float(run_started) <= float(run["created_at"])):
            return "invalid", ["approval chronology violated (CR-077)"]
        if (run["status"] or "") not in EXECUTION_STATUSES_SUITABLE:
            return "invalid", [f"execution status {run['status']!r} unsuitable "
                               "for evidence (CR-071)"]
        if run["exit_code"] is None:
            return "invalid", ["execution has no observed exit (NULL never means success)"]
        # CR-083: artifact integrity is validated UNCONDITIONALLY — required
        # identities derive from the authoritative runner manifest, NOT from
        # the evidence record's own membership; omitted references cannot
        # bypass validation, and the record must MATCH the manifest artifact
        # set
        from coderaven.agents.evidence import _artifact_hash, _load_manifest
        manifest, mproblem = _load_manifest(run)
        if mproblem or not manifest.get("artifacts"):
            return "invalid", [f"authoritative artifact manifest unavailable: "
                               f"{mproblem or 'empty'} (CR-083)"]
        manifest_paths = set(manifest["artifacts"].keys())
        for key in ("stdout_path", "stderr_path"):
            # both captures are MANDATORY for reproduction evidence — a
            # missing capture is missing mandatory evidence, not an
            # optional artifact
            if not run[key]:
                return "invalid", [f"mandatory capture {key} missing (CR-083)"]
            h, problem = _artifact_hash(run, key)
            if h is None:
                return "invalid", [f"artifact integrity failure: {problem} (CR-083)"]
        recorded_paths = {a.get("path") for a in ev.get("artifacts", []) if a.get("path")}
        if recorded_paths != manifest_paths:
            return "invalid", ["evidence record's artifact references do not "
                               "match the authoritative execution manifest "
                               "(omitted or extra artifacts — CR-083)"]
        # independent re-evaluation of the approved specification (with the
        # job's recorded analyzer consent — CR-078)
        evaluation = evaluate_spec(json.loads(spec["spec_json"]), run, self.snap,
                                   analyzer_consent=self._job_analyzer_consent(
                                       finding.get("job_id")),
                                   finding=finding)
        # CR-083: verified status must not survive when its supporting
        # evidence is no longer valid — the classification IS the recheck
        return evaluation["classification"], evaluation["reasons"]

    def _executed_reproduction_proof(self, finding: dict) -> dict | None:
        """CR-035/044: ONLY validated executed evidence counts as proof of
        DEFECT OCCURRENCE — classification must be 'reproduced'. A successful
        execution demonstrating correct behavior, an unrelated failure, or a
        nonzero exit code alone is never proof."""
        raw = finding.get("reproduction_evidence_json") or ""
        if not raw.strip():
            return None
        try:
            ev = json.loads(raw)
        except (ValueError, TypeError):
            return None
        if not isinstance(ev, dict):
            return None
        classification, reasons = self._validate_execution_evidence_v4(finding, ev)
        # CR-067: ONLY the trusted-harness analyzer rule automatically
        # establishes a defect; generic observed facts never do
        if classification != "harness_established":
            return None
        return {"kind": "trusted_harness_rule",
                "outcome": "harness_established",
                "spec_id": ev.get("spec_id"),
                "execution_id": ev.get("execution_id"),
                "command": str(ev.get("command"))[:200],
                "exit_code": ev.get("exit_code"),
                "isolation": ev.get("isolation"),
                "authorized_by": ev.get("authorized_by"),
                "detail": "; ".join(reasons)[:240]}

    def _executed_supporting_evidence(self, finding: dict) -> dict | None:
        """CR-067: generic output/exit assertions matched (behavior_observed)
        are SUPPORTING evidence — observed execution facts that require
        human adjudication. They never verify a finding by themselves; the
        verdict mapping surfaces them as requires_human_review."""
        raw = finding.get("reproduction_evidence_json") or ""
        if not raw.strip():
            return None
        try:
            ev = json.loads(raw)
        except (ValueError, TypeError):
            return None
        if not isinstance(ev, dict):
            return None
        classification, reasons = self._validate_execution_evidence_v4(finding, ev)
        if classification != "behavior_observed":
            return None
        return {"kind": "observed_execution_facts",
                "outcome": "behavior_observed",
                "spec_id": ev.get("spec_id"),
                "execution_id": ev.get("execution_id"),
                "requires_adjudication": True,
                "detail": ("generic output/exit observations matched — "
                           "supporting facts only: ") + "; ".join(reasons)[:160]}

    def _independent_proof(self, finding: dict, det: dict) -> dict | None:
        """CR-025/035/041: establish INDEPENDENT evidence beyond AI reasoning.

        Accepted kinds (each independently validated):
          - executed_reproduction: a RECORDED EXECUTION bound to this exact
            snapshot and finding, with command, environment class, expected
            vs actual behavior, exit status and artifacts (CR-035). A
            model-generated reproduction PROCEDURE (finding.reproduction) is
            a suggestion, never evidence.
          - analyzer_corroboration: a deterministic analyzer finding with
            PROVEN provenance (identified analyzer actually executed
            successfully for this job — analyzer_runs table), matching
            defect SEMANTICS (the analyzer rule maps to the claimed
            category), same file, overlapping range, same snapshot, and not
            itself invalidated (CR-041).
          - human_adjudication: recorded explicitly via the adjudication API.
        Returns None when no independent proof exists."""
        ev = self._executed_reproduction_proof(finding)
        if ev:
            return ev
        return self._analyzer_corroboration_proof(finding)

    def _analyzer_corroboration_proof(self, finding: dict) -> dict | None:
        """CR-041: trustworthy analyzer provenance + semantic match."""
        if finding.get("origin_type") == "analyzer":
            return None   # an analyzer finding corroborating itself is circular
        try:
            # CR-041: bind to the SAME job — an analyzer finding from an
            # earlier run against the same snapshot is stale evidence for
            # this verification. Ad-hoc findings (job_id NULL) pair only
            # with analyzer findings from the same ad-hoc context.
            # (Two fully literal statements — no dynamic SQL assembly.)
            if finding.get("job_id") is not None:
                rows = self.db.query(
                    "SELECT uid, file_path, line_start, line_end, category, "
                    "origin_tool, status FROM findings WHERE snapshot_id = ? "
                    "AND file_path = ? AND origin_type = 'analyzer' "
                    "AND category = ? AND origin_tool IS NOT NULL AND job_id = ?",
                    (finding.get("snapshot_id"), finding.get("file_path"),
                     finding.get("category"), finding.get("job_id")))
            else:
                rows = self.db.query(
                    "SELECT uid, file_path, line_start, line_end, category, "
                    "origin_tool, status FROM findings WHERE snapshot_id = ? "
                    "AND file_path = ? AND origin_type = 'analyzer' "
                    "AND category = ? AND origin_tool IS NOT NULL AND job_id IS NULL",
                    (finding.get("snapshot_id"), finding.get("file_path"),
                     finding.get("category")))
        except Exception:
            rows = []
        fl = finding.get("line_start") or 0
        fh = finding.get("line_end") or fl
        for r in rows:
            if (r["status"] or "") in ("false_positive", "disputed_finding",
                                       "inconclusive"):
                continue   # invalidated analyzer evidence is unsuitable
            tool = (r["origin_tool"] or "").lower()
            sem = self.RULE_CATEGORY_MAP.get(tool, set())
            if sem and (r["category"] or "").lower() not in sem:
                continue   # rule does not establish the claimed category
            rl = r["line_start"] or 0
            rh = r["line_end"] or rl
            if fl <= rh + 3 and rl <= fh + 3:
                # provenance: the analyzer must have ACTUALLY executed
                # successfully for this job (durable analyzer_runs record)
                if not self._analyzer_executed(finding.get("job_id"), tool):
                    continue
                return {"kind": "analyzer_corroboration",
                        "tool": r["origin_tool"], "uid": r["uid"],
                        "provenance": "analyzer_runs execution record",
                        "detail": f"{r['origin_tool']} ({r['category']}) flagged "
                                  f"lines {rl}-{rh} — establishes only what that "
                                  f"rule checks"}
        return None

    def _analyzer_executed(self, job_id: int | None, tool: str) -> bool:
        """CR-041: provenance — a successfully executed run of the identified
        analyzer for this job. Fabricated or stale tool rows never pass."""
        if not job_id:
            return False
        try:
            row = self.db.query_one(
                "SELECT id FROM analyzer_runs WHERE job_id = ? AND analyzer_id = ? "
                "AND status = 'completed'", (job_id, tool))
        except Exception:
            return False
        return row is not None

    def _refutation_grounding(self, finding: dict, evidence: str | None) -> dict:
        """CR-036: validate the REFUTATION evidence itself against the
        snapshot: grounded somewhere in the file, and whether it grounds
        inside the finding's cited range (or explains absence there)."""
        out = {"grounded": False, "in_range": False}
        if not (evidence or "").strip():
            return out
        try:
            source = self.snap.file_content(finding.get("snapshot_id"),
                                            finding.get("file_path"))
        except (FileNotFoundError, OSError):
            return out
        ev_norm = _normalize_code(evidence)
        src_norm = _normalize_code(source)
        if not ev_norm or ev_norm not in src_norm:
            return out
        out["grounded"] = True
        lines = physical_lines(source)
        rng = _cited_range(finding, len(lines))
        if rng:
            lo, hi = rng
            window = _normalize_code("\n".join(lines[max(0, lo - 4):hi + 3]))
            out["in_range"] = bool(window) and ev_norm in window
        return out

    def _refutation_proof(self, finding: dict) -> dict | None:
        """CR-036/045: independent refutation proof — executed evidence must
        classify as 'absence_proven' (a declared absence assertion verified
        the claimed mechanism cannot occur: a DETERMINISTIC contradiction).
        Ordinary non-reproduction, an unrelated successful command, or a
        bare "ok" result is INCONCLUSIVE, never proof of absence; explicit
        human adjudication is handled separately by the API layer."""
        raw = finding.get("reproduction_evidence_json") or ""
        if not raw.strip():
            return None
        try:
            ev = json.loads(raw)
        except (ValueError, TypeError):
            return None
        if not isinstance(ev, dict):
            return None
        # CR-068/069: executed evidence NEVER refutes a claim — complete
        # output capture establishes what a command emitted, not what the
        # software cannot do; ordinary non-reproduction and missing markers
        # are inconclusive, and symbol absence is an observed fact. Only
        # explicit human adjudication can dismiss a finding.
        return None

    @staticmethod
    def _range_valid(det: dict, finding: dict) -> bool:
        """CR-003: complete source range validation."""
        if det.get("range_valid") is False:
            return False
        ls, le = finding.get("line_start"), finding.get("line_end")
        if ls and le and int(le) < int(ls):
            return False
        return True

    # ------------------------------------------------------------ main loop
    # ------------------------------------------------- verification cache (5.4)
    CRITERIA_VERSION = "verification-criteria-v4"

    def _cache_key(self, finding: dict) -> str | None:
        """Cache key binding snapshot identity, affected source content,
        criteria version and provider/model. Any change invalidates the
        cached verdict (Phase 5.4)."""
        try:
            snap = self.snap.get(finding["snapshot_id"])
            manifest_hash = snap["manifest_hash"] if snap else None
            source = self.snap.file_content(finding["snapshot_id"],
                                            finding["file_path"] or "")
            # IR-061/IR-062 (1.1.17): the cache key carries the FULL
            # effective provider identity (provider AND model — two
            # providers serving the same model name do not share verdicts)
            # and hashes the finding's evidence/explanation, so changed
            # evidence or reasoning invalidates the cached verdict.
            _prov = self._job_provider_kwargs(finding.get("job_id"))
            payload = "|".join([
                str(manifest_hash), self.CRITERIA_VERSION,
                finding.get("file_path") or "",
                str(finding.get("line_start")), str(finding.get("line_end")),
                finding.get("title") or "",
                hashlib.sha256((source or "").encode("utf-8", "replace")).hexdigest()[:32],
                str(_prov.get("provider") or ""),
                str(_prov.get("model") or ""),
                hashlib.sha256((finding.get("evidence") or "").encode(
                    "utf-8", "replace")).hexdigest()[:32],
                hashlib.sha256((finding.get("explanation") or "").encode(
                    "utf-8", "replace")).hexdigest()[:32],
            ])
            return hashlib.sha256(payload.encode("utf-8", "replace")).hexdigest()
        except Exception:
            return None

    def _cache_lookup(self, finding: dict) -> VerificationVerdict | None:
        key = self._cache_key(finding)
        if not key:
            return None
        try:
            row = self.db.query_one(
                "SELECT verdict_json FROM verification_cache WHERE cache_key = ?",
                (key,))
            if not row:
                return None
            return VerificationVerdict.model_validate_json(row["verdict_json"])
        except Exception:
            return None

    def _cache_store(self, finding: dict, verdict) -> None:
        key = self._cache_key(finding)
        if not key or verdict is None:
            return
        try:
            self.db.execute(
                "INSERT OR REPLACE INTO verification_cache "
                "(cache_key, finding_uid, snapshot_id, status, verdict_json, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (key, finding.get("uid"), finding.get("snapshot_id"),
                 verdict.verdict, verdict.model_dump_json(), time.time()))
        except Exception:
            pass

    async def verify_finding(self, finding_id: int, cancel_event: asyncio.Event | None = None,
                             propagate_authorization_errors: bool = False,
                             allow_ai: bool = True,
                             focused: bool = True) -> str:
        """``focused=False`` runs the FLAT experimental arm (CR-117): the
        same evidence, same authorization, same model — but a plain prompt
        WITHOUT the investigation pack and adversarial critique checklist.
        The mode is recorded on the finding so experiments measure genuinely
        different verification workflows."""

        row = self.db.query_one("SELECT * FROM findings WHERE id = ?", (finding_id,))
        if not row:
            raise ValueError(f"finding {finding_id} not found")
        finding = dict(row)
        snapshot_id = finding["snapshot_id"]
        # 1.1.12 audit (I-1): the standalone re-verification path (operator
        # "Re-run independent verification") previously bypassed every
        # snapshot integrity gate — findings could be "verified" against
        # drifted content, including automatic harness proofs. Refuse
        # before any deterministic check touches the tree.
        _snap_id = finding.get("snapshot_id")
        if _snap_id is not None and self.snap is not None:
            _vi = self.snap.verify_snapshot_integrity(int(_snap_id))
            if _vi is not None:
                self.db.update("findings", finding_id, {
                    "verification_json": json.dumps({
                        "mode": "focused" if focused else "flat",
                        "skipped": "snapshot_integrity_failed",
                        "retryable": 1,
                        "conclusion": str(_vi.get("reason"))[:300]})})
                self.events.publish(
                    finding.get("job_id"), "error",
                    f"re-verification REFUSED for {finding.get('uid')}: "
                    f"snapshot {_snap_id} integrity check failed "
                    f"({_vi.get('reason')}) — findings cannot be verified "
                    "against drifted source",
                    stage="verification")
                return "skipped_snapshot_integrity_failed"

        det = self.deterministic_checks(snapshot_id, finding)
        self.events.publish(finding.get("job_id"), "info",
                            f"Verifying finding {finding['uid']}: det(loc={det.get('location_valid')}, "
                            f"ev={det.get('evidence_in_source')}, guards={len(det.get('guards_found', []))})",
                            stage="verification", agent="finding_verifier",
                            data={"finding_id": finding_id})
        ai_verdict: VerificationVerdict | None = None
        provider_configured = (allow_ai and bool(self.manager.providers)
                               and self.manager.has_usable_model())
        cached = self._cache_lookup(finding) if det.get("location_valid") else None
        if cached is not None:
            # Phase 5.4: identical claim against identical snapshot content and
            # identical criteria — reuse the verdict instead of re-investigating
            ai_verdict = cached
            self.events.publish(finding.get("job_id"), "info",
                                f"verification cache hit for {finding['uid']} "
                                f"({cached.verdict})",
                                stage="verification", data={"cache_hit": True})
        elif provider_configured and det.get("location_valid"):
            try:
                ai_verdict = await self._ai_verify(
                    finding, det, cancel_event,
                    propagate_authorization_errors=propagate_authorization_errors,
                    focused=focused)
            except VerificationInfeasible as exc:
                # 1.1.12: record the skip as durable, NON-retryable
                # disclosure on the finding — re-verification cannot help
                # until the operator changes the configuration
                self.db.update("findings", finding_id, {
                    "verification_json": json.dumps({
                        "mode": "focused" if focused else "flat",
                        "skipped": "infeasible_configuration",
                        "retryable": 0,
                        "conclusion": str(exc)[:400]})})
                self.events.publish(
                    finding.get("job_id"), "warning",
                    f"verification SKIPPED for {finding['uid']}: {exc}",
                    stage="verification")
                return "skipped_infeasible_configuration"
        status = self.apply_verdict(finding_id, finding, det, ai_verdict,
                                    mode=("focused" if focused else "flat"))
        if finding.get("file_path"):
            self.coverage.set_verification_state(finding["job_id"], finding["file_path"],
                                                 awaiting=False)
        return status

    async def _ai_verify(self, finding: dict, det: dict,
                         cancel_event: asyncio.Event | None = None,
                         propagate_authorization_errors: bool = False,
                         focused: bool = True) -> VerificationVerdict | None:
        from coderaven.agents.profiles import overlay_specialist_model

        agent = Agent("finding_verifier", self.manager, self.db, self.events,
                      finding["job_id"], max_output_tokens=self.cfg.agent_output_max_tokens,
                      inference_snapshot_id=finding.get("snapshot_id"),
                      **overlay_specialist_model(
                          self.manager, "finding_verifier",
                          self._job_provider_kwargs(finding.get("job_id")),
                          task="false_positive"))
        # CR-H: verification requests carry finding claims, investigation
        # packs and critique checklists — enforce the same request-budget
        # discipline (model context minus output reservation) so a huge
        # investigation pack cannot produce an oversized provider request.
        # Over-budget packs fail the verification attempt with an explicit
        # reason; the finding itself is untouched.
        try:
            _pcfg = getattr(getattr(self.manager.get(agent.provider_name),
                                    "cfg", None), "context_length", 32768) or 32768
        except Exception:
            _pcfg = 32768
        # CR-129: self.cfg IS config.audit — the old getattr(self.cfg,
        # "audit") hop always returned None and silently replaced the
        # operator's context_token_reserve with 0.25. The 2000-token
        # minimum clamp manufactured budget that does not exist on
        # small-context / high-reserve configurations and produced
        # provider context-overflow failures for every verification.
        _reserve = float(getattr(self.cfg, "context_token_reserve", 0.5)
                         or 0.5)
        _computed = (int(_pcfg * (1.0 - _reserve))
                     - int(self.cfg.agent_output_max_tokens or 2048))
        # 1.1.12 (outstanding 1.1.11 gap): for small-context configurations
        # this computed <= 0 and EVERY verification request was refused with
        # "exceeds the enforced request budget 0". The floor here is not
        # arbitrary: it is the MEASURED minimum request this verification
        # attempt must assemble (system + the smallest possible evidence
        # pack + schema overhead). Below that, verification is genuinely
        # infeasible for the configuration — disclosed and skipped, never
        # silently retried into uniform failure, and model capabilities are
        # untouched everywhere else.
        _min_request = 1400  # measured: smallest pack+system+schema assembly
        if _computed < _min_request:
            raise VerificationInfeasible(
                f"verification infeasible for this configuration: "
                f"computed request budget {_computed} tokens "
                f"(context {_pcfg}, reserve {_reserve}, output "
                f"{int(self.cfg.agent_output_max_tokens or 2048)}) is below "
                f"the minimal measurable request {_min_request} tokens")
        agent.start_run()
        try:
            # Phase 5.1: focused investigation pack — exact affected source,
            # enclosing function, dependency-graph callers, imports, guards,
            # tests and manifests — instead of whole-file batches.
            from coderaven.core.security import sanitize_for_prompt

            if focused:
                pack = build_investigation_pack(self.snap, self.db,
                                                finding["snapshot_id"], finding)
            else:
                # CR-117 flat arm: same claim + deterministic pre-checks,
                # plain whole-file context, NO investigation pack and NO
                # adversarial critique checklist — a genuinely different
                # verification workflow, not a relabelled one.
                pack = None
            # Phase 5.2: the critic receives the CLAIM and evidence — never
            # the original reviewer's confidence or verdict (no anchoring).
            claim = sanitize_for_prompt(json.dumps(
                {k: finding.get(k) for k in (
                    'title', 'severity', 'category', 'file_path', 'line_start',
                    'line_end', 'evidence', 'explanation', 'impact',
                    'reproduction', 'origin_agent', 'origin_tool')}, default=str), 3000)
            context = (
                f"### Finding under verification (claim JSON)\n"
                f"{claim}\n\n"
                f"### Deterministic pre-checks\n"
                f"location_valid={det.get('location_valid')}; evidence_in_source={det.get('evidence_in_source')}; "
                f"evidence_in_exact_range={det.get('evidence_in_range')}; "
                f"guards_near_site={det.get('guards_found')}\n"
            )
            for note in det.get("deterministic_notes") or []:
                context += f"### Deterministic note (computed locally, not a verdict)\n{note}\n"
            task = VERIFIER_TASK if focused else FLAT_VERIFIER_TASK
            system = agent_role_system(agent)
            if pack is not None:
                prefix = task + "\n\n" + context + "\n### Focused investigation evidence\n"
                budget = 4 * (_computed - estimate_tokens(system.content)) - len(prefix) - 1
                messages = [system, Message("user", prefix + pack.render(min(24000, budget)) + "\n")]
            else:
                src_text = ""
                try:
                    src_text = self.snap.file_content(
                        finding.get("snapshot_id"), finding.get("file_path")) or ""
                except Exception:
                    src_text = ""
                context += ("\n### Current source\n"
                            f"{sanitize_for_prompt(src_text[:12000], 12000)}\n")
                messages = [system, Message("user", task + "\n\n" + context)]
            verdict, _meta = await ask_json(agent, messages, VerificationVerdict, max_attempts=2)
            # Phase 5.4: cache the verdict against snapshot identity + source
            # content + criteria version + provider/model (see _cache_key)
            self._cache_store(finding, verdict)
            agent.finish_run("completed")
            return verdict
        except asyncio.CancelledError:
            agent.finish_run("cancelled")
            raise
        except ProviderError as exc:
            if propagate_authorization_errors:
                # CR-049: standalone verification surfaces authorization
                # refusals accurately instead of reporting a misleading
                # "engine unavailable" outcome
                agent.finish_run("failed", f"authorization refused: {exc}"[:500])
                raise
            log.warning("AI verification unavailable for finding %s: %s",
                        finding["uid"], exc)
            agent.finish_run("failed", str(exc)[:500])
            return None
        except Exception as exc:
            log.warning("AI verification failed for finding %s: %s", finding["uid"], exc)
            agent.finish_run("failed", str(exc)[:500])
            return None


def agent_role_system(agent: Agent) -> Message:
    from coderaven.agents.roles import system_prompt

    return Message("system", system_prompt(
        agent.role, "Independent verification of a single reported finding.",
        "verification context follows in the user message"))
