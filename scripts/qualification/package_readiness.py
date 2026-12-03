#!/usr/bin/env python3
"""Package readiness qualification for Kayock CodeRaven 1.0.10 (CR-085/089):
clean extraction, ALL source checksums (zero failures), outer archive
checksum, version consistency and application startup — executed against
the RELEASED archive, not the working tree.

Usage:  python scripts/qualification/package_readiness.py <release.zip> [SHA256SUMS]
Exit:   0 ready · 1 NOT ready (every failure is printed)
"""
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path


def main() -> int:
    if len(sys.argv) < 2:
        print("usage: package_readiness.py <release.zip> [SHA256SUMS]")
        return 2
    zip_path = Path(sys.argv[1]).resolve()
    sums_path = (Path(sys.argv[2]).resolve() if len(sys.argv) > 2
                 else zip_path.parent / "SHA256SUMS")
    problems: list[str] = []

    # 1. outer archive checksum (CR-085 step 6)
    if not zip_path.exists():
        print(f"NOT READY — archive missing: {zip_path}")
        return 1
    if sums_path.exists():
        expected = {
            line.split(maxsplit=1)[1].strip(): line.split(maxsplit=1)[0]
            for line in sums_path.read_text().splitlines() if line.strip()}
        actual = hashlib.sha256(zip_path.read_bytes()).hexdigest()
        if expected.get(zip_path.name) == actual:
            print("[PASS] outer archive checksum matches SHA256SUMS")
        else:
            problems.append("outer archive checksum MISMATCH")
    else:
        problems.append(f"SHA256SUMS missing: {sums_path}")

    # 2. clean extraction + ALL source checksums (CR-085 steps 4-5)
    work = Path(tempfile.mkdtemp(prefix="qual-package-"))
    try:
        with zipfile.ZipFile(zip_path) as zf:
            names = zf.namelist()
            zf.extractall(work)
        top = names[0].split("/")[0]
        tree = work / top
        print(f"[PASS] clean extraction ({len(names)} entries)")

        manifest = tree / "SHA256SUMS.sources"
        if not manifest.exists():
            problems.append("SHA256SUMS.sources missing from the archive")
        else:
            proc = subprocess.run(["sha256sum", "-c", "SHA256SUMS.sources"],
                                  cwd=tree, capture_output=True, text=True)
            failed_lines = [ln.strip() for ln in proc.stdout.splitlines()
                            if ln.endswith(": FAILED")]
            if proc.returncode == 0 and not failed_lines:
                print("[PASS] SHA256SUMS.sources — ZERO checksum failures")
            else:
                problems.append(f"source checksum failures ({len(failed_lines)}): "
                                + "; ".join(failed_lines[:6]))

        # 3. version consistency
        version = (tree / "VERSION").read_text().strip()
        runtime_version = subprocess.run(
            [sys.executable, "-c", "import coderaven; print(coderaven.__version__)"],
            cwd=tree, capture_output=True, text=True, timeout=10,
        )
        if runtime_version.returncode != 0 or runtime_version.stdout.strip() != version:
            problems.append(f"VERSION {version!r} inconsistent with runtime version")
        else:
            print(f"[PASS] version consistency ({version})")

        # 4. application startup + health
        port = 8477
        proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "coderaven.main:app",
             "--host", "127.0.0.1", "--port", str(port), "--log-level",
             "error"], cwd=tree,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            ok = False
            for _ in range(30):
                time.sleep(0.5)
                try:
                    r = urllib.request.urlopen(
                        f"http://127.0.0.1:{port}/api/health", timeout=3)
                    body = json.loads(r.read())
                    if body.get("status") == "ok" and body.get("version") == version:
                        ok = True
                    break
                except Exception as exc:          # retry until the server is up
                    print(f"[wait] startup retry: {type(exc).__name__}")
                    continue
            if ok:
                print("[PASS] application startup + health (version matches)")
            else:
                problems.append("application failed to start / health mismatch")
        finally:
            proc.terminate()
            proc.wait(timeout=10)
    finally:
        shutil.rmtree(work, ignore_errors=True)

    if problems:
        print("\nNOT READY:")
        for p in problems:
            print("  - " + p)
        return 1
    print("\nPACKAGE READINESS: PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
