/* REL Group – Global Intelligence | Frontend Controller */
"use strict";

const state = {
  user: null,
  dashboard: null,
  selectedFile: null,
  activeView: "dashboard",
  drawerData: null,
  drawerTab: "overview",
  serperConfigured: false,
};

const VIEW_META = {
  dashboard: ["Intelligence Dashboard", "Overview of researched parts, suppliers, buyer leads, and market coverage."],
  upload: ["Upload Excel & Run Pipeline", "Ingest part lists, flag issues, protect sensitive columns, and run automated research."],
  parts: ["Parts & Verification", "Search researched parts and inspect source-backed details, conflicts, and findings."],
  buyers: ["Buyer Leads Intelligence", "Ranked Confirmed, Probable, and Potential buyer leads with proof."],
  lookup: ["Single-Part Lookup", "Research an individual part number instantly without uploading a spreadsheet."],
  reports: ["Reports & Exports", "Download multi-sheet Excel workbooks and executive PDF summaries."],
};

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

function esc(value) {
  if (value === null || value === undefined) return "";
  return String(value)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function safeUrl(url) {
  if (!url || url === "Not found") return "";
  try {
    const u = new URL(url);
    return u.protocol === "http:" || u.protocol === "https:" ? u.href : "";
  } catch {
    return "";
  }
}

function sourceLink(url, label = "View source ↗") {
  const safe = safeUrl(url);
  if (!safe) return `<span class="muted">No source link</span>`;
  return `<a class="source-link" href="${esc(safe)}" target="_blank" rel="noopener noreferrer">${esc(label)}</a>`;
}

function toast(message, type = "info") {
  const container = document.getElementById("toast-container");
  const el = document.createElement("div");
  el.className = `toast ${type}`;
  el.textContent = message;
  container.appendChild(el);
  setTimeout(() => el.remove(), 4200);
}

async function api(path, options = {}) {
  const resp = await fetch(path, {
    credentials: "same-origin",
    ...options,
  });
  if (resp.status === 401 && path !== "/api/login" && path !== "/api/me") {
    showLogin();
    throw new Error("Session expired. Please sign in again.");
  }
  if (!resp.ok) {
    let detail = `Request failed (${resp.status})`;
    try {
      const data = await resp.json();
      if (data && data.detail) detail = data.detail;
    } catch { /* ignore */ }
    throw new Error(detail);
  }
  return resp.json();
}

function buyerBadge(type) {
  const cls = (type || "").toLowerCase();
  return `<span class="badge badge-${esc(cls)}">${esc(type || "Unknown")}</span>`;
}

function statusBadge(status) {
  const s = (status || "").toLowerCase();
  const label = s.replace(/_/g, " ");
  return `<span class="badge badge-${esc(s)}">${esc(label)}</span>`;
}

// ---------------------------------------------------------------------------
// Auth & Shell
// ---------------------------------------------------------------------------

function showLogin() {
  state.user = null;
  document.getElementById("login-screen").classList.remove("hidden");
  document.getElementById("app-shell").classList.add("hidden");
}

function showApp(user) {
  state.user = user;
  document.getElementById("login-screen").classList.add("hidden");
  document.getElementById("app-shell").classList.remove("hidden");
  document.getElementById("user-name").textContent = user.username;
  document.getElementById("user-role").textContent = user.role;
  document.getElementById("user-avatar").textContent = (user.username[0] || "U").toUpperCase();

  const canRun = user.permissions.can_run_research;
  document.getElementById("upload-readonly-notice").classList.toggle("hidden", canRun);
  document.getElementById("lookup-btn").disabled = !canRun;
  updateUploadButtonState();
}

async function checkSession() {
  try {
    const user = await api("/api/me");
    state.serperConfigured = Boolean(user.serper_configured);
    showApp(user);
    await loadDashboard();
  } catch {
    showLogin();
  }
}

async function handleLogin(e) {
  e.preventDefault();
  const errEl = document.getElementById("login-error");
  errEl.classList.add("hidden");
  const username = document.getElementById("login-username").value.trim();
  const password = document.getElementById("login-password").value;
  const btn = document.getElementById("login-btn");
  btn.disabled = true;
  btn.innerHTML = `<span class="spinner"></span> Signing in...`;
  try {
    const user = await api("/api/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username, password }),
    });
    showApp(user);
    await loadDashboard();
    switchView("dashboard");
    toast(`Signed in as ${user.username} (${user.role})`, "success");
  } catch (err) {
    errEl.textContent = err.message;
    errEl.classList.remove("hidden");
  } finally {
    btn.disabled = false;
    btn.textContent = "Sign In";
  }
}

async function handleLogout() {
  await fetch("/api/logout", { method: "POST" });
  showLogin();
  toast("Signed out.");
}

// ---------------------------------------------------------------------------
// Navigation
// ---------------------------------------------------------------------------

function switchView(view) {
  state.activeView = view;
  document.querySelectorAll(".view").forEach((el) => el.classList.add("hidden"));
  const target = document.getElementById(`view-${view}`);
  if (target) target.classList.remove("hidden");

  document.querySelectorAll(".nav-item").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.view === view);
  });
  const [title, sub] = VIEW_META[view] || ["REL Intelligence", ""];
  document.getElementById("page-title").textContent = title;
  document.getElementById("page-subtitle").textContent = sub;

  // Show full-database export buttons on Dashboard/Reports; hide on Upload Excel page
  const globalExports = document.getElementById("global-export-actions");
  if (globalExports) {
    globalExports.classList.toggle("hidden", view === "upload");
  }

  if (view === "dashboard" || view === "parts" || view === "buyers") {
    loadDashboard();
  }
}

// ---------------------------------------------------------------------------
// Dashboard & Filters
// ---------------------------------------------------------------------------

async function loadDashboard() {
  try {
    const data = await api("/api/dashboard");
    state.dashboard = data;
    state.serperConfigured = Boolean(data.serper_configured);
    populateCountryDropdowns(data.available_countries || []);
    renderKPIs(data.kpis);
    renderMarketBars(data.market_view || []);
    renderRecentRuns(data.recent_runs || []);
    renderDashboardParts(data.parts || []);
    renderPartsTable();
    renderBuyersTable();
  } catch (err) {
    toast(err.message, "error");
  }
}

function populateCountryDropdowns(countries) {
  ["parts-country", "buyers-country"].forEach((id) => {
    const sel = document.getElementById(id);
    if (!sel) return;
    const current = sel.value || "ALL";
    sel.innerHTML = `<option value="ALL">All Countries</option>` +
      countries.map((c) => `<option value="${esc(c)}">${esc(c)}</option>`).join("");
    if ([...sel.options].some((o) => o.value === current)) sel.value = current;
  });
}

function renderKPIs(k) {
  const grid = document.getElementById("kpi-grid");
  const cards = [
    ["Parts Researched", k.parts_researched, "Saved shared knowledge", "accent-blue"],
    ["In Progress", k.in_progress, "Active lookups", ""],
    ["Suppliers Found", k.suppliers_found, "With pricing / links", ""],
    ["Possible Buyers", k.possible_buyers, `${k.confirmed_buyers} Confirmed`, "accent-green"],
    ["Conflicts", k.conflicts, "Disagreeing sources", k.conflicts > 0 ? "accent-rose" : ""],
    ["Rejected Claims", k.rejected_claims, "Unverified & filtered", k.rejected_claims > 0 ? "accent-amber" : ""],
  ];
  grid.innerHTML = cards
    .map(
      ([label, val, sub, cls]) => `
      <div class="kpi-card ${cls}">
        <div class="kpi-label">${esc(label)}</div>
        <div class="kpi-value">${esc(val ?? 0)}</div>
        <div class="kpi-sub">${esc(sub)}</div>
      </div>`
    )
    .join("");
}

function renderMarketBars(rows) {
  const wrap = document.getElementById("market-bars");
  if (!rows.length) {
    wrap.innerHTML = `<div class="empty-state">No country market data yet. Upload an Excel file to begin.</div>`;
    return;
  }
  const maxTotal = Math.max(1, ...rows.map((r) => (r.suppliers || 0) + (r.total_buyers || 0)));
  wrap.innerHTML = rows
    .map((r) => {
      const supW = ((r.suppliers || 0) / maxTotal) * 100;
      const buyW = ((r.total_buyers || 0) / maxTotal) * 100;
      return `
        <div class="market-row">
          <div class="market-country">${esc(r.country)}</div>
          <div class="bar-track" title="Suppliers: ${r.suppliers}, Buyers: ${r.total_buyers}">
            <div class="bar-seg-sup" style="width:${supW}%"></div>
            <div class="bar-seg-buy" style="width:${buyW}%"></div>
          </div>
          <div class="market-counts">${r.suppliers} sup · ${r.total_buyers} buy</div>
        </div>`;
    })
    .join("");
}

function renderRecentRuns(runs) {
  const body = document.getElementById("recent-runs-body");
  if (!runs.length) {
    body.innerHTML = `<tr><td colspan="4" class="empty-state">No uploads yet.</td></tr>`;
    return;
  }
  body.innerHTML = runs
    .slice(0, 6)
    .map(
      (r) => `
      <tr>
        <td><strong>${esc(r.source_file)}</strong><div class="muted" style="font-size:11px;">Run #${r.run_id} · ${esc(r.created_by)}</div></td>
        <td>${r.valid_count}/${r.total_rows}</td>
        <td>${r.issues_count > 0 ? `<span class="badge badge-warning">${r.issues_count}</span>` : `<span class="badge badge-verified">0</span>`}</td>
        <td><span class="badge badge-neutral">${esc(r.provider)}</span></td>
      </tr>`
    )
    .join("");
}

function renderDashboardParts(parts) {
  const body = document.getElementById("dash-parts-body");
  if (!parts.length) {
    body.innerHTML = `<tr><td colspan="7" class="empty-state">No parts researched yet. Click <strong>+ Upload File</strong> to get started.</td></tr>`;
    return;
  }
  body.innerHTML = parts
    .map(
      (p) => `
      <tr class="clickable" data-part="${esc(p.part_number)}">
        <td class="mono"><button class="btn btn-ghost btn-sm" type="button" data-expand="${esc(p.part_number)}" title="Expand inline details" style="padding:2px 6px; margin-right:4px;">☰</button>${esc(p.part_number)}</td>
        <td><strong>${esc(p.product_name)}</strong></td>
        <td>${esc(p.manufacturer)}${p.manufacturer_country && p.manufacturer_country !== "Not found" ? `<div class="muted" style="font-size:11.5px;">${esc(p.manufacturer_country)}</div>` : ""}</td>
        <td>${esc(p.in_production)}</td>
        <td>${p.suppliers_count}</td>
        <td>${p.buyers_count}</td>
        <td>${p.conflicts_count > 0 ? `<span class="badge badge-conflict">${p.conflicts_count} Conflict</span>` : `<span class="badge badge-verified">Clear</span>`}</td>
      </tr>
      <tr id="inline-${esc(p.part_number)}" class="hidden"><td colspan="7" style="background:#f8fbff; padding:12px 16px;"></td></tr>`
    )
    .join("");
}

function renderPartsTable() {
  if (!state.dashboard) return;
  const q = (document.getElementById("parts-search").value || "").trim().toLowerCase();
  const country = document.getElementById("parts-country").value || "ALL";
  const buyerType = document.getElementById("parts-buyer-type").value || "ALL";

  let parts = state.dashboard.parts || [];
  if (q) {
    parts = parts.filter(
      (p) =>
        p.part_number.toLowerCase().includes(q) ||
        p.product_name.toLowerCase().includes(q) ||
        p.manufacturer.toLowerCase().includes(q) ||
        (p.original_description || "").toLowerCase().includes(q)
    );
  }
  if (country !== "ALL") {
    parts = parts.filter((p) => (p.countries || []).some((c) => c.toUpperCase() === country.toUpperCase()));
  }
  if (buyerType !== "ALL") {
    parts = parts.filter((p) => (p.buyer_counts?.[buyerType] || 0) > 0);
  }

  const body = document.getElementById("parts-table-body");
  if (!parts.length) {
    body.innerHTML = `<tr><td colspan="8" class="empty-state">No parts match your current filters.</td></tr>`;
    return;
  }
  body.innerHTML = parts
    .map((p) => {
      const bc = p.buyer_counts || {};
      const pills = [
        bc.Confirmed ? `<span class="badge badge-confirmed">${bc.Confirmed} Confirmed</span>` : "",
        bc.Probable ? `<span class="badge badge-probable">${bc.Probable} Probable</span>` : "",
        bc.Potential ? `<span class="badge badge-potential">${bc.Potential} Potential</span>` : "",
      ]
        .filter(Boolean)
        .join(" ") || `<span class="muted">None</span>`;
      return `
        <tr class="clickable" data-part="${esc(p.part_number)}">
          <td class="mono">${esc(p.part_number)}</td>
          <td><strong>${esc(p.product_name)}</strong><div class="muted" style="font-size:11.5px;">${esc(p.original_description || "")}</div></td>
          <td>${esc(p.manufacturer)}</td>
          <td>${esc(p.in_production)}</td>
          <td>${p.suppliers_count}</td>
          <td style="display:flex; gap:4px; flex-wrap:wrap;">${pills}</td>
          <td>${p.conflicts_count > 0 ? `<span class="badge badge-conflict">${p.conflicts_count}</span>` : `<span class="badge badge-verified">0</span>`}</td>
          <td><button class="btn btn-secondary btn-sm" type="button" data-part="${esc(p.part_number)}">Inspect</button></td>
        </tr>`;
    })
    .join("");
}

function renderBuyersTable() {
  if (!state.dashboard) return;
  const q = (document.getElementById("buyers-search").value || "").trim().toLowerCase();
  const country = document.getElementById("buyers-country").value || "ALL";
  const btype = document.getElementById("buyers-type").value || "ALL";

  let buyers = state.dashboard.buyers || [];
  if (q) {
    buyers = buyers.filter(
      (b) =>
        b.company_name.toLowerCase().includes(q) ||
        b.part_number.toLowerCase().includes(q) ||
        (b.product_name || "").toLowerCase().includes(q)
    );
  }
  if (country !== "ALL") {
    buyers = buyers.filter((b) => (b.country || "").toUpperCase() === country.toUpperCase());
  }
  if (btype !== "ALL") {
    buyers = buyers.filter((b) => b.buyer_type === btype);
  }

  const body = document.getElementById("buyers-table-body");
  if (!buyers.length) {
    body.innerHTML = `<tr><td colspan="6" class="empty-state">No buyer leads match your current filters.</td></tr>`;
    return;
  }
  body.innerHTML = buyers
    .map((b) => {
      const scoreClass = b.score >= 75 ? "high" : b.score >= 45 ? "med" : "";
      const reasons = (b.reasons || []).map((r) => `<li>${esc(r)}</li>`).join("");
      return `
        <tr>
          <td><strong>${esc(b.company_name)}</strong></td>
          <td><span class="badge badge-neutral">${esc(b.country)}</span></td>
          <td><button class="btn btn-ghost btn-sm mono" style="padding:2px 6px;" type="button" data-part="${esc(b.part_number)}">${esc(b.part_number)}</button></td>
          <td>${buyerBadge(b.buyer_type)}</td>
          <td>
            <div class="score-wrap">
              <strong>${b.score}</strong>
              <div class="score-bar"><div class="score-fill ${scoreClass}" style="width:${b.score}%"></div></div>
            </div>
          </td>
          <td style="max-width:340px;">
            <div style="font-size:12.5px;">${esc(b.proof_snippet)}</div>
            ${reasons ? `<ul class="muted" style="margin:4px 0 6px; padding-left:16px; font-size:11.5px;">${reasons}</ul>` : ""}
            ${sourceLink(b.source_url, "Open proof source ↗")}
          </td>
        </tr>`;
    })
    .join("");
}

// ---------------------------------------------------------------------------
// Upload & 5-Step Pipeline
// ---------------------------------------------------------------------------

function setSelectedFile(file) {
  state.selectedFile = file;
  const badge = document.getElementById("selected-file");
  if (file) {
    badge.textContent = `Selected: ${file.name} (${(file.size / 1024).toFixed(1)} KB)`;
    badge.classList.remove("hidden");
  } else {
    badge.classList.add("hidden");
  }
  updateUploadButtonState();
}

function updateUploadButtonState() {
  const canRun = Boolean(state.user?.permissions?.can_run_research);
  document.getElementById("run-upload-btn").disabled = !(canRun && state.selectedFile);
}

function getSelectedCountries() {
  const chips = [...document.querySelectorAll("#upload-country-chips .chip.active")].map((c) => c.dataset.country);
  if (chips.includes("ALL")) return "";
  return chips.join(",");
}

function setPipelineStep(activeStep) {
  document.querySelectorAll("#pipeline-steps .pipe-step").forEach((el) => {
    const n = Number(el.dataset.step);
    el.classList.remove("active", "done");
    if (activeStep === 6 || n < activeStep) el.classList.add("done");
    else if (n === activeStep) el.classList.add("active");
  });
}

async function runUploadPipeline() {
  if (!state.selectedFile) return;
  const btn = document.getElementById("run-upload-btn");
  const statusText = document.getElementById("upload-status-text");
  const provider = document.getElementById("upload-provider").value;
  const refresh = document.getElementById("upload-refresh").checked;

  btn.disabled = true;
  btn.innerHTML = `<span class="spinner"></span> Running Pipeline...`;
  setPipelineStep(1);
  statusText.textContent = "Uploading & validating rows...";

  try {
    const fd = new FormData();
    fd.append("file", state.selectedFile);
    fd.append("countries", getSelectedCountries());
    fd.append("provider", provider);
    fd.append("refresh", String(refresh));

    const resp = await fetch("/api/upload", {
      method: "POST",
      body: fd,
      credentials: "same-origin",
    });
    if (!resp.ok) {
      const err = await resp.json().catch(() => ({}));
      throw new Error(err.detail || `Upload failed (${resp.status})`);
    }
    let job = await resp.json();
    setPipelineStep(2);

    while (job.status === "running") {
      const done = job.completed_count || 0;
      const total = Math.max(1, job.valid_count || 1);
      const pct = Math.round((done / total) * 100);
      const eta = job.eta_seconds !== null && job.eta_seconds !== undefined ? ` · ~${job.eta_seconds}s left` : "";
      const cur = job.current_part ? ` · ${job.current_part}` : "";
      statusText.textContent = `Researching: ${done}/${total} parts (${pct}%)${eta}${cur}`;
      if (pct >= 30 && pct < 75) setPipelineStep(3);
      else if (pct >= 75) setPipelineStep(4);

      await new Promise((r) => setTimeout(r, 1200));
      job = await api(`/api/jobs/${encodeURIComponent(job.job_id)}`);
    }

    setPipelineStep(6);
    statusText.textContent = `Completed Run #${job.run_id} (${job.valid_count} valid parts processed).`;
    renderUploadResults(job);
    toast(`Run #${job.run_id} complete! ${job.valid_count} parts researched.`, "success");
    await loadDashboard();
  } catch (err) {
    setPipelineStep(0);
    statusText.textContent = err.message;
    toast(err.message, "error");
  } finally {
    btn.disabled = false;
    btn.textContent = "Run 5-Step Intelligence Pipeline";
    updateUploadButtonState();
  }
}

function renderUploadResults(res) {
  const card = document.getElementById("upload-results-card");
  card.classList.remove("hidden");
  document.getElementById("upload-results-title").textContent = `Run #${res.run_id} Complete — ${res.source_file}`;
  document.getElementById("upload-results-sub").textContent =
    `Total rows: ${res.total_rows} · Valid unique parts: ${res.valid_count} · Validation issues: ${res.issues.length} · Mode: ${res.provider}`;

  const pdfLink = document.getElementById("upload-download-pdf");
  const excelLink = document.getElementById("upload-download-excel");
  if (res.job_id) {
    pdfLink.href = `/api/jobs/${encodeURIComponent(res.job_id)}/export/pdf`;
    excelLink.href = `/api/jobs/${encodeURIComponent(res.job_id)}/export/excel`;
  }

  const sensAlert = document.getElementById("upload-sensitive-alert");
  if (res.sensitive_columns_detected?.length) {
    sensAlert.innerHTML = `<strong>Commercial data protected:</strong> Columns <code>${esc(res.sensitive_columns_detected.join(", "))}</code> were isolated for <strong>admin</strong> view only and excluded from all searches.`;
    sensAlert.classList.remove("hidden");
  } else {
    sensAlert.classList.add("hidden");
  }

  const issuesBox = document.getElementById("upload-issues-box");
  if (res.issues?.length) {
    issuesBox.innerHTML = `
      <div class="alert alert-warning" style="margin-bottom:0;">
        <strong>Validation Issues Flagged (${res.issues.length}) — original file unchanged:</strong>
        <ul style="margin:6px 0 0; padding-left:18px;">
          ${res.issues.map((i) => `<li>${esc(i.message)}</li>`).join("")}
        </ul>
      </div>`;
    issuesBox.classList.remove("hidden");
  } else {
    issuesBox.classList.add("hidden");
  }

  const errBox = document.getElementById("upload-errors-box");
  if (res.errors?.length) {
    errBox.innerHTML = `
      <div class="alert alert-error" style="margin-bottom:0;">
        <strong>Part Research Errors (${res.errors.length}):</strong>
        <ul style="margin:6px 0 0; padding-left:18px;">
          ${res.errors.map((e) => `<li><strong>${esc(e.part_number)}:</strong> ${esc(e.error)}</li>`).join("")}
        </ul>
      </div>`;
    errBox.classList.remove("hidden");
  } else {
    errBox.classList.add("hidden");
  }

  const tbody = document.getElementById("upload-parts-body");
  tbody.innerHTML = (res.parts || [])
    .map(
      (p) => `
      <tr class="clickable" data-part="${esc(p.part_number)}">
        <td class="mono">${esc(p.part_number)}</td>
        <td><strong>${esc(p.product_name)}</strong></td>
        <td>${esc(p.manufacturer)}</td>
        <td>${p.suppliers_count}</td>
        <td>${p.buyers_count}</td>
        <td>${p.conflicts_count > 0 ? `<span class="badge badge-conflict">${p.conflicts_count}</span>` : `<span class="badge badge-verified">0</span>`}</td>
      </tr>`
    )
    .join("");
}

// ---------------------------------------------------------------------------
// Single-Part Lookup
// ---------------------------------------------------------------------------

async function handleLookup(e) {
  e.preventDefault();
  const errEl = document.getElementById("lookup-error");
  errEl.classList.add("hidden");
  const btn = document.getElementById("lookup-btn");
  btn.disabled = true;
  btn.innerHTML = `<span class="spinner"></span> Researching...`;
  try {
    const data = await api("/api/lookup", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        part_number: document.getElementById("lookup-part").value.trim(),
        description: document.getElementById("lookup-desc").value.trim(),
        provider: document.getElementById("lookup-provider").value,
        countries: [],
        refresh: false,
      }),
    });
    await loadDashboard();
    openDrawerWithData(data);
    toast(`Lookup complete for ${data.part.part_number}`, "success");
  } catch (err) {
    errEl.textContent = err.message;
    errEl.classList.remove("hidden");
  } finally {
    btn.disabled = false;
    btn.textContent = "Research Part";
  }
}

// ---------------------------------------------------------------------------
// Part Detail Drawer
// ---------------------------------------------------------------------------

async function toggleInlinePart(partNumber) {
  const row = document.getElementById(`inline-${partNumber}`);
  if (!row) return;
  if (!row.classList.contains("hidden")) {
    row.classList.add("hidden");
    return;
  }
  const cell = row.querySelector("td");
  cell.innerHTML = `<span class="muted">Loading details...</span>`;
  row.classList.remove("hidden");
  try {
    const data = await api(`/api/parts/${encodeURIComponent(partNumber)}`);
    const p = data.part;
    const sups = (p.suppliers || []).slice(0, 3).map((s) => `${esc(s.supplier_name)} (${esc(s.asking_price)})`).join(" · ") || "Not found";
    const bups = (p.buyers || []).slice(0, 3).map((b) => `${esc(b.company_name)} [${esc(b.buyer_type)}]`).join(" · ") || "Not found";
    cell.innerHTML = `
      <div style="display:grid; grid-template-columns:repeat(3, 1fr); gap:10px; font-size:12.5px;">
        <div><strong>Manufacturer:</strong> ${esc(p.manufacturer?.name || "Not found")} (${esc(p.manufacturer?.country || "—")})</div>
        <div><strong>Specs:</strong> ${esc(p.details?.specifications || "Not found")}</div>
        <div><strong>In Production:</strong> ${esc(p.details?.in_production || "Not found")}</div>
        <div><strong>Top Suppliers:</strong> ${sups}</div>
        <div><strong>Top Buyers:</strong> ${bups}</div>
        <div><strong>Sources:</strong> ${(p.details?.source_urls || []).slice(0, 2).map((u) => sourceLink(u, "Open ↗")).join(" ") || "None"}</div>
      </div>`;
  } catch (err) {
    cell.innerHTML = `<span class="muted">${esc(err.message)}</span>`;
  }
}

async function openPartDrawer(partNumber) {
  try {
    const data = await api(`/api/parts/${encodeURIComponent(partNumber)}`);
    openDrawerWithData(data);
  } catch (err) {
    toast(err.message, "error");
  }
}

function openDrawerWithData(data) {
  state.drawerData = data;
  state.drawerTab = "overview";
  const p = data.part;
  document.getElementById("drawer-part-number").textContent = p.part_number;
  document.getElementById("drawer-title").textContent = p.details?.product_name || p.part_number;
  const partPdfBtn = document.getElementById("drawer-download-pdf");
  if (partPdfBtn) {
    partPdfBtn.href = `/api/parts/${encodeURIComponent(p.part_number)}/export/pdf`;
  }

  const badges = [
    `<span class="badge badge-neutral">${p.suppliers?.length || 0} Suppliers</span>`,
    `<span class="badge badge-confirmed">${p.buyers?.length || 0} Buyers</span>`,
  ];
  if (p.conflicts?.length) badges.push(`<span class="badge badge-conflict">${p.conflicts.length} Conflict(s)</span>`);
  if (p.rejected_claims?.length) badges.push(`<span class="badge badge-warning">${p.rejected_claims.length} Rejected Claim(s)</span>`);
  document.getElementById("drawer-badges").innerHTML = badges.join("");

  document.querySelectorAll("#drawer-tabs .tab-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.tab === "overview");
  });
  renderDrawerTab();
  document.getElementById("part-drawer-backdrop").classList.remove("hidden");
}

function closeDrawer() {
  document.getElementById("part-drawer-backdrop").classList.add("hidden");
  state.drawerData = null;
}

function renderDrawerTab() {
  if (!state.drawerData) return;
  const { part: p, show_sensitive, sensitive, electromind: em } = state.drawerData;
  const body = document.getElementById("drawer-body");
  const tab = state.drawerTab;

  if (tab === "electromind") {
    if (!em) {
      body.innerHTML = `<div class="empty-state">ElectroMind AI analysis not available for this part.</div>`;
      return;
    }
    const abbrHtml = Object.entries(em.decoded_abbreviations || {})
      .map(([k, v]) => `<span class="badge badge-admin" style="margin:2px;"><strong>${esc(k)}</strong>: ${esc(v)}</span>`)
      .join("") || `<span class="muted">None detected</span>`;
    const specsHtml = Object.entries(em.normalized_specs || {})
      .map(([k, v]) => `<div class="detail-item"><div class="k">${esc(k.replace(/_/g, " "))}</div><div class="v">${esc(v || "NULL (Not found)")}</div></div>`)
      .join("");
    const audits = em.compatibility_audits || [];
    const queriesHtml = (em.generated_queries || []).map((q) => `<code>${esc(q)}</code>`).join(" · ");
    body.innerHTML = `
      <div class="alert alert-info">
        <strong>Engine:</strong> <code>${esc(em.ai_engine)}</code> · <strong>Outcome:</strong> <span class="badge badge-admin">${esc((em.outcome || "").replace(/_/g, " "))}</span> · <strong>Category:</strong> ${esc(em.category)} · <strong>Normalized Maker:</strong> ${esc(em.normalized_manufacturer || "NULL")}
      </div>
      ${queriesHtml ? `<div class="muted" style="font-size:11.5px; margin-bottom:14px;"><strong>Multi-Source Queries:</strong> ${queriesHtml}</div>` : ""}
      <h4 style="margin:0 0 8px;">Decoded FRU &amp; Hardware Abbreviations</h4>
      <div style="margin-bottom:16px;">${abbrHtml}</div>
      <h4 style="margin:0 0 8px;">Normalized Technical Specifications (NULL = Unknown)</h4>
      <div class="detail-grid">${specsHtml}</div>
      <h4 style="margin:16px 0 8px;">Price Comparison &amp; Margin Analysis</h4>
      <div class="detail-grid">
        <div class="detail-item"><div class="k">Comparable Total Min / Median / Max (USD)</div><div class="v">${em.market_min_usd !== null ? `$${em.market_min_usd} / $${em.market_median_usd} / $${em.market_max_usd}` : "No comparable offers"}</div></div>
        <div class="detail-item"><div class="k">Profit Margin % (Admin Only)</div><div class="v">${show_sensitive ? (em.profit_margin_pct !== null ? `${em.profit_margin_pct}%` : "Not available") : "Restricted (Admin only)"}</div></div>
        <div class="detail-item" style="grid-column:span 2;"><div class="k">Recommendation</div><div class="v">${esc(em.price_recommendation)}</div></div>
      </div>
      <h4 style="margin:16px 0 8px;">Ranked Offers, Compatibility &amp; Landed Cost (${audits.length})</h4>
      ${!audits.length ? `<div class="empty-state">No supplier offers to compare.</div>` : `
        <div class="table-wrap">
          <table>
            <thead><tr><th>Supplier</th><th>Classification</th><th>Condition &amp; Stock</th><th>Base + Ship</th><th>Total (USD)</th><th>Reason</th></tr></thead>
            <tbody>
              ${audits.map((a) => `
                <tr>
                  <td><strong>${esc(a.supplier_name)}</strong><br/>${sourceLink(a.source_url)}</td>
                  <td><span class="badge ${a.compatible ? "badge-verified" : "badge-rejected"}">${esc(a.match_type.replace(/_/g, " "))}</span><div class="muted" style="font-size:11px;">${(a.similarity_score * 100).toFixed(0)}% match</div></td>
                  <td>${esc(a.condition || "—")}<div class="muted" style="font-size:11px;">Stock: ${esc(a.stock || "—")}</div></td>
                  <td>${a.base_price_usd !== null ? `$${a.base_price_usd}` : "—"} + $${a.shipping_usd ?? 0}</td>
                  <td><strong>${a.price_usd !== null ? `$${a.price_usd}` : "—"}</strong></td>
                  <td>${esc(a.reason)}</td>
                </tr>`).join("")}
            </tbody>
          </table>
        </div>`}
    `;
    return;
  }

  if (tab === "overview") {
    const d = p.details || {};
    const m = p.manufacturer || {};
    const machines = (p.machines || []).length
      ? p.machines.map((x) => `<span class="badge badge-neutral" style="margin:2px;">${esc(x)}</span>`).join("")
      : `<span class="muted">Not found</span>`;
    body.innerHTML = `
      <div class="detail-grid">
        <div class="detail-item"><div class="k">Product Name</div><div class="v">${esc(d.product_name || "Not found")}</div></div>
        <div class="detail-item"><div class="k">Part Type</div><div class="v">${esc(d.part_type || "Not found")}</div></div>
        <div class="detail-item"><div class="k">In Production</div><div class="v">${esc(d.in_production || "Not found")}</div></div>
        <div class="detail-item"><div class="k">Uploaded Description</div><div class="v">${esc(p.original_description || "Not provided")}</div></div>
        <div class="detail-item" style="grid-column:span 2;"><div class="k">Specifications</div><div class="v">${esc(d.specifications || "Not found")}</div></div>
        <div class="detail-item" style="grid-column:span 2;"><div class="k">Uses</div><div class="v">${esc(d.uses || "Not found")}</div></div>
      </div>

      <h4 style="margin:18px 0 10px;">Original Manufacturer <span class="muted" style="font-weight:400; font-size:12px;">(kept separate from sellers)</span></h4>
      <div class="detail-grid">
        <div class="detail-item"><div class="k">Manufacturer</div><div class="v">${esc(m.name || "Not found")}</div></div>
        <div class="detail-item"><div class="k">Country</div><div class="v">${esc(m.country || "Not found")}</div></div>
        <div class="detail-item"><div class="k">Website</div><div class="v">${sourceLink(m.website, m.website || "Not found")}</div></div>
        <div class="detail-item"><div class="k">Source Proof</div><div class="v">${sourceLink(m.source_url)}</div></div>
      </div>

      <h4 style="margin:18px 0 8px;">Machines / Equipment Using This Part</h4>
      <div>${machines}</div>
    `;
    return;
  }

  if (tab === "suppliers") {
    const sups = p.suppliers || [];
    if (!sups.length) {
      body.innerHTML = `<div class="empty-state">Not found — no verified supplier listings available for this part.</div>`;
      return;
    }
    body.innerHTML = `
      <div class="table-wrap">
        <table>
          <thead><tr><th>Supplier</th><th>Country</th><th>Asking Price</th><th>Condition</th><th>Stock</th><th>Source</th></tr></thead>
          <tbody>
            ${sups.map((s) => `
              <tr>
                <td><strong>${esc(s.supplier_name)}</strong></td>
                <td><span class="badge badge-neutral">${esc(s.country)}</span></td>
                <td><strong>${esc(s.asking_price)}</strong></td>
                <td>${esc(s.condition)}</td>
                <td>${esc(s.stock)}</td>
                <td>${sourceLink(s.source_url)}</td>
              </tr>`).join("")}
          </tbody>
        </table>
      </div>`;
    return;
  }

  if (tab === "buyers") {
    const buyers = p.buyers || [];
    if (!buyers.length) {
      body.innerHTML = `<div class="empty-state">Not found — no verified possible buyers identified for this part yet.</div>`;
      return;
    }
    body.innerHTML = `
      <div class="table-wrap">
        <table>
          <thead><tr><th>Company</th><th>Country</th><th>Type</th><th>Score</th><th>Reasons &amp; Proof</th></tr></thead>
          <tbody>
            ${buyers.map((b) => {
              const scoreClass = b.score >= 75 ? "high" : b.score >= 45 ? "med" : "";
              return `
                <tr>
                  <td><strong>${esc(b.company_name)}</strong></td>
                  <td><span class="badge badge-neutral">${esc(b.country)}</span></td>
                  <td>${buyerBadge(b.buyer_type)}</td>
                  <td><div class="score-wrap"><strong>${b.score}</strong><div class="score-bar"><div class="score-fill ${scoreClass}" style="width:${b.score}%"></div></div></div></td>
                  <td>
                    <div style="font-size:12.5px;">${esc(b.proof_snippet)}</div>
                    ${(b.reasons || []).length ? `<ul class="muted" style="margin:4px 0 6px; padding-left:16px; font-size:11.5px;">${b.reasons.map((r) => `<li>${esc(r)}</li>`).join("")}</ul>` : ""}
                    ${sourceLink(b.source_url)}
                  </td>
                </tr>`;
            }).join("")}
          </tbody>
        </table>
      </div>`;
    return;
  }

  if (tab === "alternatives") {
    const matches = (p.matching_numbers || []).length
      ? p.matching_numbers.map((m) => `<span class="badge badge-admin mono" style="margin:2px;">${esc(m)}</span>`).join("")
      : `<span class="muted">Not found</span>`;
    const alts = p.alternatives || [];
    body.innerHTML = `
      <h4 style="margin-top:0;">Matching Part Numbers</h4>
      <div style="margin-bottom:20px;">${matches}</div>
      <h4>Equivalent / Alternative Parts</h4>
      ${!alts.length ? `<div class="empty-state">Not found — no verified alternatives recorded.</div>` : `
        <div class="table-wrap">
          <table>
            <thead><tr><th>Alternative Part</th><th>Manufacturer</th><th>Reason</th><th>Source</th></tr></thead>
            <tbody>
              ${alts.map((a) => `
                <tr>
                  <td class="mono">${esc(a.part_number)}</td>
                  <td>${esc(a.manufacturer)}</td>
                  <td>${esc(a.reason)}</td>
                  <td>${sourceLink(a.source_url)}</td>
                </tr>`).join("")}
            </tbody>
          </table>
        </div>`}`;
    return;
  }

  if (tab === "conflicts") {
    const conflicts = p.conflicts || [];
    if (!conflicts.length) {
      body.innerHTML = `<div class="alert alert-success">No source conflicts detected for this part.</div>`;
      return;
    }
    body.innerHTML = conflicts
      .map(
        (c) => `
        <div class="conflict-box">
          <strong>Disagreement on field: <code>${esc(c.field_name)}</code></strong>
          <div class="muted" style="font-size:12px; margin-top:2px;">${esc(c.note)}</div>
          <div class="conflict-grid">
            ${(c.claims || []).map((cl) => `
              <div class="conflict-claim">
                <div><strong>${esc(typeof cl.value === "object" ? JSON.stringify(cl.value) : cl.value)}</strong></div>
                <div class="muted" style="font-size:11.5px; margin:4px 0;">${esc(cl.evidence?.snippet || "")}</div>
                ${sourceLink(cl.evidence?.source_url)}
              </div>`).join("")}
          </div>
        </div>`
      )
      .join("");
    return;
  }

  if (tab === "findings") {
    const canReview = Boolean(state.user?.permissions?.can_review_findings);
    const findings = p.findings || [];
    const rejected = p.rejected_claims || [];
    body.innerHTML = `
      <h4 style="margin-top:0;">Verified Findings (${findings.length})</h4>
      ${!canReview ? `<div class="alert alert-info">Read-only view: sign in as <strong>analyst</strong> or <strong>admin</strong> to approve or reject findings.</div>` : ""}
      ${!findings.length ? `<div class="empty-state">No verified findings recorded.</div>` : `
        <div class="table-wrap">
          <table>
            <thead><tr><th>ID</th><th>Category / Field</th><th>Value &amp; Source</th><th>Status</th><th>Review</th></tr></thead>
            <tbody>
              ${findings.map((f) => {
                const val = typeof f.value === "object" ? JSON.stringify(f.value) : String(f.value);
                return `
                  <tr>
                    <td class="mono">${esc(f.finding_id)}</td>
                    <td><strong>${esc(f.category)}</strong><div class="muted" style="font-size:11.5px;">${esc(f.field_name)}</div></td>
                    <td style="max-width:300px;">
                      <div style="font-size:12.5px;">${esc(val)}</div>
                      <div class="muted" style="font-size:11.5px; margin:2px 0;">${esc(f.evidence?.snippet || "")}</div>
                      ${sourceLink(f.evidence?.source_url)}
                    </td>
                    <td>
                      ${statusBadge(f.status)}
                      ${f.reviewed_by ? `<div class="muted" style="font-size:10.5px; margin-top:3px;">by ${esc(f.reviewed_by)}</div>` : ""}
                    </td>
                    <td style="white-space:nowrap;">
                      ${canReview ? `
                        <button class="btn btn-success btn-sm" type="button" data-review="approve" data-fid="${esc(f.finding_id)}">Approve</button>
                        <button class="btn btn-danger-outline btn-sm" type="button" data-review="reject" data-fid="${esc(f.finding_id)}">Reject</button>
                      ` : `<span class="muted">—</span>`}
                    </td>
                  </tr>`;
              }).join("")}
            </tbody>
          </table>
        </div>`}
      ${rejected.length ? `
        <h4 style="margin-top:22px;">Automatically Rejected (Unverified) Claims (${rejected.length})</h4>
        <div class="alert alert-warning">These claims failed source verification and were excluded from the dashboard.</div>
        <div class="table-wrap">
          <table>
            <thead><tr><th>Field</th><th>Value</th><th>Rejection Reason</th></tr></thead>
            <tbody>
              ${rejected.map((r) => `
                <tr>
                  <td>${esc(r.field_name)}</td>
                  <td>${esc(typeof r.value === "object" ? JSON.stringify(r.value) : r.value)}</td>
                  <td>${esc(r.rejection_reason || "No source proof")}</td>
                </tr>`).join("")}
            </tbody>
          </table>
        </div>` : ""}`;
    return;
  }

  if (tab === "sensitive") {
    if (!show_sensitive) {
      body.innerHTML = `
        <div class="alert alert-warning">
          <strong>Restricted Area — Administrator Only</strong><br/>
          Cost, Sales, and Bidder details are hidden for your role (<strong>${esc(state.user?.role)}</strong>) and are never included in web searches.
        </div>`;
      return;
    }
    const s = sensitive || {};
    body.innerHTML = `
      <div class="alert alert-info">
        <strong>Admin-Only Commercial Data:</strong> These fields were isolated during Excel upload and excluded from all external searches.
      </div>
      <div class="detail-grid">
        <div class="detail-item"><div class="k">Cost</div><div class="v">${esc(s.cost || "Not provided")}</div></div>
        <div class="detail-item"><div class="k">Sales</div><div class="v">${esc(s.sales || "Not provided")}</div></div>
        <div class="detail-item"><div class="k">Bidder</div><div class="v">${esc(s.bidder || "Not provided")}</div></div>
      </div>`;
  }
}

async function handleReview(findingId, approve) {
  if (!state.drawerData) return;
  const pn = state.drawerData.part.part_number;
  try {
    await api(`/api/parts/${encodeURIComponent(pn)}/findings/${encodeURIComponent(findingId)}/review`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ approve }),
    });
    const refreshed = await api(`/api/parts/${encodeURIComponent(pn)}`);
    state.drawerData = refreshed;
    renderDrawerTab();
    toast(`Finding ${findingId} marked as ${approve ? "approved" : "rejected"}.`, "success");
    loadDashboard();
  } catch (err) {
    toast(err.message, "error");
  }
}

// ---------------------------------------------------------------------------
// Event Wiring
// ---------------------------------------------------------------------------

document.addEventListener("DOMContentLoaded", () => {
  // Login
  document.getElementById("login-form").addEventListener("submit", handleLogin);
  document.querySelectorAll(".demo-role-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.getElementById("login-username").value = btn.dataset.user;
      document.getElementById("login-password").value = btn.dataset.pass;
      document.getElementById("login-form").requestSubmit();
    });
  });
  document.getElementById("logout-btn").addEventListener("click", handleLogout);

  // Navigation
  document.querySelectorAll(".nav-item").forEach((btn) => {
    btn.addEventListener("click", () => switchView(btn.dataset.view));
  });
  document.querySelectorAll("[data-goto]").forEach((btn) => {
    btn.addEventListener("click", () => switchView(btn.dataset.goto));
  });
  document.getElementById("topbar-upload-btn").addEventListener("click", () => switchView("upload"));

  // Filters
  ["parts-search", "parts-country", "parts-buyer-type"].forEach((id) => {
    document.getElementById(id).addEventListener("input", renderPartsTable);
    document.getElementById(id).addEventListener("change", renderPartsTable);
  });
  ["buyers-search", "buyers-country", "buyers-type"].forEach((id) => {
    document.getElementById(id).addEventListener("input", renderBuyersTable);
    document.getElementById(id).addEventListener("change", renderBuyersTable);
  });

  // Dropzone
  const dropzone = document.getElementById("dropzone");
  const fileInput = document.getElementById("file-input");
  dropzone.addEventListener("click", () => fileInput.click());
  fileInput.addEventListener("change", () => {
    if (fileInput.files?.[0]) setSelectedFile(fileInput.files[0]);
  });
  dropzone.addEventListener("dragover", (e) => {
    e.preventDefault();
    dropzone.classList.add("dragover");
  });
  dropzone.addEventListener("dragleave", () => dropzone.classList.remove("dragover"));
  dropzone.addEventListener("drop", (e) => {
    e.preventDefault();
    dropzone.classList.remove("dragover");
    if (e.dataTransfer?.files?.[0]) setSelectedFile(e.dataTransfer.files[0]);
  });

  // Country chips
  document.querySelectorAll("#upload-country-chips .chip").forEach((chip) => {
    chip.addEventListener("click", () => {
      if (chip.dataset.country === "ALL") {
        document.querySelectorAll("#upload-country-chips .chip").forEach((c) => c.classList.remove("active"));
        chip.classList.add("active");
      } else {
        document.querySelector('#upload-country-chips .chip[data-country="ALL"]').classList.remove("active");
        chip.classList.toggle("active");
      }
    });
  });

  document.getElementById("upload-provider").addEventListener("change", (e) => {
    document.getElementById("live-mode-note").classList.toggle("hidden", e.target.value !== "live");
  });
  document.getElementById("run-upload-btn").addEventListener("click", runUploadPipeline);

  // Single Lookup
  document.getElementById("lookup-form").addEventListener("submit", handleLookup);

  // Delegate part clicks across tables
  document.addEventListener("click", (e) => {
    const expBtn = e.target.closest("[data-expand]");
    if (expBtn) {
      e.stopPropagation();
      toggleInlinePart(expBtn.dataset.expand);
      return;
    }
    const reviewBtn = e.target.closest("[data-review]");
    if (reviewBtn) {
      e.stopPropagation();
      handleReview(reviewBtn.dataset.fid, reviewBtn.dataset.review === "approve");
      return;
    }
    const partEl = e.target.closest("[data-part]");
    if (partEl) {
      openPartDrawer(partEl.dataset.part);
    }
  });

  // Drawer controls
  document.getElementById("drawer-close").addEventListener("click", closeDrawer);
  document.getElementById("part-drawer-backdrop").addEventListener("click", (e) => {
    if (e.target.id === "part-drawer-backdrop") closeDrawer();
  });
  document.querySelectorAll("#drawer-tabs .tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.drawerTab = btn.dataset.tab;
      document.querySelectorAll("#drawer-tabs .tab-btn").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      renderDrawerTab();
    });
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") closeDrawer();
  });

  checkSession();
});
