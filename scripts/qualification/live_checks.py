#!/usr/bin/env python3
"""LIVE qualification checks for Kayock CodeRaven 1.0.10 (CR-090/091/092/093) —
the two gates that require real infrastructure: GENUINE inference and STRONG
kernel containment.

Honesty contract: a check that cannot run here is reported as PENDING
(exit code 3) — never as passed, never silently skipped. Unavailable
infrastructure is distinguished from application errors (exit 1). The
inference check performs GENUINE model discovery and a REAL completion
through the production ProviderManager — fixture inference is never
substituted (the protocol fixtures live only in the regression suite and
exercise this same completion path against a local fake endpoint).

Usage:
  python scripts/qualification/live_checks.py inference \
      --endpoint http://127.0.0.1:11434 --provider-type ollama \
      --model qwen2.5-coder:7b
  python scripts/qualification/live_checks.py containment
  python scripts/qualification/live_checks.py all

Endpoint/provider/model may also come from QUAL_ENDPOINT,
QUAL_PROVIDER_TYPE and QUAL_MODEL. There is NO hardcoded endpoint: an
explicitly supplied local endpoint is required. Exit codes:
  0 executed+passed · 1 executed+failed (application/config error)
  3 pending (infrastructure absent — genuinely NOT executed)
  2 usage error
"""
import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

PROJ = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJ))

QUAL_JOB_KEY = "qual:live"
EXPECTED_RESPONSE = "QUALIFICATION-OK"


# ------------------------------------------------------------------ inference
def check_genuine_inference(endpoint: str | None = None,
                            provider_type: str | None = None,
                            model: str | None = None,
                            report: dict | None = None) -> int:
    """Genuine model discovery, model-existence verification and a REAL
    completion through the production ProviderManager (CR-090).

    Production interfaces used (verified against source):
    - coderaven.config.AIProviderConfig — explicit endpoint/type/model;
      configured context_length, temperature, timeout and
      max_tokens_per_call defaults are PRESERVED (never overridden).
    - ProviderManager.has_usable_model() — configuration-only gate
      (documented as such); availability is established separately.
    - ProviderManager.verify_endpoint_model(name, model) — GENUINE
      discovery (GET /api/tags for the native ollama type, /v1/models for
      openai_compatible) + model-existence verification
      (CR-012/CR-034: failed or empty discovery is never "verified").
    - ProviderManager.inference_context(job_key=..., provider=...,
      model=..., scope=...) — the job-scoped authorization context.
    - ProviderManager.chat(provider_name, messages, model, ...,
      expected_job_key=...) — the REAL completion; the mandatory request
      identity (expected_job_key, CR-060) is supplied because the context
      is job-scoped and every request must declare its job.
    """
    from coderaven.ai.base import Message
    from coderaven.config import AIProviderConfig, load_config

    endpoint = endpoint or os.environ.get("QUAL_ENDPOINT")
    provider_type = provider_type or os.environ.get("QUAL_PROVIDER_TYPE", "ollama")
    model = model or os.environ.get("QUAL_MODEL")
    if not endpoint or not model:
        _pending("genuine_inference",
                 "no explicitly supplied endpoint/model — pass --endpoint "
                 "http://127.0.0.1:11434 --provider-type ollama --model "
                 "<id> (or QUAL_ENDPOINT/QUAL_MODEL); no endpoint is "
                 "hardcoded and no fixture inference is substituted")
        return 3
    if provider_type not in ("ollama", "llamacpp", "lmstudio", "openai_compatible"):
        print(f"FAIL genuine_inference — unsupported provider type "
              f"{provider_type!r} (AIProviderConfig supports ollama, "
              "llamacpp, lmstudio, openai_compatible)")
        return 1

    out = report if report is not None else {}
    cfg = load_config(None)
    # configured context lengths and timeouts are PRESERVED: only the
    # endpoint identity fields are set, never context_length/timeout/etc.
    # the operator EXPLICITLY supplied this local endpoint → enabled=True
    # is the configuration act (providers default to disabled until a real
    # endpoint is configured); context_length/timeout stay at the configured
    # defaults and are never overridden here
    src = next((p for p in cfg.providers if p.enabled), None) or (
        cfg.providers[0] if cfg.providers else None)
    cfg.providers = [AIProviderConfig(
        name="qual-live", type=provider_type, base_url=endpoint,
        default_model=model, enabled=True,
        context_length=getattr(src, "context_length", 32768) or 32768,
        temperature=getattr(src, "temperature", 0.2),
        timeout=getattr(src, "timeout", 600) or 600,
        max_tokens_per_call=getattr(src, "max_tokens_per_call", 2048) or 2048,
    )]
    # Explicit --endpoint is the configuration act. If that endpoint is
    # RFC1918 LAN (Portable), authorize its host — live_checks previously
    # omitted trusted_lan and refused genuine LAN inference.
    from urllib.parse import urlparse
    from coderaven.ai.manager import classify_endpoint
    endpoint_host = (urlparse(endpoint).hostname or "").lower()
    trusted = list(cfg.audit.trusted_lan_endpoints or [])
    if endpoint_host and classify_endpoint(endpoint) == "lan" and endpoint_host not in trusted:
        trusted.append(endpoint_host)
    cfg.audit.trusted_lan_endpoints = trusted

    from coderaven.api.context import build_context

    db = build_context().db
    from coderaven.ai.manager import ProviderManager

    manager = ProviderManager(cfg, db)

    if not manager.has_usable_model():          # configuration-only check
        print("FAIL genuine_inference — no enabled provider has a model "
              "configured (has_usable_model checks configuration, not "
              "availability)")
        return 1

    # ---- genuine model discovery + model-existence verification ----
    import asyncio

    async def _discovery():
        return await manager.verify_endpoint_model("qual-live", model)

    try:
        verification = asyncio.run(_discovery())
    except Exception as exc:
        verification = {"ok": False, "status": "discovery_error",
                        "error": f"{type(exc).__name__}: {exc}"}
    status = verification.get("status")
    if status == "discovery_failed" and _unreachable(verification.get("error", "")):
        _pending("genuine_inference",
                 f"endpoint {endpoint} unreachable during model discovery — "
                 f"infrastructure absent, NOT executed ({verification.get('error')})")
        return 3
    if not verification.get("ok"):
        print(f"FAIL genuine_inference — discovery/verification: "
              f"{verification.get('status')}: {verification.get('error')}")
        return 1
    out["discovery"] = {"status": status, "endpoint": verification.get("endpoint"),
                        "model": verification.get("model")}

    # ---- REAL completion through ProviderManager.chat ----
    async def _completion():
        with manager.inference_context(job_key=QUAL_JOB_KEY,
                                       provider="qual-live",
                                       model=model, scope="audit",
                                       trusted_lan=list(cfg.audit.trusted_lan_endpoints or [])):
            t0 = time.monotonic()
            resp = await manager.chat(
                "qual-live",
                [Message(role="user",
                         content="Reply with exactly: QUALIFICATION-OK")],
                model, temperature=0.0, max_tokens=16,
                expected_job_key=QUAL_JOB_KEY)   # mandatory request identity
            return resp, time.monotonic() - t0

    try:
        resp, latency = asyncio.run(_completion())
    except Exception as exc:
        if _unreachable(f"{type(exc).__name__}: {exc}"):
            _pending("genuine_inference",
                     f"endpoint unreachable during completion — infrastructure "
                     f"absent, NOT executed ({type(exc).__name__})")
            return 3
        print(f"FAIL genuine_inference — completion refused: "
              f"{type(exc).__name__}: {exc}")
        return 1

    # ---- validate the actual response (CR-090, CR-093) ----
    problems = []
    raw_content = getattr(resp, "content", None)
    if not isinstance(raw_content, str) or not raw_content.strip():
        problems.append("empty or non-string response content")
    elif raw_content.strip() != EXPECTED_RESPONSE:
        problems.append(
            f"response content {raw_content.strip()!r} != expected "
            f"{EXPECTED_RESPONSE!r}")
    if getattr(resp, "model", None) != model:
        problems.append(f"response model identity {resp.model!r} != requested {model!r}")
    if getattr(resp, "provider", None) != "qual-live":
        problems.append(f"response provider {resp.provider!r} != qual-live")
    if problems:
        out["failure_reason"] = "; ".join(problems)
        if isinstance(raw_content, str):
            out["response_content"] = raw_content[:200]
        print(f"FAIL genuine_inference — invalid response: {'; '.join(problems)}")
        return 1

    # ---- report actual model identity, response, latency, token usage ----
    usage = _token_usage_report(db, "qual-live", cfg, resp)
    out["completion"] = {
        "model": resp.model, "provider": resp.provider,
        "content": resp.content[:200], "finish_reason": resp.finish_reason,
        "latency_sec": round(latency, 3),
        "prompt_tokens": resp.prompt_tokens,
        "completion_tokens": resp.completion_tokens,
        "usage_source": usage["source"], "daily_budget": usage["daily_budget"],
        "used_24h": usage["used_24h"], "remaining_budget": usage["remaining"],
    }
    print(f"PASS genuine_inference — model={resp.model} provider={resp.provider} "
          f"latency={latency:.3f}s finish={resp.finish_reason} "
          f"tokens(prompt={resp.prompt_tokens}, completion={resp.completion_tokens}) "
          f"budget(used_24h={usage['used_24h']}, remaining={usage['remaining']}) "
          f"response={resp.content[:80]!r}")
    return 0


def _unreachable(error_text: str) -> bool:
    """Distinguish UNAVAILABLE infrastructure (connect/timeout failures →
    PENDING) from application/config errors (→ FAIL)."""
    markers = ("ConnectError", "ConnectTimeout", "ReadTimeout", "Timeout",
               "timed out", "not reachable", "ConnectionRefused",
               "unreachable", "ProviderUnavailable")
    return any(m in (error_text or "") for m in markers)


def _token_usage_report(db, provider_name: str, cfg, resp) -> dict:
    """Actual usage from the production token ledger (same SQL the API's
    usage endpoints run) + the provider's configured daily budget."""
    pcfg = next((p for p in cfg.providers if p.name == provider_name), None)
    daily = int(getattr(pcfg, "daily_token_budget", 0) or 0)
    row = db.query_one(
        "SELECT COALESCE(SUM(prompt_tokens + completion_tokens), 0) AS used "
        "FROM token_usage_log WHERE provider = ? AND ts > ?",
        (provider_name, time.time() - 86400))
    used = int(row["used"] or 0) if row else 0
    source = ("provider-reported" if resp.prompt_tokens or resp.completion_tokens
              else "estimated (provider reported no usage metadata)")
    remaining = (daily - used) if daily else None
    return {"source": source, "daily_budget": daily or None,
            "used_24h": used, "remaining": remaining}


# ---------------------------------------------------------------- containment
RUNNER_MANDATORY_KEYS = (
    "sentinel_read", "workspace_write", "tmpdir_write", "network",
)
ANALYZER_MANDATORY_KEYS = (
    "sentinel_read", "workspace_write", "tmpdir_write", "network",
    "snapshot_write",
)


def _dir_fingerprint(root: Path) -> dict[str, str]:
    """Content digest of every file under ``root`` for snapshot-immutability
    verification (CR-087 / CR-092)."""
    import hashlib

    fp: dict[str, str] = {}
    for p in sorted(root.rglob("*")):
        if p.is_file() or p.is_symlink():
            rel = p.relative_to(root).as_posix()
            if p.is_symlink():
                fp[rel] = f"symlink:{os.readlink(p)}"
            else:
                fp[rel] = hashlib.sha256(p.read_bytes()).hexdigest()
    return fp


def _build_containment_probe(sentinel: Path, *,
                             check_snapshot_write: bool = False) -> str:
    """Build the containment probe script (CR-092).

    All applicable checks run BEFORE the final PROBE-JSON line is emitted,
    so the analyzer snapshot-write test is always included in the emitted
    payload rather than executed after stdout was already flushed.
    """
    lines = [
        "import json, os, socket, sys",
        "results = {}",
        "# 1. the host sentinel must be INVISIBLE",
        "try:",
        f"    with open({str(sentinel)!r}) as fh:",
        '        results["sentinel_read"] = fh.read()[:20]',
        "except (FileNotFoundError, PermissionError, OSError):",
        '    results["sentinel_read"] = "BLOCKED"',
        "# 2. writable surfaces: runner workspace (cwd) is writable; analyzer cwd is READ-ONLY",
        "try:",
        '    with open("scratch-probe.txt", "w") as fh:',
        '        fh.write("ok")',
        '    results["workspace_write"] = "ok"',
        "except OSError:",
        '    results["workspace_write"] = "BLOCKED"',
        "# 3. execution-owned scratch directory (TMPDIR) must be writable",
        "try:",
        '    with open(os.path.join(os.environ.get("TMPDIR", "/tmp"), "scratch-probe.txt"), "w") as fh:',
        '        fh.write("ok")',
        '    results["tmpdir_write"] = "ok"',
        "except OSError as exc:",
        '    results["tmpdir_write"] = f"failed: {exc}"',
        "# 4. controlled LOCAL network probe (no `ip` dependency)",
        "listener_port = int(sys.argv[1])",
        "try:",
        '    s = socket.create_connection(("127.0.0.1", listener_port), timeout=3)',
        "    s.close()",
        '    results["network"] = "CONNECTED"',
        "except OSError:",
        '    results["network"] = "BLOCKED"',
    ]
    if check_snapshot_write:
        lines += [
            "# 5. the analyzed snapshot (cwd) is bound READ-ONLY — writing must FAIL",
            "try:",
            '    with open("INJECTED-BY-PROBE.txt", "w") as fh:',
            '        fh.write("x")',
            '    results["snapshot_write"] = "ok"',
            "except OSError:",
            '    results["snapshot_write"] = "BLOCKED"',
        ]
    lines.append('print("PROBE-JSON:" + json.dumps(results, sort_keys=True))')
    return "\n".join(lines) + "\n"


def check_strong_containment(report: dict | None = None) -> int:
    """STRONG kernel containment exercised through the PRODUCTION sandboxes
    (CR-091, CR-092) — never through a separately constructed bwrap command:

    - production test-runner sandbox: coderaven.testing.sandbox.run_sandboxed
    - production analyzer sandbox:
      coderaven.testing.sandbox.run_analyzer_command(containment="bwrap")

    Probes: a harmless confidential host sentinel OUTSIDE the permitted
    workspace must be INVISIBLE to sandboxed processes; the read-only
    snapshot must NOT be modifiable by an external analyzer (verified both
    inside the probe and by before/after host-side directory fingerprinting);
    the execution-owned scratch directory MUST be writable; network is probed
    with a controlled LOCAL connection (no `ip` dependency); process
    cleanup is verified on timeout. All temporary directories are cleaned up
    in finally. The actual containment tier is reported. Fail closed:
    without a REAL bubblewrap (not a stub, not missing) the check stays
    PENDING — weak containment or host execution never claims strong
    containment passed.
    """
    from coderaven.testing import sandbox as sb

    out = report if report is not None else {}
    bwrap = shutil.which("bwrap")
    if not bwrap:
        _pending("strong_containment",
                 "bubblewrap not installed (apt install bubblewrap) — "
                 "strong containment NOT exercised, fail closed")
        return 3
    version = subprocess.run([bwrap, "--version"], capture_output=True,
                             text=True, timeout=30).stdout.strip()
    if "stub" in version.lower():
        _pending("strong_containment",
                 f"containment binary is a TEST STUB ({version}) — kernel "
                 "enforcement cannot be verified here, fail closed (weak "
                 "containment or host execution never claims strong "
                 "containment passed)")
        return 3

    tier, _expl = sb.analyzer_containment(allow_weak=False)
    mode = sb.sandbox_mode("auto")
    out["tier"] = {"analyzer": tier, "runner": mode, "version": version}
    if tier != "bwrap" or mode != "bwrap":
        _pending("strong_containment",
                 f"production tier resolution is {tier!r}/{mode!r}, not the "
                 "strong tier — fail closed")
        return 3

    # the confidential sentinel lives OUTSIDE every permitted workspace
    temp_dirs: list[Path] = []
    host_sentinel_dir = Path(tempfile.mkdtemp(prefix="coderaven-qual-sentinel-"))
    temp_dirs.append(host_sentinel_dir)
    sentinel = host_sentinel_dir / "confidential.txt"
    sentinel.write_text("host-secret-QUALIFICATION-SENTINEL")
    probes: dict = {}

    runner_probe_script = _build_containment_probe(
        sentinel, check_snapshot_write=False)
    analyzer_probe_script = _build_containment_probe(
        sentinel, check_snapshot_write=True)

    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(4)
    port = listener.getsockname()[1]

    def _parse(marker_stdout: str) -> dict:
        parsed: dict = {}
        for line in (marker_stdout or "").splitlines():
            if line.startswith("PROBE-JSON:"):
                parsed = json.loads(line[len("PROBE-JSON:"):])
        return parsed

    try:
        # ---- production test-runner sandbox (run_sandboxed) ----
        runner_ws = Path(tempfile.mkdtemp(prefix="coderaven-qual-runner-"))
        temp_dirs.append(runner_ws)
        (runner_ws / "probe.py").write_text(runner_probe_script)
        runner = sb.run_sandboxed(
            [sys.executable, "probe.py", str(port)], runner_ws,
            mode="auto", timeout=60)
        runner_results = _parse(runner["stdout"])
        probes["runner_tier"] = runner["sandbox_level"]
        probes["runner_exit_code"] = runner["exit_code"]
        probes["runner_exit_ok"] = runner["exit_code"] == 0
        probes["runner_mandatory_keys"] = all(
            k in runner_results for k in RUNNER_MANDATORY_KEYS)
        probes["runner_sentinel_invisible"] = (
            runner_results.get("sentinel_read") == "BLOCKED")
        probes["runner_workspace_writable"] = (
            runner_results.get("workspace_write") == "ok")
        probes["runner_tmpdir_writable"] = (
            runner_results.get("tmpdir_write") == "ok")
        probes["runner_network_blocked"] = (
            runner_results.get("network") == "BLOCKED")
        probes["runner_probe_ran"] = bool(runner_results)

        # ---- production analyzer sandbox (run_analyzer_command) ----
        analyzer_ws = Path(tempfile.mkdtemp(prefix="coderaven-qual-analyzer-"))
        temp_dirs.append(analyzer_ws)
        analyzer_scratch = Path(tempfile.mkdtemp(prefix="coderaven-qual-scratch-"))
        temp_dirs.append(analyzer_scratch)
        (analyzer_ws / "probe.py").write_text(analyzer_probe_script)
        before_fp = _dir_fingerprint(analyzer_ws)
        analyzer_env = {
            "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
            "HOME": str(analyzer_scratch),
            "TMPDIR": str(analyzer_scratch),
            "NO_COLOR": "1",
            "CI": "1",
            "LC_ALL": "C.UTF-8",
        }
        analyzer_args = [sys.executable, "probe.py", str(port)]
        acode: int | None = None
        try:
            acode, aout, _aerr, _adur = sb.run_analyzer_command(
                analyzer_args, analyzer_ws, timeout=60, env=analyzer_env,
                containment="bwrap", allow_network=False,
                rw_binds=(analyzer_scratch,))
            analyzer_results = _parse(aout)
        except sb.ContainmentUnavailable as exc:
            analyzer_results = {}
            probes["analyzer_containment_available"] = False
            probes["analyzer_detail"] = str(exc)
        after_fp = _dir_fingerprint(analyzer_ws)
        probes.setdefault("analyzer_containment_available", True)
        probes["analyzer_exit_code"] = acode
        probes["analyzer_exit_ok"] = acode == 0
        probes["analyzer_mandatory_keys"] = all(
            k in analyzer_results for k in ANALYZER_MANDATORY_KEYS)
        probes["analyzer_sentinel_invisible"] = (
            analyzer_results.get("sentinel_read") == "BLOCKED")
        # the analyzed snapshot (cwd) is bound READ-ONLY: writing is
        # EXPECTED to be blocked (CR-087), the execution-owned scratch
        # (TMPDIR) is the writable surface
        probes["analyzer_snapshot_readonly"] = (
            analyzer_results.get("snapshot_write") == "BLOCKED"
            and analyzer_results.get("workspace_write") == "BLOCKED")
        probes["analyzer_snapshot_immutable"] = (
            before_fp == after_fp
            and not (analyzer_ws / "INJECTED-BY-PROBE.txt").exists()
            and not (analyzer_ws / "scratch-probe.txt").exists())
        probes["analyzer_scratch_writable"] = (
            analyzer_results.get("tmpdir_write") == "ok"
            and (analyzer_scratch / "scratch-probe.txt").is_file())
        probes["analyzer_network_blocked"] = (
            analyzer_results.get("network") == "BLOCKED")
        probes["analyzer_probe_ran"] = bool(analyzer_results)

        # ---- process cleanup on timeout (production kill path) ----
        slow_ws = Path(tempfile.mkdtemp(prefix="coderaven-qual-timeout-"))
        temp_dirs.append(slow_ws)
        (slow_ws / "slow.py").write_text(
            "import time, sys\nprint('started', flush=True)\n"
            "time.sleep(30)\nprint('finished')\n")
        timeout_result = sb.run_sandboxed(
            [sys.executable, "slow.py"], slow_ws, mode="auto", timeout=3)
        # the production runner reports the raw signal exit (-9/SIGKILL)
        # with kill_reason="timeout" — both are the timeout-kill signature
        probes["timeout_killed"] = (
            timeout_result["exit_code"] in (124, -9)
            and timeout_result["kill_reason"] == "timeout")
        # production cleanup metadata: the whole process group was killed
        probes["timeout_no_stragglers"] = bool(
            timeout_result["process_group_killed"])

        gate_keys = ("runner_probe_ran", "runner_exit_ok",
                     "runner_mandatory_keys", "runner_sentinel_invisible",
                     "runner_workspace_writable", "runner_tmpdir_writable",
                     "runner_network_blocked",
                     "analyzer_containment_available", "analyzer_probe_ran",
                     "analyzer_exit_ok", "analyzer_mandatory_keys",
                     "analyzer_sentinel_invisible", "analyzer_snapshot_readonly",
                     "analyzer_snapshot_immutable",
                     "analyzer_scratch_writable", "analyzer_network_blocked",
                     "timeout_killed", "timeout_no_stragglers")
        passed = all(probes.get(k) is True for k in gate_keys)
        passed = passed and probes.get("runner_tier") == "bwrap"
        out["probes"] = probes
        if passed:
            print(f"PASS strong_containment — tier={tier} ({version}); "
                  f"sentinel invisible, snapshot read-only & immutable, "
                  f"scratch writable, network blocked, timeout cleanup verified")
            return 0
        print(f"FAIL strong_containment — probes: {probes}")
        return 1
    finally:
        listener.close()
        for td in temp_dirs:
            shutil.rmtree(td, ignore_errors=True)


def _pending(name: str, detail: str) -> None:
    print(f"PENDING {name} — {detail}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", nargs="?", default="all",
                        choices=["inference", "containment", "all"])
    parser.add_argument("--endpoint", help="explicit LOCAL model endpoint "
                        "(e.g. http://127.0.0.1:11434) — none is hardcoded")
    parser.add_argument("--provider-type", default=None,
                        choices=["ollama", "llamacpp", "lmstudio",
                                 "openai_compatible"])
    parser.add_argument("--model", help="model identifier to verify and use")
    args = parser.parse_args()
    results = {}
    if args.target in ("inference", "all"):
        results["inference"] = check_genuine_inference(
            endpoint=args.endpoint, provider_type=args.provider_type,
            model=args.model)
    if args.target in ("containment", "all"):
        results["containment"] = check_strong_containment()
    codes = set(results.values())
    if 1 in codes:
        return 1
    if codes == {0}:
        return 0
    return 3          # pending — infrastructure absent, honestly reported


if __name__ == "__main__":
    raise SystemExit(main())
