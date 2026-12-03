"""Security helpers: path containment, archive-safety, size limits, sanitization.

Repository content is untrusted data. These helpers are the single place where
path-traversal, symlink-escape and archive-bomb protections live; ingestion,
analyzer dispatch, findings validation and report generation must all use them.

CR-014: validation covers Windows-specific hazards — reserved device names,
alternate data streams, invalid characters, trailing dots/spaces, drive-
relative paths, and case-collision normalization — consistently across
ingestion, patching, snapshot access and GitHub imports.
"""
from __future__ import annotations

import codecs
import re
import stat
import zipfile
from collections.abc import Iterable, Iterator
from pathlib import Path, PurePosixPath

MAX_ARCHIVE_TOTAL_BYTES = 1_500_000_000   # 1.5 GB uncompressed ceiling
MAX_ARCHIVE_ENTRIES = 150_000

# CR-014: Windows reserved device names (CON, PRN, AUX, NUL, COM1-9, LPT1-9);
# name.txt variants are reserved too.
_WINDOWS_RESERVED = re.compile(
    r"^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(\..+)?$", re.IGNORECASE)
# Characters invalid on Windows filenames (colon handled separately).
_WINDOWS_INVALID_CHARS = re.compile(r'[<>:"|?*\x00-\x1f]')
_TRAILING_DOT_SPACE = re.compile(r"[. ]$")


class SecurityError(Exception):
    """Raised when repository-supplied data attempts to escape containment."""


def _validate_component(part: str, raw: str) -> None:
    """Validate one path component against Windows hazards (CR-014)."""
    if _WINDOWS_RESERVED.match(part):
        raise SecurityError(f"Windows reserved device name rejected: {raw!r}")
    if _WINDOWS_INVALID_CHARS.search(part):
        # Includes ':' — on relative paths a colon is alternate-data-stream
        # or drive-relative syntax; both are rejected (CR-014).
        raise SecurityError(f"invalid path characters rejected: {raw!r}")
    if _TRAILING_DOT_SPACE.search(part):
        raise SecurityError(
            f"component ends with dot or space (Windows strips it): {raw!r}")


def safe_relative_path(raw: str) -> Path:
    """Normalize a repository-relative path and reject traversal attempts
    plus Windows-specific hazards.

    Raises SecurityError for absolute paths, '..' segments, drive letters,
    drive-relative paths, NUL bytes, reserved device names, alternate data
    stream syntax, invalid characters, and components ending in dot/space.
    Returns a POSIX-style relative Path.
    """
    if not raw:
        raise SecurityError("empty path")
    if "\x00" in raw:
        raise SecurityError("NUL byte in path")
    if re.match(r"^[A-Za-z]:", raw):
        # covers both "C:\" absolute and "C:foo" drive-relative (CR-014)
        raise SecurityError(f"drive-letter path rejected: {raw!r}")
    p = PurePosixPath(raw.replace("\\", "/"))
    if p.is_absolute() or raw.startswith(("/", "\\")):
        raise SecurityError(f"absolute path rejected: {raw!r}")
    parts: list[str] = []
    for part in p.parts:
        if part in ("", "."):
            continue
        if part == "..":
            raise SecurityError(f"path traversal rejected: {raw!r}")
        _validate_component(part, raw)
        parts.append(part)
    if not parts:
        raise SecurityError(f"empty normalized path: {raw!r}")
    return Path("/".join(parts))


def check_case_collision(path: str, existing: Iterable[str]) -> str | None:
    """CR-014: normalized (case-insensitive) collision detection.

    Windows treats ``A.txt`` and ``a.txt`` as the same file; a snapshot
    containing both cannot round-trip on Windows. Returns the colliding
    existing path (exactly-equal names excluded), or None.
    """
    lowered = path.lower()
    for other in existing:
        if other.lower() == lowered and other != path:
            return other
    return None


def contained_path(root: Path, relative: str | Path) -> Path:
    """Join ``root`` with a relative path and verify containment after
    resolving symlinks. The result must stay inside ``root``."""
    rel = safe_relative_path(str(relative))
    full = (root / rel).resolve()
    root_resolved = root.resolve()
    if full != root_resolved and root_resolved not in full.parents:
        raise SecurityError(f"path escapes repository root: {relative!r}")
    return full


def is_symlink_escape(root: Path, target: Path) -> bool:
    """True when ``target`` is a symlink whose resolution leaves ``root``.

    A DANGLING symlink (target missing) resolves nowhere and cannot escape;
    1.1.11 audit: treating every OSError as an escape made repositories
    containing broken symlinks unimportable. Such links are still excluded
    from audit content by the indexer (status unsafe_symlink)."""
    try:
        if not target.is_symlink():
            return False
        resolved = target.resolve()
        root_resolved = root.resolve()
        return resolved != root_resolved and root_resolved not in resolved.parents
    except FileNotFoundError:
        return False  # dangling: escapes nowhere
    except OSError:
        return True


def is_probably_binary(chunk: bytes) -> bool:
    if b"\x00" in chunk:
        return True
    if not chunk:
        return False
    # A bounded source sample may end in the middle of a UTF-8 character.
    try:
        text = codecs.getincrementaldecoder("utf-8")().decode(chunk, final=False)
    except UnicodeDecodeError:
        text = chunk.decode("ascii", errors="replace")
    printable = sum(char.isprintable() or char in "\t\n\r"
                    for char in text if char != "\ufffd")
    return not text or printable / len(text) < 0.75


def _zip_entry_kinds(zf: zipfile.ZipFile) -> Iterator[tuple[zipfile.ZipInfo, int]]:
    for info in zf.infolist():
        yield info, (info.external_attr >> 16) & 0o170000


def validate_zip_archive(zf: zipfile.ZipFile) -> None:
    """Reject zip-slip, symlink/device entries, bombs and absurd archives.

    CR-013: regular directory entries (S_IFDIR) are VALID and permitted;
    symlinks, devices and other special file types remain rejected.
    """
    total = 0
    count = 0
    for info, mode in _zip_entry_kinds(zf):
        count += 1
        if count > MAX_ARCHIVE_ENTRIES:
            raise SecurityError("archive exceeds maximum entry count")
        safe_relative_path(info.filename)
        if info.file_size > 512 * 1024 * 1024:
            raise SecurityError(f"archive entry too large: {info.filename}")
        total += info.file_size
        if total > MAX_ARCHIVE_TOTAL_BYTES:
            raise SecurityError("archive exceeds uncompressed size ceiling (extraction bomb)")
        if mode in (0, stat.S_IFDIR, stat.S_IFREG):
            # 0 = plain entry (zips created without Unix attributes),
            # S_IFDIR = directory entry (valid, CR-013), S_IFREG = regular file.
            continue
        raise SecurityError(
            f"archive entry is a symlink/device/special file: {info.filename}")
    # Directory/file collisions: a name used both as a directory prefix and
    # as a regular file cannot exist on any filesystem.
    dirs: set[str] = set()
    files: set[str] = set()
    for info, mode in _zip_entry_kinds(zf):
        name = info.filename.rstrip("/")
        is_dir = info.filename.endswith("/") or mode == stat.S_IFDIR
        if is_dir:
            dirs.add(name)
        else:
            files.add(name)
    for fname in files:
        prefix = fname.rsplit("/", 1)[0] if "/" in fname else ""
        ancestor = prefix
        while ancestor:
            if ancestor in files:
                raise SecurityError(
                    f"archive file/dir collision: {fname!r} vs {ancestor!r}")
            ancestor = ancestor.rsplit("/", 1)[0] if "/" in ancestor else ""


def sanitize_for_prompt(text: str, max_chars: int) -> str:
    """Make untrusted file content safe to embed in a prompt: cap length,
    strip control characters that could forge chat framing."""
    if len(text) > max_chars:
        text = text[:max_chars] + f"\n... [truncated at {max_chars} characters]"
    cleaned = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", text)
    cleaned = cleaned.replace("<|", "<\u200b|").replace("|>", "|\u200b>")
    # 1.1.11 audit: repo content could forge the batch framing markers
    # (=== END FILE === / === TASK ===) and re-frame the prompt — the
    # markers are neutralized in untrusted content before delivery
    for marker in ("=== BEGIN FILE", "=== END FILE", "=== TASK ===",
                   "=== END FILE (untrusted", "=== INVESTIGATION ==="):
        cleaned = cleaned.replace(
            marker, "--[framing marker removed by sanitizer]--")
    return cleaned


def content_fingerprint(content: bytes) -> str:
    import hashlib

    return hashlib.sha256(content).hexdigest()


def glob_excluded(rel_path: Path, patterns: Iterable[str]) -> bool:
    """Match a relative path against configured exclusion patterns."""
    parts = rel_path.parts
    for pattern in patterns:
        pat = pattern.rstrip("/")
        if pat in parts:
            return True
        if rel_path.match(pat) or rel_path.as_posix().startswith(pat + "/"):
            return True
    return False


def validate_path_for_platform(raw: str) -> Path:
    """CR-014 entry point for ingestion/patch/import flows: validate and
    return the normalized relative path."""
    return safe_relative_path(raw)
