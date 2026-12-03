"""PDF report export via ReportLab (registered Chinese-safe fonts are not
needed for the default English report, but Noto fonts are used when present)."""
from __future__ import annotations

import time
from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import (
    PageBreak,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from coderaven import __version__
from coderaven.reports.builders import STATUS_LABELS, VERDICT_LABELS
from coderaven.reports.common import SEVERITY_ORDER

PURPLE = colors.HexColor("#8b5cf6")
DARK = colors.HexColor("#141419")
LIGHT_TEXT = colors.HexColor("#1d1d24")
GREY = colors.HexColor("#6b7280")


def export_pdf(data: dict, path: Path) -> str:
    styles = getSampleStyleSheet()
    h1 = ParagraphStyle("H1", parent=styles["Heading1"], fontSize=20, textColor=PURPLE, spaceAfter=6)
    h2 = ParagraphStyle("H2", parent=styles["Heading2"], fontSize=14, textColor=DARK,
                        spaceBefore=14, spaceAfter=4)
    body = ParagraphStyle("Body", parent=styles["BodyText"], fontSize=9.5, leading=13.5)
    small = ParagraphStyle("Small", parent=body, fontSize=8, textColor=GREY)
    ParagraphStyle("Mono", parent=body, fontName="Courier", fontSize=8, leading=10)

    story = []
    story.append(Paragraph("Kayock CodeRaven — Audit Report", h1))
    repo, snap, job = data["repo"], data["snapshot"], data["job"]
    story.append(Paragraph(
        f"Repository: {repo.get('name')} ({repo.get('source_type')}) &nbsp;|&nbsp; "
        f"Snapshot: {snap.get('id')} &nbsp;|&nbsp; Manifest: {(snap.get('manifest_hash') or '')[:24]} &nbsp;|&nbsp; "
        f"Commit: {snap.get('commit_hash') or 'n/a'} &nbsp;|&nbsp; "
        f"Job: {job['id']} &nbsp;|&nbsp; Mode: {data['mode']}", small))
    story.append(Spacer(1, 6 * mm))

    verified = data["by_status"].get("verified_defect", 0)
    story.append(Paragraph("Executive summary", h2))
    story.append(Paragraph(
        f"Audit <b>{data['mode']}</b> of repository <b>{repo.get('name')}</b> produced "
        f"<b>{len(data['findings'])}</b> finding(s), of which <b>{verified}</b> are independently "
        f"verified defects. AI inspection coverage: <b>{data['coverage_pct']}%</b> of "
        f"{data['coverage'].get('total_files', 0)} indexed files (fully or partially examined). "
        f"Verification engine available: <b>{'yes' if data['summary'].get('verifier_available') else 'no'}</b>. "
        f"Audit completeness: <b>{data['summary'].get('completeness', 'unknown')}</b>.", body))
    story.append(Spacer(1, 3 * mm))

    story.append(Paragraph("Severity distribution", h2))
    story.append(_table(["Severity", "Count"],
                        [[sev, str(data["by_severity"].get(sev, 0))] for sev in SEVERITY_ORDER]))
    story.append(Paragraph("Finding statuses", h2))
    story.append(_table(["Status", "Count"],
                        [[STATUS_LABELS.get(s, s), str(n)] for s, n in sorted(data["by_status"].items())],
                        ))

    story.append(Paragraph("Scope, exclusions and limitations", h2))
    story.append(Paragraph(
        f"{len(data.get('targets') or [])} file(s) selected for AI analysis. Default indexing exclusions apply "
        f"(node_modules, .git, binaries, files over 2 MB). "
        + ("This audit is explicitly PARTIAL; findings may be missed."
           if data["summary"].get("completeness") == "incomplete" else
           "All files in scope received at least partial AI inspection."), body))
    import html as _html
    for lim in data["summary"].get("limitations", []):
        story.append(Paragraph(f"• {_html.escape(str(lim))}", small))

    story.append(Paragraph("Methodology", h2))
    story.append(Paragraph(
        f"Mode: {data['mode']} — {data['mode_description']} Deterministic analyzers run first; AI agents "
        f"receive bounded context batches and acknowledge what they examined; significant AI findings pass "
        f"the independent verification engine before any status change; AI agreement is never treated as "
        f"proof; coverage metrics measure inspection performed, not defect absence.", body))

    story.append(Paragraph("Agents used", h2))
    rows = [[r["agent_role"], f"{r['provider']}/{r['model']}", r["status"], str(r["calls"]),
             f"{r['prompt_tokens']}/{r['completion_tokens']}"] for r in data["agent_runs"]] or \
           [["(none — no AI provider configured)", "-", "-", "-", "-"]]
    story.append(_table(["Agent", "Model", "Status", "Calls", "Tokens"], rows))

    story.append(Paragraph("Analyzers used", h2))
    arows = [[r["analyzer_id"], r["status"], str(r.get("finding_count", 0)),
              (r.get("error") or r.get("skipped_reason") or "")[:80]] for r in data["analyzer_results"]] or \
            [["(none)", "-", "-", "-"]]
    story.append(_table(["Analyzer", "Status", "Findings", "Note"], arows))

    story.append(Paragraph("Findings", h2))
    findings = data["findings"]
    if not findings:
        story.append(Paragraph("No findings recorded for this audit.", body))
    frows = []
    for fnd in findings:
        frows.append([
            f"{fnd['severity']}",
            f"{fnd['title'][:110]}",
            f"{fnd['file_path']}:{fnd['line_start']}" if fnd.get("file_path") else "-",
            STATUS_LABELS.get(fnd["status"], fnd["status"]),
            fnd["uid"],
        ])
    story.append(_table(["Severity", "Title", "Location", "Status", "ID"], frows))
    story.append(PageBreak())

    cov = data["coverage"]
    story.append(Paragraph("Audit coverage", h2))
    for dim in ("ai", "static", "test"):
        entries = cov.get(dim) or {}
        total = sum(entries.values())
        detail = ", ".join(f"{k}: {v}" for k, v in sorted(entries.items(), key=lambda kv: -kv[1]) if v)
        story.append(Paragraph(f"<b>{dim.upper()}</b> — {total} files: {detail or 'no data'}", body))
    story.append(Paragraph(
        "Definitions: AI coverage = did agents receive and acknowledge examining the file; static coverage = "
        "did an applicable deterministic analyzer execute over the file; test coverage = exercised by an "
        "executed test run WITH a coverage artifact. Coverage measures inspection performed, not defect "
        "absence; passing tests are not proof of full functionality.", small))

    story.append(Paragraph("Test results", h2))
    if data["test_runs"]:
        trows = [[t["framework"], t["tier"], str(t["exit_code"]), str(t["total"]), str(t["passed"]),
                  str(t["failed"]), str(t["skipped"]), t["sandbox_mode"]] for t in data["test_runs"]]
        story.append(_table(["Framework", "Tier", "Exit", "Total", "Passed", "Failed", "Skipped", "Sandbox"],
                            trows))
    else:
        story.append(Paragraph("No repository tests were executed in this audit.", body))

    story.append(Paragraph("Release readiness assessment", h2))
    qual = data["qualification"]
    if qual:
        story.append(Paragraph(VERDICT_LABELS.get(qual["verdict"], qual["verdict"].upper()), h2))
        import html as _html
        story.append(Paragraph(_html.escape(qual["rationale"] or ""), body))
        crows = [[c["title"], c["status"], (c.get("evidence") or "")[:120]] for c in qual.get("checks", [])]
        story.append(_table(["Check", "Status", "Evidence"], crows))
    else:
        story.append(Paragraph("This audit mode does not produce a release qualification verdict.", body))

    story.append(Spacer(1, 6 * mm))
    story.append(Paragraph(
        f"Generated by Kayock CodeRaven {__version__} on {time.strftime('%Y-%m-%d %H:%M:%S UTC', time.gmtime())}. "
        "Permissive license for original code; third-party tools retain their own licenses "
        "(see LICENSE and docs).", small))

    doc = SimpleDocTemplate(str(path), pagesize=A4,
                            leftMargin=18 * mm, rightMargin=18 * mm,
                            topMargin=16 * mm, bottomMargin=16 * mm,
                            title="Kayock CodeRaven Audit Report",
                            author="Kayock CodeRaven")
    doc.build(story)
    return str(path)


def _table(header: list[str], rows: list[list[str]]) -> Table:
    style = TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#efe9ff")),
        ("TEXTCOLOR", (0, 0), (-1, 0), DARK),
        ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#c9c4d4")),
        ("FONTSIZE", (0, 0), (-1, -1), 7.5),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f7f5fb")]),
    ])
    t = Table([header, *rows], style=style)
    return t
