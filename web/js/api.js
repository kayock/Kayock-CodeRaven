/* Kayock CodeRaven — API client, tiny SVG charts, shared helpers. */
"use strict";

const API = {
  async req(path, opts = {}) {
    const resp = await fetch(path, opts);
    let body = null;
    try { body = await resp.json(); } catch (e) { /* non-JSON */ }
    if (!resp.ok) {
      const detail = body && (body.detail || body.error) ? (body.detail || body.error) : resp.statusText;
      throw new Error(typeof detail === "string" ? detail : JSON.stringify(detail));
    }
    return body;
  },
  get(path) { return API.req(path); },
  post(path, body) {
    return API.req(path, { method: "POST", headers: { "Content-Type": "application/json" },
                           body: body ? JSON.stringify(body) : "{}" });
  },
  put(path, body) {
    return API.req(path, { method: "PUT", headers: { "Content-Type": "application/json" },
                           body: JSON.stringify(body) });
  },
  del(path) { return API.req(path, { method: "DELETE" }); },
};

/* ---------- helpers ---------- */
function esc(s) {
  if (s === null || s === undefined) return "";
  return String(s).replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;",
    '"': "&quot;", "'": "&#39;" }[c]));
}
function fmtTime(ts) {
  if (!ts) return "—";
  const d = new Date(ts * 1000);
  return d.toLocaleString();
}
function sevBadge(sev) { return `<span class="badge ${esc(sev)}">${esc(sev)}</span>`; }
function statusBadge(st) {
  const map = { verified_defect: "ok", false_positive: "neutral", suspected_defect: "warn",
    requires_human_review: "err", disputed_finding: "warn", inconclusive: "neutral",
    verified_repair: "ok", unverified_repair: "warn", accepted_risk: "info" };
  const label = st.replace(/_/g, " ");
  return `<span class="badge ${map[st] || "neutral"}">${esc(label)}</span>`;
}
function jobStatusBadge(st) {
  const map = { completed: "ok", running: "purple", queued: "neutral", paused: "warn",
    failed: "err", cancelled: "neutral", cancelling: "warn" };
  return `<span class="badge ${map[st] || "neutral"}">${esc(st)}</span>`;
}
function analyzerStatusBadge(st) {
  const map = { completed: "ok", unavailable: "warn", skipped: "neutral", failed: "err",
    interrupted: "err", unknown_analyzer: "err" };
  return `<span class="badge ${map[st] || "neutral"}">${esc(st)}</span>`;
}
function toast(msg, isError) {
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.className = isError ? "error" : "";
  el.style.display = "block";
  clearTimeout(toast._t);
  toast._t = setTimeout(() => { el.style.display = "none"; }, 4200);
}
async function wrap(fn, okMsg) {
  try { const r = await fn(); if (okMsg) toast(okMsg); return r; }
  catch (e) { toast(e.message, true); throw e; }
}
function selOptions(items, valueKey, labelFn, selected) {
  return items.map(it => {
    const v = valueKey ? it[valueKey] : it;
    const l = labelFn ? labelFn(it) : v;
    return `<option value="${esc(v)}" ${String(v) === String(selected) ? "selected" : ""}>${esc(l)}</option>`;
  }).join("");
}

/* ---------- tiny SVG charts (no external deps) ---------- */
const Charts = {
  donut(entries, total) {
    // entries: [{label, value, color}]
    const size = 150, r = 58, cx = size / 2, cy = size / 2, sw = 20;
    const sum = entries.reduce((a, e) => a + e.value, 0) || 1;
    let angle = -Math.PI / 2;
    let arcs = "";
    for (const e of entries) {
      if (!e.value) continue;
      const frac = e.value / sum;
      const end = angle + frac * Math.PI * 2;
      const large = frac > 0.5 ? 1 : 0;
      const x1 = cx + r * Math.cos(angle), y1 = cy + r * Math.sin(angle);
      const x2 = cx + r * Math.cos(end), y2 = cy + r * Math.sin(end);
      arcs += `<circle cx="${cx}" cy="${cy}" r="${r}" fill="none" stroke="${e.color}" stroke-width="${sw}"
        stroke-dasharray="${(frac * 2 * Math.PI * r).toFixed(1)} ${(2 * Math.PI * r).toFixed(1)}"
        stroke-dashoffset="${(-(angle + Math.PI / 2) * r).toFixed(1)}" transform="rotate(0)"/>`;
      angle = end;
    }
    const legend = entries.map(e =>
      `<span class="dot" style="background:${e.color}"></span>${esc(e.label)}: ${e.value}`).join(" &nbsp; ");
    return `<div style="display:flex;gap:18px;align-items:center;flex-wrap:wrap">
      <svg width="${size}" height="${size}" viewBox="0 0 ${size} ${size}" role="img">
        <circle cx="${cx}" cy="${cy}" r="${r}" fill="none" stroke="#1e1e28" stroke-width="${sw}"/>${arcs}
        <text x="${cx}" y="${cy + 7}" text-anchor="middle" fill="#e6e6ee" font-size="24" font-weight="700">${total}</text>
      </svg>
      <div class="chart-legend" style="flex-direction:column;gap:4px">${legend}</div></div>`;
  },
  hbars(entries, max) {
    // entries: [{label, value, color, sub}]
    const top = max || Math.max(...entries.map(e => e.value), 1);
    return `<div style="display:flex;flex-direction:column;gap:7px">` + entries.map(e => `
      <div style="display:grid;grid-template-columns:minmax(90px,max-content) 1fr max-content;gap:10px;align-items:center;font-size:.82rem">
        <span style="color:var(--text-dim)">${esc(e.label)}</span>
        <div class="progress" style="height:12px"><div style="width:${(100 * e.value / top).toFixed(1)}%;background:${e.color}"></div></div>
        <span style="font-family:var(--mono)">${e.value}${e.sub ? ` <span style="color:var(--text-faint)">${esc(e.sub)}</span>` : ""}</span>
      </div>`).join("") + `</div>`;
  },
};

/* generic modal-less select builder */
function buildSelect(id, placeholder) {
  return `<select id="${id}">${placeholder ? `<option value="">${esc(placeholder)}</option>` : ""}</select>`;
}
