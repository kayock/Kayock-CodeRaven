"""Repository indexing: file walk, hashing, language detection, symbol and
dependency extraction (AST for Python, Tree-sitter for supported grammars),
duplicate-code detection, and architecture mapping.

Indexing is read-only and incremental: symbol/dependency extraction results are
cached by content hash, so unchanged files are not re-parsed between snapshots.
"""
from __future__ import annotations

import ast
import hashlib
import json
import logging
import re
from collections import defaultdict
from pathlib import Path

from coderaven.core.cache import ResultCache
from coderaven.core.security import (
    SecurityError,
    contained_path,
    glob_excluded,
    is_probably_binary,
    is_symlink_escape,
)
from coderaven.repo.languages import (
    get_tree_sitter_parser,
    grammar_available,
    is_binary_path,
    language_for_content,
)

log = logging.getLogger("coderaven.repo.index")

SYM_TYPE_NODES = {
    "function_definition", "function_declaration", "method_definition",
    "method_declaration", "function_item", "function_signature",
    "class_definition", "class_declaration", "class_specifier", "impl_item",
    "struct_item", "interface_declaration", "constructor_declaration",
}

IMPORT_NODES = {
    "import_statement", "import_from_statement", "import_specifier",
    "import_declaration", "import_list", "package_declaration",
    "use_declaration", "include_statement", "require",
}

_CHUNK = 65536


class Indexer:
    def __init__(self, exclusions: list[str], max_file_size: int, max_files: int,
                 cache_dir: str):
        self.exclusions = list(exclusions)
        self.max_file_size = max_file_size
        self.max_files = max_files
        self.cache = ResultCache(cache_dir)

    # ------------------------------------------------------------------ walk
    def walk(self, root: Path) -> list[dict]:
        """Collect files for indexing. Returns records with path/hash/lang/flags."""
        records: list[dict] = []
        count = 0
        for dirpath, _dirnames, filenames in self._pruned_walk(root):
            for fname in filenames:
                count += 1
                if count > self.max_files:
                    log.warning("file limit (%s) reached; remaining files excluded", self.max_files)
                    return records
                full = dirpath / fname
                rel = full.relative_to(root)
                try:
                    if is_symlink_escape(root, full):
                        records.append(self._rec(rel, 0, None, excluded=True, status="unsafe_symlink"))
                        continue
                    if is_binary_path(full):
                        records.append(self._rec(rel, full.stat().st_size if full.exists() else 0,
                                                 None, binary=True))
                        continue
                    size = full.stat().st_size
                    if size > self.max_file_size:
                        records.append(self._rec(rel, size, None, excluded=True, status="too_large"))
                        continue
                    with open(full, "rb") as fh:
                        head = fh.read(_CHUNK)
                        if is_probably_binary(head):
                            records.append(self._rec(rel, size, None, binary=True))
                            continue
                        fh.seek(0)
                        digest = hashlib.sha256()
                        while chunk := fh.read(_CHUNK):
                            digest.update(chunk)
                    lang, grammar = language_for_content(rel, head)
                    rec = self._rec(rel, size, lang)
                    rec["content_hash"] = digest.hexdigest()
                    rec["grammar"] = grammar
                    records.append(rec)
                except (OSError, PermissionError) as exc:
                    records.append(self._rec(rel, 0, None, excluded=True, status=f"unreadable:{type(exc).__name__}"))
        return records

    @staticmethod
    def _rec(rel: Path, size: int, lang: str | None, *, excluded: bool = False,
             binary: bool = False, status: str = "active") -> dict:
        return {"path": rel.as_posix(), "size": size, "language": lang,
                "excluded": excluded, "binary": binary, "status": status,
                "content_hash": None, "grammar": None}

    def _pruned_walk(self, root: Path):
        for dirpath, dirnames, filenames in root.walk():
            rel = Path(dirpath).relative_to(root)
            if dirpath != root and glob_excluded(rel, self.exclusions):
                dirnames[:] = []
                continue
            # never descend into symlinked directories that escape the root
            keep = []
            for d in list(dirnames):
                candidate = Path(dirpath) / d
                if candidate.is_symlink():
                    dirnames.remove(d)
                    if not is_symlink_escape(root, candidate):
                        keep.append(d)
                else:
                    keep.append(d)
            dirnames[:] = keep
            dirnames.sort()
            yield Path(dirpath), dirnames, sorted(filenames)

    # --------------------------------------------------------------- symbols
    def extract_symbols(self, rel_path: str, grammar: str | None, source: str) -> list[dict]:
        """Extract functions/classes/methods. Python uses ast; others use
        Tree-sitter when the grammar is installed. Results cached by content."""
        fp = ResultCache.fingerprint(rel_path, grammar, source)
        cached = self.cache.get("symbols", fp)
        if cached is not None:
            return cached
        symbols: list[dict] = []
        if (grammar or "") == "python":
            symbols = self._python_symbols(rel_path, source)
        elif grammar_available(grammar):
            symbols = self._tree_sitter_symbols(rel_path, source, grammar)  # type: ignore[arg-type]
        self.cache.put("symbols", fp, symbols)
        return symbols

    @staticmethod
    def _python_symbols(rel_path: str, source: str) -> list[dict]:
        symbols: list[dict] = []
        try:
            tree = ast.parse(source)
        except SyntaxError as exc:
            return [{"kind": "syntax_error", "name": f"line {exc.lineno}", "line_start": exc.lineno or 0,
                     "line_end": exc.lineno or 0, "signature": None, "file_path": rel_path}]
        class Visitor(ast.NodeVisitor):
            def __init__(self):
                self.stack: list[str] = []
            def _visit_func(self, node):
                name = ".".join([*self.stack, node.name])
                symbols.append({
                    "kind": "method" if (self.stack and not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))) or self.stack else "function",
                    "name": name,
                    "line_start": node.lineno,
                    "line_end": getattr(node, "end_lineno", node.lineno) or node.lineno,
                    "signature": f"def {node.name}({', '.join(a.arg for a in node.args.args)})",
                    "file_path": rel_path,
                })
                self.stack.append(node.name)
                self.generic_visit(node)
                self.stack.pop()
            def _visit_class(self, node):
                name = ".".join([*self.stack, node.name])
                symbols.append({
                    "kind": "class", "name": name,
                    "line_start": node.lineno,
                    "line_end": getattr(node, "end_lineno", node.lineno) or node.lineno,
                    "signature": None, "file_path": rel_path,
                })
                self.stack.append(node.name)
                self.generic_visit(node)
                self.stack.pop()
            visit_FunctionDef = _visit_func
            visit_AsyncFunctionDef = _visit_func
            visit_ClassDef = _visit_class
        Visitor().visit(tree)
        for s in symbols:
            if s.get("kind") == "function" and "." in s["name"]:
                s["kind"] = "method"
        return symbols

    @staticmethod
    def _tree_sitter_symbols(rel_path: str, source: str, grammar: str) -> list[dict]:
        out: list[dict] = []
        try:
            parser = get_tree_sitter_parser(grammar)
            tree = parser.parse(source.encode("utf-8", "replace"))
        except Exception:
            return out
        src_bytes = source.encode("utf-8", "replace")

        def name_of(node) -> str | None:
            child = node.child_by_field_name("name")
            if child is None:
                return None
            return src_bytes[child.start_byte:child.end_byte].decode("utf-8", "replace")

        stack: list[str] = []

        def visit(node):
            ntype = node.type
            if ntype in SYM_TYPE_NODES:
                nm = name_of(node)
                if nm:
                    kind = "class" if "class" in ntype or ntype in ("impl_item", "interface_declaration") else \
                           "method" if stack else "function"
                    qualified = ".".join([*stack, nm])
                    out.append({
                        "kind": kind, "name": qualified,
                        "line_start": node.start_point[0] + 1,
                        "line_end": node.end_point[0] + 1,
                        "signature": None, "file_path": rel_path,
                    })
                    stack.append(nm)
                    for ch in node.children:
                        visit(ch)
                    stack.pop()
                    return
            for ch in node.children:
                visit(ch)

        visit(tree.root_node)
        return out

    # ----------------------------------------------------------- dependencies
    def extract_dependencies(self, rel_path: str, grammar: str | None, source: str) -> list[dict]:
        """Internal (file→file) and external imports."""
        fp = ResultCache.fingerprint("deps", rel_path, grammar, source)
        cached = self.cache.get("deps", fp)
        if cached is not None:
            for d in cached:
                if isinstance(d, dict):
                    d.setdefault("file_path", rel_path)
            return cached
        deps: list[dict] = []
        if (grammar or "") == "python":
            deps = self._python_deps(rel_path, source)
        elif grammar in ("javascript", "typescript", "tsx", "typescriptreact"):
            deps = self._js_deps(rel_path, source)
        elif grammar == "go":
            deps = self._go_deps(rel_path, source)
        else:
            deps = self._generic_imports(rel_path, source)
        for d in deps:
            d.setdefault("file_path", rel_path)
        self.cache.put("deps", fp, deps)
        return deps

    @staticmethod
    def _python_deps(rel_path: str, source: str) -> list[dict]:
        deps: list[dict] = []
        try:
            tree = ast.parse(source)
        except SyntaxError:
            return deps
        modules: list[tuple[str, bool]] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    modules.append((alias.name, False))
            elif isinstance(node, ast.ImportFrom):
                modules.append((node.module or ".", node.level > 0))
        for module, relative in modules:
            deps.append({"file_path": rel_path, "module": module,
                         "kind": "import", "relative": relative, "external": not relative})
        return deps

    @staticmethod
    def _js_deps(rel_path: str, source: str) -> list[dict]:
        pattern = re.compile(
            r"""(?:import[^'"]*?from\s*|require\(\s*|import\(\s*)['"]([^'"]+)['"]""")
        deps = []
        for match in pattern.finditer(source[:500_000]):
            spec = match.group(1)
            deps.append({"file_path": rel_path, "module": spec,
                         "kind": "import", "relative": spec.startswith("."),
                         "external": not spec.startswith(".")})
        return deps

    @staticmethod
    def _go_deps(rel_path: str, source: str) -> list[dict]:
        deps = []
        block = re.search(r"import\s*\((.*?)\)", source[:200_000], re.DOTALL)
        if block:
            for line in block.group(1).splitlines():
                line = line.strip()
                if not line or line.startswith("//"):
                    continue
                module = line.split()[-1].strip('"')
                if module:
                    deps.append({"file_path": rel_path, "module": module,
                                 "kind": "import",
                                 "relative": False, "external": True})
        return deps

    @staticmethod
    def _generic_imports(rel_path: str, source: str) -> list[dict]:
        deps = []
        for match in re.finditer(r"^\s*(?:import|use|require|using)\s+([\w.:\/\-]+)",
                                 source[:200_000], re.MULTILINE):
            module = match.group(1).rstrip(";")
            if module:
                deps.append({"file_path": rel_path, "module": module,
                             "kind": "import", "relative": False, "external": True})
        return deps

    @staticmethod
    def resolve_internal(module: str, from_file: str, all_paths: set[str]) -> str | None:
        """Map a module string onto an indexed file path (best effort)."""
        if module.startswith("."):
            base = from_file.rsplit("/", 1)[0]
            parts = base.split("/")
            module_l = module
            while module_l.startswith("."):
                if module_l.startswith("./"):
                    module_l = module_l[2:]
                elif module_l.startswith("../"):
                    parts = parts[:-1] if parts else []
                    module_l = module_l[3:]
                else:
                    break
            candidates = ["/".join(parts + ([module_l] if module_l else []))]
        else:
            module_parts = module.split(".")
            candidates = []
            for i in range(len(module_parts), 0, -1):
                candidates.append("/".join(module_parts[:i]))
        for cand in candidates:
            for suffix in (".py", ".ts", ".tsx", ".js", "/__init__.py", "/index.ts", "/index.js", ".go", ".java"):
                if cand + suffix in all_paths:
                    return cand + suffix
            if cand in all_paths:
                return cand
        return None

    # ------------------------------------------------------------ duplicates
    @staticmethod
    def find_duplicates(files_with_source: list[tuple[str, str]], min_lines: int = 8) -> list[dict]:
        """Near-duplicate block detection via exact normalized block hashing.
        Pairs are reported when at least 3 identical >=min_lines blocks are shared."""
        shingles: dict[str, list[str]] = {}
        for path, source in files_with_source:
            lines = [ln.strip() for ln in source.splitlines()]
            lines = [ln for ln in lines if ln and not ln.startswith(("#", "//", "*", "/*"))]
            blocks = ["\n".join(lines[i:i + min_lines]) for i in range(max(0, len(lines) - min_lines + 1))]
            shingles[path] = [b for b in blocks if len(b.split()) >= 12][:200]
        pairs: dict[tuple[str, str], int] = defaultdict(int)
        seen_sig: dict[str, str] = {}
        for path, blocks in shingles.items():
            for block in blocks:
                sig = hashlib.blake2b(" ".join(block.split()).encode(), digest_size=16).hexdigest()  # non-crypto fingerprint
                first = seen_sig.get(sig)
                if first and first != path:
                    pair = tuple(sorted((first, path)))
                    pairs[pair] += 1
                elif first is None:
                    seen_sig[sig] = path
        results = []
        for (a, b), count in pairs.items():
            if count >= 3:
                results.append({"files": [a, b], "shared_blocks": count,
                                "block_lines": min_lines})
        return results

    # ---------------------------------------------------------- architecture
    @staticmethod
    def architecture_map(all_paths: list[str], deps: list[dict]) -> dict:
        """Coarse component map: top-level dirs, file counts, internal edges."""
        components: dict[str, dict] = defaultdict(lambda: {"files": 0, "languages": set(), "edge_out": 0, "edge_in": 0})
        path_set = set(all_paths)
        for p in all_paths:
            top = p.split("/", 1)[0] if "/" in p else "(root)"
            components[top]["files"] += 1
        edge_list = []
        for d in deps:
            target = Indexer.resolve_internal(d.get("module", ""), d["file_path"], path_set)
            if target and target != d["file_path"]:
                src_top = d["file_path"].split("/", 1)[0] if "/" in d["file_path"] else "(root)"
                dst_top = target.split("/", 1)[0] if "/" in target else "(root)"
                components[src_top]["edge_out"] += 1
                components[dst_top]["edge_in"] += 1
                edge_list.append({"from": d["file_path"], "to": target})
        for comp in components.values():
            comp["languages"] = sorted(comp["languages"])
        return {"components": dict(components), "edges": edge_list}


def snapshot_manifest_hash(entries: list[dict]) -> str:
    """Content manifest: deterministic hash over sorted file records."""
    canonical = json.dumps(
        sorted((e["path"], e.get("content_hash") or "", e.get("size", 0),
                e.get("language") or "", e.get("excluded", False)) for e in entries),
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode()).hexdigest()


def detect_dependency_manifests(all_paths: list[str]) -> list[str]:
    """Find dependency manifests present in the repo (for the Dependency Reviewer)."""
    known = {
        "requirements.txt", "requirements-dev.txt", "pyproject.toml", "setup.py",
        "Pipfile", "poetry.lock", "package.json", "package-lock.json", "yarn.lock",
        "pnpm-lock.yaml", "go.mod", "Cargo.toml", "Cargo.lock", "pom.xml",
        "build.gradle", "Gemfile", "composer.json", "pubspec.yaml", "composer.lock",
    }
    return [p for p in all_paths if p.rsplit("/", 1)[-1] in known]


def safe_read(root: Path, rel_path: str, max_bytes: int | None = None) -> str:
    """Read a file from the snapshot root with containment validation."""
    full = contained_path(root, rel_path)
    if not full.is_file():
        raise FileNotFoundError(rel_path)
    data = full.read_bytes()
    if max_bytes:
        data = data[:max_bytes]
    return data.decode("utf-8", "replace")


__all__ = [
    "Indexer",
    "SecurityError",
    "detect_dependency_manifests",
    "safe_read",
    "snapshot_manifest_hash",
]
