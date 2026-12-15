"use strict";
/* POC Break UI — no framework. Pages: live, watch, journal, slip, bt, cfg (hash routed). */

// ============ helpers ============
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const isNum = v => v != null && v !== "" && !isNaN(v);
const INR = v => !isNum(v) ? "—" : (v < 0 ? "−₹" : "₹") + Math.abs(Math.round(v)).toLocaleString("en-IN");
const SINR = v => !isNum(v) ? "—" : (v > 0 ? "+" : "") + INR(v);
const N = (v, d = 2) => !isNum(v) ? "—" : (+v).toLocaleString("en-IN", {minimumFractionDigits: d, maximumFractionDigits: d});
const P = (v, d = 2) => !isNum(v) ? "—" : (v > 0 ? "+" : "") + (+v).toFixed(d) + "%";
const P0 = (v, d = 1) => !isNum(v) ? "—" : (+v).toFixed(d) + "%";
const cls = v => v > 0 ? "up" : v < 0 ? "dn" : "";
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
const css = n => getComputedStyle(document.documentElement).getPropertyValue(n).trim();
const sideTag = s => `<span class="tag ${String(s).toLowerCase()}">${esc(s)}</span>`;
const kpi = (l, v, c = "", h = "") => `<div class="kpi"><div class="l">${esc(l)}</div><div class="v ${c}">${v}</div>${h ? `<div class="h">${h}</div>` : ""}</div>`;

function toast(msg, kind = "", ms = 4000) {
  const t = document.createElement("div");
  t.className = "toast " + kind; t.textContent = msg; $("#toasts").append(t);
  setTimeout(() => t.remove(), ms);
}

/** Promise<boolean | string>. opts: {title, body, ok, danger, require (text the user must type), input} */
function dialog(opts) {
  return new Promise(res => {
    const d = $("#dlg"), ok = $("#dlgOk"), no = $("#dlgNo"), inp = $("#dlgIn");
    $("#dlgT").textContent = opts.title || "Confirm";
    $("#dlgB").textContent = opts.body || "";
    ok.textContent = opts.ok || "OK";
    ok.className = "btn " + (opts.danger ? "danger" : "primary");
    inp.hidden = !(opts.require || opts.input);
    inp.value = ""; inp.placeholder = opts.require || opts.input || "";
    ok.disabled = !!opts.require;
    inp.oninput = () => { if (opts.require) ok.disabled = inp.value.trim() !== opts.require; };
    const prev = document.activeElement;
    const close = v => { d.hidden = true; document.removeEventListener("keydown", key); prev && prev.focus && prev.focus(); res(v); };
    const key = e => { if (e.key === "Escape") close(false); if (e.key === "Enter" && !ok.disabled) close(opts.input ? inp.value : true); };
    ok.onclick = () => close(opts.input ? inp.value : (opts.require ? inp.value.trim() : true));
    no.onclick = () => close(false);
    d.hidden = false; document.addEventListener("keydown", key);
    (inp.hidden ? no : inp).focus();
  });
}

async function api(path, opts = {}) {
  let r;
  try {
    r = await fetch(path, {credentials: "same-origin", headers: {"content-type": "application/json"}, ...opts,
      body: opts.body ? JSON.stringify(opts.body) : undefined});
  } catch (e) { throw new Error("network error — server unreachable"); }
  if (r.status === 401) { showLogin(); throw new Error("login required"); }
  const j = r.headers.get("content-type")?.includes("json") ? await r.json() : await r.text();
  if (!r.ok) throw new Error((j && j.detail) || r.statusText || "request failed");
  return j;
}

/** panel state line: kind = "loading" | "error" | "empty" | null */
function setState(el, kind, msg = "", retry = null) {
  if (!el) return;
  el.className = "state" + (kind ? " on" : "") + (kind === "error" ? " err" : "");
  el.innerHTML = !kind ? "" : (kind === "loading" ? `<span class="spin"></span>` : "") + `<span>${esc(msg)}</span>` +
    (retry ? ` <button class="btn sm">Retry</button>` : "");
  if (retry) $("button", el).onclick = retry;
}

/** Sortable table. cols: [{k, t, f(v,row)->html, n (numeric), s:false (not sortable), c(v,row)->class}] */
function table(el, cols, rows, o = {}) {
  el._args = [cols, rows, o];
  const st = el._st || (el._st = {k: o.sort || null, d: o.dir || 1});
  el.innerHTML = `<thead><tr>${cols.map(c => `<th class="${c.n ? "n" : ""} ${c.s === false ? "" : "s"}" data-k="${c.k}" ${c.title ? `title="${esc(c.title)}"` : ""}>${c.t}${st.k === c.k ? `<span class="ar">${st.d > 0 ? "▲" : "▼"}</span>` : ""}</th>`).join("")}</tr></thead><tbody></tbody>`;
  let rs = rows.slice();
  if (st.k) {
    const k = st.k;
    rs.sort((a, b) => {
      const x = a[k], y = b[k];
      if (x == null && y == null) return 0; if (x == null) return 1; if (y == null) return -1;
      return (x > y ? 1 : x < y ? -1 : 0) * st.d;
    });
  }
  const max = o.max || 2000, shown = rs.slice(0, max);
  $("tbody", el).innerHTML = shown.length ? shown.map(r => `<tr class="${o.onRow ? "click" : ""} ${o.rowCls ? o.rowCls(r) : ""}" ${o.key ? `data-key="${esc(r[o.key])}"` : ""}>` +
    cols.map(c => { const v = r[c.k]; return `<td class="${c.n ? "n" : ""} ${c.c ? c.c(v, r) : ""}">${c.f ? c.f(v, r) : esc(v ?? "")}</td>`; }).join("") + `</tr>`).join("")
    + (rs.length > max ? `<tr><td colspan="${cols.length}" class="empty">${rs.length - max} more — use the CSV</td></tr>` : "")
    : `<tr><td colspan="${cols.length}" class="empty">${esc(o.empty || "Nothing to show")}</td></tr>`;
  $$("th.s", el).forEach(th => th.onclick = () => {
    st.d = st.k === th.dataset.k ? -st.d : (o.firstDir || 1); st.k = th.dataset.k; table(el, ...el._args);
  });
  if (o.onRow) $("tbody", el).onclick = e => {
    if (e.target.closest("button,a,input")) return;
    const tr = e.target.closest("tr[data-key]"); if (tr) o.onRow(tr.dataset.key);
  };
}

// ============ auth ============
function showLogin() { $("#app").hidden = true; $("#login").hidden = false; $("#lu").focus(); }
$("#loginForm").onsubmit = async e => {
  e.preventDefault(); $("#lerr").textContent = "";
  try { await api("/api/login", {method: "POST", body: {username: $("#lu").value, password: $("#lp").value}}); start(); }
  catch (err) { $("#lerr").textContent = err.message === "Unauthorized" ? "Wrong username or password" : err.message; }
};

// ============ router ============
let page = "live";
const loaders = {live: () => drawChart(), watch: loadWatch, journal: loadJournal, slip: loadSlip, bt: loadBt, cfg: loadCfg};
function route() {
  const p = (location.hash || "#live").slice(1);
  page = loaders[p] ? p : "live";
  $$(".page").forEach(s => s.hidden = s.id !== "p-" + page);
  $$("#nav a").forEach(a => a.classList.toggle("on", a.dataset.p === page));
  try { loaders[page](); } catch (e) { toast(e.message, "bad"); }
}
window.addEventListener("hashchange", route);

// ============ live push ============
let ws, wsTry = 0, sym = localStorage.getItem("sym") || "", last = null, lastMsgAt = 0, chartData = null;
function connect() {
  const proto = location.protocol === "https:" ? "wss" : "ws";
  ws = new WebSocket(`${proto}://${location.host}/ws?sym=${encodeURIComponent(sym)}`);
  ws.onopen = () => { wsTry = 0; $("#connBanner").hidden = true; };
  ws.onmessage = e => { const m = JSON.parse(e.data); if (m.type === "update") onUpdate(m); };
  ws.onclose = e => {
    if (e.code === 4401) return showLogin();
    const wait = Math.min(30, 2 ** Math.min(wsTry++, 4));
    const b = $("#connBanner"); b.hidden = false; b.textContent = `Connection to the server lost — reconnecting in ${wait}s…`;
    setTimeout(connect, wait * 1000);
  };
}
setInterval(() => {   // stale-data guard: the server pushes at least every ~5 s
  if (!lastMsgAt || $("#connBanner").textContent.startsWith("Connection")) return;
  const age = (Date.now() - lastMsgAt) / 1000, b = $("#connBanner");
  if (age > 15 && ws && ws.readyState === 1) { b.hidden = false; b.textContent = `No update from the server for ${Math.round(age)}s — figures may be stale`; }
  else if (age <= 15 && b.textContent.startsWith("No update")) b.hidden = true;
}, 3000);

function onUpdate(m) {
  last = m; lastMsgAt = Date.now();
  renderTop(m.status);
  if (page === "live") { renderLive(m.status); renderScanner(m.scanner); }
  if (m.chart) { chartData = m.chart; if (page === "live") drawChart(); }
}

function renderTop(s) {
  const f = $("#feedChip"), st = s.feed.state;
  const good = ["STREAMING", "SIMULATED"].includes(st), warn = ["WARMING_UP", "LOADING_INSTRUMENTS", "RECONNECTING", "STARTING"].includes(st);
  $(".dot", f).className = "dot " + (good ? "ok" : warn ? "warn" : "bad");
  $("span", f).textContent = st.replaceAll("_", " ").toLowerCase();
  f.title = s.feed.note || "";
  $("#clockChip").textContent = s.now.slice(11, 19) + " IST · " + s.stocks + " stocks";
  const nf = s.nifty || {}, nc = $("#niftyChip");
  $("span", nc).textContent = nf.ltp ? `${N(nf.ltp)} ${P(nf.chg_pct)}` + (s.nifty_gate ? (nf.below_open == null ? " · gate: no data" : nf.below_open ? " · below open" : " · above open") : "") : "no data";
  nc.className = "chip " + (nf.chg_pct > 0 ? "ok" : nf.chg_pct < 0 ? "bad" : "");
  nc.title = "NIFTY 50: last closed 1-minute candle vs today's open" + (s.nifty_gate ? " · NIFTY gate ON (shorts only while NIFTY is below its open)" : " · NIFTY gate off");
  $("#simBanner").hidden = !s.simulated;
  $("#killBanner").hidden = !s.killed;
  $("#liveBanner").hidden = s.mode !== "live";
  $("#killBtn").hidden = s.killed; $("#resumeBtn").hidden = !s.killed;
  $$("#modeSeg button").forEach(b => { const on = b.dataset.m === s.mode; b.classList.toggle("on", on); b.setAttribute("aria-pressed", on); });
  $("#autoT").checked = !!s.auto;
  const d = s.day, tot = d.realised + d.unrealised, pc = $("#pnlChip");
  pc.textContent = `Day ${SINR(tot)}`; pc.className = "chip strong " + (tot > 0 ? "ok" : tot < 0 ? "bad" : "");
}

function renderLive(s) {
  const d = s.day;
  $("#dayKpis").innerHTML = kpi("Realised", SINR(d.realised), cls(d.realised)) + kpi("Open P&L", SINR(d.unrealised), cls(d.unrealised)) +
    kpi("Trades today", d.trades) + kpi("Capital in use", INR(d.margin_used), "", "of " + INR(d.capital)) +
    kpi("Mode", s.mode.toUpperCase(), s.mode === "live" ? "dn" : "", s.auto ? "auto-trade on" : "manual: take or skip") +
    kpi("NIFTY gate", s.nifty_gate ? "ON" : "off", "", s.nifty_gate ? "shorts only below NIFTY open" : "not filtering");
  $("#dayNote").innerHTML = `Trades with <b>${s.instrument === "OPT" ? "ATM options" : "equity (MIS)"}</b> · entries ${esc(s.entry_window[0])}–${esc(s.entry_window[1])} · square-off ${esc(s.square_off)} · ${s.tf}-minute candles` +
    (s.warming ? " · <span class='warn'>warming up from today's candles</span>" : "") + (s.feed.note ? ` · <span class="muted">${esc(s.feed.note)}</span>` : "");
  const sigs = s.signals || [];
  $("#sigList").innerHTML = sigs.length ? sigs.slice(0, 40).map(g => {
    const pend = g.status === "PENDING";
    return `<div class="li">${sideTag(g.side)}<b class="clk" data-sym="${esc(g.sym)}" style="cursor:pointer">${esc(g.sym)}</b>
      <span class="muted mono">${g.at.slice(11, 16)}</span><span class="mono">@ ${N(g.entry)}</span><span class="muted mono">stop ${N(g.stop)} (${N(g.stop_pct)}%)</span>
      <span class="grow"></span>${pend ? `<button class="btn sm primary" data-take="${g.id}">Take</button><button class="btn sm" data-skip="${g.id}">Skip</button>` : `<span class="tag ${g.status.startsWith("TAKEN") ? "" : "warn"}">${esc(g.status)}</span>`}
      <span class="why">${esc(g.reason)}</span></div>`;
  }).join("") : `<div class="empty">No signals yet today</div>`;
  table($("#openT"), [
    {k: "sym", t: "Stock", f: v => `<b>${esc(v)}</b>`}, {k: "side", t: "Side", f: sideTag},
    {k: "instrument", t: "Inst", f: (v, p) => (v === "OPT" ? esc(p.tradingsymbol) : "EQ") + (p.mode === "live" ? ' <span class="tag live">LIVE</span>' : "")},
    {k: "qty", t: "Qty", n: 1}, {k: "entry_px", t: "Entry", n: 1, f: v => N(v)}, {k: "spot", t: "Spot", n: 1, f: v => N(v)},
    {k: "stop", t: "Stop", n: 1, f: v => N(v)}, {k: "r_now", t: "R", n: 1, f: v => N(v), c: cls}, {k: "mark", t: "P&L", n: 1, f: SINR, c: cls},
    {k: "id", t: "", s: false, f: (v, p) => p.status === "OPEN" ? `<button class="btn sm" data-exit="${v}">Exit</button>` : esc(p.status)},
  ], s.open || [], {key: "sym", onRow: selectSym, empty: "No open positions"});
  table($("#closedT"), [
    {k: "sym", t: "Stock"}, {k: "side", t: "Side", f: sideTag}, {k: "entry_px", t: "Entry", n: 1, f: v => N(v)},
    {k: "exit_px", t: "Exit", n: 1, f: v => N(v)}, {k: "exit_reason", t: "Reason"}, {k: "pnl", t: "Net", n: 1, f: SINR, c: cls},
  ], s.closed_today || [], {key: "sym", onRow: selectSym, empty: "None yet"});
}

document.addEventListener("click", async e => {
  const t = e.target.closest("[data-take],[data-skip],[data-exit],.clk[data-sym]");
  if (!t) return;
  try {
    if (t.dataset.take) { t.disabled = true; const r = await api(`/api/signals/${t.dataset.take}/take`, {method: "POST"}); toast(r.message, "ok"); }
    else if (t.dataset.skip) await api(`/api/signals/${t.dataset.skip}/skip`, {method: "POST"});
    else if (t.dataset.exit) { if (await dialog({title: "Exit position", body: "Exit this position now at market?", ok: "Exit", danger: true})) { await api(`/api/positions/${t.dataset.exit}/exit`, {method: "POST"}); toast("Exiting", "ok"); } }
    else if (t.dataset.sym) selectSym(t.dataset.sym);
  } catch (err) { toast(err.message, "bad"); t.disabled = false; }
});
function selectSym(s) {
  sym = s; localStorage.setItem("sym", s);
  if (ws && ws.readyState === 1) ws.send(JSON.stringify({sym}));
  if (page !== "live") location.hash = "#live";
  $$("#scanT tbody tr").forEach(r => r.classList.toggle("sel", r.dataset.key === s));
  $("#chTitle").textContent = s + " · loading…";
}

function renderScanner(rows) {
  const only = $("#onlyActive").checked, q = $("#scanQ").value.trim().toUpperCase();
  const r = rows.filter(x => (!only || x.active) && (!q || x.sym.includes(q)));
  $("#scanCount").textContent = `${r.length} / ${rows.length}`;
  table($("#scanT"), [
    {k: "sym", t: "Stock", f: v => `<b>${esc(v)}</b>`}, {k: "ltp", t: "LTP", n: 1, f: v => N(v)}, {k: "chg_pct", t: "Chg", n: 1, f: v => P(v), c: cls},
    {k: "early_drop_pct", t: "Early drop", n: 1, f: v => N(v) + "%", c: () => "dn"}, {k: "early_rise_pct", t: "Early rise", n: 1, f: v => N(v) + "%", c: () => "up"},
    {k: "poc", t: "POC", n: 1, f: v => N(v)}, {k: "vs_poc_pct", t: "vs POC", n: 1, f: v => P(v), c: cls},
    {k: "long", t: "Long", c: v => String(v).startsWith("SIGNAL") ? "up" : "muted"}, {k: "short", t: "Short", c: v => String(v).startsWith("SIGNAL") ? "dn" : "muted"},
  ], r, {key: "sym", onRow: selectSym, rowCls: x => x.sym === sym ? "sel" : "", empty: rows.length ? "No stock matches" : "Waiting for candles"});
}
$("#onlyActive").onchange = $("#scanQ").oninput = () => last && renderScanner(last.scanner);

// mode / auto / kill
$$("#modeSeg button").forEach(b => b.onclick = async () => {
  try {
    if (b.dataset.m === "live") {
      const v = await dialog({title: "Switch to LIVE trading", body: "Real orders will be placed in your Zerodha account (MIS equity, or ATM option buys) with today's Kite session.\nType GO LIVE to confirm.", ok: "Go live", danger: true, require: "GO LIVE"});
      if (!v) return;
      await api("/api/mode", {method: "POST", body: {mode: "live", confirm: v}}); toast("LIVE trading on", "bad");
    } else { await api("/api/mode", {method: "POST", body: {mode: "paper"}}); toast("Paper mode", "ok"); }
  } catch (e) { toast(e.message, "bad"); }
});
$("#autoT").onchange = async e => { try { await api("/api/auto", {method: "POST", body: {on: e.target.checked}}); toast(e.target.checked ? "Auto-trade on" : "Auto-trade off"); } catch (err) { toast(err.message, "bad"); e.target.checked = !e.target.checked; } };
$("#killBtn").onclick = async () => {
  if (!await dialog({title: "Kill switch", body: "Exit every open position, switch to paper and block entries for the rest of today?", ok: "Kill", danger: true})) return;
  try { const r = await api("/api/kill", {method: "POST"}); toast(`Kill switch on — ${r.closed} position(s) exiting`, "bad"); } catch (e) { toast(e.message, "bad"); }
};
$("#resumeBtn").onclick = async () => { try { await api("/api/resume", {method: "POST"}); toast("Entries allowed again", "ok"); } catch (e) { toast(e.message, "bad"); } };

// ============ charts ============
function setupCanvas(cv) {
  const dpr = window.devicePixelRatio || 1, w = cv.clientWidth || cv.parentElement.clientWidth || 600;
  const h = +(cv.dataset.h || 240) * (w < 560 ? 0.8 : 1);
  cv.width = w * dpr; cv.height = h * dpr; cv.style.height = h + "px";
  const g = cv.getContext("2d"); g.setTransform(dpr, 0, 0, dpr, 0, 0); g.font = "11px Inter,system-ui,sans-serif";
  return [g, w, h];
}
const redraw = new Map();          // canvas -> draw fn (for resize)
new ResizeObserver(() => { for (const [cv, fn] of redraw) if (cv.offsetParent) fn(); }).observe(document.body);
function tipAt(cv, html, x, y, W) { const t = cv.parentElement.querySelector(".tip"); if (!html) { t.style.display = "none"; return; }
  t.innerHTML = html; t.style.display = "block"; t.style.left = Math.min(x + 12, W - 200) + "px"; t.style.top = Math.max(0, y - 40) + "px"; }
function noData(g, msg) { g.fillStyle = css("--muted"); g.fillText(msg, 12, 24); }

function lineChart(cv, labels, series, o = {}) {
  const draw = () => {
    const [g, W, H] = setupCanvas(cv); g.clearRect(0, 0, W, H);
    if (!labels.length) return noData(g, o.empty || "No data");
    const all = series.flatMap(s => s.values).concat([0]);
    let lo = Math.min(...all), hi = Math.max(...all); const pad = (hi - lo) * 0.08 || 1; lo -= pad; hi += pad;
    const L = 72, R = 10, T = 10, B = H - 22, n = labels.length;
    const x = i => L + (n === 1 ? (W - L - R) / 2 : i * (W - L - R) / (n - 1)), y = v => T + (hi - v) / (hi - lo) * (B - T);
    g.strokeStyle = css("--line"); g.fillStyle = css("--muted");
    for (let k = 0; k <= 4; k++) { const v = lo + (hi - lo) * k / 4; g.beginPath(); g.moveTo(L, y(v)); g.lineTo(W - R, y(v)); g.stroke(); g.fillText((o.fmt || INR)(v), 2, y(v) + 4); }
    g.strokeStyle = css("--line2"); g.beginPath(); g.moveTo(L, y(0)); g.lineTo(W - R, y(0)); g.stroke();
    series.forEach(s => { g.strokeStyle = s.color; g.lineWidth = s.width || 2; g.beginPath(); s.values.forEach((v, i) => i ? g.lineTo(x(i), y(v)) : g.moveTo(x(i), y(v))); g.stroke(); g.lineWidth = 1; });
    g.fillStyle = css("--muted"); const step = Math.ceil(n / 6);
    labels.forEach((l, i) => { if (i % step === 0) g.fillText(String(l).slice(5), x(i) - 14, H - 6); });
    cv.onmousemove = e => { const r = cv.getBoundingClientRect(), fx = e.clientX - r.left;
      const i = Math.max(0, Math.min(n - 1, Math.round((fx - L) / ((W - L - R) / Math.max(n - 1, 1)))));
      tipAt(cv, `<b>${esc(labels[i])}</b><br>` + series.map(s => `${esc(s.name)}: ${(o.fmt || SINR)(s.values[i])}`).join("<br>"), fx, 50, W); };
    cv.onmouseleave = () => tipAt(cv, null);
  };
  redraw.set(cv, draw); draw();
}

function barChart(cv, labels, values, o = {}) {
  const draw = () => {
    const [g, W, H] = setupCanvas(cv); g.clearRect(0, 0, W, H);
    if (!values.length) return noData(g, o.empty || "No data");
    let lo = Math.min(0, ...values), hi = Math.max(0, ...values); const pad = (hi - lo) * 0.08 || 1; lo -= lo < 0 ? pad : 0; hi += pad;
    const L = 64, R = 8, T = 8, B = H - 22, n = values.length, bw = (W - L - R) / n;
    const y = v => T + (hi - v) / (hi - lo) * (B - T), fmt = o.fmt || INR;
    g.strokeStyle = css("--line"); g.fillStyle = css("--muted");
    for (let k = 0; k <= 4; k++) { const v = lo + (hi - lo) * k / 4; g.beginPath(); g.moveTo(L, y(v)); g.lineTo(W - R, y(v)); g.stroke(); g.fillText(fmt(v), 2, y(v) + 4); }
    values.forEach((v, i) => { g.fillStyle = v >= 0 ? css("--up") : css("--dn"); g.globalAlpha = .85;
      g.fillRect(L + i * bw + bw * 0.15, Math.min(y(v), y(0)), Math.max(1, bw * 0.7), Math.max(1, Math.abs(y(v) - y(0)))); g.globalAlpha = 1; });
    g.fillStyle = css("--muted"); const step = Math.ceil(n / 8);
    labels.forEach((l, i) => { if (i % step === 0) g.fillText(String(l).slice(-6), L + i * bw, H - 6); });
    cv.onmousemove = e => { const r = cv.getBoundingClientRect(), fx = e.clientX - r.left, i = Math.floor((fx - L) / bw);
      tipAt(cv, i >= 0 && i < n ? `<b>${esc(labels[i])}</b><br>${(o.tipFmt || fmt)(values[i])}` : null, fx, 50, W); };
    cv.onmouseleave = () => tipAt(cv, null);
  };
  redraw.set(cv, draw); draw();
}

/** bins: [{lo, hi, n}], marks: [{v, label, color}] */
function histChart(cv, bins, marks = [], o = {}) {
  const draw = () => {
    const [g, W, H] = setupCanvas(cv); g.clearRect(0, 0, W, H);
    if (!bins || !bins.length) return noData(g, "No data");
    const L = 10, R = 10, T = 16, B = H - 22, lo = bins[0].lo, hi = bins[bins.length - 1].hi, mx = Math.max(...bins.map(b => b.n));
    const x = v => L + (v - lo) / ((hi - lo) || 1) * (W - L - R), y = c => B - c / (mx || 1) * (B - T);
    bins.forEach(b => { g.fillStyle = (b.hi <= 0 ? css("--dn") : b.lo >= 0 ? css("--up") : css("--muted")); g.globalAlpha = .7;
      g.fillRect(x(b.lo) + 0.5, y(b.n), Math.max(1, x(b.hi) - x(b.lo) - 1), B - y(b.n)); g.globalAlpha = 1; });
    g.strokeStyle = css("--line2"); g.beginPath(); g.moveTo(L, B); g.lineTo(W - R, B); g.stroke();
    marks.forEach((m, k) => { if (!isNum(m.v)) return; const xx = x(m.v); g.strokeStyle = m.color || css("--fg"); g.setLineDash([4, 3]);
      g.beginPath(); g.moveTo(xx, T - 4); g.lineTo(xx, B); g.stroke(); g.setLineDash([]); g.fillStyle = m.color || css("--fg");
      g.fillText(m.label, Math.min(Math.max(xx + 3, 2), W - 90), T + 2 + k * 12); });
    g.fillStyle = css("--muted"); [lo, (lo + hi) / 2, hi].forEach((v, k) => g.fillText((o.fmt || INR)(v), k === 0 ? L : k === 1 ? W / 2 - 20 : W - R - 60, H - 6));
    cv.onmousemove = e => { const r = cv.getBoundingClientRect(), fx = e.clientX - r.left, v = lo + (fx - L) / (W - L - R) * (hi - lo);
      const b = bins.find(b => v >= b.lo && v <= b.hi); tipAt(cv, b ? `${(o.fmt || INR)(b.lo)} … ${(o.fmt || INR)(b.hi)}<br>${b.n} runs` : null, fx, 50, W); };
    cv.onmouseleave = () => tipAt(cv, null);
  };
  redraw.set(cv, draw); draw();
}

// price chart with FRVP profile
function drawChart() {
  const cv = $("#chart");
  const draw = () => {
    const d = chartData, [g, W, H] = setupCanvas(cv); g.clearRect(0, 0, W, H);
    if (!d || !d.bars || (!d.bars.length && !d.forming)) {
      noData(g, sym ? "No candles for " + sym + " yet" : "Pick a stock in the scanner, watchlist or a signal");
      $("#chTitle").textContent = sym || "Chart"; $("#chInfo").textContent = ""; return;
    }
    const bars = d.bars.concat(d.forming ? [{...d.forming, forming: true}] : []);
    $("#chTitle").textContent = `${d.sym} · ${d.tf}m`;
    $("#chInfo").textContent = `POC ${N(d.poc)} · VA ${d.va ? N(d.va[0]) + "–" + N(d.va[1]) : "—"}` + (d.status ? ` · long: ${d.status.LONG || "—"} · short: ${d.status.SHORT || "—"}` : "");
    const pr = Math.min(170, W * 0.24), axis = 58, pw = W - pr - axis, top = 10, bot = H - 22;
    let lo = Math.min(...bars.map(b => b.l)), hi = Math.max(...bars.map(b => b.h));
    (d.ema || []).forEach(v => { if (v != null) { lo = Math.min(lo, v); hi = Math.max(hi, v); } });
    (d.positions || []).forEach(p => { if (p.stop0) { lo = Math.min(lo, p.stop0); hi = Math.max(hi, p.stop0); } });
    (d.signals || []).forEach(s => { lo = Math.min(lo, s.stop); hi = Math.max(hi, s.stop); });
    const pad = (hi - lo) * 0.06 || 1; lo -= pad; hi += pad;
    const y = v => top + (hi - v) / (hi - lo) * (bot - top), n = Math.max(bars.length, 20), bw = pw / n, x = i => i * bw + bw / 2;
    g.strokeStyle = css("--line"); g.fillStyle = css("--muted");
    for (let k = 0; k <= 5; k++) { const v = lo + (hi - lo) * k / 5, yy = y(v); g.beginPath(); g.moveTo(0, yy); g.lineTo(pw, yy); g.stroke(); g.fillText(N(v), pw + pr + 4, yy + 4); }
    if (d.va) { g.fillStyle = "#4c9aff18"; g.fillRect(0, y(d.va[1]), pw + pr, y(d.va[0]) - y(d.va[1])); }
    if (d.profile && d.profile.length) {
      const mx = Math.max(...d.profile.map(r => r[1])), rh = Math.max(1, Math.abs(y(0) - y(d.row)) - 0.5);
      d.profile.forEach(([p, v]) => { g.fillStyle = Math.abs(p - d.poc) < d.row / 2 ? "#f0b429" : "#4c9aff66"; g.fillRect(pw + 4, y(p) - rh / 2, (pr - 8) * v / mx, rh); });
    }
    bars.forEach((b, i) => {
      const col = b.c >= b.o ? css("--up") : css("--dn");
      g.strokeStyle = col; g.fillStyle = col; g.globalAlpha = b.forming ? 0.6 : 1;
      g.beginPath(); g.moveTo(x(i), y(b.h)); g.lineTo(x(i), y(b.l)); g.stroke();
      const bh = Math.max(1, Math.abs(y(b.o) - y(b.c))), bwid = Math.max(2, bw * 0.65);
      b.forming ? g.strokeRect(x(i) - bwid / 2, Math.min(y(b.o), y(b.c)), bwid, bh) : g.fillRect(x(i) - bwid / 2, Math.min(y(b.o), y(b.c)), bwid, bh);
      g.globalAlpha = 1;
    });
    if (d.ema && d.ema.length) { g.strokeStyle = "#5aa9ff"; g.lineWidth = 1.5; g.beginPath();
      d.ema.forEach((v, i) => { if (v == null) return; i ? g.lineTo(x(i), y(v)) : g.moveTo(x(i), y(v)); }); g.stroke(); g.lineWidth = 1; }
    if (d.poc) { g.strokeStyle = "#f0b429"; g.setLineDash([5, 4]); g.beginPath(); g.moveTo(0, y(d.poc)); g.lineTo(pw + pr, y(d.poc)); g.stroke(); g.setLineDash([]);
      g.fillStyle = "#f0b429"; g.fillText("POC " + N(d.poc), 4, y(d.poc) - 4); }
    const idx = t => bars.findIndex(b => b.t === t);
    (d.signals || []).forEach(s => {
      const i = idx(s.bar_t); if (i < 0) return;
      const long = s.side === "LONG", yy = long ? y(bars[i].l) + 12 : y(bars[i].h) - 12;
      g.fillStyle = s.accepted ? (long ? css("--up") : css("--dn")) : css("--muted");
      g.beginPath(); if (long) { g.moveTo(x(i), yy - 9); g.lineTo(x(i) - 6, yy + 2); g.lineTo(x(i) + 6, yy + 2); } else { g.moveTo(x(i), yy + 9); g.lineTo(x(i) - 6, yy - 2); g.lineTo(x(i) + 6, yy - 2); }
      g.fill();
      g.strokeStyle = css("--warn"); g.setLineDash([2, 3]); g.beginPath(); g.moveTo(x(i), y(s.stop)); g.lineTo(pw, y(s.stop)); g.stroke(); g.setLineDash([]);
    });
    (d.positions || []).filter(p => p.status === "OPEN").forEach(p => {
      g.strokeStyle = css("--warn"); g.beginPath(); g.moveTo(0, y(p.stop)); g.lineTo(pw, y(p.stop)); g.stroke();
      g.fillStyle = css("--warn"); g.fillText("stop " + N(p.stop), 4, y(p.stop) - 3);
    });
    g.fillStyle = css("--muted");
    const tstep = Math.ceil(n / Math.max(3, Math.floor(pw / 70)));
    bars.forEach((b, i) => { if (i % tstep === 0) g.fillText(b.t.slice(11, 16), x(i) - 14, H - 6); });
    cv.onmousemove = e => {
      const r = cv.getBoundingClientRect(), i = Math.floor((e.clientX - r.left) / bw);
      if (i < 0 || i >= bars.length || e.clientX - r.left > pw) return tipAt(cv, null);
      const b = bars[i];
      tipAt(cv, `${b.t.slice(11, 16)}${b.forming ? " (forming)" : ""}<br>O ${N(b.o)} H ${N(b.h)}<br>L ${N(b.l)} C ${N(b.c)}<br>Vol ${Math.round(b.v).toLocaleString("en-IN")}` +
        (d.ema && d.ema[i] != null ? `<br>EMA ${N(d.ema[i])} (close ${P((b.c - d.ema[i]) / d.ema[i] * 100)})` : ""), e.clientX - r.left, e.clientY - r.top, W);
    };
    cv.onmouseleave = () => tipAt(cv, null);
  };
  redraw.set(cv, draw); draw();
}

// ============ watchlist ============
let wData = null, wFilter = "all";
async function loadWatch() {
  setState($("#wState"), "loading", "Loading watchlist…");
  try { wData = await api("/api/watchlist"); setState($("#wState"), null); renderWatch(); }
  catch (e) { setState($("#wState"), "error", "Could not load the watchlist: " + e.message, loadWatch); }
}
function renderWatch() {
  const w = wData; if (!w) return;
  $("#wNote").textContent = w.note || "";
  const pe = w.rows.filter(r => r.pe_candidate).length, sb = w.rows.filter(r => r.buildup === "short buildup").length, dt = w.rows.filter(r => r.downtrend).length;
  $("#wKpis").innerHTML = kpi("Data as of", esc(w.ref_day || "—")) + kpi("NIFTY 5-day", P(w.nifty_ret5_pct), cls(w.nifty_ret5_pct)) +
    kpi("Stocks", w.stocks) + kpi("PE candidates", pe, "", "weakest 40% vs NIFTY") + kpi("Short buildup", sb) + kpi("Downtrend", dt, "", "close < SMA20 < SMA50");
  if (!w.rows.length) setState($("#wState"), "empty", "No daily data yet. The history download (after each close, or Backtest → Download / update) fills the watchlist.");
  const q = $("#wQ").value.trim().toUpperCase();
  const rows = w.rows.filter(r => (!q || r.sym.includes(q)) && (wFilter === "all" || (wFilter === "pe" && r.pe_candidate) ||
    (wFilter === "down" && r.downtrend) || (wFilter === "sb" && r.buildup === "short buildup")));
  table($("#wT"), [
    {k: "sym", t: "Stock", f: (v, r) => `<b>${esc(v)}</b>${r.pe_candidate ? ' <span class="tag pe">PE</span>' : ""}`},
    {k: "rank5", t: "Rank", n: 1, f: v => isNum(v) ? (v * 100).toFixed(0) : "—", title: "0 = weakest vs NIFTY over 5 sessions"},
    {k: "rs5_pct", t: "5d vs NIFTY", n: 1, f: v => P(v), c: cls}, {k: "ret5_pct", t: "5d", n: 1, f: v => P(v), c: cls},
    {k: "prev_chg_pct", t: "Prev day", n: 1, f: v => P(v), c: cls}, {k: "prev_range_pct", t: "Prev range", n: 1, f: v => P0(v, 2)},
    {k: "close", t: "Close", n: 1, f: v => N(v)}, {k: "prev_high", t: "Prev high", n: 1, f: v => N(v)}, {k: "prev_low", t: "Prev low", n: 1, f: v => N(v)},
    {k: "vs_sma20_pct", t: "vs SMA20", n: 1, f: v => P(v), c: cls}, {k: "downtrend", t: "Trend", f: v => v ? '<span class="dn">down</span>' : ""},
    {k: "oi_chg_pct", t: "OI chg", n: 1, f: v => P(v)}, {k: "buildup", t: "Futures", f: (v, r) => r.rollover ? '<span class="muted">rollover</span>' : esc(v || "—"),
      c: v => v === "short buildup" || v === "long unwinding" ? "dn" : v ? "up" : ""},
    {k: "ltp", t: "LTP", n: 1, f: v => N(v)}, {k: "today_chg_pct", t: "Today", n: 1, f: v => P(v), c: cls},
  ], rows, {key: "sym", onRow: selectSym, sort: "rank5", empty: "No stock matches the filter"});
}
$$("#wFilters .fchip").forEach(b => b.onclick = () => { wFilter = b.dataset.f; $$("#wFilters .fchip").forEach(x => x.classList.toggle("on", x === b)); renderWatch(); });
$("#wQ").oninput = renderWatch; $("#wRefresh").onclick = loadWatch;

// ============ journal ============
let jMode = "all", jTab = "pnl", jPer = "daily", jData = null;
function segBind(sel, fn) { $$(sel + " button").forEach(b => b.onclick = () => { $$(sel + " button").forEach(x => x.classList.toggle("on", x === b)); fn(b.dataset.v); }); }
segBind("#jMode", v => { jMode = v; loadJournal(); });
segBind("#jTabs", v => { jTab = v; showJTab(); });
segBind("#jPer", v => { jPer = v; renderJournal(); });
function showJTab() { $("#jPnl").hidden = jTab !== "pnl"; $("#jDaily").hidden = jTab !== "daily"; $("#jLog").hidden = jTab !== "log"; if (jTab === "daily") loadDaily(); }
async function loadJournal() {
  showJTab();
  setState($("#jState"), "loading", "Loading journal…");
  try { jData = await api("/api/journal?mode=" + jMode); setState($("#jState"), null); renderJournal(); }
  catch (e) { setState($("#jState"), "error", "Could not load the journal: " + e.message, loadJournal); }
}
function renderJournal() {
  const j = jData; if (!j) return;
  const s = j.pnl.summary;
  $("#jKpis").innerHTML = kpi("Net P&L", SINR(s.pnl), cls(s.pnl)) + kpi("Trades", s.trades) + kpi("Win rate", P0(s.win_rate)) +
    kpi("Profit factor", s.profit_factor ?? "—") + kpi("Avg win", INR(s.avg_win), "up") + kpi("Avg loss", INR(s.avg_loss), "dn") + kpi("Max drawdown", INR(s.max_drawdown), "dn");
  const per = (j.pnl[jPer] || []).slice().reverse();
  table($("#jPerT"), [{k: "period", t: "Period"}, {k: "trades", t: "Trades", n: 1}, {k: "win_rate", t: "Win %", n: 1, f: v => N(v, 1)},
    {k: "pnl", t: "Net", n: 1, f: SINR, c: cls}, {k: "cum", t: "Cumulative", n: 1, f: SINR, c: cls}], per, {empty: "No closed trades"});
  const daily = j.pnl.daily || [];
  lineChart($("#jCurve"), daily.map(r => r.period), [{name: "Net", color: "#4c9aff", values: daily.map(r => r.cum)}], {empty: "No closed trades"});
  table($("#jGrpT"), [{k: "side", t: "Side", f: sideTag}, {k: "instrument", t: "Instrument"}, {k: "mode", t: "Mode"}, {k: "trades", t: "Trades", n: 1},
    {k: "win_rate", t: "Win %", n: 1, f: v => N(v, 1)}, {k: "avg_r", t: "Avg R", n: 1, f: v => N(v)}, {k: "profit_factor", t: "PF", n: 1, f: v => v ?? "—"},
    {k: "pnl", t: "Net", n: 1, f: SINR, c: cls}], j.groups, {empty: "—"});
  const q = $("#jQ").value.trim().toUpperCase();
  table($("#jTrT"), [{k: "day", t: "Day"}, {k: "sym", t: "Stock", f: v => `<b>${esc(v)}</b>`}, {k: "side", t: "Side", f: sideTag}, {k: "instrument", t: "Inst"},
    {k: "mode", t: "Mode"}, {k: "tradingsymbol", t: "Contract"}, {k: "qty", t: "Qty", n: 1}, {k: "entry_px", t: "Entry", n: 1, f: v => N(v)},
    {k: "exit_px", t: "Exit", n: 1, f: v => N(v)}, {k: "exit_reason", t: "Reason"}, {k: "gross", t: "Gross", n: 1, f: SINR, c: cls},
    {k: "charges", t: "Charges", n: 1, f: INR}, {k: "pnl", t: "Net", n: 1, f: SINR, c: cls}],
    j.trades.filter(p => !q || p.sym.includes(q)), {key: "sym", onRow: selectSym, empty: "No closed trades"});
  table($("#jSigT"), [{k: "day", t: "Day"}, {k: "at", t: "Time", f: v => esc(String(v).slice(11, 16))}, {k: "sym", t: "Stock"}, {k: "side", t: "Side", f: sideTag},
    {k: "entry", t: "Entry", n: 1, f: v => N(v)}, {k: "stop_pct", t: "Stop %", n: 1, f: v => N(v)},
    {k: "status", t: "Status", f: (v, g) => esc(v + (g.accepted ? "" : " · " + g.reason))}], j.signals, {empty: "—"});
  table($("#jEvT"), [{k: "ts", t: "Time", f: v => esc(String(v).slice(5, 19).replace("T", " "))}, {k: "kind", t: "Event"}, {k: "sym", t: "Stock"},
    {k: "payload", t: "Details", s: false, f: v => `<span class="muted">${esc(JSON.stringify(v)).slice(0, 160)}</span>`}], j.events, {empty: "—"});
}
$("#jQ").oninput = renderJournal;
async function loadDaily(force = false) {
  const days = $("#jDays").value, mode = jMode === "all" ? "paper" : jMode;
  $("#jDailyCsv").href = `/api/journal/daily.csv?mode=${mode}&days=${days}`;
  setState($("#jState"), "loading", `Running the backtest for the last ${days} days (${mode})…`);
  try {
    const r = await api(`/api/journal/daily?mode=${mode}&days=${days}`);
    setState($("#jState"), null);
    $("#jDailyNote").textContent = (r.note || "") + (r.from ? ` Days ${r.from} → ${r.to}. Mode: ${mode}.` : "");
    const rows = r.rows || [], act = rows.reduce((a, x) => a + x.net, 0), exp = rows.reduce((a, x) => a + x.bt_net, 0), sl = rows.reduce((a, x) => a + x.slip_cost, 0);
    $("#jDailyKpis").innerHTML = kpi(`${mode === "live" ? "Live" : "Paper"} net`, SINR(act), cls(act)) + kpi("Backtest net", SINR(exp), cls(exp)) +
      kpi("Difference", SINR(act - exp), cls(act - exp)) + kpi("Slippage cost", INR(sl), sl > 0 ? "dn" : "") +
      kpi("Days with a gap", rows.filter(x => x.only_paper || x.only_backtest).length, "", "trades in one but not the other");
    table($("#jDailyT"), [{k: "day", t: "Day"}, {k: "trades", t: "Trades", n: 1}, {k: "net", t: "Net", n: 1, f: SINR, c: cls},
      {k: "bt_trades", t: "BT trades", n: 1}, {k: "bt_net", t: "BT net", n: 1, f: SINR, c: cls}, {k: "diff", t: "Diff", n: 1, f: SINR, c: cls},
      {k: "slip_cost", t: "Slippage ₹", n: 1, f: INR}, {k: "both", t: "Both"}, {k: "only_paper", t: "Only paper/live", c: () => "warn"},
      {k: "only_backtest", t: "Only backtest", c: () => "warn"}], rows.slice().reverse(), {empty: "No days yet"});
  } catch (e) { setState($("#jState"), "error", "Daily check failed: " + e.message, () => loadDaily(true)); }
}
$("#jDailyRun").onclick = () => loadDaily(true); $("#jDays").onchange = () => loadDaily(true);

// ============ slippage ============
let sMode = "all";
segBind("#sMode", v => { sMode = v; loadSlip(); });
async function loadSlip() {
  $("#sCsv").href = "/api/slippage.csv?mode=" + sMode;
  setState($("#sState"), "loading", "Loading fills…");
  try {
    const r = await api("/api/slippage?mode=" + sMode), s = r.summary;
    setState($("#sState"), s.trades ? null : "empty", s.trades ? "" : "No closed trades yet. Every paper or live fill from now on is measured here.");
    const rt = s.avg_round_trip_pct, as = s.assumed_round_trip_pct;
    $("#sKpis").innerHTML = kpi("Trades measured", `${s.measured} / ${s.trades}`) + kpi("Avg entry slip", P(s.avg_entry_slip_pct, 3), cls(-s.avg_entry_slip_pct)) +
      kpi("Avg exit slip", P(s.avg_exit_slip_pct, 3), cls(-s.avg_exit_slip_pct)) + kpi("Avg round trip", P(rt, 3), cls(-rt), `backtest assumes ${P0(as, 3)}`) +
      kpi("vs backtest", P(s.vs_assumption_pct, 3), cls(-s.vs_assumption_pct), s.vs_assumption_pct > 0 ? "worse than assumed" : s.vs_assumption_pct != null ? "better than assumed" : "") +
      kpi("Avg spread at entry", P0(s.avg_entry_spread_pct, 3)) + kpi("Slippage cost", INR(s.total_cost), s.total_cost > 0 ? "dn" : "up", "₹ vs expected prices");
    const tr = r.trades.filter(t => t.round_trip_pct != null).slice().reverse();
    barChart($("#sChart"), tr.map(t => `${t.day} ${t.sym}`), tr.map(t => -t.round_trip_pct), {fmt: v => P(v, 2), tipFmt: v => `round trip ${P(-v, 3)} (${-v > 0 ? "worse" : "better"})`, empty: "No measured trades"});
    table($("#sReasonT"), [{k: "reason", t: "Exit"}, {k: "trades", t: "Trades", n: 1}, {k: "avg_exit_slip_pct", t: "Avg exit slip", n: 1, f: v => P(v, 3), c: v => cls(-v)},
      {k: "avg_round_trip_pct", t: "Avg round trip", n: 1, f: v => P(v, 3), c: v => cls(-v)}, {k: "cost", t: "Cost", n: 1, f: INR}], r.by_exit_reason, {empty: "—"});
    table($("#sTrT"), [{k: "day", t: "Day"}, {k: "sym", t: "Stock", f: v => `<b>${esc(v)}</b>`}, {k: "side", t: "Side", f: sideTag}, {k: "mode", t: "Mode"},
      {k: "exp_entry", t: "Exp entry", n: 1, f: v => N(v)}, {k: "entry_px", t: "Fill", n: 1, f: v => N(v)}, {k: "entry_slip_pct", t: "Entry slip", n: 1, f: v => P(v, 3), c: v => cls(-v)},
      {k: "entry_spread_pct", t: "Spread", n: 1, f: v => P0(v, 3)}, {k: "exit_reason", t: "Exit"}, {k: "exp_exit", t: "Exp exit", n: 1, f: v => N(v)},
      {k: "exit_px", t: "Fill", n: 1, f: v => N(v)}, {k: "exit_slip_pct", t: "Exit slip", n: 1, f: v => P(v, 3), c: v => cls(-v)},
      {k: "round_trip_pct", t: "Round trip", n: 1, f: v => P(v, 3), c: v => cls(-v)}, {k: "slip_cost", t: "Cost ₹", n: 1, f: INR}, {k: "pnl", t: "Net", n: 1, f: SINR, c: cls}],
      r.trades, {key: "sym", onRow: selectSym, empty: "No closed trades"});
  } catch (e) { setState($("#sState"), "error", "Could not load slippage: " + e.message, loadSlip); }
}

// ============ settings form (shared with backtest) ============
let cfgMeta = null;
async function getCfgMeta(force = false) { if (!cfgMeta || force) cfgMeta = await api("/api/config"); return cfgMeta; }
function buildForm(el, values, base, onChange) {
  el.innerHTML = cfgMeta.schema.map(([group, fields]) => `<div class="form-group"><h3>${esc(group)}</h3><div class="form">${fields.map(([k, label, type, opts]) => {
    const v = values[k]; let inp;
    if (type === "choice" || (type === "int" && opts)) inp = `<select data-k="${k}">${opts.map(o => `<option ${String(o) === String(v) ? "selected" : ""}>${o}</option>`).join("")}</select>`;
    else if (type === "bool") inp = `<input type="checkbox" data-k="${k}" ${v ? "checked" : ""}>`;
    else if (type === "time") inp = `<input type="time" data-k="${k}" value="${esc(v)}">`;
    else if (type === "text") inp = `<input data-k="${k}" value="${esc(v)}">`;
    else inp = `<input type="number" step="any" data-k="${k}" value="${esc(v)}">`;
    return `<label class="field ${type === "bool" ? "bool" : ""}" data-f="${k}"><span>${esc(label)}</span>${inp}</label>`;
  }).join("")}</div></div>`).join("");
  const mark = () => { let n = 0; $$("[data-k]", el).forEach(i => { const ch = String(readVal(i)) !== String(base[i.dataset.k]); n += ch; i.closest(".field").classList.toggle("changed", ch); }); onChange && onChange(n); };
  el.oninput = el.onchange = mark; mark();
}
function readVal(i) { return i.type === "checkbox" ? i.checked : i.value; }
function readForm(el) { const o = {}; $$("[data-k]", el).forEach(i => o[i.dataset.k] = readVal(i)); return o; }
function fillPresetSel(sel) {
  const p = cfgMeta.presets || {}, cur = sel.value;
  sel.replaceChildren(...Object.entries(p).map(([k, v]) => { const o = document.createElement("option"); o.value = k; o.textContent = v.label; o.title = v.note; return o; }));
  if (cur) sel.value = cur;
}

async function loadCfg() {
  try { await getCfgMeta(true); } catch (e) { toast("Could not load settings: " + e.message, "bad"); return; }
  fillPresetSel($("#cPreset")); showPresetNote();
  buildForm($("#cForm"), cfgMeta.config, cfgMeta.config, n => { $("#cBar").hidden = !n; $("#cBarTxt").textContent = `${n} unsaved change${n === 1 ? "" : "s"}`; });
}
function showPresetNote() { const p = cfgMeta.presets[$("#cPreset").value]; $("#cPresetNote").textContent = p ? "Preset: " + p.note : ""; }
$("#cPreset").onchange = showPresetNote;
$("#cPresetApply").onclick = async () => {
  const name = $("#cPreset").value, p = cfgMeta.presets[name]; if (!p) return;
  if (!await dialog({title: `Apply “${p.label}”?`, body: p.note + "\n\nThis replaces the matching live settings. Only allowed in PAPER mode.", ok: "Apply"})) return;
  try { const r = await api("/api/config/preset", {method: "POST", body: {name}}); cfgMeta.config = r.config; await loadCfg(); toast("Preset applied", "ok"); } catch (e) { toast(e.message, "bad", 6000); }
};
$("#cSave").onclick = async () => {
  try { const r = await api("/api/config", {method: "PUT", body: {changes: readForm($("#cForm"))}}); cfgMeta.config = r.config; await loadCfg(); toast("Saved — live setups rebuilt", "ok"); }
  catch (e) { toast(e.message, "bad", 6000); }
};
$("#cRevert").onclick = () => loadCfg();
$("#cDefaults").onclick = () => buildForm($("#cForm"), cfgMeta.defaults, cfgMeta.config, n => { $("#cBar").hidden = !n; $("#cBarTxt").textContent = `${n} unsaved change${n === 1 ? "" : "s"} (defaults)`; });

// ============ backtest ============
let hTimer = null, bTimer = null, runData = null, alertsCsv = "", bFormReady = false;
async function loadBt() {
  loadHistory();
  try { await getCfgMeta(); } catch (e) { return toast(e.message, "bad"); }
  fillPresetSel($("#bPresetSel"));
  if (!bFormReady) { setBtForm(cfgMeta.config); bFormReady = true; }
  pollBt(); loadRuns();
}
function setBtForm(values) { buildForm($("#bForm"), values, cfgMeta.config, n => $("#bChanged").textContent = n ? `· ${n} different from live` : ""); }
async function loadHistory() {
  try {
    const h = await api("/api/history"), c = h.coverage || {};
    $("#hInfo").textContent = c.candles ? `· ${c.stocks} instruments · ${(c.first || "").slice(0, 10)} → ${(c.last || "").slice(0, 16).replace("T", " ")} · ${c.candles.toLocaleString("en-IN")} candles (${h.tf}m)` : "· no data yet";
    const run = h.state === "RUNNING";
    $("#hBar").style.width = run && h.total ? (100 * h.done / h.total) + "%" : (c.candles ? "100%" : "0");
    $("#hStat").textContent = run ? `downloading ${h.done}/${h.total} ${h.sym || ""}` : h.state === "IDLE" ? "" : `${h.state.toLowerCase()}${h.finished ? " " + h.finished.slice(0, 16).replace("T", " ") : ""}${h.errors ? ` · ${h.errors} errors` : ""}${h.last_error ? " · " + h.last_error : ""}`;
    $("#hDl").hidden = run; $("#hCancel").hidden = !run;
    let why = "";
    if (!c.candles && run) why = "Downloading the backtest history now — Run unlocks when it finishes.";
    else if (!c.candles && !h.token_ok && !h.simulated) why = "No historical data yet and no Kite session today. Log in to Kite in the trading agent — this app picks the session up within a minute and downloads ~6 months of 5-minute candles automatically.";
    else if (!c.candles) why = "No historical data yet — press “Download / update”.";
    else if (!h.token_ok && !h.simulated) why = "Kite session not active today: backtests run on the data already downloaded; updates resume after the next Kite login.";
    $("#hWhy").hidden = !why; $("#hWhy").textContent = why;
    $("#bRun").disabled = !c.candles; $("#bRun").title = c.candles ? "" : "Needs historical data first";
    if (!$("#bFrom").value && h.days && h.days.length) { $("#bFrom").value = h.days[0]; $("#bTo").value = h.days[h.days.length - 1]; }
    clearTimeout(hTimer); if (run && page === "bt") hTimer = setTimeout(loadHistory, 2000);
  } catch (e) { $("#hStat").textContent = "Could not load history status: " + e.message; }
}
$("#hDl").onclick = async () => { try { await api("/api/history/download", {method: "POST"}); toast("History download started", "ok"); loadHistory(); } catch (e) { toast(e.message, "bad", 6000); } };
$("#hCancel").onclick = async () => { await api("/api/history/cancel", {method: "POST"}); loadHistory(); };
$("#bReset").onclick = async () => { await getCfgMeta(true); setBtForm(cfgMeta.config); toast("Loaded live settings"); };
$("#bPreset").onclick = () => { const p = cfgMeta.presets[$("#bPresetSel").value]; if (!p) return; setBtForm({...cfgMeta.config, ...p.changes}); $("#bForm").closest("details").open = true; toast("Loaded preset: " + p.label); };

// alert file: pick or drop
async function takeAlertFile(f) {
  alertsCsv = ""; $("#bDrop").classList.remove("has"); $("#bAlertsClear").hidden = true;
  if (!f) { $("#bAlertInfo").textContent = ""; return; }
  if (f.size > 5e6) { toast("Alert file too large (5 MB max)", "bad"); return; }
  const text = await f.text();
  try {
    const p = await api("/api/backtest/alerts/preview", {method: "POST", body: {alerts_csv: text}});
    alertsCsv = text; $("#bDrop").classList.add("has"); $("#bAlertsClear").hidden = false;
    $("#bAlertInfo").textContent = `${f.name}: ${p.rows} alerts · ${p.stocks} stocks · ${p.stock_days} stock-days · ${p.from} → ${p.to}` + (p.bad_rows ? ` · ${p.bad_rows} rows unreadable` : "");
    $("#bFrom").value = p.from; $("#bTo").value = p.to;
    if (!$("#bName").value) $("#bName").value = f.name.replace(/\.csv$/i, "");
  } catch (e) { $("#bAlertInfo").textContent = "Could not read file: " + e.message; }
}
$("#bPick").onclick = () => $("#bAlerts").click();
$("#bAlerts").onchange = e => takeAlertFile(e.target.files[0]);
$("#bAlertsClear").onclick = () => { $("#bAlerts").value = ""; takeAlertFile(null); };
["dragenter", "dragover"].forEach(ev => $("#bDrop").addEventListener(ev, e => { e.preventDefault(); $("#bDrop").classList.add("over"); }));
["dragleave", "drop"].forEach(ev => $("#bDrop").addEventListener(ev, e => { e.preventDefault(); $("#bDrop").classList.remove("over"); }));
$("#bDrop").addEventListener("drop", e => takeAlertFile(e.dataTransfer.files[0]));

$("#bRun").onclick = async () => {
  const body = {start: $("#bFrom").value, end: $("#bTo").value, name: $("#bName").value, config: readForm($("#bForm")), alerts_csv: alertsCsv, alert_side: $("#bSide").value};
  if (!alertsCsv && (!body.start || !body.end)) return toast("Pick a date range", "bad");
  if (body.start && body.end && body.end < body.start) return toast("End is before start", "bad");
  try { $("#bRun").disabled = true; await api("/api/backtest", {method: "POST", body}); pollBt(); }
  catch (e) { $("#bStat").textContent = "Not started: " + e.message; toast(e.message, "bad", 6000); $("#bRun").disabled = false; }
};
$("#bCancel").onclick = async () => { await api("/api/backtest/cancel", {method: "POST"}); };
async function pollBt() {
  let s; try { s = await api("/api/backtest"); } catch (e) { return; }
  const run = s.state === "RUNNING";
  $("#bRun").disabled = run || $("#bRun").title !== ""; $("#bCancel").hidden = !run;
  $("#bBar").style.width = run && s.total ? (100 * s.done / s.total) + "%" : s.state === "DONE" ? "100%" : "0";
  $("#bStat").textContent = run ? `running ${s.done}/${s.total} ${s.sym}` : s.state === "ERROR" ? "error: " + s.error : s.state === "IDLE" ? "" : s.state.toLowerCase();
  clearTimeout(bTimer);
  if (run) bTimer = setTimeout(pollBt, 1200);
  else if (s.state === "DONE" && s.run_id && (!runData || runData.id !== s.run_id) && page === "bt" && $("#bBar").dataset.wait !== String(s.run_id)) {
    $("#bBar").dataset.wait = String(s.run_id); await showRun(s.run_id); loadRuns();
  }
}
async function loadRuns() {
  try {
    const r = await api("/api/runs");
    table($("#runsT"), [{k: "id", t: "#", n: 1}, {k: "name", t: "Name", f: v => `<b>${esc(v)}</b>`}, {k: "created", t: "Created", f: v => esc(String(v).slice(0, 16).replace("T", " "))},
      {k: "inst", t: "Inst"}, {k: "dir", t: "Signals"}, {k: "trades", t: "Trades", n: 1}, {k: "win_rate", t: "Win %", n: 1, f: v => N(v, 1)},
      {k: "pf", t: "PF", n: 1, f: v => v ?? "—"}, {k: "dd", t: "Max DD", n: 1, f: INR, c: () => "dn"}, {k: "net", t: "Net", n: 1, f: SINR, c: cls},
      {k: "eq_net", t: "Equity", n: 1, f: SINR, c: cls}, {k: "opt_net", t: "Options*", n: 1, f: SINR, c: cls, title: "MODELLED option prices"},
      {k: "id2", t: "", s: false, f: (v, x) => `<button class="btn sm" data-del="${x.id}">Delete</button>`}],
      r.runs.map(x => ({id: x.id, id2: x.id, name: x.name, created: x.created, inst: x.config.instrument, dir: x.config.direction + (x.summary.alerts ? ` · ${x.summary.alerts} alerts` : ""),
        trades: x.summary.trades, win_rate: x.summary.win_rate, pf: x.summary.profit_factor, dd: x.summary.max_drawdown, net: x.summary.net, eq_net: x.summary.eq_net, opt_net: x.summary.opt_net})),
      {key: "id", sort: "id", dir: -1, rowCls: x => runData && runData.id === x.id ? "sel" : "", onRow: async id => { await showRun(+id); loadRuns(); }, empty: "No runs yet"});
  } catch (e) { toast("Could not load runs: " + e.message, "bad"); }
}
$("#runsT").addEventListener("click", async e => {
  const del = e.target.closest("[data-del]"); if (!del) return; e.stopPropagation();
  if (!await dialog({title: "Delete run", body: `Delete backtest run #${del.dataset.del}?`, ok: "Delete", danger: true})) return;
  try { await api("/api/runs/" + del.dataset.del, {method: "DELETE"}); if (runData && runData.id === +del.dataset.del) { runData = null; $("#bRes").hidden = true; } loadRuns(); } catch (err) { toast(err.message, "bad"); }
});
segBind("#rTabs", v => { ["ov", "rob", "bd", "tr"].forEach(k => $("#r" + {ov: "Ov", rob: "Rob", bd: "Bd", tr: "Tr"}[k]).hidden = k !== v); if (runData) renderRunTab(v); });
let rTab = "ov";
function renderRunTab(v) { rTab = v; if (v === "ov") renderOverview(); if (v === "rob") renderRob(); if (v === "bd") renderBd(); if (v === "tr") renderTrades(); }
async function showRun(id) {
  try { runData = await api("/api/runs/" + id); } catch (e) { return toast("Could not load run: " + e.message, "bad"); }
  const R = runData.result, s = R.summary, m = R.meta, c = runData.config;
  $("#bRes").hidden = false;
  $("#rTitle").textContent = `#${runData.id} ${runData.name} — ${c.instrument === "OPT" ? "ATM options" : "equity MIS"}, ${c.direction}, ${c.tf}m${c.nifty_gate ? ", NIFTY gate" : ""}`;
  $("#rCsv").href = `/api/runs/${runData.id}/trades.csv`;
  const rb = R.robustness || {}, mc = rb.monte_carlo || {};
  $("#rKpis").innerHTML = kpi("Net P&L", SINR(s.net), cls(s.net)) + kpi("Return", P(s.return_pct), cls(s.return_pct)) + kpi("Trades", s.trades) +
    kpi("Win rate", P0(s.win_rate)) + kpi("Profit factor", s.profit_factor ?? "—") + kpi("Avg R", N(s.avg_r), cls(s.avg_r)) +
    kpi("Max drawdown", INR(s.max_drawdown), "dn") + kpi("MC 95% drawdown", INR(mc.dd_p95), "dn", "1,000 shuffles") +
    kpi("MC chance of loss", isNum(mc.prob_loss_pct) ? mc.prob_loss_pct + "%" : "—", mc.prob_loss_pct > 10 ? "dn" : "", "resampled trades") +
    kpi("Win days", `${s.win_days}/${s.days}`) + kpi("Best / worst day", `${SINR(s.best_day)} / ${SINR(s.worst_day)}`);
  $("#rNote").innerHTML = `${esc(m.start)} → ${esc(m.end)} · ${m.stocks} stocks · ${m.alerts ? `trades only from the uploaded alert file (${m.alerts.rows} alerts, ${esc(m.alerts.side)}) · ` : ""}${m.trading_days} trading days · ${m.base_tf}-minute Kite candles. Equity fills are candle prices ± ${N(c.eq_slippage_pct)}% slippage. ` +
    (m.opt_pricing === "kite" ? `<b>Option prices are REAL Kite 1-minute candles</b> (${m.opt_real ? `${m.opt_real.priced} priced · ${m.opt_real.expired_contract} expired contracts (no Kite history) · ${m.opt_real.illiquid} illiquid · ${m.opt_real.no_contract + m.opt_real.fetch_error} unavailable` : ""}) with ${N(c.opt_slippage_pct)}% slippage per side` +
      (c.opt_trail_act_pct > 0 ? `; premium trail from +${c.opt_trail_act_pct}% keeping ${c.opt_trail_keep_pct}% of the peak gain` : "") + `. ` :
      `<b>Option prices are MODELLED</b> (Black-Scholes, IV = realised vol × ${c.iv_mult}, floor ${c.iv_floor_pct}%); Kite has no history for expired contracts. `) + `All figures net of charges.` +
    (m.missing && m.missing.length ? ` No data for: ${esc(m.missing.join(", "))}.` : "");
  const sel = $("#rBdSel"), bds = {by_side: "Side", by_time: "Entry time", by_stop: "Stop distance", by_move: "Early move", by_exit: "Exit reason", by_weekday: "Weekday", by_month: "Month", by_strong: "Break candle", top_symbols: "Best stocks", bottom_symbols: "Worst stocks"};
  if (!sel.options.length) sel.innerHTML = Object.entries(bds).map(([k, l]) => `<option value="${k}">${l}</option>`).join("");
  renderRunTab(rTab);
  $("#bRes").scrollIntoView({behavior: "smooth", block: "start"});
}
function renderOverview() {
  const R = runData.result, c = runData.config;
  lineChart($("#rCurve"), R.curve.map(r => r.day), [
    {name: "Equity MIS", color: "#8b98a7", values: R.curve.map(r => r.eq_cum), width: 1.5},
    {name: R.meta.opt_pricing === "kite" ? "ATM options (REAL Kite)" : "ATM options (MODELLED)", color: "#c38bff", values: R.curve.map(r => r.opt_cum), width: 1.5},
    {name: "Chosen", color: "#4c9aff", values: R.curve.map(r => r.cum), width: 2.5}], {empty: "No trades"});
  const e = R.equity, o = R.options;
  const rows = [["Trades", e.trades, o.trades], ["Net P&L", SINR(e.net), SINR(o.net)], ["Win rate", P0(e.win_rate), P0(o.win_rate)],
    ["Avg trade", SINR(e.avg), SINR(o.avg)], ["Avg win", INR(e.avg_win), INR(o.avg_win)], ["Avg loss", INR(e.avg_loss), INR(o.avg_loss)],
    ["Profit factor", e.profit_factor ?? "—", o.profit_factor ?? "—"], ["Max drawdown", INR(e.max_drawdown), INR(o.max_drawdown)],
    ["Charges", INR(e.charges), INR(o.charges)], ["Capital per trade", "margin " + INR(c.margin_per_trade), "premium " + INR(o.avg_premium)]];
  $("#rCmpT").innerHTML = `<thead><tr><th></th><th class="n">Equity MIS</th><th class="n">ATM options ${R.meta.opt_pricing === "kite" ? "(REAL)" : "(MODELLED)"}</th></tr></thead><tbody>` + rows.map(r => `<tr><td>${r[0]}</td><td class="n">${r[1]}</td><td class="n">${r[2]}</td></tr>`).join("") + "</tbody>";
  const f = R.signals;
  $("#rFunT").innerHTML = "<tbody>" + [["Signals found", f.total], ["Passed strategy filters", f.passed_filters], ["Taken after risk limits", f.taken]].map(r => `<tr><td>${r[0]}</td><td class="n">${r[1]}</td></tr>`).join("") +
    Object.entries(f.rejected_by_filters).map(([k, v]) => `<tr><td class="muted">filtered: ${esc(k)}</td><td class="n">${v}</td></tr>`).join("") +
    Object.entries(f.skipped_by_risk).map(([k, v]) => `<tr><td class="muted">risk: ${esc(k.toLowerCase().replaceAll("_", " "))}</td><td class="n">${v}</td></tr>`).join("") + "</tbody>";
}
function renderRob() {
  const rb = runData.result.robustness;
  if (!rb || !rb.trades) { $("#rbKpis").innerHTML = `<div class="empty">No robustness data for this run (no trades, or saved before this feature).</div>`; return; }
  const mc = rb.monte_carlo, cc = rb.concentration;
  $("#rbKpis").innerHTML = kpi("Net", SINR(rb.net), cls(rb.net)) + kpi("Without top 5 trades", SINR(cc.ex_top5), cls(cc.ex_top5)) +
    kpi("Without top 10", SINR(cc.ex_top10), cls(cc.ex_top10)) + kpi("Top 10 share", P0(cc.top10_share_of_gross_profit_pct), "", "of gross profit") +
    kpi("Longest losing run", rb.max_losing_streak, "", `MC 95%: ${mc.losing_streak_p95}`) + kpi("Max drawdown", INR(rb.actual_max_dd), "dn", `MC median ${INR(mc.dd_median)}`) +
    kpi("MC 95% drawdown", INR(mc.dd_p95), "dn", isNum(mc.dd_p95_pct_capital) ? `${P0(Math.abs(mc.dd_p95_pct_capital))} of capital` : "") +
    kpi("MC net 5–95%", `${INR(mc.net_p5)} … ${INR(mc.net_p95)}`, "", `chance of a loss ${mc.prob_loss_pct}%`);
  histChart($("#mcNet"), mc.net_hist, [{v: 0, label: "0", color: css("--muted")}, {v: mc.net_p5, label: "5%", color: css("--dn")}, {v: rb.net, label: "actual", color: css("--acc")}]);
  $("#mcNetNote").textContent = `${mc.sims} runs that redraw the same number of trades from this run's trades (with replacement). 5% of runs ended below ${INR(mc.net_p5)}; ${mc.prob_loss_pct}% ended in a loss.`;
  histChart($("#mcDd"), mc.dd_hist, [{v: mc.dd_p95, label: "95%", color: css("--dn")}, {v: rb.actual_max_dd, label: "actual", color: css("--acc")}]);
  $("#mcDdNote").textContent = `${mc.sims} random orderings of the same trades. Median drawdown ${INR(mc.dd_median)}, 1-in-20 worse than ${INR(mc.dd_p95)}, worst ${INR(mc.dd_worst)}. Plan capital for the 95% figure, not the backtest's own.`;
  barChart($("#rbWeek"), rb.weekly.map(w => w.week), rb.weekly.map(w => w.net), {fmt: INR, tipFmt: SINR});
  table($("#rbWeekT"), [{k: "week", t: "Week"}, {k: "trades", t: "Trades", n: 1}, {k: "net", t: "Net", n: 1, f: SINR, c: cls}, {k: "cum", t: "Cumulative", n: 1, f: SINR, c: cls}], rb.weekly);
  table($("#rbHalfT"), [{k: "half", t: "Half"}, {k: "trades", t: "Trades", n: 1}, {k: "net", t: "Net", n: 1, f: SINR, c: cls}, {k: "pf", t: "PF", n: 1, f: v => v ?? "—"}], rb.halves);
  table($("#rbConcT"), [{k: "k", t: "Result"}, {k: "v", t: "Net", n: 1, f: SINR, c: cls}],
    [{k: "All trades", v: rb.net}, ...[1, 3, 5, 10].filter(k => cc["ex_top" + k] != null).map(k => ({k: `Without top ${k}`, v: cc["ex_top" + k]}))], {});
}
function renderBd() {
  const rows = runData.result[$("#rBdSel").value] || [];
  table($("#rBdT"), [{k: "key", t: "Group"}, {k: "trades", t: "Trades", n: 1}, {k: "win_rate", t: "Win %", n: 1, f: v => N(v, 1)},
    {k: "avg_r", t: "Avg R", n: 1, f: v => N(v), c: cls}, {k: "sum_r", t: "Sum R", n: 1, f: v => N(v, 1), c: cls}, {k: "profit_factor", t: "PF", n: 1, f: v => v ?? "—"},
    {k: "net", t: "Net", n: 1, f: SINR, c: cls}, {k: "eq_net", t: "Equity", n: 1, f: SINR, c: cls}, {k: "opt_net", t: "Options*", n: 1, f: SINR, c: cls}], rows, {empty: "—"});
}
$("#rBdSel").onchange = renderBd;
function renderTrades() {
  if (!runData) return;
  const f = $("#rFilt").value, sd = $("#rSide").value, q = $("#rSym").value.trim().toUpperCase();
  const t = runData.result.trades.filter(x => (f === "all" || (f === "taken" ? x.taken : !x.taken)) && (!sd || x.side === sd) && (!q || x.sym.includes(q)));
  table($("#rTrT"), [{k: "day", t: "Day"}, {k: "sym", t: "Stock", f: v => `<b>${esc(v)}</b>`}, {k: "side", t: "Side", f: sideTag}, {k: "entry_t", t: "In"},
    {k: "entry", t: "Entry", n: 1, f: v => N(v)}, {k: "stop_pct", t: "Stop %", n: 1, f: v => N(v)}, {k: "move_pct", t: "Early move", n: 1, f: v => N(v)},
    {k: "exit_t", t: "Out"}, {k: "exit_reason", t: "Exit"}, {k: "r_mult", t: "R", n: 1, f: v => N(v), c: cls}, {k: "mfe_r", t: "MFE R", n: 1, f: v => N(v)},
    {k: "eq_qty", t: "Shares", n: 1}, {k: "eq_net", t: "Equity", n: 1, f: SINR, c: cls},
    {k: "opt_strike", t: "Option*", f: (v, x) => x.opt_kind ? `${v} ${x.opt_kind}` : esc(x.opt_note)}, {k: "opt_lots", t: "Lots", n: 1, f: v => v || "—"},
    {k: "opt_net", t: "Option*", n: 1, f: SINR, c: cls}, {k: "skip", t: "Skipped", f: v => `<span class="muted">${esc(String(v || "").toLowerCase().replaceAll("_", " "))}</span>`}],
    t, {max: 1500, empty: "No trades"});
}
["#rFilt", "#rSide"].forEach(s => $(s).onchange = renderTrades); $("#rSym").oninput = renderTrades;
$("#rApply").onclick = async () => {
  if (!runData || !await dialog({title: "Use these settings live?", body: "Replace the live strategy settings with this run's settings. Open positions are not touched.", ok: "Replace"})) return;
  try { await api("/api/config", {method: "PUT", body: {changes: runData.config}}); await getCfgMeta(true); toast("Live settings updated", "ok"); } catch (e) { toast(e.message, "bad", 6000); }
};

// ============ start ============
async function start() {
  let me;
  try { me = await fetch("/api/me").then(r => r.json()); } catch (e) { $("#app").hidden = true; $("#login").hidden = false; $("#lerr").textContent = "Server unreachable — retrying…"; return setTimeout(start, 4000); }
  if (me.auth && !me.authed) return showLogin();
  $("#login").hidden = true; $("#app").hidden = false;
  if (!ws) connect();
  route();
  setInterval(() => { if (page === "journal" && jTab === "pnl") loadJournal(); if (page === "slip") loadSlip(); }, 30000);
}
start();
