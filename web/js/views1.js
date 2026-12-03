/* Kayock CodeRaven views, part 1: overview, repositories, new audit,
   active audits, history, findings, explorer. */
"use strict";
window.Views = window.Views || {};

/* ------------------------------- Overview ------------------------------- */
Views.overview = async function (el) {
  const [health, audits, repos, findings] = await Promise.all([
    API.get("/api/health"), API.get("/api/audits?limit=8"),
    API.get("/api/repositories"), API.get("/api/findings?limit=1000")]);
  const counts = health.counts;
  const sev = { critical: 0, high: 0, medium: 0, low: 0, info: 0 };
  findings.findings.forEach(f => { if (sev[f.severity] !== undefined) sev[f.severity]++; });
  const colors = { critical: "#ef4444", high: "#fb923c", medium: "#facc15", low: "#60a5fa", info: "#94a3b8" };
  el.innerHTML = `
    <h1>Overview</h1>
    <p class="sub">Live state of the CodeRaven workspace — every number comes from the local database.</p>
    <div class="grid cols-4">
      <div class="stat purple"><div class="label">Repositories</div><div class="value">${counts.repos}</div></div>
      <div class="stat"><div class="label">Audits</div><div class="value">${counts.jobs}</div></div>
      <div class="stat"><div class="label">Findings</div><div class="value">${counts.findings}</div>
        <div class="hint">${findings.total} total in query window</div></div>
      <div class="stat"><div class="label">Uptime</div><div class="value small">${Math.round(health.uptime_sec)}s</div>
        <div class="hint">v${esc(health.version)}</div></div>
    </div>
    <div class="grid cols-2" style="margin-top:14px">
      <div class="card"><h3>Findings by severity (all jobs)</h3>
        ${Charts.donut(Object.keys(sev).map(k => ({ label: k, value: sev[k], color: colors[k] })), counts.findings)}</div>
      <div class="card"><h3>Recent audits</h3><div class="table-wrap" style="border:none">
        <table><tr><th>Job</th><th>Repo</th><th>Mode</th><th>Status</th><th>Findings</th></tr>
        ${audits.map(a => `<tr><td><a href="#/audit/${a.id}">#${a.id}</a></td><td>${esc(a.repo_name)}</td>
          <td>${esc(a.mode)}</td><td>${jobStatusBadge(a.status)}</td><td>${a.finding_count}</td></tr>`).join("")
          || `<tr><td colspan="5" class="empty">No audits yet — start one under New Audit.</td></tr>`}
        </table></div></div>
    </div>
    <div class="grid cols-2">
      <div class="card"><h3>Quick actions</h3><div class="btn-row">
        <a class="btn primary" href="#/new-audit">New audit</a>
        <a class="btn" href="#/repositories">Import repository</a>
        <a class="btn" href="#/models">Check model providers</a>
        <a class="btn" href="#/health">System health</a></div></div>
      <div class="card"><h3>Honesty notice</h3>
        <p style="color:var(--text-dim);font-size:.86rem;margin:0">
        Coverage metrics measure <b>inspection performed</b>, not defect absence. Findings carry
        status badges: only <b>verified defect</b> items passed independent verification; everything
        else is unconfirmed until verified or adjudicated by a human.</p></div>
    </div>`;
};

/* ----------------------------- Repositories ----------------------------- */
Views.repositories = async function (el, params) {
  const repos = await API.get("/api/repositories");
  el.innerHTML = `
    <h1>Repositories</h1>
    <p class="sub">Local-first storage: imported copies live under data/repos. Original sources are never modified.</p>
    <div class="card"><h3>Import a repository</h3>
      <div class="field-row">
        <div><label>Name</label><input id="repo-name" placeholder="my-project"></div>
        <div><label>Source type</label><select id="repo-type">
          <option value="local">Local directory</option><option value="zip">ZIP archive</option>
          <option value="git">Public git URL (https)</option></select></div>
        <div><label id="repo-src-label">Path on this machine</label><input id="repo-src" placeholder="/path/to/project"></div>
      </div>
      <div id="repo-git-extra" style="display:none" class="field-row">
        <div><label>Branch (optional)</label><input id="repo-branch"></div>
        <div><label>Tag (optional)</label><input id="repo-tag"></div>
        <div><label>Commit (optional)</label><input id="repo-commit"></div>
      </div>
      <label>Notes (optional)</label><input id="repo-notes">
      <div class="btn-row" style="margin-top:12px"><button class="btn primary" id="repo-import">Import & index</button></div>
    </div>
    <div class="table-wrap"><table>
      <tr><th>Name</th><th>Source</th><th>Snapshots</th><th>Audits</th><th>Created</th><th>Actions</th></tr>
      ${repos.map(r => `<tr>
        <td><a href="#/explorer/${r.id}">${esc(r.name)}</a>${r.notes ? `<div style="color:var(--text-faint);font-size:.78rem">${esc(r.notes)}</div>` : ""}</td>
        <td style="font-size:.8rem">${esc(r.source_type)}${r.source_url ? `<div class="mono" style="color:var(--text-faint)">${esc(r.source_url.slice(0, 60))}</div>` : `<div class="mono" style="color:var(--text-faint)">${esc(r.local_path.slice(0, 60))}</div>`}</td>
        <td>${r.snapshot_count}</td><td>${r.audit_count}</td><td>${fmtTime(r.created_at)}</td>
        <td><div class="btn-row">
          <button class="btn small" data-snap="${r.id}" data-repo="${esc(r.name)}">Snapshot</button>
          <button class="btn small danger" data-del="${r.id}">Delete</button></div></td></tr>`).join("")
      || `<tr><td colspan="6" class="empty">No repositories imported yet.</td></tr>`}
    </table></div>`;

  const typeSel = el.querySelector("#repo-type");
  typeSel.onchange = () => {
    const git = typeSel.value === "git";
    el.querySelector("#repo-src-label").textContent = git ? "Git URL (https:// or git@)" : "Path on this machine";
    el.querySelector("#repo-src").placeholder = git ? "https://github.com/owner/repo.git" : "/path/to/project";
    el.querySelector("#repo-git-extra").style.display = git ? "grid" : "none";
  };
  el.querySelector("#repo-import").onclick = () => wrap(async () => {
    const body = { name: el.querySelector("#repo-name").value.trim(),
      source_type: typeSel.value, path: el.querySelector("#repo-src").value.trim(),
      url: el.querySelector("#repo-src").value.trim(),
      branch: el.querySelector("#repo-branch").value.trim() || null,
      tag: el.querySelector("#repo-tag").value.trim() || null,
      commit: el.querySelector("#repo-commit").value.trim() || null,
      notes: el.querySelector("#repo-notes").value.trim() || null };
    if (!body.name || (!body.path && !body.url)) throw new Error("name and source are required");
    const res = await API.post("/api/repositories", body);
    toast(`Imported — repository ${res.repository_id}, snapshot ${res.snapshot_id}`);
    Views.repositories(el);
  });
  el.querySelectorAll("[data-del]").forEach(b => b.onclick = () => wrap(async () => {
    if (!confirm("Remove this repository from CodeRaven? Imported files stay on disk unless you confirm the second prompt.")) return;
    await API.del(`/api/repositories/${b.dataset.del}`);
    if (confirm("Also delete the imported files from data/repos?")) await API.del(`/api/repositories/${b.dataset.del}?delete_files=true`);
    Views.repositories(el);
  }, "Deleted"));
  el.querySelectorAll("[data-snap]").forEach(b => b.onclick = () => wrap(async () => {
    const res = await API.post(`/api/repositories/${b.dataset.snap}/snapshots?label=manual`);
    toast(`Snapshot ${res.snapshot_id} created`);
    Views.repositories(el);
  }));
  if (params && params.highlight) {
    toast(`Imported — repository ${params.highlight}`);
  }
};

/* ------------------------------ New Audit ------------------------------- */
Views.newAudit = async function (el) {
  const [repos, modes, analyzers] = await Promise.all([
    API.get("/api/repositories"), API.get("/api/audit-modes"), API.get("/api/analyzers")]);
  const installed = analyzers.analyzers.filter(a => a.installed);
  el.innerHTML = `
    <h1>New Audit</h1>
    <p class="sub">Choose a repository and an audit mode. Modes select agents, analyzers and scope; you can override everything.</p>
    <div class="card"><h3>Target</h3>
      <div class="field-row">
        <div><label>Repository</label><select id="na-repo">${selOptions(repos, "id", r => r.name)}</select></div>
        <div><label>Provider (optional)</label><input id="na-provider" placeholder="default"></div>
        <div><label>Model (optional)</label><input id="na-model" placeholder="provider default"></div>
      </div>
      <label>Mode</label>
      <select id="na-mode">${modes.modes.map(m => `<option value="${esc(m.key)}">${esc(m.name)} — ${esc(m.scope)}</option>`).join("")}</select>
      <p id="na-mode-desc" style="color:var(--text-dim);font-size:.84rem;margin:8px 0 0"></p>
      <label>Custom objectives (one per line, Custom Audit mode)</label>
      <textarea id="na-objectives" placeholder="e.g. Focus on authentication flows in the payments module"></textarea>
      <div class="field-row">
        <div><label>Agent override (comma-separated, optional)</label><input id="na-agents" placeholder="${esc(modes.roles.slice(0, 2).map(r => r.key).join(", "))}"></div>
        <div><label>Analyzer override (comma-separated, optional)</label><input id="na-analyzers" placeholder="${esc(installed.slice(0, 3).map(a => a.id).join(", "))}"></div>
        <div><label>Max files in AI scope</label><input id="na-maxfiles" type="number" value="400" min="1" max="20000"></div>
      </div>
      <label>Specialist selection</label>
      <select id="na-profile">
        <option value="">Mode default (Full Repository Audit keeps its full specialist list)</option>
        <option value="intelligent_audit">Risk-targeted — fewer specialists, prioritized on this repository's risk signals</option>
        <option value="exhaustive_audit">Exhaustive — every specialist for this mode</option>
      </select>
      <p style="color:var(--text-faint);font-size:.78rem;margin:4px 0 0">Risk-targeted applies to THIS audit only; it never silently shrinks a mode's default specialist list.</p>
      <div class="checkbox-line" style="margin-top:12px">
        <input type="checkbox" id="na-runtests"><label for="na-runtests" style="margin:0">
        Authorize repository test execution (sandboxed: offline by default, resource-limited, isolated copy)</label></div>
      <div class="checkbox-line">
        <input type="checkbox" id="na-verify" checked><label for="na-verify" style="margin:0">
        Enable independent verification of AI findings</label></div>
      <div class="btn-row" style="margin-top:14px"><button class="btn primary" id="na-launch">Launch audit</button>
        <span id="na-launching" style="display:none"><span class="spin"></span></span></div>
    </div>
    <div class="card"><h3>Available agent roles</h3>
      <div class="table-wrap" style="border:none"><table>
        <tr><th>Role</th><th>Focus</th></tr>
        ${modes.roles.map(r => `<tr><td style="white-space:nowrap"><b>${esc(r.title)}</b><div class="mono" style="color:var(--text-faint);font-size:.75rem">${esc(r.key)}</div></td>
          <td style="color:var(--text-dim);font-size:.84rem">${esc(r.focus)}</td></tr>`).join("")}
      </table></div></div>
    <div class="card"><h3>Available analyzers (${installed.length} installed of ${analyzers.analyzers.length})</h3>
      <div class="table-wrap" style="border:none"><table>
        <tr><th>ID</th><th>Status</th><th>Version</th><th>Needs network</th><th>Install hint</th></tr>
        ${analyzers.analyzers.map(a => `<tr><td class="mono">${esc(a.id)}</td>
          <td>${a.installed ? `<span class="badge ok">installed</span>` : `<span class="badge neutral">not installed</span>`}</td>
          <td style="font-size:.8rem">${esc(a.version || "—")}</td>
          <td>${a.needs_network ? `<span class="badge warn">yes</span>` : `<span class="badge neutral">no</span>`}</td>
          <td style="font-size:.8rem;color:var(--text-dim)">${esc(a.install_hint)}</td></tr>`).join("")}
      </table></div></div>`;

  const modeSel = el.querySelector("#na-mode");
  const showDesc = () => {
    const m = modes.modes.find(x => x.key === modeSel.value);
    el.querySelector("#na-mode-desc").textContent = m ? m.description : "";
  };
  modeSel.onchange = showDesc; showDesc();
  el.querySelector("#na-launch").onclick = () => wrap(async () => {
    const objectives = el.querySelector("#na-objectives").value.split("\n").map(s => s.trim()).filter(Boolean);
    const agents = el.querySelector("#na-agents").value.split(",").map(s => s.trim()).filter(Boolean);
    const analyzerOv = el.querySelector("#na-analyzers").value.split(",").map(s => s.trim()).filter(Boolean);
    const body = {
      repository_id: parseInt(el.querySelector("#na-repo").value, 10),
      mode: modeSel.value, objectives: objectives.length ? objectives : null,
      agents: agents.length ? agents : null, analyzers: analyzerOv.length ? analyzerOv : null,
      max_files: parseInt(el.querySelector("#na-maxfiles").value, 10) || null,
      provider: el.querySelector("#na-provider").value.trim() || null,
      model: el.querySelector("#na-model").value.trim() || null,
      run_tests: el.querySelector("#na-runtests").checked,
      verification: el.querySelector("#na-verify").checked,
      review_profile: el.querySelector("#na-profile").value || null,
    };
    const res = await API.post("/api/audits", body);
    toast(`Audit #${res.job_id} queued`);
    location.hash = "#/active";
  }, null);
};

/* ---------------------------- Active Audits ----------------------------- */
Views.active = async function (el) {
  const active = await API.get("/api/audits/active");
  el.innerHTML = `
    <h1>Active Audits</h1>
    <p class="sub">Live progress via server-sent events. Pause/resume/cancel act at stage boundaries; inference calls abort cooperatively.</p>
    <div id="active-list">
    ${active.map(a => `
      <div class="card" id="job-card-${a.id}">
        <div style="display:flex;justify-content:space-between;gap:10px;flex-wrap:wrap">
          <div><b><a href="#/audit/${a.id}">Audit #${a.id}</a></b> — ${esc(a.repo_name)}
            <span class="badge purple">${esc(a.mode)}</span> <span data-status="1">${jobStatusBadge(a.status)}</span>
            <div data-stage="1" style="color:var(--text-faint);font-size:.8rem">stage: ${esc(a.stage || "—")} · started ${fmtTime(a.started_at)}</div></div>
          <div class="btn-row">
            <button class="btn small" data-act="pause" data-job="${a.id}">Pause</button>
            <button class="btn small" data-act="resume" data-job="${a.id}">Resume</button>
            <button class="btn small danger" data-act="cancel" data-job="${a.id}">Cancel</button>
          </div></div>
        <div style="display:flex;align-items:center;gap:12px;margin-top:10px">
          <div class="progress" style="flex:1"><div style="width:${Math.round((a.progress || 0) * 100)}%"></div></div>
          <span class="mono" data-pct="1" style="font-size:.8rem">${Math.round((a.progress || 0) * 100)}%</span></div>
      </div>`).join("") || `<div class="card empty">No active audits.</div>`}
    </div>
    <div id="sse-log-card" class="card" style="display:none"><h3>Live events — job <span id="sse-job"></span></h3>
      <div id="eventlog"></div></div>`;
  el.querySelectorAll("[data-act]").forEach(b => b.onclick = () => wrap(async () => {
    await API.post(`/api/audits/${b.dataset.job}/${b.dataset.act}`);
    toast(`${b.dataset.act} accepted for job ${b.dataset.job}`);
    Views.active(el);
  }, null));
  if (active.length) {
    const jid = active[0].id;
    el.querySelector("#sse-log-card").style.display = "block";
    el.querySelector("#sse-job").textContent = "#" + jid;
    App.attachSSE(jid, el.querySelector("#eventlog"));
  }
  // P0.2: the stage/progress columns are written by the engine DURING each
  // stage; poll them so the operator sees live movement (the 1.1.5 view
  // froze at the last completed stage for the whole run).
  startActivePoll(el);
};

/* keep the active-audit cards current without a full re-render */
let activePoll = null;
function startActivePoll(el) {
  clearInterval(activePoll);
  activePoll = setInterval(async () => {
    if (location.hash !== "#/active" || !document.getElementById("active-list")) {
      clearInterval(activePoll);
      activePoll = null;
      return;
    }
    try {
      const list = await API.get("/api/audits/active");
      if (location.hash !== "#/active") return;
      // IR-037 (1.1.17): an EMPTY active collection no longer terminates
      // monitoring — a job queued one second later must still appear;
      // polling continues while the view is mounted.
      // IR-035 (1.1.17): the poll RECONCILES the card set with the server
      // list — newly queued audits get cards, audits that left the active
      // set (terminal) have their cards removed; 1.1.16 only updated
      // cards that already existed and never removed stale ones.
      const known = new Set(list.map(a => String(a.id)));
      const rendered = [...document.querySelectorAll("[id^='job-card-']")]
        .map(c => c.id.replace("job-card-", ""))
        .filter(id => !id.includes(" "));
      const added = [...known].filter(id => !rendered.includes(id));
      const removed = rendered.filter(id => !known.has(id));
      if (added.length || removed.length) {
        if (list.length) { Views.active(el); return; }
        const container = document.getElementById("active-list");
        if (container && removed.length && !list.length) {
          container.innerHTML = `<div class="card empty">No active audits.</div>`;
        }
        if (!list.length) return;  // keep polling on empty (IR-037)
      }
      for (const a of list) {
        const card = document.getElementById(`job-card-${a.id}`);
        if (!card) continue;
        const stageEl = card.querySelector("[data-stage]");
        if (stageEl) stageEl.textContent = `stage: ${a.stage || "—"} · started ${fmtTime(a.started_at)}`;
        const bar = card.querySelector(".progress > div");
        const pct = Math.round((a.progress || 0) * 100);
        if (bar) bar.style.width = pct + "%";
        const pctEl = card.querySelector("[data-pct]");
        if (pctEl) pctEl.textContent = pct + "%";
        const stEl = card.querySelector("[data-status]");
        if (stEl) stEl.innerHTML = jobStatusBadge(a.status);
      }
    } catch (e) { /* transient network error — keep polling */ }
  }, 4000);
}

/* ---------------------------- Audit History ----------------------------- */
Views.history = async function (el) {
  const audits = await API.get("/api/audits?limit=200");
  el.innerHTML = `
    <h1>Audit History</h1>
    <p class="sub">Every audit job with its outcome. Click a job for its full report view.</p>
    <div class="table-wrap"><table>
      <tr><th>Job</th><th>Repository</th><th>Mode</th><th>Status</th><th>Progress</th>
          <th>Findings</th><th>Created</th><th>Finished</th><th></th></tr>
      ${audits.map(a => `<tr>
        <td><a href="#/audit/${a.id}">#${a.id}</a></td><td>${esc(a.repo_name)}</td>
        <td>${esc(a.mode)}</td><td>${jobStatusBadge(a.status)}</td>
        <td style="min-width:100px"><div class="progress"><div style="width:${Math.round((a.progress || 0) * 100)}%"></div></div></td>
        <td>${a.finding_count}</td><td>${fmtTime(a.created_at)}</td><td>${fmtTime(a.finished_at)}</td>
        <td>${a.error ? `<span class="badge err" title="${esc(a.error)}">error</span>` : ""}</td></tr>`).join("")
      || `<tr><td colspan="9" class="empty">No audits recorded yet.</td></tr>`}
    </table></div>`;
};

/* ------------------------------ Audit detail ---------------------------- */
Views.audit = async function (el, params) {
  const jid = params[0];
  const [job, summary, coverage, agents, tests, reports, inference] = await Promise.all([
    API.get(`/api/audits/${jid}`), API.get(`/api/audits/${jid}/summary`),
    API.get(`/api/audits/${jid}/coverage`), API.get(`/api/audits/${jid}/agents`),
    API.get(`/api/audits/${jid}/tests`).catch(() => []),
    API.get(`/api/audits/${jid}/reports`).catch(() => []),
    API.get(`/api/audits/${jid}/inference`).catch(() => null)]);
  const s = summary.summary || {};
  const cov = coverage;
  const diag = inference || null;
  const diagBad = diag && (diag.failed_attempts > 0);
  const diagHtml = !diag ? "" : `
    <div class="card" ${diagBad ? 'style="border-color:var(--warn)"' : ""}>
      <h3>Inference diagnostics</h3>
      <div style="font-size:.85rem;margin-bottom:6px">
        attempts recorded: <b>${diag.recent_attempts.length}</b> ·
        failed: <b>${diag.failed_attempts}</b> ·
        timeouts (deadline expiry — <b>not retried</b> in 1.1.6): <b>${diag.timeout_attempts}</b>
      </div>
      ${diag.recent_attempts.length ? `<div class="table-wrap"><table>
        <tr><th>Provider</th><th>Model</th><th>Prompt tokens</th><th>Completion tokens</th><th>Kind</th></tr>
        ${diag.recent_attempts.slice(0, 12).map(a => `<tr>
          <td class="mono">${esc(a.provider)}</td><td class="mono">${esc(a.model)}</td>
          <td>${a.prompt_tokens}</td><td>${a.completion_tokens}</td>
          <td>${a.kind === "timeout" ? '<span class="badge err">timeout</span>' : esc(a.kind || "")}</td></tr>`).join("")}
      </table></div>` : `<div class="empty">No inference attempts recorded.</div>`}
    </div>`;
  el.innerHTML = `
    <h1>Audit #${jid} <span class="badge purple">${esc(job.mode)}</span> ${jobStatusBadge(job.status)}</h1>
    <p class="sub">${esc(job.repo_name)} · snapshot ${esc(job.snapshot_id || "—")} ·
      stage <b>${esc(job.stage || "—")}</b> (${Math.round((job.progress || 0) * 100)}%) ·
      completed stages: ${esc((job.completed_stages || []).join(", ") || "none yet")}</p>
    ${diagBad ? `<div class="card" style="border-color:var(--warn)"><b>Inference problems:</b>
      ${diag.timeout_attempts} timeout(s), ${diag.failed_attempts - diag.timeout_attempts} other failure(s).
      Timeouts are per-request deadline expiries and are NOT retried; failed batches leave the
      remaining work queued — use "Recover remaining work" below to process it.</div>` : ""}
    ${job.error ? `<div class="card" style="border-color:var(--err)"><b>Error:</b> <span class="mono">${esc(job.error)}</span></div>` : ""}
    ${["completed", "failed", "cancelled"].includes(job.status) && job.remaining_work_items > 0
      ? `<div class="card" style="border-color:var(--warn)"><b>Incomplete audit:</b>
         ${job.remaining_work_items} work item(s) never reached a model (failed batches or a stopped queue).
         <button class="btn small primary" id="recover-btn" data-job="${jid}">Recover remaining work</button>
         <span id="recover-msg"></span>
         <div style="color:var(--text-faint);font-size:.8rem;margin-top:6px">Recovery continues THIS audit: completed batches, findings, verification records and token accounting are preserved; only the remaining items run, then verification and dedup re-run over the combined results.</div></div>`
      : ""}
    ${diagHtml}
    <div class="grid cols-4">
      <div class="stat"><div class="label">Total findings</div><div class="value">${job.findings_total}</div></div>
      <div class="stat"><div class="label">Verified defects</div><div class="value">${job.findings_verified}</div></div>
      <div class="stat"><div class="label">Completeness</div><div class="value small">${esc(s.completeness || "pending")}</div></div>
      <div class="stat"><div class="label">AI coverage</div><div class="value small">${Views._covPct(cov)}</div></div>
    </div>
    <div class="grid cols-2" style="margin-top:14px">
      <div class="card"><h3>Coverage summary</h3>${Views._covTables(cov)}</div>
      <div class="card"><h3>Agent runs</h3>${agents.length ? `<div class="table-wrap" style="border:none"><table>
        <tr><th>Agent</th><th>Model</th><th>Status</th><th>Calls</th><th>Tokens</th><th>Elapsed</th></tr>
        ${agents.map(a => `<tr><td>${esc(a.agent_role)}${a.error ? ` <span class="badge err" title="${esc(a.error)}">error</span>` : ""}</td>
          <td class="mono" style="font-size:.8rem">${esc(a.provider)}/${esc(a.model)}</td>
          <td>${jobStatusBadge(a.status)}</td><td>${a.calls}</td><td>${a.prompt_tokens}/${a.completion_tokens}</td>
          <td>${a.duration_sec != null ? Math.round(a.duration_sec) + "s" : "—"}</td></tr>`).join("")}
      </table></div>` : `<div class="empty">No AI agents ran${summary && !s.verifier_available ? " (no model configured — deterministic analyzers only)" : ""}.</div>`}</div>
    </div>
    <div class="card"><h3>Severity distribution</h3>${s.by_severity ? Charts.hbars(
      Object.entries(s.by_severity).filter(([, v]) => v > 0).map(([k, v]) => ({ label: k, value: v,
        color: { critical: "#ef4444", high: "#fb923c", medium: "#facc15", low: "#60a5fa", info: "#94a3b8" }[k] })))
      : `<div class="empty">No severity data yet.</div>`}</div>
    ${summary && summary.qualification && summary.qualification.verdict ? `
      <div class="card"><h3>Release qualification</h3>
        <div class="badge ${summary.qualification.verdict.includes("qualified") && !summary.qualification.verdict.includes("not") ? "ok" : "err"}" style="font-size:.9rem">${esc(summary.qualification.verdict.toUpperCase().replace(/_/g, " "))}</div>
        <p style="color:var(--text-dim)">${esc(summary.qualification.rationale)}</p></div>` : ""}
    ${tests && tests.length ? `<div class="card"><h3>Test runs</h3><div class="table-wrap" style="border:none"><table>
        <tr><th>Framework</th><th>Tier</th><th>Exit</th><th>Total</th><th>Passed</th><th>Failed</th><th>Skipped</th><th>Sandbox</th></tr>
        ${tests.map(t => `<tr><td>${esc(t.framework)}</td><td>${esc(t.tier)}</td><td>${t.exit_code}</td>
          <td>${t.total ?? "—"}</td><td>${t.passed ?? "—"}</td><td>${t.failed ?? "—"}</td>
          <td>${t.skipped ?? "—"}</td><td>${esc(t.sandbox_mode || "—")}</td></tr>`).join("")}
      </table></div>
      <p style="color:var(--text-faint);font-size:.8rem">Passing tests are evidence the suite ran, not proof that all functionality works.</p></div>` : ""}
    <div class="card"><h3>Reports</h3><div class="btn-row">
      <button class="btn primary" id="gen-reports">Generate all formats</button>
      <span id="report-status"></span></div>
      <div id="report-links" style="margin-top:10px">${reports.map(r => `
        <a class="btn small" href="/api/reports/${r.id}/download">${esc(r.format)} <span style="color:var(--text-faint)">(${r.sha256 ? r.sha256.slice(0, 8) : ""})</span></a>`).join("") || ""}</div>
    </div>
    <div class="card"><h3>Event history</h3><div id="eventlog"></div></div>`;
  el.querySelector("#gen-reports").onclick = () => wrap(async () => {
    el.querySelector("#report-status").innerHTML = `<span class="spin"></span>`;
    const res = await API.post(`/api/audits/${jid}/reports`);
    const ok = res.generated.filter(g => g.path).length;
    el.querySelector("#report-status").textContent = ` ${ok} format(s) generated`;
    Views.audit(el, params);
  }, null);
  App.attachSSE(jid, el.querySelector("#eventlog"));
  const recoverBtn = el.querySelector("#recover-btn");
  if (recoverBtn) recoverBtn.onclick = () => wrap(async () => {
    recoverBtn.disabled = true;
    try {
      await API.post(`/api/audits/${recoverBtn.dataset.job}/recover`);
      toast("recovery accepted — remaining work re-queued");
      Views.audit(el, params);
    } catch (e) {
      const msg = el.querySelector("#recover-msg");
      if (msg) msg.textContent = " recovery refused: " + (e.message || "no remaining work");
      recoverBtn.disabled = false;
    }
  }, null);
};

Views._covPct = function (cov) {
  if (!cov || !cov.total_files) return "0%";
  const ai = cov.ai || {};
  const examined = (ai.fully_examined || 0) + (ai.partially_examined || 0);
  return Math.round(100 * examined / cov.total_files) + "%";
};
Views._covTables = function (cov) {
  if (!cov || !cov.total_files) return `<div class="empty">Coverage initializes when the audit starts.</div>`;
  const row = (name, data) => `<tr><td><b>${name}</b></td><td>${Object.entries(data || {})
    .filter(([, v]) => v > 0).map(([k, v]) => `${esc(k.replace(/_/g, " "))}: <b>${v}</b>`).join(" · ") || "—"}</td></tr>`;
  return `<div class="table-wrap" style="border:none"><table>
    <tr><th>Dimension</th><th>States (files)</th></tr>
    ${row("AI inspection", cov.ai)}${row("Static analysis", cov.static)}${row("Test execution", cov.test)}
  </table></div>
  <details style="margin-top:8px"><summary style="color:var(--text-dim);cursor:pointer;font-size:.82rem">What these metrics measure</summary>
  <div style="color:var(--text-dim);font-size:.8rem;margin-top:6px">${Object.entries(cov.definitions || {})
    .map(([k, v]) => `<p style="margin:4px 0"><b>${esc(k)}</b> — ${esc(v)}</p>`).join("")}</div></details>`;
};

/* ------------------------------- Findings ------------------------------- */
Views.findings = async function (el, params) {
  const jid = params && params[0];
  const [vocab, jobs] = await Promise.all([
    API.get("/api/meta/finding-vocab"), API.get("/api/audits?limit=100")]);
  el.innerHTML = `
    <h1>Findings</h1>
    <p class="sub">Filter across all audits. Status shows the verification pipeline state.</p>
    <div class="card"><div class="field-row">
      <div><label>Audit job</label><select id="f-job"><option value="">All</option>
        ${jobs.map(j => `<option value="${j.id}" ${String(jid) === String(j.id) ? "selected" : ""}>#${j.id} — ${esc(j.repo_name)} (${esc(j.mode)})</option>`).join("")}</select></div>
      <div><label>Severity</label><select id="f-sev"><option value="">All</option>
        ${vocab.severities.map(s => `<option>${s}</option>`).join("")}</select></div>
      <div><label>Status</label><select id="f-status"><option value="">All</option>
        ${vocab.statuses.map(s => `<option value="${s}">${esc(s.replace(/_/g, " "))}</option>`).join("")}</select></div>
      <div><label>Origin</label><select id="f-origin"><option value="">All</option>
        <option value="ai">ai agent</option><option value="analyzer">analyzer</option></select></div>
      <div><label>File contains</label><input id="f-file"></div>
      <div><label>Text search</label><input id="f-q"></div>
    </div>
    <div class="btn-row" style="margin-top:12px"><button class="btn primary" id="f-apply">Apply filters</button></div></div>
    <div id="findings-table"><div class="empty">Loading…</div></div>`;
  const load = async () => {
    const q = new URLSearchParams();
    if (el.querySelector("#f-job").value) q.set("job_id", el.querySelector("#f-job").value);
    if (el.querySelector("#f-sev").value) q.set("severity", el.querySelector("#f-sev").value);
    if (el.querySelector("#f-status").value) q.set("status", el.querySelector("#f-status").value);
    if (el.querySelector("#f-origin").value) q.set("origin_type", el.querySelector("#f-origin").value);
    if (el.querySelector("#f-file").value) q.set("file", el.querySelector("#f-file").value);
    if (el.querySelector("#f-q").value) q.set("q", el.querySelector("#f-q").value);
    q.set("limit", "300");
    const res = await API.get(`/api/findings?${q}`);
    el.querySelector("#findings-table").innerHTML = `
      <p style="color:var(--text-dim);font-size:.84rem">${res.total} finding(s)</p>
      <div class="table-wrap"><table>
      <tr><th>Sev</th><th>Title</th><th>Location</th><th>Status</th><th>Origin</th><th>Job</th></tr>
      ${res.findings.map(f => `<tr data-fid="${f.id}" style="cursor:pointer">
        <td>${sevBadge(f.severity)}</td><td>${esc(f.title)}</td>
        <td class="mono" style="font-size:.78rem">${esc(f.file_path)}:${f.line_start ?? "?"}</td>
        <td>${statusBadge(f.status)}</td>
        <td style="font-size:.8rem">${esc(f.origin_type)}:${esc(f.origin_agent || f.origin_tool || "")}</td>
        <td><a href="#/audit/${f.job_id}">#${f.job_id}</a></td></tr>`).join("")
      || `<tr><td colspan="6" class="empty">No findings match the filters.</td></tr>`}
      </table></div>`;
    el.querySelectorAll("[data-fid]").forEach(tr => tr.onclick = () => Views._findingDrawer(tr.dataset.fid));
  };
  el.querySelector("#f-apply").onclick = load;
  await load();
};

Views._findingDrawer = async function (fid) {
  const f = await API.get(`/api/findings/${fid}`);
  const drawer = document.getElementById("drawer");
  const vocab = await API.get("/api/meta/finding-vocab");
  const ver = f.verification || {};
  const det = ver.deterministic || {};
  const ai = ver.ai || {};
  drawer.innerHTML = `
    <button class="close" onclick="document.getElementById('drawer').classList.remove('open')">✕</button>
    <h1 style="font-size:1.15rem">${esc(f.title)}</h1>
    <p>${sevBadge(f.severity)} ${statusBadge(f.status)} <span class="badge neutral">${esc(f.uid)}</span></p>
    <dl class="kv">
      <dt>Location</dt><dd class="mono">${esc(f.file_path)}:${f.line_start ?? "?"}${f.line_end ? "-" + f.line_end : ""}</dd>
      <dt>Category</dt><dd>${esc(f.category || "—")}</dd>
      <dt>Confidence</dt><dd>${Math.round((f.confidence || 0) * 100)}%</dd>
      <dt>Origin</dt><dd>${esc(f.origin_type)}:${esc(f.origin_agent || f.origin_tool || "")}</dd>
      <dt>Snapshot</dt><dd>#${f.snapshot_id}</dd>
      ${f.merged_count ? `<dt>Merged</dt><dd>${f.merged_count} duplicate(s) folded in</dd>` : ""}
    </dl>
    ${f.evidence ? `<h2 style="margin-top:16px">Evidence (as reported)</h2><pre class="evidence">${esc(f.evidence)}</pre>` : ""}
    ${f.source_excerpt ? `<h2>Actual source (from snapshot)</h2><pre class="evidence">${esc(f.source_excerpt)}</pre>` : ""}
    ${f.explanation ? `<h2>Explanation</h2><p style="font-size:.9rem">${esc(f.explanation)}</p>` : ""}
    ${f.impact ? `<h2>Impact</h2><p style="font-size:.9rem">${esc(f.impact)}</p>` : ""}
    ${f.reproduction ? `<h2>Reproduction</h2><p style="font-size:.9rem">${esc(f.reproduction)}</p>` : ""}
    ${f.repair_recommendation ? `<h2>Recommended repair</h2><p style="font-size:.9rem">${esc(f.repair_recommendation)}</p>` : ""}
    ${f.regression_test ? `<h2>Suggested regression test</h2><p style="font-size:.9rem">${esc(f.regression_test)}</p>` : ""}
    <h2>Verification</h2>
    <dl class="kv">
      <dt>Verification available</dt><dd>${ver.verification_available ? "yes" : "no — " + esc(ver.conclusion || "not yet verified")}</dd>
      <dt>Location valid</dt><dd>${det.location_valid === undefined ? "—" : det.location_valid}</dd>
      <dt>Evidence in source</dt><dd>${det.evidence_in_source === undefined ? "—" : det.evidence_in_source}</dd>
      <dt>Guards near site</dt><dd>${esc((det.guards_found || []).join(", ") || "none found")}</dd>
      ${ai.verdict ? `<dt>AI verdict</dt><dd><b>${esc(ai.verdict)}</b> (${Math.round((ai.confidence || 0) * 100)}%)</dd>
        <dt>Reasoning</dt><dd style="font-size:.85rem">${esc(ai.reasoning || "")}</dd>` : ""}
    </dl>
    <h2>Actions</h2>
    <label>Set status (human adjudication)</label>
    <div class="btn-row">
      <select id="fd-status" style="max-width:240px">${vocab.statuses.map(s =>
        `<option value="${s}" ${s === f.status ? "selected" : ""}>${esc(s.replace(/_/g, " "))}</option>`).join("")}</select>
      <button class="btn small" id="fd-set">Apply status</button>
    </div>
    <div class="btn-row" style="margin-top:12px">
      <button class="btn small" id="fd-verify">Re-run independent verification</button>
      <button class="btn small" id="fd-repair">Propose repair patch (AI)</button>
      <span id="fd-busy"></span>
    </div>
    <div id="fd-patch"></div>`;
  drawer.classList.add("open");
  drawer.querySelector("#fd-set").onclick = () => wrap(async () => {
    await API.post(`/api/findings/${fid}/status`, { status: drawer.querySelector("#fd-status").value });
    toast("Status updated"); Views._findingDrawer(fid);
  }, null);
  drawer.querySelector("#fd-verify").onclick = () => wrap(async () => {
    drawer.querySelector("#fd-busy").innerHTML = `<span class="spin"></span>`;
    const res = await API.post(`/api/findings/${fid}/verify`);
    drawer.querySelector("#fd-busy").textContent = "";
    toast(`Verification result: ${res.status}`);
    Views._findingDrawer(fid);
  }, null);
  drawer.querySelector("#fd-repair").onclick = () => wrap(async () => {
    drawer.querySelector("#fd-busy").innerHTML = `<span class="spin"></span>`;
    const res = await API.post(`/api/findings/${fid}/repair`, {});
    drawer.querySelector("#fd-busy").textContent = "";
    const patch = await API.get(`/api/patches/${res.patch_id}`);
    drawer.querySelector("#fd-patch").innerHTML = `
      <h2>Proposed patch #${res.patch_id} <span class="badge neutral">${esc(patch.status)}</span></h2>
      <pre class="evidence">${esc(patch.diff)}</pre>
      <div class="btn-row">
        <a class="btn small" href="/api/patches/${res.patch_id}/raw" download="patch-${res.patch_id}.diff">Download .diff</a>
        <button class="btn small danger" id="fd-apply">Apply to isolated copy</button>
      </div>`;
    drawer.querySelector("#fd-apply").onclick = () => wrap(async () => {
      if (!confirm("Apply this patch to an ISOLATED working copy? The original repository is never modified.")) return;
      const r2 = await API.post(`/api/patches/${res.patch_id}/apply?approve=true`);
      toast(r2.applied ? "Applied to isolated copy: " + r2.working_copy : "Apply failed: " + (r2.error || r2.status));
    }, null);
  }, null);
};

/* --------------------------- Repository Explorer ------------------------ */
Views.explorer = async function (el, params) {
  const repos = await API.get("/api/repositories");
  const rid = params && params[0] ? params[0] : (repos[0] && repos[0].id);
  if (!rid) { el.innerHTML = `<h1>Repository Explorer</h1><div class="card empty">Import a repository first.</div>`; return; }
  const files = await API.get(`/api/repositories/${rid}/files?limit=2000`);
  el.innerHTML = `
    <h1>Repository Explorer</h1>
    <p class="sub">Read-only file browser over the latest immutable snapshot, with extracted symbols.</p>
    <div class="grid" style="grid-template-columns:320px 1fr;align-items:start" id="exp-grid">
      <div class="card" style="max-height:70vh;overflow-y:auto">
        <input id="exp-filter" placeholder="Filter paths…">
        <div id="exp-list" style="margin-top:10px"></div></div>
      <div class="card"><div id="exp-view"><div class="empty">Select a file.</div></div></div>
    </div>`;
  const listEl = el.querySelector("#exp-list");
  const renderList = (filter) => {
    const rows = files.files.filter(f => !filter || f.path.includes(filter)).slice(0, 400);
    listEl.innerHTML = rows.map(f => `
      <div class="exp-file" data-path="${esc(f.path)}" style="padding:4px 6px;border-radius:6px;cursor:pointer;font-family:var(--mono);font-size:.76rem">
        ${esc(f.path)} <span style="color:var(--text-faint)">${f.language || ""}</span></div>`).join("")
      || `<div class="empty">No files match.</div>`;
    listEl.querySelectorAll("[data-path]").forEach(d => d.onclick = () => {
      listEl.querySelectorAll(".exp-file").forEach(x => x.style.background = "");
      d.style.background = "var(--accent-dim)";
      loadFile(d.dataset.path);
    });
  };
  const loadFile = async (path) => {
    el.querySelector("#exp-view").innerHTML = `<span class="spin"></span>`;
    const res = await API.get(`/api/repositories/${rid}/file?path=${encodeURIComponent(path)}`);
    el.querySelector("#exp-view").innerHTML = `
      <h3 class="mono" style="font-size:.9rem">${esc(path)}</h3>
      ${res.symbols && res.symbols.length ? `<p style="color:var(--text-dim);font-size:.8rem">Symbols: ${
        res.symbols.map(s => `${esc(s.kind)} ${esc(s.name)}(${s.line_start})`).join(" · ")}</p>` : ""}
      <pre class="evidence" style="max-height:60vh">${esc(res.content)}</pre>`;
  };
  el.querySelector("#exp-filter").oninput = (e) => renderList(e.target.value);
  renderList("");
  const first = listEl.querySelector("[data-path]");
  if (first) first.click();
};
