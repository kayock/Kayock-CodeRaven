/* Kayock CodeRaven 1.1.3 — Intelligence views (CR-104…CR-131, §13).
   Every control calls a real production endpoint; every metric renders from
   genuine backend records; missing data is shown as pending/unavailable. */
"use strict";

function _kv(label, value, cls) {
  return `<div class="kv"><span class="k">${esc(label)}</span>` +
    `<span class="v ${cls || ""}">${esc(value)}</span></div>`;
}

function _badge(text, kind) {
  return `<span class="badge ${kind || ""}">${esc(text)}</span>`;
}

function _pending(msg) {
  return `<div class="empty-state">${esc(msg || "No data recorded yet — pending a real run.")}</div>`;
}

Views.intelligence = async function (el) {
  el.innerHTML = `<h2>Intelligence Hub</h2>
    <p class="muted">Review profiles, adaptive plans, routing, retrieval, structured-output reliability and per-agent contribution. All values come from recorded audit data.</p>
    <div class="grid2">
      <section class="card" id="int-profiles"><h3>Review Profiles (CR-106)</h3><div class="loading">loading…</div></section>
      <section class="card" id="int-capability"><h3>Structured-Output Capability (CR-104)</h3><div class="loading">loading…</div></section>
      <section class="card" id="int-reliability"><h3>Structured-Output Reliability</h3><div class="loading">loading…</div></section>
      <section class="card" id="int-contribution"><h3>Agent Contribution (CR-106)</h3><div class="loading">loading…</div></section>
      <section class="card" id="int-plan"><h3>Adaptive Plan for Job</h3>
        <div class="row"><input id="int-plan-job" type="number" placeholder="job id" min="1">
        <button class="btn" id="int-plan-load">Load plan</button></div>
        <div id="int-plan-out">${_pending("Enter a job id to load its persisted adaptive plan.")}</div></section>
      <section class="card" id="int-historical"><h3>Historical Comparison (CR-114)</h3>
        <div class="row"><input id="int-hist-job" type="number" placeholder="job id" min="1">
        <button class="btn" id="int-hist-load">Compare</button></div>
        <div id="int-hist-out">${_pending("Requires a job audited against a baseline snapshot.")}</div></section>
    </div>`;
  // profiles
  try {
    const data = await API.get("/api/profiles");
    document.getElementById("int-profiles").innerHTML = `<h3>Review Profiles (CR-106)</h3>` +
      data.profiles.map(p => `<details><summary>${esc(p.title)} <code>${esc(p.key)}</code></summary>` +
        `<p>${esc(p.description)}</p><p><strong>Scope disclosure:</strong> ${esc(p.scope_disclosure.join(" "))}</p>` +
        `<p><strong>Agents:</strong> ${esc((p.agents || ["risk-based selection"]).join(", "))}</p></details>`).join("");
  } catch (e) { document.getElementById("int-profiles").innerHTML = `<h3>Review Profiles</h3>${_pending(e.message)}`; }
  // capability (cached state only — probing requires an authorized audit)
  try {
    const provs = await API.get("/api/providers");
    const names = (provs.providers || provs || []).map(p => p.name || p);
    let html = `<h3>Structured-Output Capability (CR-104)</h3>`;
    for (const n of names.slice(0, 6)) {
      try {
        const c = await API.get(`/api/providers/${encodeURIComponent(n)}/capabilities`);
        html += _kv(n + " · " + (c.model || "—"), c.capability.state,
                    c.capability.state === "supported" ? "ok" : "");
        if (c.capability.probe_error) html += `<div class="muted small">${esc(c.capability.probe_error)}</div>`;
      } catch (e) { html += _kv(n, "unavailable"); }
    }
    html += `<div class="muted small">Live probes run under audit authorization (CR-104) and are cached against provider+backend+model identity.</div>`;
    document.getElementById("int-capability").innerHTML = html;
  } catch (e) { document.getElementById("int-capability").innerHTML = `<h3>Capability</h3>${_pending("No providers configured.")}`; }
  // reliability across recorded audits
  try {
    const jobs = await API.get("/api/audits?limit=10");
    const rows = (jobs.jobs || jobs || []).slice(0, 5);
    let html = `<h3>Structured-Output Reliability</h3>`;
    let any = false;
    for (const j of rows) {
      try {
        const s = await API.get(`/api/jobs/${j.id}/structured-reliability`);
        if (s.stats && s.stats.events > 0) {
          any = true;
          html += _kv(`job ${j.id}`, `first-pass ${(s.stats.first_pass_rate * 100).toFixed(0)}% · recovered ${s.stats.recovered} · failed ${s.stats.failed}`);
        }
      } catch (e) { /* job without events */ }
    }
    document.getElementById("int-reliability").innerHTML = html + (any ? "" : _pending("No structured-output events recorded yet."));
  } catch (e) { document.getElementById("int-reliability").innerHTML = `<h3>Reliability</h3>${_pending(e.message)}`; }
  // agent contribution picker
  try {
    const jobs = await API.get("/api/audits?limit=10");
    const sel = document.createElement("select");
    sel.id = "int-contrib-job";
    (jobs.jobs || jobs || []).slice(0, 10).forEach(j => {
      const o = document.createElement("option"); o.value = j.id;
      o.textContent = `#${j.id} ${j.mode} (${j.status})`; sel.appendChild(o);
    });
    document.getElementById("int-contribution").innerHTML = `<h3>Agent Contribution (CR-106)</h3>`;
    document.getElementById("int-contribution").appendChild(sel);
    const btn = document.createElement("button"); btn.className = "btn"; btn.textContent = "Show contribution";
    btn.onclick = async () => {
      try {
        const c = await API.get(`/api/jobs/${sel.value}/agent-contribution`);
        const entries = Object.entries(c.contribution || {});
        document.getElementById("int-contribution").innerHTML = `<h3>Agent Contribution</h3>` +
          (entries.length ? entries.map(([agent, m]) =>
            `<details><summary>${esc(agent)}</summary>${_kv("runs", m.runs)}${_kv("calls", m.calls)}${_kv("prompt tokens", m.prompt_tokens)}${_kv("findings", m.findings)}${_kv("merged duplicates", m.merged)}${_kv("verified", m.verified)}</details>`).join("")
            : _pending("No agent activity recorded for this job."));
      } catch (e) { document.getElementById("int-contribution").innerHTML = `<h3>Agent Contribution</h3>${_pending(e.message)}`; }
    };
    document.getElementById("int-contribution").appendChild(btn);
  } catch (e) { /* no audits yet */ }
  document.getElementById("int-plan-load").onclick = async () => {
    const id = document.getElementById("int-plan-job").value;
    try {
      const r = await API.get(`/api/jobs/${id}/plan`);
      document.getElementById("int-plan-out").innerHTML = r.plan ?
        `<pre class="code">${esc(JSON.stringify(r.plan, null, 2))}</pre>` : _pending("This job has no persisted plan (pre-1.1.1 or not yet run).");
    } catch (e) { document.getElementById("int-plan-out").innerHTML = _pending(e.message); }
  };
  document.getElementById("int-hist-load").onclick = async () => {
    const id = document.getElementById("int-hist-job").value;
    try {
      const r = await API.get(`/api/jobs/${id}/historical`);
      document.getElementById("int-hist-out").innerHTML = r.comparison ?
        `<pre class="code">${esc(JSON.stringify(r.comparison.counts, null, 2))}</pre>` :
        _pending("No comparison recorded — requires a baseline snapshot.");
    } catch (e) { document.getElementById("int-hist-out").innerHTML = _pending(e.message); }
  };
};

Views.graph = async function (el) {
  el.innerHTML = `<h2>Repository Relationship Graph</h2>
    <p class="muted">Approximate relationship graph with certainty labels — a retrieval aid, never complete program understanding.</p>
    <div class="row"><input id="graph-snap" type="number" placeholder="snapshot id" min="1">
    <select id="graph-kind"><option value="">all kinds</option><option>call</option><option>inherit</option><option>test</option><option>route</option><option>model</option></select>
    <button class="btn" id="graph-load">Load</button></div><div id="graph-out"></div>`;
  document.getElementById("graph-load").onclick = async () => {
    const sid = document.getElementById("graph-snap").value;
    const kind = document.getElementById("graph-kind").value;
    try {
      const g = await API.get(`/api/snapshots/${sid}/graph${kind ? "?kind=" + kind : ""}`);
      const summary = Object.entries(g.summary || {}).map(([k, v]) => _kv(k, v)).join("");
      const edges = (g.edges || []).slice(0, 100).map(e =>
        `<tr><td>${esc(e.src_path)}${e.src_symbol ? " :: " + esc(e.src_symbol) : ""}</td>` +
        `<td>${esc(e.kind)}</td><td>${_badge(e.certainty, e.certainty === "exact" ? "ok" : "")}</td>` +
        `<td>${esc(e.dst_path)}${e.dst_symbol ? " :: " + esc(e.dst_symbol) : ""}</td></tr>`).join("");
      document.getElementById("graph-out").innerHTML =
        `<div class="card">${summary || _pending("No edges recorded for this snapshot.")}</div>` +
        `<table class="table"><thead><tr><th>Source</th><th>Kind</th><th>Certainty</th><th>Target</th></tr></thead><tbody>${edges}</tbody></table>`;
    } catch (e) { document.getElementById("graph-out").innerHTML = _pending(e.message); }
  };
};

Views.retrieval = async function (el) {
  el.innerHTML = `<h2>Retrieval Diagnostics (CR-108)</h2>
    <p class="muted">Shows exactly the ranked, budgeted context the reviewer would receive. Retrieval is NOT completed inspection.</p>
    <div class="row"><input id="ret-snap" type="number" placeholder="snapshot id" min="1">
    <input id="ret-query" type="text" placeholder="query (e.g. symbol, defect terms)">
    <input id="ret-path" type="text" placeholder="affected path (optional)">
    <button class="btn" id="ret-run">Retrieve</button></div><div id="ret-out"></div>`;
  document.getElementById("ret-run").onclick = async () => {
    const sid = document.getElementById("ret-snap").value;
    try {
      const r = await API.post(`/api/snapshots/${sid}/retrieve`, {
        query: document.getElementById("ret-query").value || "security review",
        affected_path: document.getElementById("ret-path").value || null,
        token_budget: 2500});
      const secs = (r.sections || []).map(s =>
        `<details><summary>${esc(s.path)} lines ${s.start_line}-${s.end_line}${s.complete ? "" : " (partial)"} · ${esc(s.channels.join(","))}</summary>` +
        `<pre class="code">${esc((s.content || "").slice(0, 2000))}</pre></details>`).join("");
      document.getElementById("ret-out").innerHTML =
        _kv("delivered tokens", `${r.delivered_tokens}/${r.budget_tokens}`) + secs +
        `<div class="muted small">${esc(r.note)}</div>`;
    } catch (e) { document.getElementById("ret-out").innerHTML = _pending(e.message); }
  };
};

Views.investigate = async function (el) {
  el.innerHTML = `<h2>Focused Investigation (CR-108)</h2>
    <p class="muted">Bounded, read-only follow-ups against the authorized snapshot. Refusals and budget exhaustion are shown as-is.</p>
    <div class="row"><input id="inv-snap" type="number" placeholder="snapshot id" min="1">
    <select id="inv-op"><option>find_symbol</option><option>find_references</option><option>read_range</option><option>search_text</option><option>find_callers</option><option>find_tests</option><option>inspect_config</option><option>inspect_dependencies</option></select>
    <input id="inv-target" type="text" placeholder="target">
    <button class="btn" id="inv-run">Run (read-only)</button></div><div id="inv-out"></div>`;
  document.getElementById("inv-run").onclick = async () => {
    const sid = document.getElementById("inv-snap").value;
    const op = document.getElementById("inv-op").value;
    const target = document.getElementById("inv-target").value;
    try {
      const r = await API.post(`/api/snapshots/${sid}/investigate`,
                               {requests: [{operation: op, target}]});
      const o = (r.outcomes || [])[0] || {};
      document.getElementById("inv-out").innerHTML =
        _kv("ok", String(o.ok), o.ok ? "ok" : "err") + (o.error ? _kv("refusal", o.error, "err") : "") +
        `<pre class="code">${esc(JSON.stringify(o.results || [], null, 2).slice(0, 4000))}</pre>` +
        _kv("budget used", `${r.budget.used}/${r.budget.requests}`);
    } catch (e) { document.getElementById("inv-out").innerHTML = _pending(e.message); }
  };
};

Views.benchmarks = async function (el) {
  el.innerHTML = `<h2>Benchmark History & Ablations</h2>
    <p class="muted">Run records with honest completeness. Incomplete runs are visibly incomplete; ablation results exist only when both configurations actually ran (CR-111).</p>
    <div id="bench-list"><div class="loading">loading…</div></div>
    <section class="card"><h3>Per-model comparison</h3>
      <div class="row"><input id="cmp-a" type="number" placeholder="benchmark row A" min="1">
      <input id="cmp-b" type="number" placeholder="benchmark row B" min="1">
      <button class="btn" id="cmp-run">Compare</button></div><div id="cmp-out"></div></section>
    <section class="card"><h3>Genuine ablation results</h3><div id="abl-out"><div class="loading">loading…</div></div></section>`;
  try {
    const rows = await API.get("/api/benchmarks");
    const list = (rows || []).slice(0, 12).map(b => {
      const agg = (b.results && b.results.aggregate) || {};
      const complete = agg.completeness;
      const badge = complete === 1 ? _badge("complete", "ok")
        : (complete === undefined || complete === null ? _badge("no aggregate", "")
           : _badge(`incomplete ${(complete * 100).toFixed(0)}%`, "err"));
      return `<details><summary>#${b.id} ${esc(b.kind)} ${badge} <span class="muted">${esc(new Date(b.started_at * 1000).toLocaleString())}</span></summary>` +
        `<pre class="code">${esc(JSON.stringify({aggregate: agg, corpus: (b.results || {}).corpus, provenance: (b.results || {}).provenance}, null, 2).slice(0, 3000))}</pre></details>`;
    }).join("");
    document.getElementById("bench-list").innerHTML = list || _pending("No benchmark runs recorded yet — run one from the API or scripts.");
  } catch (e) { document.getElementById("bench-list").innerHTML = _pending(e.message); }
  document.getElementById("cmp-run").onclick = async () => {
    const a = document.getElementById("cmp-a").value, b = document.getElementById("cmp-b").value;
    try {
      const ra = await API.get("/api/benchmarks"), rb = ra;
      const pick = (id) => (rb || []).find(x => String(x.id) === String(id));
      const A = pick(a), B = pick(b);
      if (!A || !B) { document.getElementById("cmp-out").innerHTML = _pending("Both rows must exist."); return; }
      const agA = (A.results && A.results.aggregate) || {}, agB = (B.results && B.results.aggregate) || {};
      const rows = ["detected", "combined_detected", "false_positives", "duplicates", "recall", "combined_recall", "precision", "tokens"]
        .map(k => _kv(k, `A=${JSON.stringify(agA[k])} · B=${JSON.stringify(agB[k])}`)).join("");
      const provA = (A.results || {}).provenance || {}, provB = (B.results || {}).provenance || {};
      const mismatch = ["corpus_hash", "scorer_version", "model", "provider"].filter(k => provA[k] !== provB[k]);
      document.getElementById("cmp-out").innerHTML = rows +
        (mismatch.length ? `<div class="badge err">not a controlled comparison — differs in: ${esc(mismatch.join(", "))}</div>`
          : `<div class="badge ok">equivalent runs (raw deltas only)</div>`);
    } catch (e) { document.getElementById("cmp-out").innerHTML = _pending(e.message); }
  };
  try {
    const r = await fetch("/api/ablations");
    const data = await r.json();
    const list = (data.ablations || []).map(a =>
      `<details><summary>${esc(a.capability)} ${_badge(a.status, a.status === "measured" ? "ok" : "")}</summary>` +
      `<p>${esc(a.question)}</p>${_kv("config A", a.config_a)}${_kv("config B", a.config_b)}` +
      (a.delta_b_minus_a !== undefined && a.delta_b_minus_a !== null ? _kv("delta (B−A)", a.delta_b_minus_a) : "") +
      (a.reason ? _kv("reason", a.reason) : "") + `</details>`).join("");
    document.getElementById("abl-out").innerHTML = list || _pending(data.reason || "No ablation run recorded — execute scripts/ablation.py with a live endpoint.");
  } catch (e) { document.getElementById("abl-out").innerHTML = _pending("Ablation results file not found — run scripts/ablation.py."); }
};

Views.provenance = async function (el) {
  el.innerHTML = `<h2>Finding Provenance & Duplicate Grouping (CR-101/102)</h2>
    <p class="muted">Origin, stable fingerprint, merge history and pre-filter decisions for one finding.</p>
    <div class="row"><input id="prov-id" type="number" placeholder="finding id" min="1">
    <button class="btn" id="prov-run">Inspect</button></div><div id="prov-out"></div>`;
  document.getElementById("prov-run").onclick = async () => {
    const id = document.getElementById("prov-id").value;
    try {
      const p = await API.get(`/api/findings/${id}/provenance`);
      document.getElementById("prov-out").innerHTML =
        _kv("fingerprint", p.finding_fingerprint || "(legacy finding — no fingerprint)") +
        _kv("origin", `${p.origin.type} · ${p.origin.agent || p.origin.tool || "—"}`) +
        _kv("merged reports", String(p.merged_count)) +
        ((p.merges || []).length ? `<pre class="code">${esc(JSON.stringify(p.merges, null, 2))}</pre>` : "") +
        ((p.prefilter_decisions || []).length ? `<h3>Pre-filter decisions</h3><pre class="code">${esc(JSON.stringify(p.prefilter_decisions, null, 2))}</pre>` : "");
    } catch (e) { document.getElementById("prov-out").innerHTML = _pending(e.message); }
  };
};
