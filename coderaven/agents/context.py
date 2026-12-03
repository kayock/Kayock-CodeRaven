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

from coderaven.repo.languages import physical_line_count, physical_lines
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
    # CR-H: fragment provenance for within-line segmentation of extremely
    # long source lines (fragment k of n covering chars [frag_start, frag_end)
    # of line frag_line). A fragment is ALWAYS a partial excerpt.
    frag_line: int | None = None
    frag_start: int | None = None
    frag_end: int | None = None
    frag_index: int | None = None
    frag_count: int | None = None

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
        return not self.omitted_item_ids and self.total_groups == self.materialized_groups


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
        # IR-044 (1.1.17): an unreadable MANDATORY source file used to
        # VANISH from the work plan (bare continue) — the role's contract
        # then pretended the file never existed, with no omission record.
        # Unreadable files stay in the contract as explicit omissions.
        omissions: list[dict] = []
        self.last_omissions = omissions
        for path in target_paths:
            try:
                content = self.snap.file_content(snapshot_id, path)
            except (FileNotFoundError, OSError) as exc:
                omissions.append({"path": path,
                                  "reason": f"{type(exc).__name__}: {exc}"})
                items.append({"id": f"w{seq}", "path": path, "start": 1,
                              "end": 0, "total": 0, "complete": False,
                              "est_tokens": 0, "omitted": True,
                              "omit_reason": f"{type(exc).__name__}: {exc}"})
                seq += 1
                log.warning("work plan: mandatory source %s unreadable "
                            "(%s) — recorded as an omission, not dropped",
                            path, exc)
                continue
            # trailing newline does not start a new line (CR-016 range accuracy)
            total_lines = physical_line_count(content)
            est = estimate_tokens(content) + 60
            if est <= item_budget:
                items.append({"id": f"w{seq}", "path": path, "start": 1,
                              "end": total_lines, "total": total_lines,
                              "complete": True, "est_tokens": est})
                seq += 1
                continue
            # line-aware chunking through the WHOLE file (CR-017)
            lines = physical_lines(content, keepends=True)
            chunk_lines = max(20, int(chunk_chars / 64))   # ~64 chars/line avg
            start = 0
            while start < total_lines:
                end = min(total_lines, start + chunk_lines)
                slice_text = "".join(lines[start:end])
                # IR-045 (1.1.17): the chars/64 average under-counts files
                # with long lines — a window built from it could exceed the
                # item's OWN token budget. Shrink the window until the
                # estimate fits (single over-budget LINES keep their own
                # segment and stay subject to the submission gate).
                est = estimate_tokens(slice_text) + 60
                while est > item_budget and (end - start) > 1:
                    end = start + max(1, (end - start) // 2)
                    slice_text = "".join(lines[start:end])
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
    def split_oversized_item(item: dict, item_budget: int) -> list[dict]:
        """CR-A: split a work item whose token estimate exceeds the batch
        budget into bounded line-range segments.

        Provenance is preserved: every segment keeps the item's path and the
        file's total line count, covers a disjoint sub-range of the original
        range, and is marked ``complete=False`` (a partial excerpt can never
        claim full inspection — CR-016). The union of segment ranges covers
        the original range exactly: NO source content is discarded and
        nothing is silently omitted. Estimates are proportional to the
        original measurement, so segments stay bounded even for very large
        single functions (a function larger than one segment is split at a
        line boundary — safe, though not ideal; callers may supply
        symbol-aware splitting via group_items' ``split_fn``)."""
        start, end = item["start"], item["end"]
        span = max(1, end - start + 1)
        tok_per_line = max(0.1, item["est_tokens"] / span)
        # CR-A: reserve each segment's own delivery overhead (~60 tokens for
        # the file header/footer framing) INSIDE the budget, so a full
        # segment's estimate cannot exceed the budget
        max_lines = max(20, int((item_budget - 60) / tok_per_line))
        # CR-H: when even ONE line cannot fit the budget (extremely long
        # source line), segment WITHIN the line into character fragments;
        # every fragment keeps full path/line/char provenance.
        if (item_budget - 60) < tok_per_line:
            return ContextBuilder._fragment_line(item, item_budget, start, end)
        segments: list[dict] = []
        seg_start = start
        idx = 0
        while seg_start <= end:
            seg_end = min(end, seg_start + max_lines - 1)
            lines_n = seg_end - seg_start + 1
            segments.append({
                "id": f"{item['id']}p{idx}", "path": item["path"],
                "start": seg_start, "end": seg_end,
                "total": item["total"], "complete": False,
                "est_tokens": int(lines_n * tok_per_line) + 60,
                "parent_item": item["id"],
            })
            idx += 1
            seg_start = seg_end + 1
        return segments

    @staticmethod
    def _fragment_line(item: dict, item_budget: int, start: int, end: int,
                       est_tokens: float | None = None,
                       line_texts: list[str] | None = None) -> list[dict]:
        """CR-H fragment segmentation, REPAIRED by CR-125.

        When actual line texts are supplied, fragments tile the REAL line
        length: the last fragment is short, empty content is never
        fabricated, and every fragment's estimate comes from its actual
        character count — re-splitting therefore shrinks monotonically or
        produces a single same-range fragment (which the caller defers).
        Without content the estimate path is unchanged, but fragment
        ranges still never exceed the estimated line length, so repeated
        segmentation can no longer manufacture endless same-size empty
        fragments (the Job 66 amplifier)."""
        per_line_tokens = est_tokens if est_tokens is not None else item["est_tokens"]
        tok_per_line = max(0.1, per_line_tokens / max(1, end - start + 1))
        chars_per_token = 4.0
        frag_chars = max(16, int((item_budget - 60) * chars_per_token))
        segments: list[dict] = []
        idx = 0
        for offset, line_no in enumerate(range(start, end + 1)):
            lt = (line_texts[offset]
                  if line_texts and offset < len(line_texts) else None)
            if lt is not None:
                total_chars = len(lt)
                n_frags = max(1, -(-total_chars // frag_chars))
            else:
                # estimate-only path (no snapshot access): bounds fragment
                # count by the ESTIMATED line length so ranges never
                # overshoot into phantom content
                total_chars = max(1, int(tok_per_line * chars_per_token))
                n_frags = max(1, -(-total_chars // frag_chars))
            for k in range(n_frags):
                a = k * frag_chars
                b = min(total_chars, (k + 1) * frag_chars)
                seg_tokens = (b - a) / chars_per_token if lt is not None \
                    else min(frag_chars, total_chars - a) / chars_per_token
                segments.append({
                    "id": f"{item['id']}f{idx}", "path": item["path"],
                    "start": line_no, "end": line_no,
                    "total": item["total"], "complete": False,
                    "est_tokens": int(seg_tokens) + 60,
                    "parent_item": item["id"],
                    # CR-143: lineage attempt counter inherited
                    "split_attempts": item.get("split_attempts", 0),
                    "frag_line": line_no, "frag_start": a, "frag_end": b,
                    "frag_index": k + 1, "frag_count": n_frags,
                    "orig_line_start": item["start"],
                    "orig_line_end": item["end"],
                })
                idx += 1
        return segments

    @staticmethod
    def group_items(items: list[dict], item_budget: int,
                    max_items: int = 64,
                    split_fn=None) -> list[list[dict]]:
        """Group work items greedily by token budget; chunks of the same
        file stay consecutive. No cap silently drops items — the caller must
        process every group (CR-018).

        CR-A: an item whose estimate exceeds ``item_budget`` is SPLIT into
        bounded segments (symbol-aware when ``split_fn`` is supplied,
        line-proportional otherwise) instead of being passed through as a
        single oversized group that busts the calculated request budget."""
        groups: list[list[dict]] = []
        current: list[dict] = []
        used = 0
        for item in items:
            est = item["est_tokens"]
            if est > item_budget:
                segments = (split_fn(item, item_budget) if split_fn
                            else ContextBuilder.split_oversized_item(item, item_budget))
                # segments of one oversized item stay together in their own
                # groups so same-file chunks remain consecutive
                for segment in segments:
                    if current:
                        groups.append(current)
                        current, used = [], 0
                    groups.append([segment])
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
        omitted = [it for group in groups[max_batches:] for it in group] if max_batches is not None else []
        batches: list[Batch] = []
        content_cache: dict[str, str] = {}
        for group in groups[:max_batches if max_batches is not None else None]:
            batch = Batch()
            for item in group:
                if item.get("omitted"):
                    omitted.append(item)
                    continue
                try:
                    path = item["path"]
                    if path not in content_cache:
                        content_cache[path] = self.snap.file_content(snapshot_id,
                                                                     path)
                    content = content_cache[path]
                except (FileNotFoundError, OSError):
                    omitted.append(item)
                    continue
                lines = physical_lines(content, keepends=True)
                slice_text = "".join(lines[item["start"] - 1:item["end"]])
                # CR-182: total_lines is the file's REAL extent (the content
                # is already in hand) — the plan's declared total is an
                # estimate and overstated the real length, which made
                # fully_included False for complete whole-file deliveries
                # and blocked honest completion crediting.
                real_total = len(lines)
                truncated = item["end"] < real_total or item["start"] > 1
                slice_lines = physical_line_count(slice_text)
                batch.files.append(FileSlice(
                    item["path"], item["start"], item["start"] + slice_lines - 1,
                    sanitize_for_prompt(slice_text, len(slice_text) + 10),
                    real_total, truncated=truncated))
            if batch.files:
                batches.append(batch)
        accounting = BatchAccounting(
            total_groups=len(groups), materialized_groups=len(batches),
            omitted_item_ids=[it["id"] for it in omitted],
            omitted_paths=sorted({it["path"] for it in omitted}))
        return BatchSet(batches=batches, accounting=accounting)

    def assemble_group(self, snapshot_id: int, group: list[dict],
                       extra_preamble: str, standards: str, manifests: str) -> Batch:
        """Materialize one work-queue group as a Batch. Every FileSlice records
        the exact delivered range and truncation state (CR-016)."""
        batch = Batch()
        batch.preamble = (
            f"{extra_preamble}\n\nRepository standards & known false positives:\n{standards}\n\n"
            f"Dependency manifests:\n{manifests}\n")
        line_cache: dict[str, list[str]] = {}
        for item in group:
            try:
                path = item["path"]
                if path not in line_cache:
                    content = self.snap.file_content(snapshot_id, path)
                    line_cache[path] = physical_lines(content, keepends=True)
                lines = line_cache[path]
            except (FileNotFoundError, OSError):
                continue
            if item.get("frag_line") is not None:
                # CR-H: within-line fragment delivery with explicit provenance
                fl = item["frag_line"]
                line_text = lines[fl - 1] if 0 < fl <= len(lines) else ""
                seg = line_text[item["frag_start"]:item["frag_end"]]
                provenance = (
                    f"[FRAGMENT {item['frag_index']}/{item['frag_count']} of line "
                    f"{fl} (chars {item['frag_start']}-{item['frag_end']}) of "
                    f"{item['path']} lines {item.get('orig_line_start', fl)}-"
                    f"{item.get('orig_line_end', fl)} — PARTIAL excerpt, never "
                    "complete inspection]\n")
                slice_text = provenance + seg
                batch.files.append(FileSlice(
                    path=item["path"], start_line=fl, end_line=fl,
                    content=sanitize_for_prompt(slice_text, len(slice_text) + 10),
                    total_lines=len(lines), truncated=True,
                    frag_line=fl, frag_start=item["frag_start"],
                    frag_end=item["frag_end"], frag_index=item["frag_index"],
                    frag_count=item["frag_count"]))
                continue
            slice_text = "".join(lines[item["start"] - 1:item["end"]])
            # CR-016: end_line is the last line ACTUALLY delivered
            delivered_lines = physical_line_count(slice_text)
            # CR-182: truncation and extent judged against the REAL file
            # (the content is already read) — not the plan's estimate
            real_total2 = len(lines)
            truncated = (item["start"] > 1) or (item["end"] < real_total2)
            batch.files.append(FileSlice(
                path=item["path"], start_line=item["start"],
                end_line=item["start"] + delivered_lines - 1,
                content=sanitize_for_prompt(slice_text, len(slice_text) + 10),
                total_lines=real_total2, truncated=truncated))
        # CR-A: honest request-size accounting — preamble + delivered file
        # content, excluding the output reservation. The orchestrator's
        # submission gate compares this against the calculated prefill
        # budget BEFORE the provider is called.
        batch.estimated_tokens = (estimate_tokens(batch.preamble or "")
                                  + sum(estimate_tokens(fs.content) + 40
                                        for fs in batch.files))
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
            # CA-Q3: honesty fix. The retrieval manifest is authoritative:
            # a section the manifest marks "not delivered" is NOT emitted;
            # a section emitted only as an excerpt is explicitly marked
            # PARTIAL; the token figure counts what is ACTUALLY included in
            # the prompt, not what the retriever intended to deliver.
            parts = ["=== FOCUSED EVIDENCE (retrieval — NOT completed inspection) ==="]
            delivered_map = {(d["path"], d.get("start_line")): d
                             for d in ctx.get("delivered_ranges", [])}
            emitted_tokens = 0
            for s in ctx["sections"]:
                d = delivered_map.get((s["path"], s.get("start_line")))
                if d is not None and not d.get("end_line"):
                    # manifest: budget exhausted — never delivered; do not
                    # present content that the manifest excludes
                    continue
                # CR-164: the retriever's delivery manifest is the single
                # authority — sections arrive EXACTLY budgeted (the
                # 1.1.11 separate char cap re-truncated full content and
                # desynchronized manifest and prompt). Never silently
                # re-truncate here; never mark omitted evidence delivered.
                emitted = s.get("content", "")
                partial = (not s["complete"]) or (
                    d is not None and not d.get("complete", False))
                rng = (f" lines {s['start_line']}-{s['end_line']}"
                       if s["end_line"] else "")
                flag = (" [PARTIAL — excerpt; the full range was NOT "
                        "delivered]" if partial else "")
                parts.append(f"--- {s['path']}{rng}{flag} ---")
                parts.append(emitted)
                emitted_tokens += estimate_tokens(emitted)
            parts.append(f"=== delivered ranges: "
                         f"{ctx['delivered_ranges']} (retrieval budget "
                         f"{ctx['budget_tokens']} tokens; {emitted_tokens} "
                         "tokens ACTUALLY emitted above) ===")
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
