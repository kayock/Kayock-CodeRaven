"""Kayock CodeRaven — local-first autonomous code auditing and release qualification."""
from importlib.metadata import PackageNotFoundError as _PackageNotFoundError
from importlib.metadata import version as _distribution_version
from pathlib import Path as _Path

# Source archives carry VERSION. Built distributions carry the same value in metadata.
_version_file = _Path(__file__).resolve().parent.parent / "VERSION"
try:
    __version__ = _version_file.read_text(encoding="utf-8").strip()
except OSError:
    try:
        __version__ = _distribution_version("kayock-coderaven")
    except _PackageNotFoundError:
        __version__ = "0+unknown"

APP_NAME = "Kayock CodeRaven"
