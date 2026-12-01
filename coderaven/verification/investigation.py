"""Focused verification investigation (1.1.0 Phase 5.1).

Builds a compact, focused evidence pack for one candidate finding instead of
repeatedly supplying entire repository batches. Sections (bounded, ordered by
relevance):

- exact affected source (cited range with context, with the enclosing
  function identified from the symbols index)
- function definitions in the affected file (signatures only)
- callers and importers (from the deterministic dependency graph —
  labeled by edge certainty; inferred edges are never presented as exact)
- guards near the site (from the deterministic guard search)
- relevant tests (module-matched)
- configuration / dependency manifests touching the affected module

Every section records exactly which source ranges were delivered, and the
pack records total delivered characters — retrieval is NOT represented as
completed inspection.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field

from coderaven.audit.findings import excerpt

log = logging.getLogger("coderaven.verification.investigation")

PACK_VERSION = "investigation-pack-v1"


@dataclass
class InvestigationPack:
    finding_uid: str
    sections: list[dict] = field(default_factory=list)
    delivered_chars: int = 0

    def add(self, title: str, content: str, *, path: str | None = None,
            lines: tuple[int, int] | None = None, complete: bool = True) -> None:
        if not content or not content.strip():
            return
        self.sections.append({"title": title, "path": path,
                              "lines": list(lines) if lines else None,
                              "complete": complete, "content": content})
        self.delivered_chars += len(content)

    def render(self, max_chars: int = 24000) -> str:
        """Render the pack for a verifier prompt, truncated honestly: a cut
        section is marked partial, never presented as complete."""
        parts = []
        budget = max_chars
        for s in self.sections:
            content = s["content"]
            marker = ""
            if len(content) > budget:
                content = content[:max(0, budget)]
                marker = " [TRUNCATED — not the complete section]"
                s["complete"] = False
            if not s.get("complete"):
                marker = marker or " [PARTIAL — bounded delivery]"
            header = f"### {s['title']}"
            if s.get("path"):
                rng = f" lines {s['lines'][0]}-{s['lines'][1]}" if s.get("lines") else ""
                header += f" ({s['path']}{rng})"
            parts.append(header + marker + "\n" + content)
            budget -= len(content)
            if budget <= 0:
                break
        return "\n\n".join(parts)

    def manifest(self) -> dict:
        return {"version": PACK_VERSION,
                "finding_uid": self.finding_uid,
                "delivered_chars": self.delivered_chars,
                "sections": [{"title": s["title"], "path": s["path"],
                              "lines": s["lines"], "complete": s["complete"]}
                             for s in self.sections]}


def build_investigation_pack(snapshot_service, db, snapshot_id: int,
                             finding: dict, *, max_bytes_per_file: int = 6000,
                             max_callers: int = 5, max_tests: int = 3) -> InvestigationPack:
    """Assemble the focused pack for one finding (Phase 5.1)."""
    pack = InvestigationPack(finding_uid=finding.get("uid") or "?")
    file_path = (finding.get("file_path") or "").replace("\\", "/")
    try:
        source = snapshot_service.file_content(snapshot_id, file_path)
    except (FileNotFoundError, OSError, ValueError):
        return pack
    lines = source.splitlines()
    ls = int(finding.get("line_start") or 1)
    le = int(finding.get("line_end") or ls)
    # 1. exact affected source with context
    pack.add("Affected source (cited range ± 10 lines)",
             excerpt(source, ls, le, context=10, max_chars=6000),
             path=file_path, lines=(max(1, ls - 10), min(len(lines), le + 10)),
             complete=(le - ls + 21) >= (le - ls + 1) and True)
    # 2. enclosing function + sibling definitions (signatures)
    enclosing = None
    try:
        row = db.query_one(
            "SELECT name, qualified_name, kind, line_start, line_end FROM symbols "
            "WHERE snapshot_id = ? AND file_path = ? AND kind IN "
            "('function', 'method', 'class') AND line_start IS NOT NULL "
            "AND line_start <= ? ORDER BY line_start DESC LIMIT 1",
            (snapshot_id, file_path, ls))
        enclosing = dict(row) if row else None
    except Exception:
        enclosing = None
    if enclosing and enclosing.get("line_start") and enclosing.get("line_end"):
        lo, hi = int(enclosing["line_start"]), int(enclosing["line_end"])
        hi = min(hi, lo + 160)
        pack.add(f"Enclosing {enclosing['kind']} {enclosing.get('qualified_name') or enclosing['name']} "
                 f"(full body)" + (" [TRUNCATED]" if hi < int(enclosing["line_end"]) else ""),
                 "\n".join(lines[lo - 1:hi]),
                 path=file_path, lines=(lo, hi),
                 complete=hi >= int(enclosing["line_end"]))
    try:
        sigs = db.query(
            "SELECT kind, name, line_start, signature FROM symbols WHERE snapshot_id = ? "
            "AND file_path = ? AND kind IN ('function', 'method', 'class') "
            "ORDER BY line_start LIMIT 40", (snapshot_id, file_path))
        sig_lines = [f"{r['kind']} {r['name']} (line {r['line_start']})"
                     for r in sigs]
        pack.add("Definitions in the affected file (signatures)",
                 "\n".join(sig_lines), path=file_path)
    except Exception:
        pass
    # 3. callers / importers from the dependency graph (certainty-labeled)
    try:
        importer_rows = db.query(
            "SELECT file_path, kind FROM file_deps WHERE snapshot_id = ? AND "
            "depends_on_path = ? LIMIT ?", (snapshot_id, file_path, max_callers))
        caller_parts = []
        for r in importer_rows:
            edge = "exact" if r["kind"] == "import" else "inferred"
            caller_parts.append(f"- {r['file_path']} imports this module ({edge} edge)")
        if caller_parts:
            pack.add("Importers / potential callers (dependency graph)",
                     "\n".join(caller_parts))
        else:
            pack.add("Importers / potential callers (dependency graph)",
                     "(no intra-repository importers found — cross-file callers "
                     "cannot be ruled out by this evidence alone)")
    except Exception:
        pass
    # 4. imports of the affected file (dependencies in play)
    try:
        dep_rows = db.query(
            "SELECT depends_on_path, external, kind FROM file_deps WHERE snapshot_id = ? "
            "AND file_path = ? LIMIT 15", (snapshot_id, file_path))
        if dep_rows:
            pack.add("Module dependencies (imports)",
                     "\n".join(f"- {r['depends_on_path']}"
                               f"{' (external)' if r['external'] else ''}"
                               for r in dep_rows))
    except Exception:
        pass
    # 5. guards near the site (deterministic search results re-used)
    from coderaven.agents.verifier import GUARD_PATTERNS  # lazy: avoids import cycle

    window = "\n".join(lines[max(0, ls - 21):ls + 20])
    guard_hits = [label for pattern, label in GUARD_PATTERNS if pattern.search(window)]
    if guard_hits:
        pack.add("Guard constructs near the cited site (deterministic scan)",
                 "\n".join(f"- {g}" for g in guard_hits))
    # 6. relevant tests
    try:
        module_stem = file_path.rsplit("/", 1)[-1].rsplit(".", 1)[0]
        test_rows = db.query(
            "SELECT path FROM files WHERE snapshot_id = ? AND (path LIKE '%test%' "
            "OR path LIKE '%tests/%') ORDER BY CASE WHEN path LIKE ? THEN 0 ELSE 1 END, path",
            (snapshot_id, f"%{module_stem}%"))
        for tp in [r["path"] for r in test_rows[:max_tests]]:
            try:
                content = snapshot_service.file_content(snapshot_id, tp,
                                                        max_bytes=max_bytes_per_file)
                pack.add(f"Related test file {tp}", content, path=tp)
            except (FileNotFoundError, OSError):
                continue
    except Exception:
        pass
    # 7. dependency manifests (configuration context)
    try:
        from coderaven.repo.index import detect_dependency_manifests

        files = snapshot_service.files(snapshot_id)
        manifests = detect_dependency_manifests([f["path"] for f in files])[:3]
        for m in manifests:
            try:
                content = snapshot_service.file_content(snapshot_id, m,
                                                        max_bytes=2500)
                pack.add(f"Dependency manifest {m}", content, path=m)
            except (FileNotFoundError, OSError):
                continue
    except Exception:
        pass
    return pack
