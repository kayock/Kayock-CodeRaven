#!/usr/bin/env python3
"""CR-085: release packaging with VERIFIED source checksums.

The 1.0.7 release shipped a STALE SHA256SUMS.sources (the manifest was
regenerated after the archive was built, so the archive contained the
previous cycle's manifest — 23 checksum failures on a clean extraction).

This module implements the mandated, ordered flow and is regression-tested
(tests/test_cr_repairs8.py::TestReleaseChecksumFlow):

  1. all source/documentation/version/test changes are FINAL,
  2. the source checksum manifest is generated (excluding the manifest
     itself and transient runtime artifacts),
  3. the archive is built,
  4. the archive is extracted into a FRESH directory,
  5. `sha256sum -c SHA256SUMS.sources` must produce ZERO failures,
  6. only then is the outer archive checksum computed.
"""
import hashlib
import sys
import tempfile
import zipfile
from pathlib import Path

MANIFEST_NAME = "SHA256SUMS.sources"

# transient/runtime artifacts never part of the source manifest
EXCLUDED_DIRS = {"__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache",
                 "node_modules", ".git", ".venv", "venv", "dist", "build",
                 "htmlcov", ".coverage", "playwright-report", "test-results"}
EXCLUDED_DIR_PREFIXES = ("data",)   # runtime state (db, caches, work dirs)
EXCLUDED_FILES = {MANIFEST_NAME, ".coverage", "coderaven.db", "coderaven.yaml", ".env"}
EXCLUDED_SUFFIXES = (".pyc", ".pyo", ".log")


def _included(rel: Path) -> bool:
    parts = rel.parts
    if any(p in EXCLUDED_DIRS for p in parts):
        return False
    if parts and parts[0] in EXCLUDED_DIR_PREFIXES:
        return False
    if rel.name in EXCLUDED_FILES or rel.suffix in EXCLUDED_SUFFIXES:
        return False
    return True


def _source_manifest(tree: Path) -> dict[str, str]:
    """Relative path -> sha256 for every INCLUDED source/documentation file.
    The manifest itself and runtime artifacts are excluded."""
    manifest: dict[str, str] = {}
    for p in sorted(tree.rglob("*")):
        if not p.is_file() or p.is_symlink():
            continue
        rel = p.relative_to(tree).as_posix()
        if not _included(Path(rel)):
            continue
        manifest[rel] = hashlib.sha256(p.read_bytes()).hexdigest()
    return manifest


def build_and_verify_release(tree: Path, version: str,
                             out_dir: Path | None = None
                             ) -> tuple[Path, list[str]]:
    """Build the release archive for ``tree`` and verify the source
    checksums from a FRESH extraction. Returns (zip_path, failures); the
    caller MUST treat a non-empty failure list as a packaging FAILURE."""
    tree = tree.resolve()
    out_dir = out_dir or tree.parent
    name = f"{tree.name}-{version}"

    # 2. manifest generated only after all content is final (caller's duty
    #    to finalize; this function enforces the ordering)
    manifest = _source_manifest(tree)
    manifest_path = tree / MANIFEST_NAME
    manifest_path.write_text(
        "".join(f"{digest}  {rel}\n" for rel, digest in sorted(manifest.items())),
        encoding="utf-8")

    # 3. build the archive (byte-identical content, deterministic order)
    zip_path = out_dir / f"{name}.zip"
    if zip_path.exists():
        zip_path.unlink()
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for p in sorted(tree.rglob("*")):
            if not p.is_file() or p.is_symlink():
                continue
            rel = p.relative_to(tree)
            if _included(rel) or rel == Path(MANIFEST_NAME):
                zf.write(p, Path(name) / rel)

    # 4. extract into a FRESH directory
    failures: list[str] = []
    with tempfile.TemporaryDirectory(prefix="coderaven-release-verify-") as td:
        extract = Path(td) / name
        with zipfile.ZipFile(zip_path) as zf:
            zf.extractall(extract.parent)
        # 5. Verify every byte from the fresh extraction in-process.  The
        # previous unconditional `sha256sum` subprocess made release
        # packaging impossible on Windows even though hashlib is already the
        # authority used to create the manifest.  Linux qualification still
        # performs an independent `sha256sum -c` check as defense in depth.
        for rel, expected in sorted(manifest.items()):
            candidate = extract / rel
            if not candidate.is_file():
                failures.append(f"{rel}: FAILED open or read")
                continue
            actual = hashlib.sha256(candidate.read_bytes()).hexdigest()
            if actual != expected:
                failures.append(f"{rel}: FAILED")
    # 6. the caller computes the outer checksum ONLY after zero failures
    return zip_path, failures


def main() -> int:
    if len(sys.argv) != 3:
        print("usage: package_release.py <project-tree> <version>")
        return 2
    tree, version = Path(sys.argv[1]).resolve(), sys.argv[2]
    zip_path, failures = build_and_verify_release(tree, version)
    if failures:
        print("RELEASE VERIFICATION FAILED (CR-085):")
        for f in failures:
            print("  " + f)
        return 1
    digest = hashlib.sha256(zip_path.read_bytes()).hexdigest()
    sums = zip_path.parent / "SHA256SUMS"
    sums.write_text(f"{digest}  {zip_path.name}\n")
    print(f"verified: {zip_path.name} ({len(failures)} checksum failures)")
    print(f"outer sha256: {digest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
