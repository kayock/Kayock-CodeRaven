"""Language detection by extension/shebang, with Tree-sitter grammar mapping."""
from __future__ import annotations

import os
from pathlib import Path

# extension -> (display language, tree-sitter grammar or None)
EXTENSION_MAP: dict[str, tuple[str, str | None]] = {
    ".py": ("Python", "python"), ".pyw": ("Python", "python"),
    ".js": ("JavaScript", "javascript"), ".mjs": ("JavaScript", "javascript"), ".cjs": ("JavaScript", "javascript"),
    ".jsx": ("JavaScriptReact", "javascript"),
    ".ts": ("TypeScript", "typescript"), ".mts": ("TypeScript", "typescript"),
    ".tsx": ("TypeScriptReact", "tsx"),
    ".go": ("Go", "go"), ".rs": ("Rust", "rust"), ".java": ("Java", "java"),
    ".rb": ("Ruby", "ruby"), ".php": ("PHP", "php"),
    ".c": ("C", "c"), ".h": ("C", "c"),
    ".cpp": ("C++", "cpp"), ".cc": ("C++", "cpp"), ".hpp": ("C++", "cpp"), ".cxx": ("C++", "cpp"),
    ".cs": ("C#", "c_sharp"),
    ".swift": ("Swift", None), ".kt": ("Kotlin", "kotlin"), ".kts": ("Kotlin", "kotlin"),
    ".scala": ("Scala", None), ".dart": ("Dart", None),
    ".sh": ("Shell", "bash"), ".bash": ("Shell", "bash"), ".zsh": ("Shell", "bash"),
    ".ps1": ("PowerShell", None), ".psm1": ("PowerShell", None),
    ".bat": ("Batch", None), ".cmd": ("Batch", None),
    ".sql": ("SQL", None), ".r": ("R", None), ".lua": ("Lua", "lua"),
    ".yaml": ("YAML", "yaml"), ".yml": ("YAML", "yaml"),
    ".json": ("JSON", "json"), ".toml": ("TOML", None), ".ini": ("INI", None),
    ".cfg": ("INI", None), ".env": ("DotEnv", None),
    ".html": ("HTML", "html"), ".htm": ("HTML", "html"),
    ".css": ("CSS", "css"), ".scss": ("SCSS", None), ".less": ("Less", None),
    ".xml": ("XML", None), ".md": ("Markdown", None), ".rst": ("reStructuredText", None),
    ".dockerfile": ("Dockerfile", "dockerfile"),
    ".hcl": ("HCL", "hcl"), ".tf": ("HCL", "hcl"),
    ".vue": ("Vue", None), ".svelte": ("Svelte", None),
    ".gradle": ("Gradle", None), ".pl": ("Perl", None), ".ex": ("Elixir", "elixir"),
    ".exs": ("Elixir", "elixir"), ".hs": ("Haskell", None), ".erl": ("Erlang", None),
}

DOCKERFILE_NAMES = {"dockerfile", "dockerfile.prod", "dockerfile.dev"}
MAKEFILE_NAMES = {"makefile", "gnumakefile"}

BINARY_EXTENSIONS = {
    ".png", ".jpg", ".jpeg", ".gif", ".ico", ".webp", ".bmp", ".pdf", ".zip",
    ".tar", ".gz", ".bz2", ".7z", ".rar", ".exe", ".dll", ".so", ".dylib",
    ".woff", ".woff2", ".ttf", ".otf", ".eot", ".mp3", ".mp4", ".mov", ".avi",
    ".jar", ".class", ".pyc", ".pyd", ".wasm", ".db", ".sqlite", ".parquet",
}


def detect_language(path: Path) -> tuple[str | None, str | None]:
    """Return (language, tree_sitter_grammar)."""
    name = path.name.lower()
    ext = path.suffix.lower()
    if name in DOCKERFILE_NAMES or name.startswith("dockerfile"):
        return "Dockerfile", "dockerfile"
    if name in MAKEFILE_NAMES or name.startswith("makefile"):
        return "Makefile", None
    info = EXTENSION_MAP.get(ext)
    if info:
        return info
    return None, None


def is_binary_path(path: Path) -> bool:
    return path.suffix.lower() in BINARY_EXTENSIONS


def read_shebang(data: bytes) -> str | None:
    if not data.startswith(b"#!"):
        return None
    line = data.split(b"\n", 1)[0].decode("utf-8", "replace")
    if "python" in line:
        return "Python"
    if "bash" in line or "/sh" in line:
        return "Shell"
    if "ruby" in line:
        return "Ruby"
    if "node" in line:
        return "JavaScript"
    return None


def language_for_content(path: Path, head: bytes) -> tuple[str | None, str | None]:
    lang, grammar = detect_language(path)
    if lang is None and head.startswith(b"#!"):
        lang = read_shebang(head)
        grammar = {"Python": "python", "Shell": "bash"}.get(lang or "")
    return lang, grammar


def get_tree_sitter_parser(grammar: str):
    """Return a Tree-sitter parser for ``grammar``.

    ``tree_sitter_languages`` does not ship wheels for Python 3.12+ (including
    Station's 3.14 runtime). Prefer the maintained ``tree_sitter_language_pack``
    package, then fall back to the legacy module when present.
    """
    try:
        from tree_sitter_language_pack import get_parser as _get_parser
        return _get_parser(grammar)
    except Exception:
        pass
    import tree_sitter_languages as tsl
    return tsl.get_parser(grammar)


def grammar_available(grammar: str | None) -> bool:
    if not grammar:
        return False
    try:
        get_tree_sitter_parser(grammar)
        return True
    except Exception:
        return False


def physical_lines(source: str, *, keepends: bool = False) -> list[str]:
    """Split on CR, LF or CRLF, preserving source bytes after decoding."""
    from io import StringIO

    with StringIO(source, newline="") as stream:
        return list(stream) if keepends else [line.rstrip("\r\n") for line in stream]


def physical_line_count(source: str) -> int:
    """Count physical lines without inventing a line after a terminator."""
    return (source.count("\n") + source.count("\r") - source.count("\r\n")
            + bool(source and not source.endswith(("\r", "\n"))))


def os_normalize(path: str) -> str:
    """Normalize to POSIX separators (canonical inside CodeRaven, works on Windows)."""
    return path.replace("\\", "/") if os.sep == "\\" else path
