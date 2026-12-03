"""Repository ingestion: local directories, git URLs/branches/tags/commits, ZIP.

Ingestion copies (or clones) the source into a managed directory under
``repos_dir`` and never modifies the original. All repository-supplied data is
treated as untrusted: path traversal, symlink escapes, archive bombs and
hook execution are blocked here.
"""
from __future__ import annotations

import logging
import shutil
import subprocess
import tempfile
import time
import zipfile
from pathlib import Path

from coderaven.core.security import (
    SecurityError,
    is_symlink_escape,
    validate_zip_archive,
)

log = logging.getLogger("coderaven.repo.ingest")

GIT_TIMEOUT = 600
ALLOWED_GIT_SCHEMES = ("https://", "git@", "ssh://git@")


class IngestError(Exception):
    pass


def _run_git(args: list[str], cwd: Path | None = None, check: bool = True) -> subprocess.CompletedProcess:
    env = {
        "GIT_TERMINAL_PROMPT": "0",       # never hang waiting for credentials
        "GIT_CONFIG_NOSYSTEM": "1",
        # security-audit justification: HOME fallback for git subprocess; user git config deliberately ignored
        "HOME": str(cwd or "/tmp"),        # ignore user git config/hooks  # nosec
        "PATH": "/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin",
        "LC_ALL": "C",
    }
    cmd = ["git", "-c", "core.hooksPath=/dev/null", "-c", "protocol.file.allow=user"]
    result = subprocess.run(
        cmd + args, cwd=str(cwd) if cwd else None, env=env,
        capture_output=True, text=True, timeout=GIT_TIMEOUT, check=check,
    )
    return result


def validate_git_url(url: str) -> str:
    url = url.strip()
    lowered = url.lower()
    if lowered.startswith(("file://", "http://")):
        raise IngestError(f"protocol not allowed: {url!r} (use https:// or ssh)")
    if not any(lowered.startswith(s) for s in ALLOWED_GIT_SCHEMES):
        raise IngestError(
            f"unsupported git URL {url!r}; allowed prefixes: {', '.join(ALLOWED_GIT_SCHEMES)}"
        )
    if any(ch in url for ch in (";", "&", "|", "$", "`", "\n", "\r")):
        raise IngestError("git URL contains forbidden characters")
    return url


def validate_local_path(path: str) -> Path:
    p = Path(path).expanduser().resolve()
    if not p.exists():
        raise IngestError(f"path does not exist: {path}")
    if not (p.is_dir() or zipfile.is_zipfile(p)):
        raise IngestError(f"path is neither a directory nor a zip archive: {path}")
    if p.is_dir() and not (p / ".git").exists():
        # plain source directories are allowed; git metadata optional
        pass
    return p


def ingest_local(source_path: str, dest: Path, name: str) -> Path:
    """Copy a local directory (or .zip) into managed storage."""
    src = validate_local_path(source_path)
    target = dest / name
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        raise IngestError(f"repository name already exists: {name}")
    if zipfile.is_zipfile(src):
        _extract_zip(src, target)
    else:
        shutil.copytree(src, target, symlinks=True, ignore=shutil.ignore_patterns(".git"))
    _validate_tree(target)
    return target


def ingest_git(url: str, dest: Path, name: str, *, branch: str | None = None,
               tag: str | None = None, commit: str | None = None) -> Path:
    """Clone a git repository. Credentials must already be available in the
    user's git credential helper or SSH agent; CodeRaven never handles them.

    P0.1: with no branch/tag supplied the clone checks out the remote's
    DEFAULT HEAD. The 1.1.5 tree ran ``git clone --no-checkout`` and then
    ``git checkout FETCH_HEAD`` — but ``FETCH_HEAD`` is written by ``git
    fetch``, not reliably populated by clone, so a URL-only import failed
    with ``pathspec 'FETCH_HEAD' did not match any file(s)``. We now let
    clone perform its own default checkout (and pass ``--branch`` for an
    explicit branch or tag); an explicit ``commit`` is honored afterwards
    with a detached checkout."""
    url = validate_git_url(url)
    target = dest / name
    if target.exists():
        raise IngestError(f"repository name already exists: {name}")
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="coderaven-clone-", dir=str(dest)))
    try:
        args = ["clone"]
        if branch or tag:
            args += ["--branch", branch or tag]
        args += [url, "repo"]
        _run_git(args, cwd=tmp)
        if commit:
            _run_git(["-C", "repo", "checkout", "--detach", commit], cwd=tmp)
        head = _run_git(["-C", "repo", "rev-parse", "HEAD"], cwd=tmp)
        if not head.stdout.strip():
            raise IngestError("git clone produced no HEAD revision")
        shutil.move(str(tmp / "repo"), str(target))
    except subprocess.CalledProcessError as exc:
        _cleanup(target)
        raise IngestError(f"git clone failed: {exc.stderr[-500:] if exc.stderr else exc}") from exc
    except subprocess.TimeoutExpired as exc:
        _cleanup(target)
        raise IngestError("git clone timed out") from exc
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    _validate_tree(target)
    return target


def _cleanup(target: Path) -> None:
    shutil.rmtree(target, ignore_errors=True)


def _extract_zip(zip_path: Path, target: Path) -> None:
    """Extract with zip-slip, symlink and bomb protection, flattening a single
    common top-level directory (typical GitHub archive layout)."""
    with zipfile.ZipFile(zip_path) as zf:
        validate_zip_archive(zf)
        names = zf.namelist()
        if not names:
            raise IngestError("archive is empty")
        top_levels = {n.split("/")[0] for n in names if n.strip("/")}
        strip = len(top_levels) == 1 and all(
            n == next(iter(top_levels)) or n.startswith(next(iter(top_levels)) + "/") for n in names
        )
        target.mkdir(parents=True, exist_ok=True)
        for info in zf.infolist():
            name = info.filename
            if name.endswith("/"):
                continue
            rel = name[len(next(iter(top_levels))) + 1:] if strip and len(top_levels) == 1 else name
            if not rel:
                continue
            dest_file = (target / rel).resolve()
            if not str(dest_file).startswith(str(target.resolve()) + "/"):
                raise SecurityError(f"zip entry escapes destination: {name}")
            dest_file.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info) as src, open(dest_file, "wb") as out:
                shutil.copyfileobj(src, out, length=1024 * 1024)


def _validate_tree(root: Path) -> None:
    """Reject dangerous symlinks near the root; deep trees are validated lazily
    during indexing (is_symlink_escape per file)."""
    checked = 0
    for path in root.rglob("*"):
        if checked > 50000:
            break
        checked += 1
        if is_symlink_escape(root, path):
            raise SecurityError(f"symlink escapes repository root: {path.relative_to(root)}")
    log.info("ingested repository at %s (%d paths validated)", root, checked)


def guess_name(source: str) -> str:
    src = source.rstrip("/")
    if src.lower().endswith(".git"):
        src = src[:-4]
    base = Path(src.replace("\\", "/")).name
    base = base.replace(" ", "-")
    return base or "repository"


def repository_fingerprint(root: Path) -> str:
    """Cheap identity: HEAD commit when a git repo, else mtime-ish summary."""
    git_dir = root / ".git"
    if git_dir.exists():
        try:
            res = _run_git(["-C", str(root), "rev-parse", "HEAD"], check=False)
            if res.returncode == 0:
                return res.stdout.strip()
        except (subprocess.SubprocessError, OSError):
            pass
    return "nogit:" + str(int(root.stat().st_mtime))


def find_git_commit(root: Path) -> str | None:
    git_dir = root / ".git"
    if not git_dir.exists():
        return None
    try:
        res = _run_git(["-C", str(root), "rev-parse", "HEAD"], check=False)
        return res.stdout.strip() if res.returncode == 0 else None
    except (subprocess.SubprocessError, OSError):
        return None


def git_branch(root: Path) -> str | None:
    try:
        res = _run_git(["-C", str(root), "rev-parse", "--abbrev-ref", "HEAD"], check=False)
        return res.stdout.strip() if res.returncode == 0 else None
    except (subprocess.SubprocessError, OSError):
        return None


def git_changed_files(root: Path, base_ref: str, head_ref: str) -> list[str]:
    """Changed files between two refs (used by quick/regression modes)."""
    try:
        res = _run_git(["-C", str(root), "diff", "--name-only", base_ref, head_ref], check=False)
        if res.returncode != 0:
            return []
        return [ln.strip() for ln in res.stdout.splitlines() if ln.strip()]
    except (subprocess.SubprocessError, OSError):
        return []


def git_last_commit_for_files(root: Path, paths: list[str]) -> str | None:
    if not paths:
        return None
    try:
        res = _run_git(["-C", str(root), "log", "-1", "--format=%H", "--", *paths[:200]], check=False)
        return res.stdout.strip() or None if res.returncode == 0 else None
    except (subprocess.SubprocessError, OSError):
        return None


def clone_duration_guard() -> None:  # pragma: no cover - documentation shim
    """git operations are bounded by GIT_TIMEOUT (see ingest_git)."""
    time.sleep(0)
