"""Shared containment stub (CR-086 test/qualification environment).

This sandbox has no bubblewrap and no user namespaces. The stub `bwrap`
exercises the REAL containment code path — argument construction, read-only
snapshot binds, network-unshare flags, scrubbed environment, execution-owned
writable binds — by re-executing the wrapped command. ACTUAL kernel-level
enforcement of those flags remains UNVERIFIED (disclosed in
LIVE_QUALIFICATION.md §6 and the qualification report).
"""
import os
import shutil
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path

_STUB_SOURCE = r"""#!{python}
import os, subprocess, sys

FLAGS_WITH_VALUE = {{
    "--ro-bind": 2, "--ro-bind-try": 2, "--bind": 2, "--dev-bind": 2,
    "--tmpfs": 1, "--proc": 1, "--dev": 1, "--chdir": 1, "--setenv": 2,
    "--unsetenv": 1, "--file": 2, "--perms": 2, "--size": 1,
}}
argv = sys.argv[1:]
i = 0
log = os.environ.get("CODERAVEN_STUB_BWRAP_LOG")
if log:
    with open(log, "a") as fh:
        fh.write("\\x00".join(argv) + "\\n")
if argv and argv[0] == "--version":
    print("stub-bwrap 1.10 (test containment stub)")
    raise SystemExit(0)
while i < len(argv):
    a = argv[i]
    if a == "--":
        i += 1
        break
    if a.startswith("--"):
        if a.startswith("--unshare-") or a in (
                "--die-with-parent", "--new-session", "--clearenv",
                "--unshare-all"):
            i += 1
        else:
            n = FLAGS_WITH_VALUE.get(a)
            i += 1 if n is None else 1 + n
    else:
        break
cmd = argv[i:]
if not cmd:
    raise SystemExit(0)
raise SystemExit(subprocess.run(cmd).returncode)
"""


@contextmanager
def installed():
    """Install the stub bwrap on PATH for the duration of the context and
    reset the cached capability probe on exit."""
    bwrap_dir = Path(tempfile.mkdtemp(prefix="coderaven-stub-bwrap-"))
    stub = bwrap_dir / "bwrap"
    stub.write_text(_STUB_SOURCE.format(python=sys.executable))
    stub.chmod(0o755)
    saved = os.environ.get("PATH")
    os.environ["PATH"] = str(bwrap_dir) + os.pathsep + (saved or "")
    try:
        from coderaven.testing import sandbox as _sandbox

        _sandbox._bwrap_operational_cache = None
        yield bwrap_dir
    finally:
        if saved is None:
            os.environ.pop("PATH", None)
        else:
            os.environ["PATH"] = saved
        from coderaven.testing import sandbox as _sandbox

        _sandbox._bwrap_operational_cache = None
        shutil.rmtree(bwrap_dir, ignore_errors=True)
