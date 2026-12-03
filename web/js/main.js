/* Kayock CodeRaven — application shell: router, sidebar, SSE manager. */
"use strict";

const NAV = [
  { group: "Overview" },
  { id: "overview", ico: "◈", title: "Overview" },
  { id: "repositories", ico: "⛁", title: "Repositories" },
  { id: "new-audit", ico: "✦", title: "New Audit" },
  { group: "Audits" },
  { id: "active", ico: "▶", title: "Active Audits" },
  { id: "history", ico: "≡", title: "Audit History" },
  { id: "findings", ico: "⚠", title: "Findings" },
  { group: "Intelligence" },
  { id: "explorer", ico: "🗂", title: "Repository Explorer" },
  { id: "architecture", ico: "⌗", title: "Architecture Map" },
  { id: "agents", ico: "🙠", title: "Agent Activity" },
  { id: "coverage", ico: "▩", title: "Coverage Matrix" },
  { id: "intelligence", ico: "✷", title: "Intelligence Hub" },
  { id: "graph", ico: "⌥", title: "Relationship Graph" },
  { id: "retrieval", ico: "⌕", title: "Retrieval Diagnostics" },
  { id: "investigate", ico: "⌬", title: "Focused Investigation" },
  { id: "benchmarks", ico: "≡", title: "Benchmarks & Ablations" },
  { id: "provenance", ico: "❖", title: "Finding Provenance" },
  { group: "Assurance" },
  { id: "verification", ico: "✓", title: "Verification Center" },
  { id: "regression", ico: "⇄", title: "Regression Testing" },
  { id: "qualification", ico: "⛊", title: "Release Qualification" },
  { group: "Platform" },
  { id: "models", ico: "⌾", title: "Model Management" },
  { id: "analyzers", ico: "⚙", title: "Analyzer Management" },
  { id: "github", ico: "⎇", title: "GitHub Integration" },
  { id: "reports", ico: "🗚", title: "Reports" },
  { id: "settings", ico: "⛭", title: "Settings" },
  { id: "health", ico: "♥", title: "System Health" },
];

const App = {
  sseSource: null,

  attachSSE(jobId, logEl) {
    this.sseSource?.close();
    let source;
    let retries = 0;
    let stopped = false;
    let lastId = parseInt(logEl.dataset.lastId || "0", 10);
    const close = () => {
      stopped = true;
      source?.close();
    };
    const stream = { close };
    this.sseSource = stream;
    const connect = () => {
      if (stopped || !logEl.isConnected) return;
      source = new EventSource(`/api/audits/${jobId}/events?last_event_id=${lastId}`);
      source.addEventListener("audit", (ev) => {
        retries = 0;
        try {
          const data = JSON.parse(ev.data);
          lastId = Math.max(lastId, data.id || 0);
          logEl.dataset.lastId = lastId;
          const div = document.createElement("div");
          div.className = "ev " + (data.level || "info");
          div.innerHTML = `<span class="t">${new Date(data.ts * 1000).toLocaleTimeString()}</span>` +
            (data.agent ? `<span class="agent">[${esc(data.agent)}]</span>` : "") +
            esc(data.message);
          logEl.appendChild(div);
          logEl.scrollTop = logEl.scrollHeight;
          if (data.data && data.data.kind === "finding") this.refreshBadge();
          // progress/stage cards are refreshed by the 4s active-poll (P0.2);
          // stage transitions arrive here for the event log
          if (["done", "failed", "cancelled", "paused"].includes(data.stage)) {
            close();
            setTimeout(() => {
              if (this.sseSource === stream && logEl.isConnected && location.hash === "#/active") {
                Views.active(document.getElementById("content"));
              }
            }, 800);
          }
        } catch (e) { /* malformed event — skip */ }
      });
      source.addEventListener("stream-close", close);
      source.onerror = () => {
        source.close();
        if (stopped || !logEl.isConnected || retries >= 6) return;
        const delay = Math.min(15000, 1000 * 2 ** retries++);
        setTimeout(connect, delay);
      };
    };
    connect();
  },

  refreshBadge() { /* hook for header badge updates */ },
};

let pendingRoute = null;
let rendering = false;

async function render() {
  pendingRoute = location.hash || "#/overview";
  if (rendering) return;
  rendering = true;
  try {
    while (pendingRoute !== null) {
      const route = pendingRoute;
      pendingRoute = null;
      await renderRoute(route);
    }
  } finally {
    rendering = false;
  }
}

async function renderRoute(route) {
  const hash = route.slice(2);
  const parts = hash.split("/");
  const viewId = parts[0] || "overview";
  const camelId = viewId.replace(/-([a-z])/g, (_, c) => c.toUpperCase());
  const fn = Views[viewId] || Views[camelId] || Views.overview;
  const content = document.getElementById("content");
  content.innerHTML = `<span class="spin"></span>`;
  try {
    await fn(content, parts.slice(1));
  } catch (e) {
    content.innerHTML = `<div class="card"><h3>Could not load “${esc(viewId)}”</h3>
      <p style="color:var(--err)">${esc(e.message)}</p>
      <p style="color:var(--text-dim);font-size:.84rem">Is the CodeRaven backend running on this port?</p></div>`;
  }
  if (pendingRoute !== null) return;
  document.querySelectorAll("nav a").forEach(a => {
    a.classList.toggle("active", a.getAttribute("href") === `#/${viewId}` ||
      (viewId === "audit" && a.getAttribute("href") === "#/history"));
  });
  document.getElementById("sidebar").classList.remove("open");
}

function buildSidebar() {
  const nav = document.getElementById("nav");
  nav.innerHTML = NAV.map(item => item.group
    ? `<div class="group">${esc(item.group)}</div>`
    : `<a href="#/${item.id}" data-id="${item.id}"><span class="ico">${item.ico}</span>${esc(item.title)}</a>`).join("");
}

window.addEventListener("hashchange", render);
window.addEventListener("DOMContentLoaded", () => {
  buildSidebar();
  render();
  document.getElementById("menu-toggle").onclick = () =>
    document.getElementById("sidebar").classList.toggle("open");
  // keep the brand version honest: the literal above is the fallback, the
  // running backend is authoritative (guards against a stale bump)
  fetch("/api/health").then(h => h.json()).then(hb => {
    const ver = document.querySelector(".brand .ver");
    if (ver && hb && hb.version) {
      ver.textContent = `Kayock · v${hb.version}`;
    }
  }).catch(() => { /* offline: keep the static fallback */ });
  setInterval(async () => {
    try { const h = await fetch("/api/health"); if (!h.ok) throw new Error(); }
    catch (e) { /* backend down — views will surface errors on next navigation */ }
  }, 30000);
});
