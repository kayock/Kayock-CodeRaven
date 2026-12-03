"""Report builders: Markdown, HTML, JSON, CSV, SARIF 2.1.0.

Every report carries the honesty block: scope, exclusions/limitations,
methodology, what was verified vs unverified, and coverage definitions.
Release readiness uses only the four documented verdicts.
"""
from __future__ import annotations

import csv
import html as html_mod
import json
import time
from pathlib import Path

from coderaven import __version__
from coderaven.reports.common import SEVERITY_ORDER

STATUS_LABELS = {
    "suspected_defect": "Suspected defect",
    "verified_defect": "Verified defect",
    "disputed_finding": "Disputed finding",
    "false_positive": "False positive",
    "verified_repair": "Verified repair",
    "unverified_repair": "Unverified repair",
    "accepted_risk": "Accepted risk",
    "inconclusive": "Inconclusive",
    "requires_human_review": "Requires human review",
}

VERDICT_LABELS = {
    "qualified": "QUALIFIED",
    "qualified_with_limitations": "QUALIFIED WITH DOCUMENTED LIMITATIONS",
    "not_qualified": "NOT QUALIFIED",
    "insufficient_evidence": "INSUFFICIENT EVIDENCE",
}


def _esc(t) -> str:
    return html_mod.escape(str(t if t is not None else ""))


# ------------------------------------------------------------------ markdown
def export_markdown(data: dict, path: Path) -> str:
    lines: list[str] = []
    job, repo, snap = data["job"], data["repo"], data["snapshot"]
    lines.append("# Kayock CodeRaven Audit Report")
    lines.append("")
    lines.append("## Executive summary")
    total = len(data["findings"])
    verified = data["by_status"].get("verified_defect", 0)
    lines.append(
        f"Audit **{data['mode']}** of repository **{repo.get('name')}** produced **{total}** finding(s), "
        f"of which **{verified}** are independently verified defects. AI inspection coverage: "
        f"**{data['coverage_pct']}%** of {data['coverage'].get('total_files', 0)} indexed files "
        f"(fully or partially examined). Verification engine available: "
        f"**{'yes' if data['summary'].get('verifier_available') else 'no'}**. "
        f"Audit completeness: **{data['summary'].get('completeness', 'unknown')}**.")
    lines.append("")
    lines.append("### Severity distribution")
    lines.append("")
    lines.append("| Severity | Count |")
    lines.append("|---|---|")
    for sev in SEVERITY_ORDER:
        lines.append(f"| {sev} | {data['by_severity'].get(sev, 0)} |")
    lines.append("")
    lines.append("### Finding status distribution")
    lines.append("")
    lines.append("| Status | Count |")
    lines.append("|---|---|")
    for status, n in sorted(data["by_status"].items()):
        lines.append(f"| {STATUS_LABELS.get(status, status)} | {n} |")
    lines.append("")
    lines.append("## Repository identity and snapshot")
    lines.append("")
    lines.append(f"- Repository: {repo.get('name')} ({repo.get('source_type')}) — {repo.get('source_url') or repo.get('local_path')}")
    lines.append(f"- Snapshot ID: {snap.get('id')} — commit: `{snap.get('commit_hash') or 'n/a (no git metadata)'}`")
    lines.append(f"- Content manifest: `{snap.get('manifest_hash')}`")
    lines.append(f"- Snapshot created: {_fmt_ts(snap.get('created_at'))}")
    lines.append(f"- Audit job: {job['id']} — started {_fmt_ts(job.get('started_at'))}, finished {_fmt_ts(job.get('finished_at'))}")
    lines.append("")
    lines.append("## Audit scope")
    lines.append("")
    targets = data.get("targets") or []
    lines.append(f"- {len(targets)} file(s) selected for AI analysis (mode scope: "
                 f"{data['job_cfg'].get('mode', job['mode'])})")
    if targets:
        preview = ", ".join(targets[:20])
        lines.append(f"- First targets: {preview}{' …' if len(targets) > 20 else ''}")
    lines.append("")
    lines.append("## Exclusions and limitations")
    lines.append("")

    lines.append("- Default indexing exclusions apply (see config: "
                 "node_modules, .git, build artifacts, binary files, files >2MB)")
    for lim in data["summary"].get("limitations", []):
        lines.append(f"- {lim}")
    if data["summary"].get("completeness") == "incomplete":
        lines.append("- **This audit is explicitly PARTIAL**: not all files received AI inspection; "
                     "findings may be missed. See the coverage section.")
    lines.append("")
    lines.append("## Audit methodology")
    lines.append("")
    lines.append(f"- Mode: **{data['mode']}** — {data['mode_description']}")
    lines.append("- Deterministic analyzers ran first; their findings are marked origin=analyzer.")
    lines.append("- AI agents received bounded context batches; each agent acknowledged what it examined.")
    lines.append("- Significant AI findings passed the independent verification engine before any "
                 "status change; AI agreement is never treated as proof.")
    lines.append("- Coverage metrics measure *inspection performed*, not defect absence. "
                 "See docs for exact definitions of each state.")
    lines.append("")
    lines.append("## Agents and analyzers used")
    lines.append("")
    lines.append("| Agent | Provider/Model | Status | Calls | Tokens (in/out) |")
    lines.append("|---|---|---|---|---|")
    for run in data["agent_runs"]:
        lines.append(f"| {run['agent_role']} | {run['provider']}/{run['model']} | {run['status']} | "
                     f"{run['calls']} | {run['prompt_tokens']}/{run['completion_tokens']} |")
    if not data["agent_runs"]:
        lines.append("| (none — no AI provider configured) | | | | |")
    lines.append("")
    lines.append("| Analyzer | Status | Findings | Note |")
    lines.append("|---|---|---|---|")
    for res in data["analyzer_results"]:
        lines.append(f"| {res['analyzer_id']} | {res['status']} | {res.get('finding_count', 0)} | "
                     f"{(res.get('error') or res.get('skipped_reason') or '')[:120]} |")
    if not data["analyzer_results"]:
        lines.append("| (none) | | | |")
    lines.append("")
    lines.append("## Verified defects")
    lines.append("")
    _findings_md(lines, [f for f in data["findings"] if f["status"] == "verified_defect"])
    lines.append("## Unverified findings")
    lines.append("")
    _findings_md(lines, [f for f in data["findings"] if f["status"] != "verified_defect"])
    lines.append("## Audit coverage")
    lines.append("")
    cov = data["coverage"]
    lines.append(f"- AI coverage: {_cov_row(cov.get('ai'))}")
    lines.append(f"- Static analysis coverage: {_cov_row(cov.get('static'))}")
    lines.append(f"- Test coverage: {_cov_row(cov.get('test'))}")
    lines.append("- Definitions: " + "; ".join(f"**{k}** — {v}" for k, v in (cov.get("definitions") or {}).items()))
    lines.append("")
    lines.append("## Test results")
    lines.append("")
    if data["test_runs"]:
        lines.append("| Framework | Tier | Command | Exit | Total | Passed | Failed | Skipped | Sandbox |")
        lines.append("|---|---|---|---|---|---|---|---|---|")
        for t in data["test_runs"]:
            lines.append(f"| {t['framework']} | {t['tier']} | `{(t['command'] or '')[:60]}` | "
                         f"{t['exit_code']} | {t['total']} | {t['passed']} | {t['failed']} | "
                         f"{t['skipped']} | {t['sandbox_mode']} |")
        lines.append("")
        lines.append("Passing tests are evidence the suite ran, **not** proof that all software "
                     "functionality works.")
    else:
        lines.append("No repository tests were executed in this audit (not authorized or none detected).")
    lines.append("")
    lines.append("## Independent verification evidence")
    lines.append("")
    ver_count = sum(1 for f in data["findings"] if f.get("verification"))
    lines.append(f"- {ver_count} finding(s) carry verification records "
                 "(deterministic checks always; AI verdicts when a model was configured).")
    lines.append("- Verification JSON is embedded per finding in the JSON export.")
    lines.append("")
    if data["compare"] and data["compare"].get("baseline_job"):
        lines.append("## Historical comparison")
        lines.append("")
        lines.append(f"- Baseline audit job: {data['compare']['baseline_job']}")
        lines.append(f"- New findings: {len(data['compare'].get('new_findings', []))}")
        lines.append(f"- Resolved findings: {len(data['compare'].get('resolved_findings', []))}")
        lines.append("")
    lines.append("## Repair recommendations")
    lines.append("")
    repairs = [f for f in data["findings"] if f.get("repair_recommendation")]
    if repairs:
        for fnd in repairs:
            lines.append(f"- **[{fnd['severity']}] {fnd['title']}** ({fnd['file_path']}:{fnd['line_start']}) → "
                         f"{fnd['repair_recommendation'][:300]}")
    else:
        lines.append("No repair recommendations were produced in this audit.")
    lines.append("")
    lines.append("## Release readiness assessment")
    lines.append("")
    qual = data["qualification"]
    if qual:
        lines.append(f"**{VERDICT_LABELS.get(qual['verdict'], qual['verdict'].upper())}**")
        lines.append("")
        lines.append(qual["rationale"])
        lines.append("")
        lines.append("| Check | Status | Evidence |")
        lines.append("|---|---|---|")
        for c in qual.get("checks", []):
            lines.append(f"| {c['title']} | {c['status']} | {c['evidence'][:200]} |")
    else:
        lines.append("This audit mode does not produce a release qualification verdict.")
    lines.append("")
    lines.append(f"_Generated by Kayock CodeRaven {__version__} on {_fmt_ts(time.time())}._")
    Path(path).write_text("\n".join(lines), encoding="utf-8")
    return str(path)


def _findings_md(lines: list[str], findings: list[dict]) -> None:
    if not findings:
        lines.append("_None._")
        lines.append("")
        return
    for fnd in findings:
        lines.append(f"### [{fnd['severity'].upper()}] {fnd['title']} — {STATUS_LABELS.get(fnd['status'], fnd['status'])}")
        lines.append("")
        lines.append(f"- **ID**: {fnd['uid']} — **confidence**: {fnd['confidence']:.0%} — "
                     f"**origin**: {fnd['origin_type']}:{fnd.get('origin_agent') or fnd.get('origin_tool')}")
        lines.append(f"- **Location**: `{fnd['file_path']}:{fnd['line_start']}`"
                     + (f"-{fnd['line_end']}" if fnd.get("line_end") else ""))
        if fnd.get("evidence"):
            lines.append("- **Evidence**:")
            lines.append("  ```")
            for ln in (fnd["evidence"] or "").splitlines()[:12]:
                lines.append(f"  {ln}")
            lines.append("  ```")
        if fnd.get("explanation"):
            lines.append(f"- **Explanation**: {fnd['explanation']}")
        if fnd.get("impact"):
            lines.append(f"- **Impact**: {fnd['impact']}")
        if fnd.get("reproduction"):
            lines.append(f"- **Reproduction**: {fnd['reproduction']}")
        if fnd.get("repair_recommendation"):
            lines.append(f"- **Recommended repair**: {fnd['repair_recommendation']}")
        if fnd.get("regression_test"):
            lines.append(f"- **Suggested regression test**: {fnd['regression_test']}")
        if fnd.get("verification"):
            v = fnd["verification"]
            det = v.get("deterministic", {})
            ai = v.get("ai") or {}
            lines.append(f"- **Verification**: location_valid={det.get('location_valid')}, "
                         f"evidence_in_source={det.get('evidence_in_source')}, guards={det.get('guards_found')}; "
                         f"AI verdict: {ai.get('verdict', 'unavailable')} "
                         f"(confidence {ai.get('confidence', 'n/a')})")
            if ai.get("reasoning"):
                lines.append(f"  - Verifier reasoning: {ai['reasoning'][:300]}")
        lines.append("")


def _fmt_ts(ts) -> str:
    if not ts:
        return "n/a"
    return time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(float(ts)))


def _cov_row(cov: dict) -> str:
    if not cov:
        return "n/a"
    total = sum(cov.values())
    parts = [f"{k.replace('_', ' ')}: {v}" for k, v in sorted(cov.items(), key=lambda kv: -kv[1]) if v]
    return f"{total} files — " + ", ".join(parts)


# ---------------------------------------------------------------------- html
def export_html(data: dict, path: Path) -> str:
    # IR-029 (1.1.17): the audit-SPECIFIC limitations (scope boundaries,
    # skipped stages, verifier unavailability) are rendered in the HTML
    # report — 1.1.16 listed only the default indexing exclusions and the
    # partial-completeness note, omitting every audit-specific limitation
    # the Markdown and PDF reports disclose.
    _lims = data["summary"].get("limitations", [])
    _lim_html = (""
                 if not _lims else
                 "<ul>" + "".join(f"<li>{_esc(l)}</li>" for l in _lims)
                 + "</ul>")
    findings_rows = []
    for fnd in data["findings"]:
        findings_rows.append(
            f"<tr class='sev-{_esc(fnd['severity'])}'><td>{_esc(fnd['uid'])}</td>"
            f"<td><span class='badge sev-{_esc(fnd['severity'])}'>{_esc(fnd['severity'])}</span></td>"
            f"<td>{_esc(fnd['title'])}</td><td>{_esc(fnd['file_path'])}:{_esc(fnd['line_start'])}</td>"
            f"<td>{_esc(STATUS_LABELS.get(fnd['status'], fnd['status']))}</td>"
            f"<td>{_esc(fnd['origin_type'])}:{_esc(fnd.get('origin_agent') or fnd.get('origin_tool'))}</td></tr>")
    qual = data["qualification"]
    qual_html = ""
    if qual:
        qual_html = (f"<div class='verdict verdict-{_esc(qual['verdict'])}'>"
                     f"{_esc(VERDICT_LABELS.get(qual['verdict'], qual['verdict'].upper()))}</div>"
                     f"<p>{_esc(qual['rationale'])}</p>"
                     "<table class='checks'><tr><th>Check</th><th>Status</th><th>Evidence</th></tr>"
                     + "".join(f"<tr><td>{_esc(c['title'])}</td><td>{_esc(c['status'])}</td>"
                               f"<td>{_esc(c['evidence'][:200])}</td></tr>" for c in qual.get("checks", []))
                     + "</table>")
    doc = f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>CodeRaven Audit Report — {data['repo'].get('name')} — Job {data['job']['id']}</title>
<style>
:root {{ color-scheme: dark; }}
body {{ background:#0d0d10; color:#e4e4ea; font-family:-apple-system,'Segoe UI',Roboto,sans-serif;
       margin:0; padding:clamp(1rem,3vw,3rem); line-height:1.55; }}
.wrap {{ max-width:1100px; margin:0 auto; }}
h1,h2 {{ color:#b58cff; }} h1 {{ font-size:clamp(1.4rem,4vw,2.2rem); }}
table {{ border-collapse:collapse; width:100%; margin:1rem 0; font-size:.9rem; }}
th,td {{ border:1px solid #2c2c34; padding:.45rem .6rem; text-align:left; overflow-wrap:anywhere; }}
th {{ background:#1a1a21; color:#c9c9d4; }}
.badge {{ padding:.15rem .5rem; border-radius:4px; font-size:.75rem; font-weight:600; }}
.sev-critical {{ background:#7a1f2b; color:#ffb3c0; }} .sev-high {{ background:#7a4a12; color:#ffd9a0; }}
.sev-medium {{ background:#5d5316; color:#ffe98a; }} .sev-low {{ background:#2c4a2c; color:#b8e6b8; }}
.sev-info {{ background:#1f3a5f; color:#a9c7ee; }}
.verdict {{ padding:.8rem 1rem; border-radius:8px; font-weight:700; letter-spacing:.03em; }}
.verdict-qualified {{ background:#173a22; color:#8ff0a4; }}
.verdict-qualified_with_limitations {{ background:#3a3317; color:#ffe98a; }}
.verdict-not_qualified {{ background:#3a1518; color:#ff9aa5; }}
.verdict-insufficient_evidence {{ background:#1f2a3a; color:#a9c7ee; }}
.meta {{ color:#9a9aa6; font-size:.85rem; }}
</style></head><body><div class="wrap">
<h1>Kayock CodeRaven — Audit Report</h1>
<p class="meta">Repository {_esc(data['repo'].get('name'))} · Snapshot {_esc(data['snapshot'].get('id'))} ·
Manifest <code>{_esc((data['snapshot'].get('manifest_hash') or '')[:16])}…</code> ·
Job {_esc(data['job']['id'])} · Mode {_esc(data['mode'])}</p>
<h2>Executive summary</h2>
<p>{_esc(len(data['findings']))} finding(s), {_esc(data['by_status'].get('verified_defect', 0))} verified.
AI inspection coverage {_esc(data['coverage_pct'])}% of {_esc(data['coverage'].get('total_files', 0))} files.
Completeness: {_esc(data['summary'].get('completeness', 'unknown'))}.
Verification engine available: {_esc('yes' if data['summary'].get('verifier_available') else 'no')}.</p>
<h2>Findings</h2>
<table><tr><th>ID</th><th>Severity</th><th>Title</th><th>Location</th><th>Status</th><th>Origin</th></tr>
{''.join(findings_rows)}</table>
<h2>Coverage</h2>
<ul>
<li>AI: {_esc(_cov_row(data['coverage'].get('ai')))}</li>
<li>Static: {_esc(_cov_row(data['coverage'].get('static')))}</li>
<li>Test: {_esc(_cov_row(data['coverage'].get('test')))}</li>
</ul>
<h2>Release readiness</h2>
{qual_html}
<h2>Agents</h2>
<table><tr><th>Agent</th><th>Model</th><th>Status</th><th>Calls</th><th>Tokens</th></tr>
{''.join(f"<tr><td>{_esc(r['agent_role'])}</td><td>{_esc(r['provider'])}/{_esc(r['model'])}</td>"
         f"<td>{_esc(r['status'])}</td><td>{_esc(r['calls'])}</td>"
         f"<td>{_esc(r['prompt_tokens'])}/{_esc(r['completion_tokens'])}</td></tr>"
         for r in data['agent_runs']) or '<tr><td colspan="5">No AI agents ran.</td></tr>'}</table>
<h2>Exclusions and limitations</h2>
<p>Default indexing exclusions apply (node_modules, .git, binaries, &gt;2MB files).
{'' if data['summary'].get('completeness') != 'incomplete' else
 '<strong>This audit is explicitly PARTIAL; findings may be missed.</strong>'}</p>
{_lim_html}<p class="meta">Generated by Kayock CodeRaven {__version__} — {_esc(_fmt_ts(time.time()))}</p>
</div></body></html>"""
    Path(path).write_text(doc, encoding="utf-8")
    return str(path)


# ---------------------------------------------------------------------- json
def export_json(data: dict, path: Path) -> str:
    payload = dict(data)
    payload["report_meta"] = {
        "generator": f"Kayock CodeRaven {__version__}", "generated_at": time.time(),
        "finding_statuses": STATUS_LABELS,
        "note": "coverage counts measure inspection performed, not defect absence",
    }
    Path(path).write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
    return str(path)


# ----------------------------------------------------------------------- csv
def export_csv(data: dict, path: Path) -> str:
    cols = ["uid", "title", "severity", "confidence", "status", "category", "file_path",
            "line_start", "line_end", "origin_type", "origin_agent", "origin_tool",
            "explanation", "impact", "repair_recommendation", "merged_count"]
    with open(path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(cols)
        for fnd in data["findings"]:
            writer.writerow([fnd.get(c) if fnd.get(c) is not None else "" for c in cols])
    return str(path)


# --------------------------------------------------------------------- sarif
def export_sarif(data: dict, path: Path) -> str:
    rules = {}
    results = []
    severity_map = {"critical": "error", "high": "error", "medium": "warning",
                    "low": "note", "info": "note"}
    for _i, fnd in enumerate(data["findings"]):
        rule_id = f"CR/{fnd.get('category') or 'general'}/{fnd['uid']}"
        rules[rule_id] = {
            "id": rule_id,
            "shortDescription": {"text": fnd["title"][:200]},
            "fullDescription": {"text": (fnd.get("explanation") or fnd["title"])[:1000]},
            "properties": {"severity": fnd["severity"], "confidence": fnd["confidence"],
                           "status": fnd["status"], "origin": fnd["origin_type"]},
        }
        uri = (fnd.get("file_path") or "").replace("\\", "/")
        physical = {"artifactLocation": {"uri": uri}}
        start = fnd.get("line_start")
        if fnd.get("location_valid") != 0 and type(start) is int and start > 0:
            physical["region"] = {"startLine": start}
        results.append({
            "ruleId": rule_id,
            "level": severity_map.get((fnd.get("severity") or "info").lower(), "warning"),
            "message": {"text": (fnd.get("explanation") or fnd["title"])[:2000]},
            **({"locations": [{"physicalLocation": physical}]} if uri else {}),
            "properties": {"status": fnd["status"],
                           "verified": fnd["status"] == "verified_defect",
                           "originTool": fnd.get("origin_agent") or fnd.get("origin_tool")},
        })
    sarif = {
        "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
        "version": "2.1.0",
        "runs": [{
            "tool": {"driver": {
                "name": "Kayock CodeRaven", "version": __version__,
                "informationUri": "https://github.com/kayock/coderaven",
                "rules": list(rules.values())}},
            "originalUriBaseIds": [{"description": {"text": "repository snapshot root"}}],
            "results": results,
            "properties": {
                "snapshotId": data["snapshot"].get("id"),
                "manifestHash": data["snapshot"].get("manifest_hash"),
                "auditMode": data["mode"],
                "note": "status property distinguishes verified vs suspected findings",
            },
        }],
    }
    Path(path).write_text(json.dumps(sarif, indent=2), encoding="utf-8")
    return str(path)
