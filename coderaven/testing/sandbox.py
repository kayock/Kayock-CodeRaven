"""Sandboxed subprocess execution for repository tests (CR-001, CR-006, CR-008).

Security model — tiered, fail-closed:

  bwrap    STRONG isolation via bubblewrap: separate mount + PID + network
           namespaces, read-only system trees, tmpfs /tmp-/run-/etc, scrubbed
           environment, resource limits, process-group termination.
  unshare  WEAK, network-only isolation (legacy unshare -n). No filesystem
           isolation — refused for untrusted code unless the operator
           explicitly sets testing.allow_weak_sandbox=true AND network is
           NOT allowed (weak isolation + network = no isolation at all).
  host     Direct execution on the trusted host. NEVER safe for untrusted
           repository code; requires sandbox='host' (explicitly identified
           as unsafe for untrusted input).
  refuse   No adequate isolation available — execution refused (fail closed).

CR-001 requirements mapped:
  - filesystem visibility   → bwrap read-only binds + tmpfs; unshare never
                              claims filesystem isolation
  - host files/credentials  → bwrap hides $HOME and /etc (tmpfs); scrubbed env
  - network                 → bwrap --unshare-net (or unshare -n); allow_network
                              relaxes ONLY the network namespace, never other
                              protections (the old unshare→host downgrade is gone)
  - privilege escalation    → new session + process group, rlimits, no suid
                              paths, no user namespace identity games
  - process/resource limits → RLIMIT_AS/CPU/NPROC + wall-clock timeout
  - descendant termination  → setsid process group; timeout/cancel/output-cap
                              kill the whole group (SIGKILL) and reap
  - fail closed             → refuse when no adequate technology exists

CR-006: output is captured through bounded streaming reader threads — the
child can produce gigabytes without memory growth; the cap kills the group.
"""
from __future__ import annotations

import logging
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Optional

from coderaven.core.cancel import CancelToken

log = logging.getLogger("coderaven.testing.sandbox")

LEVEL_BWRAP = "bwrap"
LEVEL_UNSHARE = "unshare"          # weak: network-only; needs allow_weak_sandbox
LEVEL_HOST = "host"                # unsafe for untrusted code
LEVEL_REFUSE = "refuse"


class SandboxRefused(Exception):
    """Raised when the requested execution is not permitted by the sandbox policy."""


# ----------------------------------------------------------------- detection
_bwrap_operational_cache: Optional[bool] = None


def bwrap_operational() -> bool:
    """CR (follow-up): bubblewrap PRESENCE is not CAPABILITY — a bwrap binary
    on a kernel without user namespaces cannot isolate. Probe once and cache."""
    global _bwrap_operational_cache
    if _bwrap_operational_cache is not None:
        return _bwrap_operational_cache
    bwrap = shutil.which("bwrap")
    if not bwrap:
        _bwrap_operational_cache = False
        return False
    try:
        probe = subprocess.run(
            [bwrap, "--unshare-all", "--die-with-parent", "--dev", "/dev",
             "--proc", "/proc",
             "--ro-bind", "/usr", "/usr",
             "--ro-bind-try", "/lib", "/lib",
             "--ro-bind-try", "/lib64", "/lib64",
             "--ro-bind-try", "/bin", "/bin",
             "true"],
            capture_output=True, timeout=15)
        _bwrap_operational_cache = probe.returncode == 0
    except (subprocess.SubprocessError, OSError):
        _bwrap_operational_cache = False
    return _bwrap_operational_cache


def which_sandbox_binary() -> Optional[str]:
    return shutil.which("bwrap") if bwrap_operational() else None


def unshare_permitted() -> bool:
    """True when `unshare -n` actually works in this environment."""
    if sys.platform != "linux" or shutil.which("unshare") is None:
        return False
    try:
        proc = subprocess.run(["unshare", "-n", "true"], capture_output=True, timeout=10)
        return proc.returncode == 0
    except (subprocess.SubprocessError, OSError):
        return False


def resolve_level(requested: str, *, allow_network: bool = False,
                  allow_weak: bool = False) -> tuple[str, str]:
    """Return (level, explanation). Fail-closed by default (CR-001).

    Network authorization NEVER downgrades other isolation layers.
    """
    if requested in ("host", "off"):
        return (LEVEL_HOST,
                "explicitly authorized host execution — UNSAFE for untrusted "
                "repository code; use only for trusted workloads")
    bwrap = which_sandbox_binary()
    if bwrap:
        return (LEVEL_BWRAP,
                "bubblewrap isolation: separate mount/PID/network namespaces, "
                "read-only system trees, tmpfs /tmp,/run,/etc, scrubbed environment")
    if allow_weak and not allow_network and unshare_permitted():
        return (LEVEL_UNSHARE,
                "WEAK network-only isolation (no filesystem isolation) — "
                "permitted because testing.allow_weak_sandbox=true and network "
                "is disabled; not adequate for hostile input")
    if allow_weak and allow_network and unshare_permitted():
        return (LEVEL_REFUSE,
                "weak (network-only) sandbox combined with network access would "
                "provide no isolation — refusing (fail closed)")
    if not bwrap and not unshare_permitted():
        return (LEVEL_REFUSE,
                "no adequate sandbox technology available (bubblewrap not "
                "installed; unshare not permitted). Install bubblewrap "
                "(apt install bubblewrap / brew / choco) or run with "
                "sandbox='host' only for explicitly trusted workloads")
    return (LEVEL_REFUSE,
            "no adequate sandbox technology available — refusing (fail closed)")


def unshare_available() -> bool:
    return unshare_permitted()


# -------------------------------------------------------------------
# CR-086: analyzer execution containment
# -------------------------------------------------------------------
class ContainmentUnavailable(RuntimeError):
    """Raised when an external analyzer requires OS-level containment and
    the required tier cannot be established (CR-086: fail closed — there is
    NO unrestricted execution fallback)."""


def analyzer_containment(allow_weak: bool = False) -> tuple[str, str]:
    """Resolve the containment tier available for EXTERNAL analyzer
    execution (CR-086). Analyzers process UNTRUSTED repositories: a scrubbed
    environment is not a filesystem or network sandbox, so every external
    executable analysis requires at least network containment and — for
    repository-configuration-executing tools — strong isolation.

    Returns ("bwrap" | "unshare" | "none", explanation):
    - bwrap    strong: read-only snapshot bind, tmpfs scratch, namespace
               isolation, network denied unless explicitly authorized;
    - unshare  WEAK network-only containment (needs allow_weak) —
               filesystem protection is then provided by application-level
               compensating controls (reports outside the snapshot,
               snapshot fingerprint validation) and honestly disclosed;
    - none     FAIL CLOSED: external analyzers are refused with an honest
               reason (install bubblewrap). Native in-process source
               inspection is unaffected.
    """
    bwrap = which_sandbox_binary()
    if bwrap and bwrap_operational():
        return ("bwrap",
                "bubblewrap containment: read-only snapshot bind, tmpfs "
                "scratch, namespace isolation, network denied unless "
                "explicitly authorized (CR-086)")
    if allow_weak and unshare_permitted():
        return ("unshare",
                "WEAK network-only containment (unshare -n): filesystem "
                "protection relies on application-level compensating "
                "controls (CR-086); not adequate for hostile input")
    return ("none",
            "no OS-level containment available (bubblewrap not operational; "
            "unshare not permitted) — external analyzer execution refused "
            "(CR-086 fail closed; install bubblewrap)")


def _runtime_ro_binds() -> list[str]:
    """Read-only bind ONLY the active isolated Python virtual environment
    (if outside /usr, /lib, /bin) so venv-installed Python/analyzers can
    execute inside bwrap while $HOME and all sibling host paths remain
    hidden behind --tmpfs /home."""
    if sys.prefix == sys.base_prefix:
        return []
    prefix = Path(sys.prefix).resolve()
    if not prefix.is_dir():
        return []
    sp = str(prefix)
    if any(sp.startswith(p) for p in ("/usr/", "/lib/", "/bin/")):
        return []
    return ["--ro-bind", sp, sp]


def _analyzer_bwrap_command(bwrap: str, cwd: Path, args: list[str], *,
                            allow_network: bool,
                            rw_binds: tuple[Path, ...] = (),
                            env: dict | None = None) -> list[str]:
    """CR-086: strong containment for EXTERNAL analyzers. The analyzed
    snapshot (cwd) is bound READ-ONLY — analyzers can never modify the
    immutable snapshot — and only execution-owned scratch/report directories
    are writable. Network is denied unless the analyzer's external-network
    consent authorized it."""
    if allow_network:
        unshare_flags = ["--unshare-ipc", "--unshare-pid",
                         "--unshare-uts", "--unshare-cgroup"]
    else:
        unshare_flags = ["--unshare-all"]
    cmd = [
        bwrap,
        *unshare_flags,
        "--die-with-parent", "--new-session",
        "--proc", "/proc", "--dev", "/dev",
        # nosec S108 - tmpfs mounts are the isolation itself
        "--tmpfs", "/tmp", "--tmpfs", "/run", "--tmpfs", "/etc",
        "--tmpfs", "/var", "--tmpfs", "/home",
        "--ro-bind", "/usr", "/usr",
        "--ro-bind-try", "/lib", "/lib",
        "--ro-bind-try", "/lib64", "/lib64",
        "--ro-bind-try", "/bin", "/bin",
        "--ro-bind-try", "/sbin", "/sbin",
        "--ro-bind-try", "/etc/ssl", "/etc/ssl",
        "--ro-bind-try", "/etc/alternatives", "/etc/alternatives",
        "--ro-bind-try", "/etc/ld.so.cache", "/etc/ld.so.cache",
        "--ro-bind-try", "/etc/ld.so.conf", "/etc/ld.so.conf",
        "--ro-bind-try", "/etc/ld.so.conf.d", "/etc/ld.so.conf.d",
        "--ro-bind-try", "/etc/localtime", "/etc/localtime",
        *_runtime_ro_binds(),
        # CR-086/087: the IMMUTABLE SNAPSHOT is READ-ONLY inside the sandbox
        "--ro-bind", str(cwd), str(cwd),
        "--chdir", str(cwd),
    ]
    # execution-owned writable directories (env scratch, analyzer reports)
    for bind in rw_binds:
        cmd += ["--bind", str(bind), str(bind)]
    cmd += ["--clearenv"]
    for key, value in (env or _base_env(cwd)).items():
        cmd += ["--setenv", key, value]
    return cmd + args


def run_analyzer_command(args: list[str], cwd: Path, *, timeout: int,
                         env: dict | None = None,
                         allow_network: bool = False,
                         containment: str | None = None,
                         allow_weak: bool = False,
                         rw_binds: tuple[Path, ...] = ()
                         ) -> tuple[int, str, str, float]:
    """CR-086: execute an EXTERNAL analyzer command under enforced
    containment. Raises ContainmentUnavailable when the required tier cannot
    be established — never falls back to unrestricted execution."""
    level, explanation = (containment, "") if containment else         analyzer_containment(allow_weak)
    if level == "bwrap":
        bwrap = which_sandbox_binary()
        cmd = _analyzer_bwrap_command(bwrap, cwd, args,
                                      allow_network=allow_network,
                                      rw_binds=rw_binds, env=env)
    elif level == "unshare":
        # weak tier: network-only OS containment; filesystem protection via
        # the application-level compensating controls (CR-087)
        cmd = ["unshare", "-n", *args]
    else:
        raise ContainmentUnavailable(explanation)
    return run_command_bounded(cmd, cwd, timeout=timeout, env=env or _base_env(cwd))


def docker_available() -> bool:
    return shutil.which("docker") is not None


def sandbox_mode(requested: str) -> str:
    """Back-compat helper: resolve level name only."""
    return resolve_level(requested)[0]


# ------------------------------------------------------------------- limits
def _current_uid_threads() -> int:
    """Count live threads owned by the current UID (Linux enforces
    RLIMIT_NPROC per real UID across the entire session, not per sandbox)."""
    if sys.platform != "linux":
        return 0
    try:
        uid = os.getuid()
        total = 0
        for entry in os.scandir("/proc"):
            if not entry.name.isdigit():
                continue
            try:
                if entry.stat().st_uid != uid:
                    continue
                with open(f"/proc/{entry.name}/status", "r",
                          encoding="utf-8", errors="ignore") as fh:
                    for line in fh:
                        if line.startswith("Threads:"):
                            total += int(line.split()[1])
                            break
            except OSError:
                continue
        return total
    except OSError:
        return 0


def _make_preexec(memory_mb: int, cpu_seconds: int):
    """Resource limits applied in the child before exec (POSIX only)."""
    if sys.platform == "win32":
        return None
    nproc_headroom = max(512, _current_uid_threads() + 256)

    def preexec() -> None:  # pragma: no cover - runs in child
        import resource

        limit = memory_mb * 1024 * 1024
        resource.setrlimit(resource.RLIMIT_AS, (limit, limit))
        resource.setrlimit(resource.RLIMIT_CPU, (cpu_seconds, cpu_seconds + 10))
        try:
            soft, hard = resource.getrlimit(resource.RLIMIT_NPROC)
            cap = nproc_headroom
            if hard != resource.RLIM_INFINITY:
                cap = min(cap, hard)
            if soft != resource.RLIM_INFINITY:
                cap = min(cap, soft)
            resource.setrlimit(resource.RLIMIT_NPROC, (cap, cap))
        except (ValueError, OSError):
            pass
        try:
            # CR (follow-up): cap per-file writes to protect the host disk
            # from extraction bombs / runaway test artifacts
            resource.setrlimit(resource.RLIMIT_FSIZE, (512 * 1024 * 1024,) * 2)
        except (ValueError, OSError):
            pass
        try:
            resource.setrlimit(resource.RLIMIT_NOFILE, (1024, 1024))
        except (ValueError, OSError):
            pass
        # NOTE: setsid comes from start_new_session=True on the Popen call
        # (preexec_fn + start_new_session both calling setsid fails).

    return preexec


SCRUB_ENV_KEYS = (
    "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "GITHUB_TOKEN", "GIT_TOKEN",
    "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "HTTP_PROXY", "HTTPS_PROXY",
    "AWS_SESSION_TOKEN", "AZURE_CLIENT_SECRET", "GOOGLE_APPLICATION_CREDENTIALS",
)


def _base_env(cwd: Path) -> dict:
    env = {
        "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
        "HOME": str(cwd),                 # never the operator's home
        "TMPDIR": str(cwd / ".tmp"),
        "PYTHONHASHSEED": "0",
        "NO_COLOR": "1", "CI": "1",
        "LC_ALL": "C.UTF-8", "LANG": "C.UTF-8",
        "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),   # Windows
        "COMSPEC": os.environ.get("COMSPEC", ""),          # Windows
    }
    for key in SCRUB_ENV_KEYS:
        env.pop(key, None)
    return env


# ------------------------------------------------------------ bwrap command
def _bwrap_command(bwrap: str, cwd: Path, args: list[str], *,
                   allow_network: bool) -> list[str]:
    """Strong-isolation command: read-only system trees, tmpfs over
    credential-bearing directories, PID+IPC namespaces, no suid, scrubbed env.

    CR-026: every flag is its own argv element. The network-enabled branch
    relaxes ONLY the network/uts namespaces — mount, PID, IPC and cgroup
    isolation remain in force (regression-tested with exact argv matching).
    """
    if allow_network:
        unshare_flags = ["--unshare-ipc", "--unshare-pid",
                         "--unshare-uts", "--unshare-cgroup"]
    else:
        unshare_flags = ["--unshare-all"]
    cmd = [
        bwrap,
        *unshare_flags,
        "--die-with-parent", "--new-session",
        "--proc", "/proc", "--dev", "/dev",
        # nosec S108 - tmpfs mounts are the isolation itself; no host temp path used
        "--tmpfs", "/tmp", "--tmpfs", "/run", "--tmpfs", "/etc",
        "--tmpfs", "/var", "--tmpfs", "/home",
        "--ro-bind", "/usr", "/usr",
        "--ro-bind-try", "/lib", "/lib",
        "--ro-bind-try", "/lib64", "/lib64",
        "--ro-bind-try", "/bin", "/bin",
        "--ro-bind-try", "/sbin", "/sbin",
        "--ro-bind-try", "/etc/ssl", "/etc/ssl",          # public CA certs only
        "--ro-bind-try", "/etc/alternatives", "/etc/alternatives",
        "--ro-bind-try", "/etc/ld.so.cache", "/etc/ld.so.cache",
        "--ro-bind-try", "/etc/ld.so.conf", "/etc/ld.so.conf",
        "--ro-bind-try", "/etc/ld.so.conf.d", "/etc/ld.so.conf.d",
        "--ro-bind-try", "/etc/localtime", "/etc/localtime",
        *_runtime_ro_binds(),
        "--bind", str(cwd), str(cwd),
        "--chdir", str(cwd),
        "--clearenv",
    ]
    # re-seed a minimal, scrubbed environment after --clearenv
    for key, value in _base_env(cwd).items():
        cmd += ["--setenv", key, value]
    return cmd + args


# --------------------------------------------------- bounded output capture
class _BoundedCapture:
    """CR-006: incremental streaming capture with a hard byte cap."""

    def __init__(self, stream, max_bytes: int):
        self.stream = stream
        self.max_bytes = max_bytes
        self.chunks: list[bytes] = []
        self.total = 0
        self.truncated = False
        self.thread = threading.Thread(target=self._drain, daemon=True)

    def _drain(self) -> None:
        try:
            while True:
                chunk = self.stream.read(65536)
                if not chunk:
                    break
                self.total += len(chunk)
                if self.total <= self.max_bytes:
                    self.chunks.append(chunk)
                else:
                    self.truncated = True
                    # keep draining (cheap) so the child's pipe never blocks;
                    # the cap logic outside may also kill the group
        except (OSError, ValueError):
            pass
        finally:
            try:
                self.stream.close()
            except OSError:
                pass

    def start(self) -> None:
        self.thread.start()

    def join(self, timeout: float = 3.0) -> bool:
        """CR-028: bounded, deterministic reader shutdown. Returns False when
        the reader is still draining (a detached descendant holding the
        inherited pipe) — callers disclose this as capture_incomplete."""
        self.thread.join(timeout=timeout)
        return not self.thread.is_alive()

    def text(self) -> str:
        return b"".join(self.chunks).decode("utf-8", "replace")


def _kill_group(proc: subprocess.Popen, reason: str,
                pgid: Optional[int] = None) -> dict:
    """CR-027: terminate the whole process group using the PGID captured at
    spawn time — NOT os.getpgid(proc.pid), which fails with ProcessLookupError
    once the parent has been reaped and lets descendants escape.

    Returns honest metadata: on Windows only the immediate process is killed
    (no tree kill is claimed); descendants that re-detach (double setsid) are
    contained only by bwrap's PID-namespace teardown (--die-with-parent).
    """
    meta = {"process_group_killed": False, "windows_limitation": False}
    if sys.platform == "win32":
        meta["windows_limitation"] = True
        try:
            proc.kill()
            meta["process_group_killed"] = False   # immediate process only
        except (OSError, ProcessLookupError):
            pass
        log.debug("sandbox killed immediate process (%s) — Windows has no "
                  "process-tree kill; use bwrap for descendant containment", reason)
        return meta
    target = pgid if pgid is not None else None
    if target is None:
        # fallback only when the caller had no chance to capture (should not
        # happen in run_sandboxed, which captures before any wait)
        try:
            target = os.getpgid(proc.pid)
        except (ProcessLookupError, OSError):
            return meta
    try:
        os.killpg(target, signal.SIGKILL)
        meta["process_group_killed"] = True
    except (ProcessLookupError, PermissionError, OSError):
        try:
            proc.kill()
        except (OSError, ProcessLookupError):
            pass
    log.debug("sandbox killed process group %s (%s)", target, reason)
    return meta


def run_command_bounded(args: list[str], cwd: Path, *, timeout: int,
                        env: dict | None = None,
                        max_output: int = 20_000_000) -> tuple[int, str, str, float]:
    """Bounded, group-killing command execution for TRUSTED local tools
    (static analyzers). Same mechanics as the sandbox core: streaming capped
    capture, pgid captured before reap, whole-group kill on timeout — but no
    isolation tiers and no writes into cwd (safe on immutable snapshots).

    CR (follow-up): replaces bare subprocess.run(capture_output=True) which
    buffered unbounded output and left descendants alive after timeouts.
    """
    proc = subprocess.Popen(
        args, cwd=str(cwd), env=env or _base_env(cwd),
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
        start_new_session=(sys.platform != "win32"))
    if proc.stdout is None or proc.stderr is None:  # pragma: no cover
        raise RuntimeError("subprocess pipes unavailable")
    pgid: Optional[int] = proc.pid if sys.platform != "win32" else None
    out_cap = _BoundedCapture(proc.stdout, max_output)
    err_cap = _BoundedCapture(proc.stderr, max_output)
    out_cap.start()
    err_cap.start()
    t0 = time.monotonic()
    kill_reason = None
    deadline = t0 + timeout
    while proc.poll() is None:
        if time.monotonic() > deadline:
            kill_reason = "timeout"
            _kill_group(proc, "timeout", pgid)
            break
        time.sleep(0.05)
    exit_code = proc.wait()
    if exit_code != 0 and kill_reason is None and proc.poll() not in (None,):
        pass
    # close the group (stragglers/descendants) even on success
    _kill_group(proc, "post-run sweep", pgid)
    out_cap.join(3.0)
    err_cap.join(3.0)
    duration = time.monotonic() - t0
    code = 124 if kill_reason == "timeout" else (exit_code if exit_code is not None else 124)
    return code, out_cap.text(), err_cap.text(), duration


# ----------------------------------------------------------------- execution
def run_sandboxed(args: list[str], cwd: Path, *, timeout: int = 900,
                  memory_mb: int = 2048, cpu_seconds: int = 600,
                  mode: str = "auto", allow_network: bool = False,
                  allow_weak: bool = False,
                  cancel_token: Optional[CancelToken] = None,
                  max_output: int = 2_000_000) -> dict:
    """Execute args under the strongest available isolation tier.

    Returns a status dict with honest metadata (level, kill reason,
    truncation). Raises SandboxRefused when policy forbids execution.
    Never uses shell=True.
    """
    (cwd / ".tmp").mkdir(exist_ok=True)
    level, explanation = resolve_level(mode, allow_network=allow_network,
                                       allow_weak=allow_weak)
    if level == LEVEL_REFUSE:
        raise SandboxRefused(f"sandbox policy refused execution: {explanation}")

    bwrap = which_sandbox_binary()
    cmd = args
    if level == LEVEL_BWRAP and bwrap:
        cmd = _bwrap_command(bwrap, cwd, args, allow_network=allow_network)
    elif level == LEVEL_UNSHARE:
        cmd = ["unshare", "-n", *args]   # network-only; weak, disclosed

    env = _base_env(cwd)
    proc = subprocess.Popen(
        cmd, cwd=str(cwd), env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        stdin=subprocess.DEVNULL,
        preexec_fn=_make_preexec(memory_mb, cpu_seconds),
        start_new_session=(sys.platform != "win32"),
    )
    # pipes are guaranteed by stdout=PIPE/stderr=PIPE above
    if proc.stdout is None or proc.stderr is None:  # pragma: no cover
        raise RuntimeError("subprocess pipes unavailable")
    # CR-027: capture the process-group identity BEFORE the parent can exit
    # and be reaped. start_new_session makes the child its own group leader,
    # so pgid == child pid; the group survives the leader's reaping while any
    # member lives, so killpg(pgid) remains effective for orphaned descendants.
    pgid: Optional[int] = proc.pid if sys.platform != "win32" else None
    out_cap = _BoundedCapture(proc.stdout, max_output)
    err_cap = _BoundedCapture(proc.stderr, max_output)
    out_cap.start()
    err_cap.start()

    t0 = time.monotonic()
    kill_reason: Optional[str] = None
    kill_meta: dict = {"process_group_killed": False, "windows_limitation": False}

    def _supervisor() -> None:
        nonlocal kill_reason, kill_meta
        deadline = t0 + timeout
        while proc.poll() is None:
            if kill_reason:
                return
            if cancel_token is not None and cancel_token.cancelled:
                kill_reason = "cancelled"
                kill_meta = _kill_group(proc, "cancelled", pgid)
                return
            if time.monotonic() > deadline:
                kill_reason = "timeout"
                kill_meta = _kill_group(proc, "timeout", pgid)
                return
            if (out_cap.total > max_output * 4) or (err_cap.total > max_output * 4):
                kill_reason = "output_cap"
                kill_meta = _kill_group(proc, "output cap exceeded", pgid)
                return
            time.sleep(0.05)

    supervisor = threading.Thread(target=_supervisor, daemon=True)
    supervisor.start()
    exit_code: Optional[int] = None
    try:
        exit_code = proc.wait()
    except subprocess.TimeoutExpired:  # pragma: no cover - supervisor handles
        kill_reason = "timeout"
        kill_meta = _kill_group(proc, "timeout", pgid)
        exit_code = proc.wait()
    supervisor.join(timeout=5)

    # CR-008: cancellation must also surface to the caller as cancelled state
    if cancel_token is not None and cancel_token.cancelled and kill_reason is None:
        kill_reason = "cancelled"
    # CR-027: final sweep with the captured pgid — effective even though the
    # parent may already be reaped (parent-exits-before-children case).
    # Metadata: keep the FIRST successful kill report (the sweep on an
    # already-dead group reports False and must not overwrite it).
    sweep_meta = _kill_group(proc, "reap-remaining", pgid)
    if sweep_meta.get("process_group_killed"):
        kill_meta = sweep_meta
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:  # pragma: no cover
        pass

    # CR-028: deterministic reader shutdown. Killing the group closes every
    # inherited pipe write-end, so readers reach EOF promptly; the bounded
    # join prevents an indefinite wait if a detached (double-setsid)
    # descendant still holds the pipe — that case is only fully contained by
    # bwrap's PID-namespace teardown, and it is disclosed in the result.
    capture_incomplete = not (out_cap.join(3.0) and err_cap.join(3.0))

    try:
        tmp_dir = cwd / ".tmp"
        if tmp_dir.is_dir() and not any(tmp_dir.iterdir()):
            tmp_dir.rmdir()
    except OSError:
        pass
    duration = round(time.monotonic() - t0, 2)
    status = "completed"
    if kill_reason in ("timeout", "output_cap"):
        status = "interrupted"
    elif cancel_token is not None and cancel_token.cancelled:
        status = "cancelled"
    elif exit_code not in (0, 1) and exit_code is not None:
        status = "failed"
    return {
        "status": status,
        "exit_code": exit_code,
        "stdout": out_cap.text(),
        "stderr": err_cap.text(),
        "stdout_truncated": out_cap.truncated,
        "stderr_truncated": err_cap.truncated,
        "capture_incomplete": capture_incomplete,
        "sandbox_level": level,
        "sandbox_explanation": explanation,
        "kill_reason": kill_reason,
        "process_group_killed": kill_meta.get("process_group_killed", False),
        "windows_no_tree_kill": kill_meta.get("windows_limitation", False),
        "duration": duration,
        "command": " ".join(cmd)[:500],
        "limits": {"memory_mb": memory_mb, "cpu_seconds": cpu_seconds,
                   "timeout": timeout, "network": allow_network,
                   "max_output_bytes": max_output},
    }
