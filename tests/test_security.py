"""Security boundary tests: traversal, archives, symlinks, sanitization."""
import zipfile

import pytest

from coderaven.core.security import (
    MAX_ARCHIVE_TOTAL_BYTES,
    SecurityError,
    contained_path,
    glob_excluded,
    is_probably_binary,
    safe_relative_path,
    sanitize_for_prompt,
    validate_zip_archive,
)


class TestPathTraversal:
    def test_rejects_absolute(self):
        with pytest.raises(SecurityError):
            safe_relative_path("/etc/passwd")

    def test_rejects_dotdot(self):
        with pytest.raises(SecurityError):
            safe_relative_path("../../etc/passwd")

    def test_rejects_drive_letter(self):
        with pytest.raises(SecurityError):
            safe_relative_path("C:\\Windows\\system32\\evil.dll")

    def test_rejects_nul(self):
        with pytest.raises(SecurityError):
            safe_relative_path("file\x00name")

    def test_accepts_normal(self):
        assert safe_relative_path("app/main.py").as_posix() == "app/main.py"

    def test_contained_path_blocks_escape(self, tmp_path):
        root = tmp_path / "root"
        (root / "sub").mkdir(parents=True)
        (root / "sub" / "f.txt").write_text("x")
        assert (root / "sub" / "f.txt") == contained_path(root, "sub/f.txt")
        with pytest.raises(SecurityError):
            contained_path(root, "../outside.txt")
        with pytest.raises(SecurityError):
            contained_path(root, "sub/../../outside.txt")


class TestZipSafety:
    def _zf(self, tmp_path, entries):
        path = tmp_path / "t.zip"
        with zipfile.ZipFile(path, "w") as zf:
            for name, data in entries:
                zf.writestr(name, data)
        return path

    def test_rejects_zip_slip(self, tmp_path):
        path = self._zf(tmp_path, [("../../evil.py", "bad")])
        with zipfile.ZipFile(path) as zf:
            with pytest.raises(SecurityError):
                validate_zip_archive(zf)

    def test_rejects_absolute_entry(self, tmp_path):
        path = self._zf(tmp_path, [("/etc/evil", "bad")])
        with zipfile.ZipFile(path) as zf:
            with pytest.raises(SecurityError):
                validate_zip_archive(zf)

    def test_rejects_symlink_entry(self, tmp_path):
        path = tmp_path / "link.zip"
        with zipfile.ZipFile(path, "w") as zf:
            info = zipfile.ZipInfo("link")
            info.external_attr = (0o120777 << 16)  # S_IFLNK
            zf.writestr(info, "/etc/passwd")
        with zipfile.ZipFile(path) as zf:
            with pytest.raises(SecurityError):
                validate_zip_archive(zf)

    def test_rejects_bomb(self, tmp_path, monkeypatch):
        monkeypatch.setattr("coderaven.core.security.MAX_ARCHIVE_TOTAL_BYTES", 100)
        path = self._zf(tmp_path, [("a.txt", "x" * 500)])
        with zipfile.ZipFile(path) as zf:
            with pytest.raises(SecurityError):
                validate_zip_archive(zf)

    def test_accepts_normal_archive(self, tmp_path):
        path = self._zf(tmp_path, [("pkg/a.py", "print(1)"), ("pkg/b.py", "print(2)")])
        with zipfile.ZipFile(path) as zf:
            validate_zip_archive(zf)  # no raise


class TestSanitization:
    def test_strips_control_chars(self):
        assert "\x1b" not in sanitize_for_prompt("a\x1bb", 100)

    def test_neutralizes_fake_delimiters(self):
        cleaned = sanitize_for_prompt("hello <|endo|> world", 100)
        assert "<|" not in cleaned

    def test_truncates(self):
        out = sanitize_for_prompt("a" * 5000, 100)
        assert len(out) < 200 and "truncated" in out

    def test_binary_detection(self):
        assert is_probably_binary(b"\x00\x01\x02\x03")
        assert not is_probably_binary(b"def f():\n    return 1\n")


def test_ingest_rejects_malicious_zip(tmp_path, ctx):
    from coderaven.repo.ingest import IngestError, ingest_local

    evil = tmp_path / "evil.zip"
    with zipfile.ZipFile(evil, "w") as zf:
        zf.writestr("../../escape.py", "evil")
    with pytest.raises((SecurityError, IngestError)):
        ingest_local(str(evil), tmp_path / "repos", "evil-repo")


def test_glob_excluded():
    from pathlib import Path

    patterns = ["node_modules", "*.pyc", ".git"]
    assert glob_excluded(Path("pkg/node_modules/x.js"), patterns)
    assert glob_excluded(Path("a/b/__pycache__/m.pyc"), patterns)
    assert not glob_excluded(Path("src/app/main.py"), patterns)
