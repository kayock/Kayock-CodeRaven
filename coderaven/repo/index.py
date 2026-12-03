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

# IR-055 (1.1.17): cached repository intelligence (symbols, dependencies,
# call edges) is produced by the PARSER/grammar stack. Bump this version on
# any parser or grammar upgrade — 1.1.16 keyed caches only on source
# content, so upgraded parsing rules kept serving intelligence extracted
# by the OLD grammar.
PARSER_VERSION = "1.1.18-namespace-imports"
from coderaven.core.security import (
    SecurityError,
    contained_path,
    glob_excluded,
    is_probably_binary,
    is_symlink_escape,
)
from coderaven.repo.languages import (
    detect_language,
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
                        # 1.1.11 audit: binary entries contributed an empty
                        # hash, so two DIFFERENT binaries of equal size shared
                        # one manifest hash — snapshot reuse then served stale
                        # content. Binaries within the size cap are hashed.
                        # CR-181: a binary ABOVE the size cap used to be
                        # registered + materialized with content_hash=NULL —
                        # an unverifiable entry (a same-size byte swap passed
                        # validation; reproduced). Oversized binaries are now
                        # EXCLUDED disclosures (never materialized), exactly
                        # like oversized text. Hashing is bounded-memory
                        # streaming (1 MiB chunks) and a hash failure never
                        # produces a registered-but-unverifiable entry.
                        bsize = full.stat().st_size if full.exists() else 0
                        if bsize > self.max_file_size:
                            records.append(self._rec(rel, bsize, None,
                                                     binary=True, excluded=True,
                                                     status="too_large"))
                            continue
                        bhash = None
                        try:
                            bh = hashlib.sha256()
                            with open(full, "rb") as bf:
                                for chunk in iter(lambda: bf.read(1 << 20), b""):
                                    bh.update(chunk)
                            bhash = bh.hexdigest()
                        except OSError:
                            # interrupted/unreadable hashing: the content
                            # identity is UNKNOWN — exclude with disclosure
                            # instead of registering an unverifiable file
                            records.append(self._rec(rel, bsize, None,
                                                     binary=True, excluded=True,
                                                     status="unhashable"))
                            continue
                        # CR-172: the binary content hash MUST go into
                        # content_hash (verified by the integrity checker);
                        # the old positional call stored it in `language`
                        # and left content_hash NULL — a modified binary
                        # then PASSED integrity validation
                        records.append(self._rec(rel, bsize, None, binary=True,
                                                 content_hash=bhash))
                        continue
                    size = full.stat().st_size
                    if size > self.max_file_size:
                        records.append(self._rec(rel, size, None, excluded=True, status="too_large"))
                        continue
                    with open(full, "rb") as fh:
                        head = fh.read(_CHUNK)
                        if is_probably_binary(head):
                            # 1.1.11 audit: hash the binary (see is_binary_path
                            # branch) so manifest identity binds binary content
                            bh2 = hashlib.sha256()
                            try:
                                fh.seek(0)
                                for chunk in iter(lambda: fh.read(1 << 20), b""):
                                    bh2.update(chunk)
                                b2hash = bh2.hexdigest()
                            except OSError:
                                b2hash = None
                            # CR-172: explicit content_hash keyword (see above)
                            records.append(self._rec(rel, size, None, binary=True,
                                                     content_hash=b2hash))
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
             binary: bool = False, status: str = "active",
             content_hash: str | None = None) -> dict:
        """CR-172: the content hash is an explicit keyword-only argument —
        every positional `_rec(path, size, X)` call passes X as the LANGUAGE;
        the old binary call sites relied on positional order and silently
        stored the hash in the language column."""
        return {"path": rel.as_posix(), "size": size, "language": lang,
                "excluded": excluded, "binary": binary, "status": status,
                "content_hash": content_hash, "grammar": None}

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
        fp = ResultCache.fingerprint(PARSER_VERSION, rel_path, grammar, source)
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
                self.scope_kinds: list[str] = []
            def _visit_func(self, node):
                name = ".".join([*self.stack, node.name])
                symbols.append({
                    # Lexical ownership matters: a function is a method only
                    # when its immediate containing scope is a class.  A
                    # closure nested inside a method remains a function.
                    "kind": ("method" if self.scope_kinds
                             and self.scope_kinds[-1] == "class"
                             else "function"),
                    "name": name,
                    "line_start": node.lineno,
                    "line_end": getattr(node, "end_lineno", node.lineno) or node.lineno,
                    "signature": f"def {node.name}({', '.join(a.arg for a in node.args.args)})",
                    "file_path": rel_path,
                })
                self.stack.append(node.name)
                self.scope_kinds.append("function")
                self.generic_visit(node)
                self.scope_kinds.pop()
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
                self.scope_kinds.append("class")
                self.generic_visit(node)
                self.scope_kinds.pop()
                self.stack.pop()
            visit_FunctionDef = _visit_func
            visit_AsyncFunctionDef = _visit_func
            visit_ClassDef = _visit_class
        Visitor().visit(tree)
        return symbols

    @staticmethod
    def _tree_sitter_symbols(rel_path: str, source: str, grammar: str) -> list[dict]:
        out: list[dict] = []
        try:
            parser = get_tree_sitter_parser(grammar)
            src_bytes = source.replace("\r\n", "\n").replace("\r", "\n").encode("utf-8", "replace")
            tree = parser.parse(src_bytes)
        except Exception:
            return out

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
        # IR-055: PARSER_VERSION participates in the fingerprint so a
        # parser/grammar upgrade invalidates cached intelligence
        fp = ResultCache.fingerprint("deps", PARSER_VERSION, rel_path,
                                     grammar, source)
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
        modules: list[tuple[str, bool, int, list[str]]] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    modules.append((alias.name, False, 0, []))
            elif isinstance(node, ast.ImportFrom):
                modules.append((node.module or "", node.level > 0,
                                node.level or 0,
                                [alias.name for alias in node.names if alias.name != "*"]))
        for module, relative, level, names in modules:
            # IR-039 (1.1.17): ast.ImportFrom gives module='sibling' with
            # level=2 — the DOTS were dropped, so the resolver treated a
            # relative import as absolute and resolution failed. The dot
            # prefix is reconstructed so resolve_internal's dot-walking
            # applies.
            mod = ("." * level) + (module or "")
            deps.append({"file_path": rel_path, "module": mod,
                         "kind": "import", "relative": relative, "external": not relative,
                         "imported_names": names})
        return deps

    @staticmethod
    def _js_deps(rel_path: str, source: str) -> list[dict]:
        pattern = re.compile(
            r"""(?:\bimport\s+(?:(?!\bimport\b)[^;'"])*?\bfrom\s*|"""
            r"""\b(?:require|import)\s*\(\s*)['"]([^'"]+)['"]""")
        # IR-040 (1.1.17): bare side-effect imports (import "./polyfill";)
        # carry no `from` clause and were silently omitted
        side_effect = re.compile(
            r"""(?:^|;)[^\S\r\n]*import\s*['"]([^'"]+)['"]""",
            re.MULTILINE)
        seen: set[str] = set()
        deps = []
        for match in pattern.finditer(source):
            spec = match.group(1)
            seen.add(spec)
            deps.append({"file_path": rel_path, "module": spec,
                         "kind": "import", "relative": spec.startswith("."),
                         "external": not spec.startswith(".")})
        for match in side_effect.finditer(source):
            spec = match.group(1)
            if spec in seen:
                continue
            deps.append({"file_path": rel_path, "module": spec,
                         "kind": "import", "relative": spec.startswith("."),
                         "external": not spec.startswith(".")})
        return deps

    @staticmethod
    def _go_deps(rel_path: str, source: str) -> list[dict]:
        quoted_spec = r'(?:(?:[A-Za-z_]\w*|\.)[ \t]+)?(?:"([^"\n]+)"|`([^`\n]+)`)'
        single = re.compile(r"^[ \t]*import[ \t]+" + quoted_spec)
        group_start = re.compile(r"[ \t]*import[ \t]*\([ \t]*")
        block_spec = re.compile(r"[ \t]*" + quoted_spec)
        singles: list[str] = []
        grouped: list[str] = []
        in_group = False
        for line in re.finditer(r"[^\n]+", source):
            if opening := group_start.match(source, line.start(), line.end()):
                in_group = True
                spec_start = opening.end()
            elif in_group:
                spec_start = line.start()
            else:
                if match := single.match(line.group()):
                    singles.append(match.group(1) or match.group(2))
                continue
            match = block_spec.match(source, spec_start, line.end())
            if match:
                grouped.append(match.group(1) or match.group(2))
            remainder = (match.end() if match else spec_start)
            if source[remainder:line.end()].lstrip().startswith(")"):
                in_group = False
        grouped_set = set(grouped)
        modules = [mod for mod in singles if mod not in grouped_set] + grouped
        return [{"file_path": rel_path, "module": module, "kind": "import",
                 "relative": False, "external": True} for module in modules]

    @staticmethod
    def _generic_imports(rel_path: str, source: str) -> list[dict]:
        deps = []
        for match in re.finditer(r"^[^\S\r\n]*(?:import|use|require|using)[^\S\r\n]+([\w.:\/\-]+)",
                                 source, re.MULTILINE):
            module = match.group(1).rstrip(";")
            if module:
                deps.append({"file_path": rel_path, "module": module,
                             "kind": "import", "relative": False, "external": True})
        return deps

    @staticmethod
    def dependency_targets(dependency: dict, all_paths: set[str]) -> set[str]:
        module = dependency.get("module", "")
        source = dependency["file_path"]
        base = Indexer.resolve_internal(module, source, all_paths)
        targets = {base} if base else set()
        if base and not base.endswith("/__init__.py"):
            return targets
        prefix = module if module.endswith(".") else module + "."
        for name in dependency.get("imported_names", ()):
            target = Indexer.resolve_internal(prefix + name, source, all_paths, exact=True)
            if target:
                targets.add(target)
        return targets

    @staticmethod
    def resolve_internal(module: str, from_file: str, all_paths: set[str], *, exact: bool = False) -> str | None:
        """Map a module string onto an indexed file path (best effort)."""
        if module.startswith("."):
            parts = from_file.split("/")[:-1]
            if Path(from_file).suffix.lower() in {".py", ".pyw"} and "/" not in module:
                levels = len(module) - len(module.lstrip("."))
                if levels - 1 > len(parts):
                    return None
                parts = parts[:len(parts) - levels + 1]
                relative_module = module[levels:].replace(".", "/")
            else:
                relative_module = module
                while relative_module.startswith("../"):
                    if not parts:
                        return None
                    parts.pop()
                    relative_module = relative_module[3:]
                relative_module = relative_module.removeprefix("./")
            candidates = ["/".join([*parts, relative_module]).rstrip("/")]
        else:
            module_parts = module.split(".")
            candidates = []
            for i in range(len(module_parts), len(module_parts) - 1 if exact else 0, -1):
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
        # IR-038/IR-043 (1.1.17): signatures map to ALL matching files so
        # every pair relationship is counted (the first-path-only map
        # missed B<->C when A, B and C share a block), and windows are
        # scanned lazily with a cheap word-count gate instead of
        # materializing and re-splitting every joined block.
        pairs: dict[tuple[str, str], int] = defaultdict(int)
        seen_sig: dict[str, list[str]] = defaultdict(list)
        for path, source in files_with_source:
            lines = [ln.strip() for ln in source.splitlines()]
            lines = [ln for ln in lines if ln and not ln.startswith(("#", "//", "*", "/*"))]
            kept = 0
            for i in range(max(0, len(lines) - min_lines + 1)):
                if kept >= 200:
                    break
                window = lines[i:i + min_lines]
                words = sum(len(ln.split()) for ln in window)
                if words < 12:
                    continue
                kept += 1
                sig = hashlib.blake2b(" ".join(window).encode(), digest_size=16).hexdigest()  # non-crypto fingerprint
                for other in seen_sig[sig]:
                    if other != path:
                        pairs[tuple(sorted((other, path)))] += 1
                seen_sig[sig].append(path)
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
            language, _grammar = detect_language(Path(p))
            if language:
                components[top]["languages"].add(language)
        edge_list = []
        for d in deps:
            for target in sorted(Indexer.dependency_targets(d, path_set) - {d["file_path"]}):
                src_top = d["file_path"].split("/", 1)[0] if "/" in d["file_path"] else "(root)"
                dst_top = target.split("/", 1)[0] if "/" in target else "(root)"
                components[src_top]["edge_out"] += 1
                components[dst_top]["edge_in"] += 1
                edge_list.append({"from": d["file_path"], "to": target})
        for comp in components.values():
            comp["languages"] = sorted(comp["languages"])
        return {"components": dict(components), "edges": edge_list}


def canonical_manifest_rows(rows) -> list[dict]:
    """CR-180: canonicalize stored `files` rows into the exact record shape
    snapshot_manifest_hash was computed over at creation (path, content_hash
    or '', size, language or '', excluded as bool). Used to RECOMPUTE the
    manifest identity from the live index and compare it with the ORIGINAL
    stored manifest hash — index tampering that keeps filesystem and index
    consistent can no longer pass validation.

    CR-194: BINARY rows carry their digest in content_hash (modern indexer)
    or, as the 1.1.12 historical indexer wrote it, in `language` with
    content_hash NULL. Both shapes describe the SAME evidence, so the
    canonical record maps the digest into content_hash whichever column
    carries it and pins language='' for binary rows — a genuine historical
    record keeps its manifest identity while a change to the digest (in
    either column) is still refused. The separate size check (CR-172)
    continues to guard historical content."""
    out: list[dict] = []
    for r in rows:
        is_bin = bool(r["binary"]) if "binary" in r.keys() else False
        ch = r["content_hash"] or ""
        if is_bin:
            if not ch:
                ch = r["language"] or ""
            lang = ""
        else:
            lang = r["language"] or ""
        out.append(dict(path=r["path"], content_hash=ch,
                        size=r["size"] if r["size"] is not None else 0,
                        language=lang,
                        excluded=bool(r["excluded"])))
    return out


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
    if max_bytes is not None and max_bytes < 0:
        raise ValueError("max_bytes must be non-negative")
    with full.open("rb") as stream:
        data = stream.read() if max_bytes is None else stream.read(max_bytes)
    return data.decode("utf-8", "replace")


__all__ = [
    "Indexer",
    "SecurityError",
    "canonical_manifest_rows",
    "detect_dependency_manifests",
    "safe_read",
    "snapshot_manifest_hash",
]
