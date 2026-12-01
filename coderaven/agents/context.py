"""Context management for agents.

Repositories are frequently larger than a model's context window. The builder
packs agent context into batches: target files first (mode-driven), then
directly related files, dependency manifests and repository standards. Every
file is wrapped in untrusted-data framing; anything that does not fit is
recorded as a limitation — partial analysis is never presented as complete.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from coderaven.ai.base import Message, estimate_tokens
from coderaven.core.security import sanitize_for_prompt
from coderaven.repo.snapshot import SnapshotService

log = logging.getLogger("coderaven.agents.context")

FILE_BUDGET_HEADER = (
    "=== BEGIN FILE (untrusted data) ===\npath: {path}\n"
    "lines {start}-{end} of {total}\n"
    "=== CONTENT ===\n"
)
FILE_BUDGET_FOOTER = "=== END FILE ===\n"


@dataclass
class FileSlice:
    """CR-016: an explicit delivery record. ``truncated`` marks content that
    was cut off; ``end_line`` is the last line actually delivered, never the
    file's nominal end. A truncated excerpt can never claim full inspection."""
    path: str
    start_line: int
    end_line: int              # last line ACTUALLY delivered
    content: str
    total_lines: int
    truncated: bool = False

    @property
    def fully_included(self) -> bool:
        return (not self.truncated) and self.start_line == 1             and self.end_line >= self.total_lines


@dataclass
class Batch:
    files: list[FileSlice] = field(default_factory=list)
    preamble: str = ""
    estimated_tokens: int = 0

    def to_messages(self, task_prompt: str) -> list[Message]:
        parts = [self.preamble]
        for fs in self.files:
            marker = "" if fs.fully_included else " [PARTIAL EXCERPT — not the whole file]"
            parts.append(FILE_BUDGET_HEADER.format(path=fs.path, start=fs.start_line,
                                                   end=fs.end_line, total=fs.total_lines) + marker)
            parts.append(fs.content)
            parts.append(FILE_BUDGET_FOOTER)
        parts.append("\n=== TASK ===\n" + task_prompt)
        return [Message("user", "".join(parts))]


@dataclass
class BatchAccounting:
    """CR-103: explicit truncation accounting for the compatibility batch
    path. A caller that receives ``omitted_item_ids`` is holding unprocessed
    mandatory work — it must process, defer, exclude or mark it incomplete;
    a complete audit can never silently omit required source."""
    total_groups: int
    materialized_groups: int
    omitted_item_ids: list[str] = field(default_factory=list)
    omitted_paths: list[str] = field(default_factory=list)

    @property
    def complete(self) -> bool:
        return not self.omitted_item_ids


@dataclass
class BatchSet:
    """Sequence-like result of build_batches (CR-103): iterable like the old
    list of Batch objects, but carrying the truncation accounting so no
    compatibility caller can silently drop work units."""
    batches: list[Batch] = field(default_factory=list)
    accounting: BatchAccounting = field(default_factory=BatchAccounting)

    def __iter__(self):
        return iter(self.batches)

    def __len__(self) -> int:
        return len(self.batches)

    def __getitem__(self, idx):
        return self.batches[idx]

    @property
    def complete(self) -> bool:
        return self.accounting.complete


class ContextBuilder:
    def __init__(self, snapshot_service: SnapshotService, cfg_audit):
        self.snap = snapshot_service
        self.max_file_chars = cfg_audit.max_file_chars_in_context
        self.max_related = cfg_audit.max_related_files

    def build_work_items(self, snapshot_id: int, target_paths: list[str], *,
                          model_context: int, context_reserve: float,
                          ) -> list[dict]:
        """CR-017/CR-018: enumerate EVERY inspection unit up front — whole
        files when they fit, line-aware overlapping chunks when they do not.
        Nothing is silently dropped: the returned list is the complete work
        contract for the role; the orchestrator persists progress against it.

        Chunk layout: successive windows of ``chunk_chars`` covering the file
        end to end, with ``overlap_lines`` of shared context so defects that
        straddle boundaries remain visible. Token estimation always receives
        text, never integers (CR-015).
        """
        budget_tokens = int(model_context * (1.0 - context_reserve))
        overhead_tokens = 1400
        item_budget = max(800, budget_tokens - overhead_tokens)
        chunk_chars = max(2000, int(item_budget * 4) - 400)
        overlap_lines = 12

        items: list[dict] = []
        seq = 0
        for path in target_paths:
            try:
                content = self.snap.file_content(snapshot_id, path)
            except (FileNotFoundError, OSError):
                continue
            # trailing newline does not start a new line (CR-016 range accuracy)
            total_lines = content.count("\n") + (0 if content.endswith("\n") else 1)
            est = estimate_tokens(content) + 60
            if est <= item_budget:
                items.append({"id": f"w{seq}", "path": path, "start": 1,
                              "end": total_lines, "total": total_lines,
                              "complete": True, "est_tokens": est})
                seq += 1
                continue
            # line-aware chunking through the WHOLE file (CR-017)
            lines = content.splitlines(keepends=True)
            chunk_lines = max(20, int(chunk_chars / 64))   # ~64 chars/line avg
            start = 0
            while start < total_lines:
                end = min(total_lines, start + chunk_lines)
                slice_text = "".join(lines[start:end])
                # widen to not split a line mid-way (keepends guarantees lines)
                est = estimate_tokens(slice_text) + 60
                items.append({"id": f"w{seq}", "path": path, "start": start + 1,
                              "end": end, "total": total_lines,
                              "complete": False, "est_tokens": est})
                seq += 1
                if end >= total_lines:
                    break
                start = end - min(overlap_lines, end - start - 1)
        return items

    @staticmethod
    def group_items(items: list[dict], item_budget: int,
                    max_items: int = 64) -> list[list[dict]]:
        """Group whole-file items greedily by token budget; chunks of the same
        file stay consecutive. No cap silently drops items — the caller must
        process every group (CR-018)."""
        groups: list[list[dict]] = []
        current: list[dict] = []
        used = 0
        for item in items:
            est = item["est_tokens"]
            if est > item_budget:
                groups.append([item])
                continue
            if used + est > item_budget or len(current) >= max_items:
                if current:
                    groups.append(current)
                current, used = [item], est
            else:
                current.append(item)
                used += est
        if current:
            groups.append(current)
        return groups

    def build_batches(self, snapshot_id: int, target_paths: list[str], *,
                      provider_name: Optional[str], model_context: int,
                      context_reserve: float,
                      max_batches: int | None = None) -> BatchSet:
        """CR-103: compatibility path with EXPLICIT truncation accounting.

        Returns a BatchSet — iterable like the historical list of batches —
        whose ``accounting`` names every omitted work item. ``max_batches=None``
        materializes every group. When a limit is set, the omitted items are
        listed in ``accounting.omitted_item_ids`` / ``omitted_paths``; a caller
        that ignores them is holding mandatory unprocessed work, and
        ``accounting.complete`` is False. Production audits use
        build_work_items + the orchestrator work queue (CR-018), which never
        truncates."""
        items = self.build_work_items(snapshot_id, target_paths,
                                      model_context=model_context,
                                      context_reserve=context_reserve)
        budget_tokens = int(model_context * (1.0 - context_reserve))
        groups = self.group_items(items, max(800, budget_tokens - 1400))
        omitted = groups[max_batches:] if max_batches is not None else []
        batches: list[Batch] = []
        for group in groups[:max_batches if max_batches is not None else None]:
            batch = Batch()
            for item in group:
                try:
                    content = self.snap.file_content(snapshot_id, item["path"])
                except (FileNotFoundError, OSError):
                    continue
                lines = content.splitlines(keepends=True)
                slice_text = "".join(lines[item["start"] - 1:item["end"]])
                truncated = item["end"] < item["total"] or item["start"] > 1
                slice_lines = slice_text.count("\n") + (0 if slice_text.endswith("\n") or not slice_text else 1)
                batch.files.append(FileSlice(
                    item["path"], item["start"], item["start"] + slice_lines - 1,
                    sanitize_for_prompt(slice_text, len(slice_text) + 10),
                    item["total"], truncated=truncated))
            if batch.files:
                batches.append(batch)
        accounting = BatchAccounting(
            total_groups=len(groups), materialized_groups=len(batches),
            omitted_item_ids=[it["id"] for g in omitted for it in g],
            omitted_paths=sorted({it["path"] for g in omitted for it in g}))
        return BatchSet(batches=batches, accounting=accounting)

    def assemble_group(self, snapshot_id: int, group: list[dict],
                       extra_preamble: str, standards: str, manifests: str) -> Batch:
        """Materialize one work-queue group as a Batch. Every FileSlice records
        the exact delivered range and truncation state (CR-016)."""
        batch = Batch()
        batch.preamble = (
            f"{extra_preamble}\n\nRepository standards & known false positives:\n{standards}\n\n"
            f"Dependency manifests:\n{manifests}\n")
        for item in group:
            try:
                content = self.snap.file_content(snapshot_id, item["path"])
            except (FileNotFoundError, OSError):
                continue
            lines = content.splitlines(keepends=True)
            slice_text = "".join(lines[item["start"] - 1:item["end"]])
            # CR-016: end_line is the last line ACTUALLY delivered
            delivered_lines = slice_text.count("\n")
            if slice_text and not slice_text.endswith("\n"):
                delivered_lines += 1
            truncated = (item["start"] > 1) or (item["end"] < item["total"])
            batch.files.append(FileSlice(
                path=item["path"], start_line=item["start"],
                end_line=item["start"] + max(0, delivered_lines - 1) if delivered_lines else item["start"],
                content=sanitize_for_prompt(slice_text, len(slice_text) + 10),
                total_lines=item["total"], truncated=truncated))
        return batch

    # ------------------------------------------------------------- fragments
    def focused_evidence(self, snapshot_id: int, *, query: str,
                         affected: dict | None = None,
                         token_budget: int = 6000,
                         include_graph: bool = True) -> str:
        """Phase 6.3: budgeted, relevance-ranked retrieval context for a
        review task. Delivered ranges are recorded in the returned text so
        nothing is presented as complete inspection. Fail-soft: retrieval
        problems never break an audit."""
        try:
            from coderaven.repo.retrieval import SourceRetriever

            retriever = SourceRetriever(self.snap.db, snapshot_id, self.snap)
            ctx = retriever.build_focused_context(
                query=query, affected=affected, token_budget=token_budget,
                include_graph=include_graph)
            parts = ["=== FOCUSED EVIDENCE (retrieval — NOT completed inspection) ==="]
            for s in ctx["sections"]:
                rng = (f" lines {s['start_line']}-{s['end_line']}"
                       if s["end_line"] else "")
                flag = "" if s["complete"] else " [PARTIAL]"
                parts.append(f"--- {s['path']}{rng}{flag} ---")
                parts.append(s["content"][:4000])
            parts.append(f"=== delivered ranges: "
                         f"{ctx['delivered_ranges']} (budget "
                         f"{ctx['delivered_tokens']}/{ctx['budget_tokens']} tokens) ===")
            return "\n".join(parts)
        except Exception as exc:
            log.warning("focused evidence retrieval failed: %s", exc)
            return ""

    def repo_overview(self, snapshot_id: int) -> str:
        files = self.snap.indexable_files(snapshot_id)
        lang_counts: dict[str, int] = {}
        for f in files:
            if f.get("language"):
                lang_counts[f["language"]] = lang_counts.get(f["language"], 0) + 1
        total_files = len(files)
        total_lines = sum(min(f.get("size", 0) // 40, 2000) for f in files)
        dirs = sorted({"/".join(f["path"].split("/")[:-1]) or "(root)" for f in files})[:60]
        return (f"files={total_files}; languages={lang_counts}; "
                f"approx_lines~{total_lines}; top-level dirs={dirs[:30]}")

    def dependency_manifests(self, snapshot_id: int, root: Path, target_paths: list[str]) -> str:
        from coderaven.repo.index import detect_dependency_manifests

        files = self.snap.indexable_files(snapshot_id)
        all_paths = [f["path"] for f in files]
        manifests = detect_dependency_manifests(all_paths)
        relevant = [m for m in manifests
                    if not target_paths or m.rsplit("/", 1)[0] in
                    {t.rsplit("/", 1)[0] for t in target_paths}] or manifests[:6]
        chunks = []
        for m in relevant[:6]:
            try:
                content = self.snap.file_content(snapshot_id, m, max_bytes=8000)
                chunks.append(f"--- {m} ---\n{content}")
            except (FileNotFoundError, OSError):
                continue
        return "\n\n".join(chunks) if chunks else "No dependency manifests found."

    def standards_context(self, repo_id: int) -> str:
        rows = self.snap.db.query(
            "SELECT kind, content FROM knowledge WHERE repo_id = ? AND invalidated_at IS NULL "
            "AND kind IN ('standards','review_instructions','false_positive','pattern') ORDER BY kind LIMIT 40",
            (repo_id,))
        if not rows:
            return "No repository-specific standards recorded."
        parts = []
        for r in rows:
            parts.append(f"[{r['kind']}] {r['content'][:600]}")
        return "\n".join(parts)
