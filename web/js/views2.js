/* Kayock CodeRaven views, part 2: architecture, agent activity, coverage matrix,
   verification, regression, qualification, models, analyzers, github, reports,
   settings, health. */
"use strict";
window.Views = window.Views || {};

/* --------------------------- Architecture Map --------------------------- */
Views.architecture = async function (el) {
  const repos = await API.get("/api/repositories");
  const rid = repos[0] && repos[0].id;
  if (!rid) { el.innerHTML = `<h1>Architecture Map</h1><div class="card empty">Import a repository first.</div>`; return; }
  const arch = await API.get(`/api/repositories/${rid}/architecture`);
  const comps = Object.entries(arch.components).sort((a, b) => b[1].files - a[1].files).slice(0, 40);
  const cols = Math.min(6, Math.max(2, Math.ceil(Math.sqrt(comps.length))));
  const W = 1000, H = Math.max(320, Math.ceil(comps.length / cols) * 130 + 60);
  const pos = comps.map(([name, c], i) => ({
    name, x: (i % cols) * (W / cols) + W / cols / 2,
    y: Math.floor(i / cols) * 130 + 80, c }));
  const nodeByName = Object.fromEntries(pos.map(p => [p.name, p]));
  const edges = arch.edges.slice(0, 300).map(e => {
    const a = e.from.split("/")[0], b = e.to.split("/")[0];
    return nodeByName[a] && nodeByName[b] && a !== b ? { from: nodeByName[a], to: nodeByName[b] } : null;
  }).filter(Boolean);
  el.innerHTML = `
    <h1>Architecture Map</h1>
    <p class="sub">Component graph derived from the import/dependency index (${arch.total_files} files, ${arch.total_edges} internal edges). Cross-component edges drawn in purple.</p>
    <div class="card" style="overflow-x:auto">
      <svg viewBox="0 0 ${W} ${H}" width="100%" style="max-width:${W}px" role="img" aria-label="architecture graph">
        ${edges.map(e => `<line x1="${e.from.x}" y1="${e.from.y}" x2="${e.to.x}" y2="${e.to.y}"
            stroke="#8b5cf6" stroke-width="0.6" opacity="0.35"/>`).join("")}
        ${pos.map(p => `<g>
          <rect x="${p.x - 62}" y="${p.y - 24}" width="124" height="52" rx="10" fill="#1e1e28" stroke="#8b5cf6" stroke-width="1.2"/>
          <text x="${p.x}" y="${p.y - 4}" text-anchor="middle" fill="#e6e6ee" font-size="12" font-weight="600">${esc(p.name.slice(0, 16))}</text>
          <text x="${p.x}" y="${p.y + 14}" text-anchor="middle" fill="#9b9baa" font-size="10">${p.c.files} files · out ${p.c.edges_out} · in ${p.c.edges_in}</text>
        </g>`).join("")}
      </svg></div>
    <div class="card"><h3>Component coupling table</h3><div class="table-wrap" style="border:none"><table>
      <tr><th>Component</th><th>Files</th><th>Edges out</th><th>Edges in</th></tr>
      ${comps.map(([name, c]) => `<tr><td class="mono">${esc(name)}</td><td>${c.files}</td>
        <td>${c.edges_out}</td><td>${c.edges_in}</td></tr>`).join("")}
    </table></div></div>`;
};

/* ---------------------------- Agent Activity ---------------------------- */
Views.agents = async function (el) {
  const jobs = await API.get("/api/audits?limit=50");
  if (!jobs.length) { el.innerHTML = `<h1>Agent Activity</h1><div class="card empty">Run an audit first.</div>`; return; }
  const jid = jobs[0].id;
  const [runs, events] = await Promise.all([
    API.get(`/api/audits/${jid}/agents`), API.get(`/api/audits/${jid}/events/recent?limit=300`)]);
  el.innerHTML = `
    <h1>Agent Activity</h1>
    <p class="sub">Agent runs for audit #${jid}. Multiple roles can share one model sequentially; concurrency is provider-bounded.</p>
    <div class="card"><h3>Runs</h3>${runs.length ? `<div class="table-wrap" style="border:none"><table>
      <tr><th>Agent</th><th>Provider/Model</th><th>Status</th><th>Calls</th><th>Prompt tokens</th><th>Completion</th><th>Duration</th><th>Error</th></tr>
      ${runs.map(r => `<tr><td><b>${esc(r.agent_role)}</b></td>
        <td class="mono" style="font-size:.78rem">${esc(r.provider)}/${esc(r.model)}</td>
        <td>${jobStatusBadge(r.status)}</td><td>${r.calls}</td><td>${r.prompt_tokens}</td>
        <td>${r.completion_tokens}</td>
        <td>${r.started_at && r.finished_at ? Math.round(r.finished_at - r.started_at) + "s" : "—"}</td>
        <td style="color:var(--err);font-size:.78rem">${esc(r.error || "")}</td></tr>`).join("")}
    </table></div>` : `<div class="empty">No agent runs recorded${runs.length === 0 ? " for this job" : ""}.</div>`}</div>
    <div class="card"><h3>Timeline (agent events)</h3><div id="eventlog"></div></div>`;
  const log = el.querySelector("#eventlog");
  events.events.filter(e => e.agent).slice(-120).forEach(e => {
    log.innerHTML += `<div class="ev ${esc(e.level)}"><span class="t">${fmtTime(e.ts)}</span>
      <span class="agent">${esc(e.agent)}</span>${esc(e.message)}</div>`;
  });
  if (!log.innerHTML) log.innerHTML = `<div class="empty">No agent events yet.</div>`;
};

/* --------------------------- Coverage Matrix ---------------------------- */
Views.coverage = async function (el) {
  const jobs = await API.get("/api/audits?limit=50");
  if (!jobs.length) { el.innerHTML = `<h1>Coverage Matrix</h1><div class="card empty">Run an audit first.</div>`; return; }
  el.innerHTML = `
    <h1>Coverage Matrix</h1>
    <p class="sub">Which agents examined which files, with per-dimension states. AI, static and test coverage are tracked independently.</p>
    <div class="card"><label>Audit job</label><select id="cov-job">
      ${jobs.map(j => `<option value="${j.id}">#${j.id} — ${esc(j.repo_name)} (${esc(j.mode)}, ${esc(j.status)})</option>`).join("")}</select>
    <div id="cov-body" style="margin-top:14px"></div></div>`;
  const load = async () => {
    const jid = el.querySelector("#cov-job").value;
    const [summary, matrix] = await Promise.all([
      API.get(`/api/audits/${jid}/coverage`), API.get(`/api/audits/${jid}/coverage/matrix?limit=400`)]);
    el.querySelector("#cov-body").innerHTML = `
      ${Views._covTables(summary)}
      <h2>Matrix (files × agents)</h2>
      <div class="table-wrap matrix" style="max-height:60vh;overflow:auto"><table>
        <tr><th>File</th><th>AI state</th><th>Agents</th><th>Static</th><th>Test</th></tr>
        ${matrix.files.map(f => `<tr>
          <td class="mono" style="font-size:.76rem">${esc(f.path)}</td>
          <td class="state-${esc(f.ai_state)}" style="font-size:.74rem;padding:5px 8px">${esc(f.ai_state.replace(/_/g, " "))}</td>
          <td style="font-size:.76rem">${f.agents.map(a => `<span class="badge purple">${esc(a)}</span>`).join(" ") || "—"}</td>
          <td class="state-${esc(f.static_state)}" style="font-size:.74rem;padding:5px 8px">${esc(f.static_state.replace(/_/g, " "))}</td>
          <td class="state-${esc(f.test_state)}" style="font-size:.74rem;padding:5px 8px">${esc(f.test_state.replace(/_/g, " "))}</td></tr>`).join("")}
      </table></div>
      <p style="color:var(--text-faint);font-size:.8rem">Agents used: ${Object.entries(matrix.agents_used)
        .map(([a, n]) => `${esc(a)} (${n} files)`).join(", ") || "none"}</p>`;
  };
  el.querySelector("#cov-job").onchange = load;
  await load();
};

/* -------------------------- Verification Center ------------------------- */
Views.verification = async function (el) {
  const findings = await API.get("/api/findings?origin_type=ai&limit=200");
  const [jobs, vocab] = await Promise.all([API.get("/api/audits?limit=50"),
    API.get("/api/meta/finding-vocab")]);
  el.innerHTML = `
    <h1>Verification Center</h1>
    <p class="sub">Independent verification state for AI-generated findings. AI agreement is never treated as proof — each verdict cites actual source.</p>
    <div class="card"><h3>How verification works</h3>
      <p style="color:var(--text-dim);font-size:.86rem">Deterministic checks always run: location validation against the snapshot,
      evidence-vs-source comparison, guard-pattern search, test lookup. AI verification (when a model is configured) re-inspects
      source, callers and tests, then returns confirmed / refuted / inconclusive. Findings that cannot be verified keep their
      suspected status; high-severity unverified findings require human review.</p></div>
    <div class="table-wrap"><table>
      <tr><th>Finding</th><th>Severity</th><th>Status</th><th>Location</th><th>Job</th></tr>
      ${findings.findings.map(f => `<tr data-fid="${f.id}" style="cursor:pointer">
        <td>${esc(f.title)}</td><td>${sevBadge(f.severity)}</td><td>${statusBadge(f.status)}</td>
        <td class="mono" style="font-size:.78rem">${esc(f.file_path)}:${f.line_start ?? "?"}</td>
        <td>#${f.job_id}</td></tr>`).join("") || `<tr><td colspan="5" class="empty">No AI findings recorded yet.</td></tr>`}
    </table></div>`;
  el.querySelectorAll("[data-fid]").forEach(tr => tr.onclick = () => Views._findingDrawer(tr.dataset.fid));
};

/* -------------------------- Regression Testing -------------------------- */
Views.regression = async function (el) {
  const jobs = await API.get("/api/audits?limit=50");
  const completed = jobs.filter(j => j.status === "completed");
  el.innerHTML = `
    <h1>Regression Testing</h1>
    <p class="sub">Run a Regression Audit comparing a baseline audit/snapshot with the current version; inspect comparisons and executed test runs.</p>
    <div class="card"><h3>Launch regression audit</h3>
      <div class="field-row">
        <div><label>Repository</label><select id="rg-repo">${selOptions(await API.get("/api/repositories"), "id", r => r.name)}</select></div>
        <div><label>Baseline audit (previous version)</label><select id="rg-base">
          ${completed.map(j => `<option value="${j.id}">#${j.id} — ${esc(j.repo_name)}</option>`).join("") || "<option value=''>none yet</option>"}</select></div>
      </div>
      <div class="btn-row" style="margin-top:12px"><button class="btn primary" id="rg-launch">Launch regression audit</button></div>
      <p style="color:var(--text-faint);font-size:.8rem;margin-top:8px">Without a baseline, the audit falls back to git-diff changed files (or all files).</p></div>
    <div class="card"><h3>Test runs across audits</h3><div id="rg-tests"><div class="empty">Select an audit to inspect its test runs.</div></div></div>`;
  el.querySelector("#rg-launch").onclick = () => wrap(async () => {
    const base = el.querySelector("#rg-base").value;
    const res = await API.post("/api/audits", {
      repository_id: parseInt(el.querySelector("#rg-repo").value, 10), mode: "regression_audit",
      previous_job_id: base ? parseInt(base, 10) : null,
      baseline_job_id: base ? parseInt(base, 10) : null });
    toast(`Regression audit #${res.job_id} queued`);
    location.hash = "#/active";
  }, null);
};

/* ------------------------ Release Qualification ------------------------- */
Views.qualification = async function (el) {
  const jobs = await API.get("/api/audits?limit=50");
  const quals = [];
  for (const j of jobs.filter(x => x.status === "completed").slice(0, 10)) {
    const s = await API.get(`/api/audits/${j.id}/summary`).catch(() => null);
    if (s && s.qualification && s.qualification.verdict) {
      quals.push({ job: j, q: s.qualification });
    }
  }
  el.innerHTML = `
    <h1>Release Qualification</h1>
    <p class="sub">Rule-based verdicts with a published decision table (see docs/USER_MANUAL.md). No numeric quality scores are manufactured.</p>
    <div class="card"><h3>Launch qualification audit</h3>
      <div class="field-row"><div><label>Repository</label><select id="q-repo">${selOptions(await API.get("/api/repositories"), "id", r => r.name)}</select></div>
      <div><label>Authorize test execution</label><select id="q-tests"><option value="false">No</option><option value="true">Yes (sandboxed)</option></select></div></div>
      <div class="btn-row" style="margin-top:12px"><button class="btn primary" id="q-launch">Launch release qualification</button></div></div>
    <div id="q-results">
    ${quals.map(({ job, q }) => `
      <div class="card"><h3>Audit #${job.id} — ${esc(job.repo_name)}</h3>
        <div class="badge ${q.verdict === "qualified" ? "ok" : q.verdict === "qualified_with_limitations" ? "warn" : q.verdict === "insufficient_evidence" ? "info" : "err"}"
          style="font-size:.95rem;padding:6px 14px">${esc(q.verdict.toUpperCase().replace(/_/g, " "))}</div>
        <p style="color:var(--text-dim)">${esc(q.rationale)}</p>
        <div class="table-wrap" style="border:none"><table>
          <tr><th>Check</th><th>Status</th><th>Evidence</th></tr>
          ${q.checks.map(c => `<tr><td>${esc(c.title)}</td>
            <td><span class="badge ${c.status === "pass" ? "ok" : c.status === "fail" ? "err" : c.status === "warn" ? "warn" : "neutral"}">${esc(c.status)}</span></td>
            <td style="font-size:.8rem">${esc(c.evidence)}</td></tr>`).join("")}
        </table></div></div>`).join("") || `<div class="card empty">No qualification audits completed yet.</div>`}
    </div>`;
  el.querySelector("#q-launch").onclick = () => wrap(async () => {
    const res = await API.post("/api/audits", {
      repository_id: parseInt(el.querySelector("#q-repo").value, 10),
      mode: "release_qualification", run_tests: el.querySelector("#q-tests").value === "true" });
    toast(`Qualification audit #${res.job_id} queued`);
    location.hash = "#/active";
  }, null);
};

/* --------------------------- Model Management --------------------------- */
Views.models = async function (el) {
  const [providers, usage] = await Promise.all([
    API.get("/api/models/providers"), API.get("/api/models/usage")]);
  el.innerHTML = `
    <h1>Model Management</h1>
    <p class="sub">Local inference endpoints (Ollama, llama.cpp server, LM Studio, any OpenAI-compatible API). Keys are read only from environment variables you configure.</p>
    ${providers.providers.map((p, i) => `
      <div class="card"><h3>${esc(p.name)} <span class="badge purple">${esc(p.type)}</span>
        ${p.default_model ? "" : `<span class="badge warn">no model configured</span>`}</h3>
      <dl class="kv">
        <dt>Base URL</dt><dd class="mono">${esc(p.base_url)}</dd>
        <dt>Default model</dt><dd>${esc(p.default_model || "—")}</dd>
        <dt>Context length</dt><dd>${p.context_length} tokens</dd>
        <dt>Temperature</dt><dd>${p.temperature}</dd>
        <dt>Timeout</dt><dd>${p.timeout}s</dd>
        <dt>Token budget (24h)</dt><dd>${p.daily_token_budget || "unlimited"}</dd>
        <dt>API key env</dt><dd class="mono">${esc(p.api_key_env || "none")}</dd>
      </dl>
      <div class="btn-row" style="margin-top:10px">
        <button class="btn small" data-test="${esc(p.name)}">Test connectivity</button>
        <button class="btn small" data-disc="${esc(p.name)}">Discover models</button>
        <span id="mp-${i}"></span>
      </div></div>`).join("") || `<div class="card empty">No providers configured. Add one in coderaven.yaml and restart.</div>`}
    <div class="card"><h3>Token consumption</h3>
      ${usage.by_model.length ? `<div class="table-wrap" style="border:none"><table>
        <tr><th>Provider</th><th>Model</th><th>Calls</th><th>Prompt tokens</th><th>Completion</th></tr>
        ${usage.by_model.map(u => `<tr><td>${esc(u.provider)}</td><td>${esc(u.model)}</td><td>${u.calls}</td>
          <td>${u.prompt}</td><td>${u.completion}</td></tr>`).join("")}
      </table></div>` : `<div class="empty">No inference recorded yet.</div>`}</div>`;
  el.querySelectorAll("[data-test]").forEach(b => b.onclick = () => wrap(async () => {
    b.disabled = true; b.textContent = "testing…";
    const r = await API.post(`/api/models/providers/${b.dataset.test}/test`);
    b.disabled = false; b.textContent = "Test connectivity";
    const span = b.parentElement.querySelector("span:last-child");
    span.innerHTML = r.ok
      ? `<span class="badge ok">reachable (${r.latency_ms}ms, ${r.models.length} models)</span>`
      : `<span class="badge err">${esc(r.error || "unreachable")}</span>`;
  }, null));
  el.querySelectorAll("[data-disc]").forEach(b => b.onclick = () => wrap(async () => {
    const r = await API.get(`/api/models/providers/${b.dataset.disc}/models`);
    const span = b.parentElement.querySelector("span:last-child");
    span.innerHTML = `<span class="badge neutral">${r.models.length} models</span> ` +
      r.models.slice(0, 6).map(m => `<span class="badge purple">${esc(m.id)}</span>`).join(" ");
  }, null));
};

/* ------------------------- Analyzer Management -------------------------- */
Views.analyzers = async function (el) {
  const [analyzers, repos] = await Promise.all([API.get("/api/analyzers"), API.get("/api/repositories")]);
  el.innerHTML = `
    <h1>Analyzer Management</h1>
    <p class="sub">Deterministic tool detection with versions. Tools that are not installed are never reported as executed — audits disclose them as unavailable.</p>
    <div class="table-wrap"><table>
      <tr><th>ID</th><th>Name</th><th>Installed</th><th>Version</th><th>Languages</th><th>Network</th><th>Install</th></tr>
      ${analyzers.analyzers.map(a => `<tr><td class="mono"><b>${esc(a.id)}</b></td><td>${esc(a.name)}</td>
        <td>${a.installed ? `<span class="badge ok">yes</span>` : `<span class="badge neutral">no</span>`}</td>
        <td style="font-size:.8rem">${esc(a.version || "—")}</td>
        <td style="font-size:.8rem">${esc(a.languages.join(", ") || "any")}</td>
        <td>${a.needs_network ? `<span class="badge warn">yes</span>` : `<span class="badge neutral">no</span>`}</td>
        <td style="font-size:.78rem;color:var(--text-dim)">${esc(a.install_hint)}</td></tr>`).join("")}
    </table></div>
    <div class="card"><h3>Probe run</h3><p style="color:var(--text-dim);font-size:.84rem">
      Execute selected analyzers against a repository snapshot right now, without a full audit.</p>
      <div class="field-row">
        <div><label>Repository</label><select id="an-repo">${selOptions(repos, "id", r => r.name)}</select></div>
        <div><label>Analyzer IDs (comma-separated)</label><input id="an-ids" value="ruff, bandit, debug-statements"></div>
      </div>
      <div class="btn-row" style="margin-top:12px"><button class="btn primary" id="an-run">Run probe</button></div>
      <div id="an-out" style="margin-top:12px"></div></div>`;
  el.querySelector("#an-run").onclick = () => wrap(async () => {
    const ids = el.querySelector("#an-ids").value.split(",").map(s => s.trim()).filter(Boolean);
    const res = await API.post("/api/analyzers/probe", {
      repository_id: parseInt(el.querySelector("#an-repo").value, 10), analyzers: ids });
    el.querySelector("#an-out").innerHTML = res.results.map(r => `
      <h3 style="font-size:.9rem">${esc(r.analyzer)} ${analyzerStatusBadge(r.result.status)}
        <span class="badge neutral">${r.findings.length} finding(s)</span></h3>
      ${r.result.error ? `<p style="color:var(--err);font-size:.8rem">${esc(r.result.error)}</p>` : ""}
      ${r.result.skipped_reason ? `<p style="color:var(--text-faint);font-size:.8rem">${esc(r.result.skipped_reason)}</p>` : ""}
      ${r.findings.slice(0, 10).map(f => `<div style="font-size:.82rem;margin:3px 0">• ${sevBadge(f.severity)} ${esc(f.title)} <span class="mono" style="color:var(--text-faint)">${esc(f.file_path)}:${f.line_start || ""}</span></div>`).join("")}`).join("");
  }, null);
};

/* --------------------------- GitHub Integration ------------------------- */
Views.github = async function (el) {
  const status = await API.get("/api/github/status");
  el.innerHTML = `
    <h1>GitHub Integration</h1>
    <p class="sub">Public repositories work without authentication. Writes (comments, check-runs) always require a token AND explicit consent — every action is previewed first.</p>
    <div class="card"><h3>Auth status</h3><dl class="kv">
      <dt>Token env variable</dt><dd class="mono">${esc(status.token_env || "not configured")}</dd>
      <dt>Token present</dt><dd>${status.token_present ? `<span class="badge ok">yes</span>` : `<span class="badge neutral">no — reads only</span>`}</dd>
      <dt>Write consent required</dt><dd>${status.write_consent_required ? "yes (double confirmation)" : "no"}</dd>
    </dl></div>
    <div class="card"><h3>Repository lookup</h3>
      <div class="field-row"><div><label>Owner</label><input id="gh-owner"></div>
      <div><label>Repository</label><input id="gh-repo"></div></div>
      <div class="btn-row" style="margin-top:12px"><button class="btn" id="gh-lookup">Fetch metadata</button>
      <span id="gh-meta"></span></div></div>
    <div class="card"><h3>Ingest a pull request for audit</h3>
      <div class="field-row">
        <div><label>Owner</label><input id="gh-pr-owner"></div><div><label>Repository</label><input id="gh-pr-repo"></div>
        <div><label>PR number</label><input id="gh-pr-num" type="number"></div></div>
      <div class="btn-row" style="margin-top:12px"><button class="btn primary" id="gh-pr-ingest">Ingest PR head contents</button>
      <span id="gh-pr-status"></span></div></div>
    <div class="card"><h3>External action previews</h3>
      <div id="gh-actions"><div class="empty">Actions appear here when you preview them from an audit report.</div></div></div>`;
  el.querySelector("#gh-lookup").onclick = () => wrap(async () => {
    const r = await API.post("/api/github/repo", {
      owner: el.querySelector("#gh-owner").value.trim(), repo: el.querySelector("#gh-repo").value.trim() });
    el.querySelector("#gh-meta").innerHTML = `<span class="badge ok">${esc(r.full_name)}</span>
      <span class="badge neutral">${esc(r.default_branch)}</span> ★${r.stars} ${r.private ? "private" : "public"}`;
  }, null);
  el.querySelector("#gh-pr-ingest").onclick = () => wrap(async () => {
    el.querySelector("#gh-pr-status").innerHTML = `<span class="spin"></span>`;
    const r = await API.post("/api/github/pr/ingest", {
      owner: el.querySelector("#gh-pr-owner").value.trim(),
      repo: el.querySelector("#gh-pr-repo").value.trim(),
      pr_number: parseInt(el.querySelector("#gh-pr-num").value, 10) });
    el.querySelector("#gh-pr-status").innerHTML = `<span class="badge ok">ingested ${r.files} files</span>
      → <a href="#/explorer/${r.repository_id}">explorer</a>`;
    toast(`PR ingested as repository ${r.repository_id}`);
  }, null);
  const actions = await API.get("/api/github/actions").catch(() => []);
  if (actions.length) {
    el.querySelector("#gh-actions").innerHTML = `<div class="table-wrap" style="border:none"><table>
      <tr><th>ID</th><th>Kind</th><th>Target</th><th>Status</th><th>Actions</th></tr>
      ${actions.map(a => `<tr><td>${a.id}</td><td>${esc(a.kind)}</td><td class="mono" style="font-size:.8rem">${esc(a.target)}</td>
        <td>${a.status === "executed" ? `<span class="badge ok">executed</span>` : a.status === "preview" ? `<span class="badge warn">preview</span>` : `<span class="badge neutral">${esc(a.status)}</span>`}</td>
        <td>${a.status === "preview" ? `<button class="btn small danger" data-exec="${a.id}">Execute (explicit)</button>` : ""}</td></tr>`).join("")}
    </table></div>`;
    el.querySelectorAll("[data-exec]").forEach(b => b.onclick = () => wrap(async () => {
      if (!confirm("Send this EXACT payload to GitHub? This modifies external state.")) return;
      const r = await API.post(`/api/github/actions/${b.dataset.exec}/execute?authorized=true`);
      toast(r.executed ? "Action executed" : "Not executed: " + (r.reason || r.status));
      Views.github(el);
    }, null));
  }
};

/* ------------------------------- Reports -------------------------------- */
Views.reports = async function (el) {
  const jobs = await API.get("/api/audits?limit=50");
  const completed = jobs.filter(j => j.status === "completed");
  el.innerHTML = `
    <h1>Reports</h1>
    <p class="sub">Professional exports: Markdown, HTML, PDF, JSON, CSV, SARIF 2.1.0. SHA256 recorded per artifact.</p>
    <div class="card"><h3>Generate for audit</h3>
      <div class="field-row"><div><label>Completed audit</label><select id="rp-job">
        ${completed.map(j => `<option value="${j.id}">#${j.id} — ${esc(j.repo_name)} (${esc(j.mode)})</option>`).join("") || "<option value=''>none completed yet</option>"}</select></div></div>
      <div class="btn-row" style="margin-top:12px"><button class="btn primary" id="rp-gen">Generate all formats</button>
      <span id="rp-status"></span></div>
      <div id="rp-links" style="margin-top:12px"></div></div>
    <div class="card"><h3>Previously generated</h3><div id="rp-existing"></div></div>`;
  el.querySelector("#rp-gen").onclick = () => wrap(async () => {
    el.querySelector("#rp-status").innerHTML = `<span class="spin"></span>`;
    const res = await API.post(`/api/audits/${el.querySelector("#rp-job").value}/reports`);
    el.querySelector("#rp-status").textContent = "";
    const ok = res.generated.filter(g => g.path);
    const failed = res.generated.filter(g => !g.path);
    el.querySelector("#rp-links").innerHTML = ok.map(r => `
      <a class="btn small" href="/api/reports/${r.id}/download">${esc(r.format)}</a>`).join("") +
      (failed.length ? `<p style="color:var(--err);font-size:.8rem">failed: ${failed.map(f => `${esc(f.format)} (${esc(f.error)})`).join(", ")}</p>` : "");
    toast(`${ok.length} report format(s) generated`);
  }, null);
};

/* ------------------------------- Settings ------------------------------- */
Views.settings = async function (el) {
  const s = await API.get("/api/settings");
  el.innerHTML = `
    <h1>Settings</h1>
    <p class="sub">Runtime-adjustable subset below. The full configuration (providers, indexing, GitHub) lives in coderaven.yaml — restart to apply file changes. No credentials are stored in the database.</p>
    <div class="grid cols-2">
      <div class="card"><h3>Audit behavior</h3>
        <div class="field-row">
          <div><label>Max concurrent agents (1 = sequential)</label><input id="s-agents" type="number" min="1" value="${s.audit.max_concurrent_agents}"></div>
          <div><label>Max concurrent jobs</label><input id="s-jobs" type="number" min="1" value="${s.audit.max_concurrent_jobs}"></div>
          <div><label>Verify min severity</label><select id="s-verifysev">
            ${["low", "medium", "high", "critical"].map(v => `<option ${v === s.audit.verify_min_severity ? "selected" : ""}>${v}</option>`).join("")}</select></div>
        </div>
        <div class="checkbox-line" style="margin-top:10px"><input type="checkbox" id="s-verify" ${s.audit.enable_verification ? "checked" : ""}>
          <label for="s-verify" style="margin:0">Enable independent verification engine</label></div>
        <div class="btn-row" style="margin-top:12px"><button class="btn primary" id="s-save">Save runtime settings</button></div></div>
      <div class="card"><h3>Server & security</h3><dl class="kv">
        <dt>Bound to</dt><dd class="mono">${esc(s.server.host)}:${s.server.port}</dd>
        <dt>Config file</dt><dd>${esc(s.config_file_searched.join(", "))}</dd>
        <dt>Providers</dt><dd>${s.providers.map(p => esc(p.name)).join(", ") || "none"}</dd>
      </dl>
      <p style="color:var(--warn);font-size:.82rem">The server binds to 127.0.0.1 by default. Before exposing it on a network, read docs/SECURITY.md — the dashboard has no authentication.</p>
      <p style="color:var(--text-dim);font-size:.82rem">Repository tests are executed only when you authorize them per audit, inside an offline, resource-limited sandbox on an isolated copy.</p></div>
    </div>`;
  el.querySelector("#s-save").onclick = () => wrap(async () => {
    await API.put("/api/settings", {
      max_concurrent_agents: parseInt(el.querySelector("#s-agents").value, 10),
      max_concurrent_jobs: parseInt(el.querySelector("#s-jobs").value, 10),
      enable_verification: el.querySelector("#s-verify").checked,
      verify_min_severity: el.querySelector("#s-verifysev").value });
    toast("Settings applied");
  }, null);
};

/* ----------------------------- System Health ---------------------------- */
Views.health = async function (el) {
  const [health, status] = await Promise.all([API.get("/api/health"), API.get("/api/system/status")]);
  el.innerHTML = `
    <h1>System Health</h1>
    <p class="sub">Live service status, resource usage and persistence health.</p>
    <div class="grid cols-4">
      <div class="stat purple"><div class="label">Service</div><div class="value small">${esc(health.status)}</div>
        <div class="hint">uptime ${Math.round(health.uptime_sec)}s</div></div>
      <div class="stat"><div class="label">Memory (max RSS)</div><div class="value small">${status.memory.max_rss_mb || "—"} MB</div></div>
      <div class="stat"><div class="label">Disk free</div><div class="value small">${status.disk.free_gb} GB</div>
        <div class="hint">of ${status.disk.total_gb} GB</div></div>
      <div class="stat"><div class="label">Tokens consumed</div><div class="value small">${status.tokens_used_total}</div>
        <div class="hint">all providers, all time</div></div>
    </div>
    <div class="card"><h3>Runtime details</h3><dl class="kv">
      <dt>Version</dt><dd>${esc(status.version)}</dd>
      <dt>Python</dt><dd>${esc(status.python)}</dd>
      <dt>Platform</dt><dd>${esc(status.platform)}</dd>
      <dt>Database</dt><dd class="mono">${esc(status.db_path)}</dd>
      <dt>Bound to</dt><dd class="mono">${esc(status.bound_to)}</dd>
      <dt>Providers</dt><dd>${esc(status.providers.join(", ") || "none configured")}</dd>
      <dt>Jobs running now</dt><dd>${status.jobs_running} ${status.active_job_ids.length ? "(#" + status.active_job_ids.join(", #") + ")" : ""}</dd>
    </dl></div>
    <div class="card"><h3>Recovery</h3>
      <p style="color:var(--text-dim);font-size:.86rem">Interrupted jobs are detected at startup, re-queued and resume from their last checkpoint.
      Pause/resume/cancel/retry controls live on the Active Audits view. Checkpoints persist after every completed stage.</p></div>`;
};
