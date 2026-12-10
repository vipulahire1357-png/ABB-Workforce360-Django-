/* ============================================================
   Workforce360 — Attendance Overview
   Self-contained: activates when #page-attendance becomes visible
   (app.js openPage() toggles the section's `hidden` attribute).
   Endpoints: /api/attendance/overview, /associates, /export
   ============================================================ */
(() => {
  "use strict";
  const section = document.getElementById("page-attendance");
  if (!section) return;

  const $ = (s, r = section) => r.querySelector(s);
  const $$ = (s, r = section) => [...r.querySelectorAll(s)];
  const SVG_NS = "http://www.w3.org/2000/svg";
  const STORAGE_KEY = "wf-attendance-state-v1";
  const PAGE_SIZE = 25;

  const state = { period: "week", anchor: "", q: "", view: "all", status: "active", contractor: "", page: 1 };
  try { Object.assign(state, JSON.parse(sessionStorage.getItem(STORAGE_KEY) || "{}")); } catch {}
  state.page = Number(state.page) || 1;
  let overview = null;
  let tableData = null;
  let requestSeq = 0;
  let tableSeq = 0;

  /* ---------- helpers ---------- */
  async function api(url) {
    const res = await fetch(url, { credentials: "same-origin", headers: { Accept: "application/json" } });
    if (!res.ok) {
      let message = `Request failed (${res.status})`;
      try { const data = await res.json(); message = data.detail || message; } catch {}
      throw new Error(message);
    }
    return res.json();
  }
  function persist() {
    try { sessionStorage.setItem(STORAGE_KEY, JSON.stringify(state)); } catch {}
  }
  function params(extra = {}) {
    const p = new URLSearchParams({ period: state.period });
    if (state.anchor) p.set("date", state.anchor);
    Object.entries(extra).forEach(([k, v]) => { if (v !== "" && v !== undefined && v !== null) p.set(k, v); });
    return p;
  }
  function filterParams() {
    return { q: state.q, view: state.view, status: state.status, contractor: state.contractor };
  }
  function el(tag, cls, text) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  }
  function svg(tag, attrs = {}, text) {
    const node = document.createElementNS(SVG_NS, tag);
    Object.entries(attrs).forEach(([k, v]) => node.setAttribute(k, v));
    if (text !== undefined) node.textContent = text;
    return node;
  }
  const fmtPct = (v) => (v === null || v === undefined ? "—" : `${Number(v).toFixed(1)}%`);
  const fmtNum = (v) => (v === null || v === undefined ? "—" : Number(v).toLocaleString());
  function showError(message) {
    const box = $("#att-error");
    box.textContent = message || "";
    box.hidden = !message;
  }
  function debounce(fn, ms) {
    let t;
    return (...args) => { clearTimeout(t); t = setTimeout(() => fn(...args), ms); };
  }

  /* ---------- period controls ---------- */
  function syncControls() {
    $$("[data-att-period]").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.attPeriod === state.period)));
    $("#att-search").value = state.q;
    $("#att-view").value = state.view;
    $("#att-status").value = state.status;
  }
  $$("[data-att-period]").forEach((button) => button.addEventListener("click", () => {
    if (state.period === button.dataset.attPeriod) return;
    state.period = button.dataset.attPeriod;
    state.page = 1;
    loadAll();
  }));
  $("#att-prev").addEventListener("click", () => {
    if (!overview) return;
    state.anchor = overview.period.previous_anchor;
    state.page = 1;
    loadAll();
  });
  $("#att-next").addEventListener("click", () => {
    if (!overview || !overview.period.has_next) return;
    state.anchor = overview.period.next_anchor;
    state.page = 1;
    loadAll();
  });
  $("#att-date-picker").addEventListener("change", (event) => {
    if (!event.target.value) return;
    state.anchor = event.target.value;
    state.page = 1;
    loadAll();
  });
  $("#att-search").addEventListener("input", debounce((event) => {
    state.q = event.target.value.trim();
    state.page = 1;
    loadTable();
  }, 300));
  ["view", "status", "contractor"].forEach((key) => $(`#att-${key}`).addEventListener("change", (event) => {
    state[key] = event.target.value;
    state.page = 1;
    loadTable();
  }));
  $("#att-refresh").addEventListener("click", () => loadAll());
  $("#att-export").addEventListener("click", () => download("table", $("#att-export")));
  $("#att-download-report").addEventListener("click", () => download("report", $("#att-download-report")));

  /* ---------- data loading ---------- */
  async function loadAll() {
    persist();
    syncControls();
    const seq = ++requestSeq;
    showError("");
    $("#att-refresh").classList.add("spinning");
    renderChartState("Loading attendance trend…");
    try {
      const data = await api(`/api/attendance/overview?${params()}`);
      if (seq !== requestSeq) return;
      overview = data;
      if (!state.anchor) state.anchor = data.period.anchor;
      renderHeader();
      renderKpis();
      renderContractors(data.contractors || []);
      renderChart();
      $("#att-updated").textContent = formatTimestamp(data.generated_at);
      persist();
    } catch (error) {
      if (seq !== requestSeq) return;
      showError(error.message || "Attendance data could not be loaded.");
      renderChartState("Attendance trend unavailable.");
    } finally {
      if (seq === requestSeq) $("#att-refresh").classList.remove("spinning");
    }
    loadTable();
  }

  async function loadTable() {
    persist();
    const seq = ++tableSeq;
    const body = $("#att-table-body");
    body.replaceChildren(loadingRow("Loading associates…"));
    try {
      const data = await api(`/api/attendance/associates?${params({ ...filterParams(), page: state.page, page_size: PAGE_SIZE })}`);
      if (seq !== tableSeq) return;
      tableData = data;
      renderTable();
    } catch (error) {
      if (seq !== tableSeq) return;
      body.replaceChildren(loadingRow(error.message || "Associate attendance could not be loaded.", true));
      $("#att-pagination").replaceChildren();
    }
  }

  async function download(kind, button) {
    button.disabled = true;
    try {
      const res = await fetch(`/api/attendance/export?${params({ ...filterParams(), kind })}`, { credentials: "same-origin" });
      if (!res.ok) {
        let message = "Export failed";
        try { message = (await res.json()).detail || message; } catch {}
        throw new Error(message);
      }
      const disposition = res.headers.get("Content-Disposition") || "";
      const match = disposition.match(/filename="?([^";]+)"?/i);
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = match ? match[1] : `attendance-${kind}.csv`;
      document.body.append(link);
      link.click();
      setTimeout(() => { link.remove(); URL.revokeObjectURL(url); }, 200);
    } catch (error) {
      showError(error.message || "Export failed");
    } finally {
      button.disabled = false;
    }
  }

  /* ---------- header + KPIs ---------- */
  function renderHeader() {
    const p = overview.period;
    $("#att-range-text").textContent = p.label;
    $("#att-date-picker").value = state.anchor || p.anchor;
    $("#att-date-picker").max = overview.business_today;
    $("#att-next").disabled = !p.has_next;
    $("#att-target-label").textContent = String(overview.target_rate);
  }

  function arrow(up) {
    const icon = svg("svg", { viewBox: "0 0 20 20", fill: "currentColor", "aria-hidden": "true" });
    icon.append(svg("path", {
      "fill-rule": "evenodd", "clip-rule": "evenodd",
      d: up ? "M10 3a1 1 0 01.7.3l5 5a1 1 0 01-1.4 1.4L11 6.4V16a1 1 0 11-2 0V6.4L5.7 9.7a1 1 0 01-1.4-1.4l5-5A1 1 0 0110 3z"
            : "M10 17a1 1 0 01-.7-.3l-5-5a1 1 0 011.4-1.4L9 13.6V4a1 1 0 112 0v9.6l3.3-3.3a1 1 0 011.4 1.4l-5 5a1 1 0 01-.7.3z",
    }));
    return icon;
  }
  function renderChange(target, value, unit, label) {
    const box = $(target);
    box.replaceChildren();
    const strong = el("b");
    if (value === null || value === undefined) {
      strong.className = "flat";
      strong.textContent = "—";
      box.append(strong, el("span", "", "No comparison data"));
      return;
    }
    const cls = value > 0 ? "up" : value < 0 ? "down" : "flat";
    strong.className = cls;
    if (value !== 0) strong.append(arrow(value > 0));
    strong.append(document.createTextNode(`${value > 0 ? "+" : ""}${Number(value).toFixed(1)}${unit}`));
    box.append(strong, el("span", "", label));
  }
  function renderKpis() {
    const k = overview.kpis;
    $("#att-kpi-total").textContent = fmtNum(k.total_associates.value);
    $("#att-kpi-rate").textContent = fmtPct(k.attendance_rate.value);
    renderChange("#att-kpi-total-change", k.total_associates.change_pct, "%", overview.period.comparison_label);
    renderChange("#att-kpi-rate-change", k.attendance_rate.change_pp, " pp", overview.period.comparison_label);
    $("#att-kpi-rate").title = `${fmtNum(k.attendance_rate.present_days)} present of ${fmtNum(k.attendance_rate.expected_days)} expected associate-days (completed business days)`;
  }
  function renderContractors(list) {
    const select = $("#att-contractor");
    const current = state.contractor;
    select.replaceChildren(new Option("All contractors", ""));
    list.forEach((name) => select.append(new Option(name, name)));
    select.value = list.includes(current) ? current : "";
    state.contractor = select.value;
  }

  /* ---------- chart ---------- */
  function renderChartState(message) {
    const box = $("#att-chart");
    box.replaceChildren(el("div", "att-chart-state", message));
  }

  function renderChart() {
    if (!overview) return;
    const box = $("#att-chart");
    const items = overview.trend.items;
    if (!items.length) { renderChartState("No data for this period."); return; }
    const width = Math.max(320, box.clientWidth || 900);
    const height = 260;
    const pad = { top: 30, right: 12, bottom: 34, left: 38 };
    const plotW = width - pad.left - pad.right;
    const plotH = height - pad.top - pad.bottom;
    const y = (pct) => pad.top + plotH - (Math.max(0, Math.min(100, pct)) / 100) * plotH;
    const root = svg("svg", { viewBox: `0 0 ${width} ${height}`, preserveAspectRatio: "none", role: "presentation" });

    const grid = svg("g", { class: "grid" });
    for (let v = 0; v <= 100; v += 20) {
      grid.append(svg("line", { x1: pad.left, x2: width - pad.right, y1: y(v), y2: y(v) }));
      grid.append(svg("text", { x: pad.left - 8, y: y(v) + 4, "text-anchor": "end" }, String(v)));
    }
    root.append(grid);
    root.append(svg("line", { class: "axis", x1: pad.left, x2: width - pad.right, y1: y(0), y2: y(0) }));

    const groupW = plotW / items.length;
    const barW = Math.max(3, Math.min(56, groupW * 0.34));
    const showInside = barW >= 18;
    const showRate = groupW >= 44;
    const labelEvery = Math.max(1, Math.ceil(56 / groupW));

    items.forEach((item, index) => {
      const cx = pad.left + groupW * index + groupW / 2;
      const g = svg("g", { class: item.state === "in_progress" ? "is-progress" : "" });
      const tip = item.state === "future"
        ? `${item.sublabel}: no data yet`
        : `${item.sublabel}${item.state === "in_progress" ? " (in progress)" : ""}\nPresent: ${fmtNum(item.present)}\nNo entry: ${fmtNum(item.no_entry)}\nExpected: ${fmtNum(item.expected)}\nAttendance: ${fmtPct(item.rate)}`
          + (overview.trend.value_basis === "average_per_day" ? "\n(average per day)" : "");
      g.append(svg("title", {}, tip));
      if (item.state !== "future" && item.expected) {
        const presentTop = y(item.present_pct || 0);
        const noEntryTop = y(item.no_entry_pct || 0);
        const xBlue = cx - barW - 1;
        const xOrange = cx + 1;
        g.append(svg("rect", { class: "bar-present", x: xBlue, y: presentTop, width: barW, height: Math.max(0, y(0) - presentTop), rx: 3 }));
        g.append(svg("rect", { class: "bar-noentry", x: xOrange, y: noEntryTop, width: barW, height: Math.max(0, y(0) - noEntryTop), rx: 3 }));
        if (showInside) {
          const barHeight = y(0) - presentTop;
          if (barHeight > 20) g.append(svg("text", { class: "in-label", x: xBlue + barW / 2, y: presentTop + barHeight / 2 + 4, "text-anchor": "middle" }, fmtNum(item.present)));
          g.append(svg("text", { class: "top-label", x: xOrange + barW / 2, y: noEntryTop - 6, "text-anchor": "middle" }, fmtNum(item.no_entry)));
        }
        if (showRate) {
          g.append(svg("text", { class: "rate-label", x: xBlue + barW / 2, y: presentTop - 8, "text-anchor": "middle" },
            `${fmtPct(item.rate)}${item.state === "in_progress" ? "*" : ""}`));
        }
      } else if (item.state !== "future") {
        g.append(svg("text", { class: "future-label", x: cx, y: y(0) - 6, "text-anchor": "middle" }, "no roster"));
      }
      if (index % labelEvery === 0 || index === items.length - 1) {
        const text = overview.trend.granularity === "day" && overview.period.kind === "week"
          ? `${item.label}, ${item.sublabel}` : item.label;
        g.append(svg("text", { class: "xlabel", x: cx, y: height - 10, "text-anchor": "middle" }, text));
      }
      root.append(g);
    });

    const target = overview.target_rate;
    root.append(svg("line", { class: "target-line", x1: pad.left, x2: width - pad.right, y1: y(target), y2: y(target) }));
    box.replaceChildren(root);

    const notes = [];
    if (items.some((i) => i.state === "in_progress")) notes.push("* Current day/month in progress — rates exclude today's pending entries.");
    if (overview.trend.value_basis === "average_per_day") notes.push("Yearly bars show monthly attendance %; counts are average associates per day.");
    notes.push("Bar height = share of expected associates. No Entry Recorded is not a confirmed absence.");
    $("#att-chart-note").textContent = notes.join(" ");
  }
  window.addEventListener("resize", debounce(() => { if (!section.hidden) renderChart(); }, 200));

  /* ---------- table ---------- */
  const STATUS_TEXT = {
    present: "Present", no_entry: "No Entry Recorded", pending: "Today – no entry yet",
    not_joined: "Before joining date", future: "Future date", not_tracked: "Inactive – not tracked",
  };
  function statusIcon(status) {
    const node = el("span", `att-status att-status-${status}`);
    node.setAttribute("role", "img");
    node.setAttribute("aria-label", STATUS_TEXT[status] || status);
    node.title = STATUS_TEXT[status] || status;
    if (status === "present" || status === "no_entry") {
      const icon = svg("svg", { viewBox: "0 0 20 20", fill: "none", stroke: "currentColor", "stroke-width": "3", "stroke-linecap": "round", "stroke-linejoin": "round", "aria-hidden": "true" });
      icon.append(svg("path", { d: status === "present" ? "M5 10.5l3.2 3.2L15 7" : "M6 6l8 8M14 6l-8 8" }));
      node.append(icon);
    }
    return node;
  }
  function rateChip(rate, target) {
    if (rate === null || rate === undefined) return el("span", "att-chip att-chip-na", "—");
    const cls = rate >= target ? "good" : rate >= 75 ? "mid" : "low";
    return el("span", `att-chip att-chip-${cls}`, fmtPct(rate));
  }
  function loadingRow(message, isError) {
    const tr = el("tr");
    const td = el("td", isError ? "empty-state" : "loading-row");
    td.colSpan = 20;
    if (!isError) td.append(el("span", "spinner"));
    td.append(document.createTextNode(message));
    tr.append(td);
    return tr;
  }
  function th(label, sub, cls) {
    const cell = el("th", cls || "", label);
    if (sub) cell.append(el("span", "att-th-sub", sub));
    return cell;
  }

  function renderTable() {
    const data = tableData;
    const kind = data.period.kind;
    $(".att-table").classList.toggle("att-compact", kind === "year");
    const head = $("#att-table-head");
    const row = el("tr");
    row.append(th("#"), th("Photo"), th("Name", "", "att-left"), th("Associate ID", "", "att-left"));
    if (kind === "week") data.columns.forEach((c) => row.append(th(c.label, c.sublabel)));
    if (kind === "month") row.append(th("Daily status", data.period.label), th("Present"), th("No entry"));
    if (kind === "year") data.columns.forEach((c) => row.append(th(c.label)));
    row.append(th("Attendance %"));
    head.replaceChildren(row);

    const body = $("#att-table-body");
    if (!data.items.length) {
      const empty = loadingRow(state.q || state.view !== "all" || state.contractor
        ? "No associates match the current search and filters." : "No associates for this period.", true);
      body.replaceChildren(empty);
      renderPagination();
      return;
    }
    body.replaceChildren(...data.items.map((item) => {
      const tr = el("tr");
      tr.append(el("td", "", String(item.serial)));
      const photo = el("td");
      const img = el("img", "cell-thumb");
      img.loading = "lazy";
      img.alt = item.name;
      img.src = item.photo_url;
      img.addEventListener("error", () => { img.style.visibility = "hidden"; }, { once: true });
      photo.append(img);
      tr.append(photo);
      const name = el("td", "att-left");
      name.append(el("span", "att-name", item.name));
      if (item.status !== "Active") name.append(el("span", "att-id-sub", "Inactive"));
      tr.append(name);
      const id = el("td", "att-left cell-mono", item.associate_no);
      id.append(el("span", "att-id-sub", item.associate_id));
      tr.append(id);

      if (kind === "week") {
        item.cells.forEach((cell) => { const td = el("td"); td.append(statusIcon(cell.status)); tr.append(td); });
      } else if (kind === "month") {
        const td = el("td");
        const strip = el("span", "att-strip");
        item.cells.forEach((cell) => {
          const dot = el("i", `s-${cell.status}`);
          dot.title = `${cell.key}: ${STATUS_TEXT[cell.status] || cell.status}`;
          strip.append(dot);
        });
        strip.setAttribute("aria-label", `${item.present_including_today} days with an accepted entry`);
        td.append(strip);
        tr.append(td, el("td", "", fmtNum(item.present_days)), el("td", "", fmtNum(item.no_entry_days)));
      } else {
        item.cells.forEach((cell) => {
          const td = el("td");
          if (cell.status === "rate") {
            const chip = rateChip(cell.rate, data.target_rate);
            chip.className = chip.className.replace("att-chip ", "att-month-cell ");
            chip.title = `${cell.present_days} of ${cell.expected_days} days`;
            td.append(chip);
          } else if (cell.status === "not_tracked" && cell.present_days) {
            td.append(el("span", "att-month-cell att-chip-na", `${cell.present_days}d`));
          } else {
            td.append(statusIcon(cell.status === "rate" ? "future" : cell.status));
          }
          tr.append(td);
        });
      }
      const rateTd = el("td");
      const chip = rateChip(item.rate, data.target_rate);
      if (item.expected_days !== null) chip.title = `${item.present_days} of ${item.expected_days} days`;
      rateTd.append(chip);
      tr.append(rateTd);
      return tr;
    }));
    renderPagination();
  }

  function renderPagination() {
    const box = $("#att-pagination");
    const { page, page_size: size, total } = tableData;
    box.replaceChildren();
    const first = total ? (page - 1) * size + 1 : 0;
    box.append(el("span", "", `Showing ${first}–${Math.min(page * size, total)} of ${total}`));
    const controls = el("div", "pagination-controls");
    const prev = el("button", "btn btn-secondary btn-xs", "← Previous");
    prev.type = "button";
    prev.disabled = page <= 1;
    prev.addEventListener("click", () => { state.page = page - 1; loadTable(); });
    const next = el("button", "btn btn-secondary btn-xs", "Next →");
    next.type = "button";
    next.disabled = page * size >= total;
    next.addEventListener("click", () => { state.page = page + 1; loadTable(); });
    controls.append(prev, el("span", "", `Page ${page}`), next);
    box.append(controls);
  }

  function formatTimestamp(value) {
    if (!value) return "—";
    const d = new Date(value);
    return Number.isNaN(d.getTime()) ? value : d.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
  }

  /* ---------- activation (no app.js changes needed) ---------- */
  function activate() {
    const crumb = document.getElementById("header-breadcrumb");
    if (crumb) crumb.textContent = "Workforce360 · Attendance Overview";
    loadAll();
  }
  let wasHidden = section.hidden;
  new MutationObserver(() => {
    if (wasHidden && !section.hidden) activate();
    wasHidden = section.hidden;
  }).observe(section, { attributes: true, attributeFilter: ["hidden"] });
  syncControls();
  if (!section.hidden) activate();
})();
