"use strict";
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const INR = v => v == null || isNaN(v) ? "—" : (v < 0 ? "−₹" : "₹") + Math.abs(Math.round(v)).toLocaleString("en-IN");
const SINR = v => v == null || isNaN(v) ? "—" : (v > 0 ? "+" : "") + INR(v);
const N = (v, d = 2) => v == null || isNaN(v) ? "—" : (+v).toLocaleString("en-IN", {minimumFractionDigits: d, maximumFractionDigits: d});
const P = (v, d = 2) => v == null || isNaN(v) ? "—" : (v > 0 ? "+" : "") + (+v).toFixed(d) + "%";
const cls = v => v > 0 ? "up" : v < 0 ? "dn" : "";
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
const td = (v, c = "") => `<td class="${c}">${v}</td>`;

function toast(msg, ms = 3500) {
  const t = $("#toast"); t.textContent = msg; t.style.display = "block";
  clearTimeout(toast._t); toast._t = setTimeout(() => t.style.display = "none", ms);
}
async function api(path, opts = {}) {
  const r = await fetch(path, {credentials: "same-origin", headers: {"content-type": "application/json"}, ...opts,
    body: opts.body ? JSON.stringify(opts.body) : undefined});
  if (r.status === 401) { showLogin(); throw new Error("login required"); }
  const j = r.headers.get("content-type")?.includes("json") ? await r.json() : await r.text();
  if (!r.ok) throw new Error(j.detail || r.statusText);
  return j;
}

// ---------- login ----------
function showLogin() { $("#app").style.display = "none"; $("#login").style.display = "block"; }
$("#lbtn").onclick = async () => {
  try { await api("/api/login", {method: "POST", body: {username: $("#lu").value, password: $("#lp").value}}); start(); }
  catch (e) { $("#lerr").textContent = e.message; }
};
$("#lp").addEventListener("keydown", e => { if (e.key === "Enter") $("#lbtn").click(); });

// ---------- tabs ----------
let tab = "live";
$$("nav.tabs button").forEach(b => b.onclick = () => {
  tab = b.dataset.t;
  $$("nav.tabs button").forEach(x => x.classList.toggle("on", x === b));
  $$("section.tab").forEach(s => s.classList.toggle("on", s.id === "t-" + tab));
  if (tab === "trades") loadJournal();
  if (tab === "bt") { loadHistory(); loadRuns(); }
  if (tab === "cfg") loadCfg();
  if (tab === "live") drawChart();
});

// ---------- live push ----------
let ws, sym = localStorage.getItem("sym") || "", last = {};
function connect() {
  const proto = location.protocol === "https:" ? "wss" : "ws";
  ws = new WebSocket(`${proto}://${location.host}/ws?sym=${encodeURIComponent(sym)}`);
  ws.onmessage = e => { const m = JSON.parse(e.data); if (m.type === "update") onUpdate(m); };
  ws.onclose = e => { if (e.code === 4401) return showLogin(); setTimeout(connect, 2000); };
}
function onUpdate(m) {
  last = m;
  renderStatus(m.status);
  renderScanner(m.scanner);
  if (m.chart) { chartData = m.chart; if (tab === "live") drawChart(); }
}

function renderStatus(s) {
  const f = $("#feed"), st = s.feed.state;
  const good = ["STREAMING", "SIMULATED"].includes(st), warn = ["WARMING_UP", "LOADING_INSTRUMENTS", "RECONNECTING", "STARTING"].includes(st);
  f.querySelector(".dot").className = "dot " + (good ? "ok" : warn ? "warn" : "bad");
  f.querySelector("span:last-child").textContent = st.replaceAll("_", " ").toLowerCase() + (s.feed.note ? " · " + s.feed.note : "");
  f.title = s.feed.note || "";
  $("#clock").textContent = s.now.slice(11, 19) + " IST · " + s.stocks + " stocks · " + s.tf + "m";
  $("#simBanner").style.display = s.simulated ? "block" : "none";
  $("#killBanner").style.display = s.killed ? "block" : "none";
  $("#kill").style.display = s.killed ? "none" : "";
  $("#resume").style.display = s.killed ? "" : "none";
  $$("#modeSeg button").forEach(b => b.classList.toggle("on", b.dataset.m === s.mode));
  $('#modeSeg button[data-m="live"]').style.cssText = s.mode === "live" ? "background:var(--live)" : "";
  $("#auto").checked = !!s.auto;
  const d = s.day, tot = d.realised + d.unrealised;
  const p = $("#pnl"); p.textContent = `Day ${SINR(tot)}`; p.className = "pill " + (tot > 0 ? "ok" : tot < 0 ? "bad" : "");
  $("#dayKpis").innerHTML = [
    ["Realised", SINR(d.realised), cls(d.realised)], ["Open P&L", SINR(d.unrealised), cls(d.unrealised)],
    ["Trades", d.trades, ""], ["Capital in use", INR(d.margin_used) + " / " + INR(d.capital), ""],
  ].map(([l, v, c]) => `<div class="kpi"><div class="l">${l}</div><div class="v ${c}">${v}</div></div>`).join("");
  $("#dayNote").innerHTML = `Mode <b>${s.mode.toUpperCase()}</b> · trades with <b>${s.instrument === "OPT" ? "ATM options" : "equity (MIS)"}</b> · entries ${s.entry_window[0]}–${s.entry_window[1]} · square-off ${s.square_off}` +
    (s.auto ? " · <b>auto-trade on</b>" : " · manual: take or skip each signal") + (s.warming ? " · <span class='warn'>warming up from today's candles</span>" : "");
  // signals
  const sigs = s.signals || [];
  $("#sigs").innerHTML = sigs.length ? sigs.slice(0, 25).map(g => {
    const pend = g.status === "PENDING";
    return `<div class="s"><span class="tag ${g.side.toLowerCase()}">${g.side}</span><b class="click" data-sym="${esc(g.sym)}" style="cursor:pointer">${esc(g.sym)}</b>
      <span class="mut">${g.at.slice(11, 16)}</span><span>@ ${N(g.entry)}</span><span class="mut">stop ${N(g.stop)} (${N(g.stop_pct)}%)</span>
      <span class="mut">${esc(g.reason)}</span><span class="spacer"></span>
      ${pend ? `<button class="small primary" data-take="${g.id}">Take</button><button class="small" data-skip="${g.id}">Skip</button>` : `<span class="tag">${esc(g.status)}</span>`}</div>`;
  }).join("") : `<div class="empty">No signals yet today</div>`;
  // open
  $("#openT tbody").innerHTML = s.open.length ? s.open.map(p => `<tr class="click" data-sym="${esc(p.sym)}">${td(esc(p.sym), "l")}
    ${td(`<span class="tag ${p.side.toLowerCase()}">${p.side}</span>`, "l")}${td(`<span class="tag ${p.instrument.toLowerCase()}">${p.instrument === "OPT" ? esc(p.tradingsymbol) : "EQ"}</span>${p.mode === "live" ? ' <span class="tag" style="color:var(--live)">LIVE</span>' : ""}`, "l")}
    ${td(p.qty, "num")}${td(N(p.entry_px), "num")}${td(N(p.spot), "num")}${td(N(p.stop), "num")}${td(N(p.r_now), "num " + cls(p.r_now))}
    ${td(SINR(p.mark), "num " + cls(p.mark))}${td(p.status === "OPEN" ? `<button class="small" data-exit="${p.id}">Exit</button>` : esc(p.status))}</tr>`).join("")
    : `<tr><td colspan="10" class="empty">No open positions</td></tr>`;
  const c = s.closed_today || [];
  $("#closedT tbody").innerHTML = c.length ? c.map(p => `<tr>${td(esc(p.sym), "l")}${td(p.side, "l")}${td(p.instrument, "l")}${td(N(p.entry_px), "num")}
    ${td(N(p.exit_px), "num")}${td(esc(p.exit_reason), "l")}${td(SINR(p.pnl), "num " + cls(p.pnl))}</tr>`).join("") : `<tr><td colspan="7" class="empty">None</td></tr>`;
}
document.addEventListener("click", async e => {
  const t = e.target.closest("[data-take],[data-skip],[data-exit],[data-sym]");
  if (!t) return;
  try {
    if (t.dataset.take) { const r = await api(`/api/signals/${t.dataset.take}/take`, {method: "POST"}); toast(r.message); }
    else if (t.dataset.skip) await api(`/api/signals/${t.dataset.skip}/skip`, {method: "POST"});
    else if (t.dataset.exit) { if (confirm("Exit this position now?")) await api(`/api/positions/${t.dataset.exit}/exit`, {method: "POST"}); }
    else if (t.dataset.sym) selectSym(t.dataset.sym);
  } catch (err) { toast(err.message); }
});
function selectSym(s) {
  sym = s; localStorage.setItem("sym", s);
  if (ws && ws.readyState === 1) ws.send(JSON.stringify({sym}));
  $$("#scan tbody tr").forEach(r => r.classList.toggle("sel", r.dataset.sym === s));
  if (tab !== "live") $('nav.tabs button[data-t="live"]').click();
}

function renderScanner(rows) {
  const only = $("#onlyActive").checked;
  const r = only ? rows.filter(x => x.active) : rows;
  $("#scanCount").textContent = `${r.length} / ${rows.length}`;
  $("#scan tbody").innerHTML = r.length ? r.map(x => `<tr class="click ${x.sym === sym ? "sel" : ""}" data-sym="${esc(x.sym)}">
    ${td(`<b>${esc(x.sym)}</b>`, "l")}${td(N(x.ltp), "num")}${td(P(x.chg_pct), "num " + cls(x.chg_pct))}
    ${td(N(x.early_drop_pct) + "%", "num dn")}${td(N(x.early_rise_pct) + "%", "num up")}${td(N(x.poc), "num")}
    ${td(P(x.vs_poc_pct), "num " + cls(x.vs_poc_pct))}${td(esc(x.long), "l " + (x.long.startsWith("SIGNAL") ? "up" : "mut"))}
    ${td(esc(x.short), "l " + (x.short.startsWith("SIGNAL") ? "dn" : "mut"))}</tr>`).join("")
    : `<tr><td colspan="9" class="empty">${rows.length ? "No stock has an early move yet" : "Waiting for candles"}</td></tr>`;
}
$("#onlyActive").onchange = () => last.scanner && renderScanner(last.scanner);

// mode / auto / kill
$$("#modeSeg button").forEach(b => b.onclick = async () => {
  if (b.dataset.m === "live") { $("#liveModal").style.display = "flex"; $("#liveTxt").value = ""; $("#liveTxt").focus(); return; }
  try { await api("/api/mode", {method: "POST", body: {mode: "paper"}}); toast("Paper mode"); } catch (e) { toast(e.message); }
});
$("#liveNo").onclick = () => $("#liveModal").style.display = "none";
$("#liveYes").onclick = async () => {
  try { await api("/api/mode", {method: "POST", body: {mode: "live", confirm: $("#liveTxt").value}}); toast("LIVE trading on"); $("#liveModal").style.display = "none"; }
  catch (e) { toast(e.message); }
};
$("#auto").onchange = async e => { try { await api("/api/auto", {method: "POST", body: {on: e.target.checked}}); } catch (err) { toast(err.message); } };
$("#kill").onclick = async () => { if (!confirm("Kill switch: exit every open position, switch to paper and block entries for today?")) return;
  const r = await api("/api/kill", {method: "POST"}); toast(`Kill switch on — ${r.closed} position(s) exiting`); };
$("#resume").onclick = async () => { await api("/api/resume", {method: "POST"}); toast("Entries allowed again"); };

// ---------- canvas helpers ----------
function setupCanvas(cv) {
  const dpr = window.devicePixelRatio || 1, w = cv.clientWidth, h = cv.height_css || (cv.height_css = cv.height);
  cv.width = w * dpr; cv.height = h * dpr; cv.style.height = h + "px";
  const g = cv.getContext("2d"); g.setTransform(dpr, 0, 0, dpr, 0, 0); g.font = "11px Inter,system-ui,sans-serif";
  return [g, w, h];
}
const css = n => getComputedStyle(document.documentElement).getPropertyValue(n).trim();

// ---------- price chart with FRVP ----------
let chartData = null;
function drawChart() {
  const cv = $("#chart"), d = chartData;
  cv.height_css = cv.clientWidth < 600 ? 300 : 380;
  const [g, W, H] = setupCanvas(cv);
  g.clearRect(0, 0, W, H);
  if (!d || !d.bars || (!d.bars.length && !d.forming)) {
    g.fillStyle = css("--mut"); g.fillText(sym ? "No candles for " + sym + " yet" : "Select a stock from the scanner", 12, 24);
    $("#chTitle").textContent = sym || "Select a stock from the scanner"; $("#chInfo").textContent = ""; return;
  }
  const bars = d.bars.concat(d.forming ? [{...d.forming, forming: true}] : []);
  $("#chTitle").textContent = `${d.sym} · ${d.tf}m`;
  $("#chInfo").textContent = `POC ${N(d.poc)} · VA ${d.va ? N(d.va[0]) + "–" + N(d.va[1]) : "—"} · row ${d.row}` +
    (d.status ? ` · long: ${d.status.LONG || "—"} · short: ${d.status.SHORT || "—"}` : "");
  const pr = Math.min(170, W * 0.24), axis = 56, pw = W - pr - axis, top = 10, bot = H - 22;
  let lo = Math.min(...bars.map(b => b.l)), hi = Math.max(...bars.map(b => b.h));
  (d.ema || []).forEach(v => { if (v != null) { lo = Math.min(lo, v); hi = Math.max(hi, v); } });
  (d.positions || []).forEach(p => { lo = Math.min(lo, p.stop0 || lo); hi = Math.max(hi, p.stop0 || hi); });
  (d.signals || []).forEach(s => { lo = Math.min(lo, s.stop); hi = Math.max(hi, s.stop); });
  const pad = (hi - lo) * 0.06 || 1; lo -= pad; hi += pad;
  const y = v => top + (hi - v) / (hi - lo) * (bot - top);
  const n = Math.max(bars.length, 20), bw = pw / n, x = i => i * bw + bw / 2;
  // grid + axis
  g.strokeStyle = "#1e2833"; g.fillStyle = css("--mut"); g.lineWidth = 1;
  for (let k = 0; k <= 5; k++) { const v = lo + (hi - lo) * k / 5, yy = y(v); g.beginPath(); g.moveTo(0, yy); g.lineTo(pw, yy); g.stroke(); g.fillText(N(v), pw + pr + 4, yy + 4); }
  // value area
  if (d.va) { g.fillStyle = "#4c9aff18"; g.fillRect(0, y(d.va[1]), pw + pr, y(d.va[0]) - y(d.va[1])); }
  // profile
  if (d.profile && d.profile.length) {
    const mx = Math.max(...d.profile.map(r => r[1])), rh = Math.max(1, Math.abs(y(0) - y(d.row)) - 0.5);
    d.profile.forEach(([p, v]) => { g.fillStyle = Math.abs(p - d.poc) < d.row / 2 ? "#f0b429" : "#4c9aff66"; g.fillRect(pw + 4, y(p) - rh / 2, (pr - 8) * v / mx, rh); });
  }
  // candles
  bars.forEach((b, i) => {
    const up = b.c >= b.o, col = up ? css("--up") : css("--dn");
    g.strokeStyle = col; g.fillStyle = b.forming ? "transparent" : col; g.globalAlpha = b.forming ? 0.7 : 1;
    g.beginPath(); g.moveTo(x(i), y(b.h)); g.lineTo(x(i), y(b.l)); g.stroke();
    const bh = Math.max(1, Math.abs(y(b.o) - y(b.c))), bwid = Math.max(2, bw * 0.65);
    if (b.forming) g.strokeRect(x(i) - bwid / 2, Math.min(y(b.o), y(b.c)), bwid, bh); else g.fillRect(x(i) - bwid / 2, Math.min(y(b.o), y(b.c)), bwid, bh);
    g.globalAlpha = 1;
  });
  // EMA line (carried over from previous days)
  if (d.ema && d.ema.length) {
    g.strokeStyle = "#5aa9ff"; g.lineWidth = 1.5; g.beginPath();
    d.ema.forEach((v, i) => { if (v == null) return; const yy = y(v); i ? g.lineTo(x(i), yy) : g.moveTo(x(i), yy); }); g.stroke(); g.lineWidth = 1;
  }
  // POC line
  if (d.poc) { g.strokeStyle = "#f0b429"; g.setLineDash([5, 4]); g.beginPath(); g.moveTo(0, y(d.poc)); g.lineTo(pw + pr, y(d.poc)); g.stroke(); g.setLineDash([]);
    g.fillStyle = "#f0b429"; g.fillText("POC " + N(d.poc), 4, y(d.poc) - 4); }
  // signals
  const idx = t => bars.findIndex(b => b.t === t);
  (d.signals || []).forEach(s => {
    const i = idx(s.bar_t); if (i < 0) return;
    const long = s.side === "LONG", yy = long ? y(bars[i].l) + 12 : y(bars[i].h) - 12;
    g.fillStyle = s.accepted ? (long ? css("--up") : css("--dn")) : css("--mut");
    g.beginPath(); if (long) { g.moveTo(x(i), yy - 9); g.lineTo(x(i) - 6, yy + 2); g.lineTo(x(i) + 6, yy + 2); } else { g.moveTo(x(i), yy + 9); g.lineTo(x(i) - 6, yy - 2); g.lineTo(x(i) + 6, yy - 2); }
    g.fill();
    g.strokeStyle = css("--warn"); g.setLineDash([2, 3]); g.beginPath(); g.moveTo(x(i), y(s.stop)); g.lineTo(pw, y(s.stop)); g.stroke(); g.setLineDash([]);
  });
  (d.positions || []).filter(p => p.status === "OPEN").forEach(p => {
    g.strokeStyle = css("--warn"); g.beginPath(); g.moveTo(0, y(p.stop)); g.lineTo(pw, y(p.stop)); g.stroke();
    g.fillStyle = css("--warn"); g.fillText("stop " + N(p.stop), 4, y(p.stop) - 3);
  });
  // time axis
  g.fillStyle = css("--mut");
  bars.forEach((b, i) => { if (i % Math.ceil(n / 8) === 0) g.fillText(b.t.slice(11, 16), x(i) - 14, H - 6); });
  // tooltip
  cv.onmousemove = e => {
    const r = cv.getBoundingClientRect(), i = Math.floor((e.clientX - r.left) / bw), tip = $("#chTip");
    if (i < 0 || i >= bars.length || e.clientX - r.left > pw) { tip.style.display = "none"; return; }
    const b = bars[i];
    tip.innerHTML = `${b.t.slice(11, 16)}${b.forming ? " (forming)" : ""}<br>O ${N(b.o)} H ${N(b.h)}<br>L ${N(b.l)} C ${N(b.c)}<br>Vol ${Math.round(b.v).toLocaleString("en-IN")}` +
      (d.ema && d.ema[i] != null ? `<br>EMA ${N(d.ema[i])} (close ${P((b.c - d.ema[i]) / d.ema[i] * 100)})` : "");
    tip.style.display = "block"; tip.style.left = Math.min(e.clientX - r.left + 12, W - 150) + "px"; tip.style.top = Math.max(0, e.clientY - r.top - 60) + "px";
  };
  cv.onmouseleave = () => $("#chTip").style.display = "none";
}
window.addEventListener("resize", () => { if (tab === "live") drawChart(); if (curveState) drawCurve(...curveState); if (jCurveState) drawCurve(...jCurveState); });

// generic line chart for P&L curves
let curveState = null, jCurveState = null;
function drawCurve(cvSel, tipSel, labels, series) {
  const cv = $(cvSel), [g, W, H] = setupCanvas(cv);
  g.clearRect(0, 0, W, H);
  if (!labels.length) { g.fillStyle = css("--mut"); g.fillText("No trades", 12, 24); return; }
  const all = series.flatMap(s => s.values).concat([0]);
  let lo = Math.min(...all), hi = Math.max(...all); const pad = (hi - lo) * 0.08 || 1; lo -= pad; hi += pad;
  const L = 70, R = 10, T = 10, B = H - 22, x = i => L + (labels.length === 1 ? (W - L - R) / 2 : i * (W - L - R) / (labels.length - 1)), y = v => T + (hi - v) / (hi - lo) * (B - T);
  g.strokeStyle = "#1e2833"; g.fillStyle = css("--mut");
  for (let k = 0; k <= 4; k++) { const v = lo + (hi - lo) * k / 4; g.beginPath(); g.moveTo(L, y(v)); g.lineTo(W - R, y(v)); g.stroke(); g.fillText(INR(v), 2, y(v) + 4); }
  g.strokeStyle = "#3a4a5c"; g.beginPath(); g.moveTo(L, y(0)); g.lineTo(W - R, y(0)); g.stroke();
  series.forEach(s => { g.strokeStyle = s.color; g.lineWidth = s.width || 2; g.beginPath(); s.values.forEach((v, i) => i ? g.lineTo(x(i), y(v)) : g.moveTo(x(i), y(v))); g.stroke(); g.lineWidth = 1; });
  g.fillStyle = css("--mut"); const step = Math.ceil(labels.length / 6);
  labels.forEach((l, i) => { if (i % step === 0) g.fillText(l.slice(5), x(i) - 14, H - 6); });
  cv.onmousemove = e => {
    const r = cv.getBoundingClientRect(), fx = e.clientX - r.left;
    const i = Math.max(0, Math.min(labels.length - 1, Math.round((fx - L) / ((W - L - R) / Math.max(labels.length - 1, 1)))));
    const tip = $(tipSel); tip.innerHTML = `<b>${labels[i]}</b><br>` + series.map(s => `${s.name}: ${SINR(s.values[i])}`).join("<br>");
    tip.style.display = "block"; tip.style.left = Math.min(fx + 12, W - 190) + "px"; tip.style.top = "10px";
  };
  cv.onmouseleave = () => $(tipSel).style.display = "none";
}

// ---------- journal ----------
let jMode = "all", jPer = "daily", jData = null;
$$("#jSeg button").forEach(b => b.onclick = () => { jMode = b.dataset.m; $$("#jSeg button").forEach(x => x.classList.toggle("on", x === b)); loadJournal(); });
$$("#pSeg button").forEach(b => b.onclick = () => { jPer = b.dataset.p; $$("#pSeg button").forEach(x => x.classList.toggle("on", x === b)); renderJournal(); });
async function loadJournal() { try { jData = await api("/api/journal?mode=" + jMode); renderJournal(); } catch (e) { toast(e.message); } }
function renderJournal() {
  const j = jData; if (!j) return;
  const s = j.pnl.summary;
  $("#jKpis").innerHTML = [["Net P&L", SINR(s.pnl), cls(s.pnl)], ["Trades", s.trades, ""], ["Win rate", N(s.win_rate, 1) + "%", ""],
    ["Profit factor", s.profit_factor ?? "—", ""], ["Avg win", INR(s.avg_win), "up"], ["Avg loss", INR(s.avg_loss), "dn"], ["Max drawdown", INR(s.max_drawdown), "dn"]]
    .map(([l, v, c]) => `<div class="kpi"><div class="l">${l}</div><div class="v ${c}">${v}</div></div>`).join("");
  const per = j.pnl[jPer] || [];
  $("#jPer tbody").innerHTML = per.length ? per.slice().reverse().map(r => `<tr>${td(r.period, "l")}${td(r.trades, "num")}${td(N(r.win_rate, 1), "num")}${td(SINR(r.pnl), "num " + cls(r.pnl))}${td(SINR(r.cum), "num " + cls(r.cum))}</tr>`).join("")
    : `<tr><td colspan="5" class="empty">No closed trades</td></tr>`;
  jCurveState = ["#jCurve", "#jTip", (j.pnl.daily || []).map(r => r.period), [{name: "Net", color: "#4c9aff", values: (j.pnl.daily || []).map(r => r.cum)}]];
  drawCurve(...jCurveState);
  $("#jGrp tbody").innerHTML = j.groups.length ? j.groups.map(g => `<tr>${td(g.side, "l")}${td(g.instrument, "l")}${td(g.mode, "l")}${td(g.trades, "num")}${td(N(g.win_rate, 1), "num")}${td(N(g.avg_r), "num")}${td(g.profit_factor ?? "—", "num")}${td(SINR(g.pnl), "num " + cls(g.pnl))}</tr>`).join("")
    : `<tr><td colspan="8" class="empty">—</td></tr>`;
  $("#jTr tbody").innerHTML = j.trades.length ? j.trades.map(p => `<tr>${td(p.day, "l")}${td(esc(p.sym), "l")}${td(p.side, "l")}${td(p.instrument, "l")}${td(p.mode, "l")}${td(esc(p.tradingsymbol), "l")}
    ${td(p.qty, "num")}${td(N(p.entry_px), "num")}${td(N(p.exit_px), "num")}${td(esc(p.exit_reason), "l")}${td(SINR(p.gross), "num " + cls(p.gross))}${td(INR(p.charges), "num")}${td(SINR(p.pnl), "num " + cls(p.pnl))}</tr>`).join("")
    : `<tr><td colspan="13" class="empty">No closed trades</td></tr>`;
  $("#jSig tbody").innerHTML = j.signals.map(g => `<tr>${td(g.day, "l")}${td(g.at.slice(11, 16), "l")}${td(esc(g.sym), "l")}${td(g.side, "l")}${td(N(g.entry), "num")}${td(N(g.stop_pct), "num")}${td(esc(g.status + (g.accepted ? "" : " · " + g.reason)), "l")}</tr>`).join("") || `<tr><td colspan="7" class="empty">—</td></tr>`;
  $("#jEv tbody").innerHTML = j.events.map(e => `<tr>${td(e.ts.slice(5, 19).replace("T", " "), "l")}${td(esc(e.kind), "l")}${td(esc(e.sym), "l")}${td(esc(JSON.stringify(e.payload)).slice(0, 160), "l")}</tr>`).join("");
}

// ---------- config forms ----------
let cfgMeta = null;
async function getCfgMeta() { cfgMeta = await api("/api/config"); return cfgMeta; }
function buildForm(el, values, base) {
  el.innerHTML = cfgMeta.schema.map(([group, fields]) => `<fieldset><legend>${esc(group)}</legend><div class="form">${fields.map(([k, label, type, opts]) => {
    const v = values[k];
    let inp;
    if (type === "choice" || (type === "int" && opts)) inp = `<select data-k="${k}">${opts.map(o => `<option ${String(o) === String(v) ? "selected" : ""}>${o}</option>`).join("")}</select>`;
    else if (type === "bool") inp = `<input type="checkbox" data-k="${k}" ${v ? "checked" : ""}>`;
    else if (type === "time") inp = `<input type="time" data-k="${k}" value="${esc(v)}">`;
    else if (type === "text") inp = `<input data-k="${k}" value="${esc(v)}">`;
    else inp = `<input type="number" step="any" data-k="${k}" value="${esc(v)}">`;
    return `<div class="field" data-f="${k}"><label>${esc(label)}</label>${inp}</div>`;
  }).join("")}</div></fieldset>`).join("");
  const mark = () => $$("[data-k]", el).forEach(i => i.closest(".field").classList.toggle("changed", String(readVal(i)) !== String(base[i.dataset.k])));
  el.oninput = mark; mark();
}
function readVal(i) { return i.type === "checkbox" ? i.checked : i.value; }
function readForm(el) { const o = {}; $$("[data-k]", el).forEach(i => o[i.dataset.k] = readVal(i)); return o; }

async function loadCfg() { await getCfgMeta(); buildForm($("#cForm"), cfgMeta.config, cfgMeta.config); fillPresets(); }
function fillPresets() {
  const sel = $("#cPreset"), p = cfgMeta.presets || {};
  sel.replaceChildren(...Object.entries(p).map(([k, v]) => { const o = document.createElement("option"); o.value = k; o.textContent = v.label; o.title = v.note; return o; }));
}
$("#cPresetApply").onclick = async () => {
  const name = $("#cPreset").value; if (!name) return;
  if (!confirm(`Apply "${cfgMeta.presets[name].label}" to the live settings?\n\n${cfgMeta.presets[name].note}`)) return;
  try { const r = await api("/api/config/preset", {method: "POST", body: {name}}); cfgMeta.config = r.config; buildForm($("#cForm"), r.config, r.config); toast("Preset applied — paper mode"); } catch (e) { toast(e.message, 6000); }
};
$("#cSave").onclick = async () => {
  try { const r = await api("/api/config", {method: "PUT", body: {changes: readForm($("#cForm"))}}); toast("Saved — live setups rebuilt"); cfgMeta.config = r.config; buildForm($("#cForm"), r.config, r.config); }
  catch (e) { toast(e.message, 6000); }
};
$("#cDefaults").onclick = () => buildForm($("#cForm"), cfgMeta.defaults, cfgMeta.config);

// ---------- history ----------
let hTimer = null;
async function loadHistory() {
  try {
    const h = await api("/api/history");
    const c = h.coverage || {};
    $("#hInfo").textContent = c.candles ? `${c.stocks} stocks · ${(c.first || "").slice(0, 10)} → ${(c.last || "").slice(0, 16).replace("T", " ")} · ${c.candles.toLocaleString("en-IN")} candles (${h.tf}m)` : "no data yet";
    const run = h.state === "RUNNING";
    $("#hBar").style.width = run && h.total ? (100 * h.done / h.total) + "%" : (c.candles ? "100%" : "0");
    $("#hStat").textContent = run ? `downloading ${h.done}/${h.total} ${h.sym || ""}` : h.state === "IDLE" ? "" : `${h.state.toLowerCase()}${h.finished ? " " + h.finished.slice(0, 16).replace("T", " ") : ""}${h.errors ? ` · ${h.errors} errors` : ""}${h.last_error ? " · " + h.last_error : ""}`;
    $("#hDl").style.display = run ? "none" : ""; $("#hCancel").style.display = run ? "" : "none";
    let why = "";
    if (!c.candles && run) why = "Downloading the backtest history now — the Run button unlocks when it finishes.";
    else if (!c.candles && !h.token_ok && !h.simulated) why = "No historical data yet, and no Kite session today. Log in to Kite in the trading agent — this app picks the session up within a minute, loads the F&O list and downloads ~6 months of 5-minute candles automatically (a few minutes). Backtests run once that finishes.";
    else if (!c.candles) why = "No historical data yet — press “Download / update”.";
    else if (!h.token_ok && !h.simulated) why = "Kite session not active today: backtests run on the data already downloaded; updates resume after the next Kite login.";
    $("#hWhy").style.display = why ? "block" : "none"; $("#hWhy").textContent = why;
    $("#bRun").disabled = !c.candles; $("#bRun").title = c.candles ? "" : "Needs historical data first";
    if (!$("#bFrom").value && h.days && h.days.length) { $("#bFrom").value = h.days[0]; $("#bTo").value = h.days[h.days.length - 1]; }
    clearTimeout(hTimer); if (run) hTimer = setTimeout(loadHistory, 2000);
  } catch (e) { toast(e.message); }
}
$("#hDl").onclick = async () => { try { await api("/api/history/download", {method: "POST"}); loadHistory(); } catch (e) { $("#hStat").textContent = e.message; toast(e.message, 6000); } };
$("#hCancel").onclick = async () => { await api("/api/history/cancel", {method: "POST"}); loadHistory(); };

// ---------- backtest ----------
let bBase = null, bTimer = null, runData = null, sortK = "day", sortDir = 1;
async function ensureBtForm(reset = false) {
  if (!cfgMeta) await getCfgMeta();
  if (!bBase || reset) { bBase = {...cfgMeta.config}; buildForm($("#bForm"), bBase, cfgMeta.config); }
}
$("#bReset").onclick = async () => { await getCfgMeta(); await ensureBtForm(true); toast("Loaded live settings"); };
$("#bPreset").onclick = async () => {
  if (!cfgMeta) await getCfgMeta();
  const name = $("#cPreset").value || Object.keys(cfgMeta.presets || {})[0]; const p = (cfgMeta.presets || {})[name]; if (!p) return;
  bBase = {...cfgMeta.config, ...p.changes}; buildForm($("#bForm"), bBase, cfgMeta.config); toast("Loaded preset: " + p.label);
};
let alertsCsv = "";
$("#bAlerts").onchange = async (ev) => {
  const f = ev.target.files[0]; alertsCsv = "";
  if (!f) { $("#bAlertInfo").textContent = ""; return; }
  if (f.size > 5e6) { toast("Alert file too large (5 MB max)"); ev.target.value = ""; return; }
  const text = await f.text();
  try {
    const p = await api("/api/backtest/alerts/preview", {method: "POST", body: {alerts_csv: text}});
    alertsCsv = text;
    $("#bAlertInfo").textContent = `${f.name}: ${p.rows} alerts, ${p.stocks} stocks, ${p.stock_days} stock-days, ${p.from} → ${p.to}` + (p.bad_rows ? ` (${p.bad_rows} rows unreadable)` : "");
    if (!$("#bFrom").value) $("#bFrom").value = p.from;
    if (!$("#bTo").value) $("#bTo").value = p.to;
    if (!$("#bName").value) $("#bName").value = f.name.replace(/\.csv$/i, "");
  } catch (e) { $("#bAlertInfo").textContent = "Could not read file: " + e.message; ev.target.value = ""; }
};
$("#bAlertsClear").onclick = () => { alertsCsv = ""; $("#bAlerts").value = ""; $("#bAlertInfo").textContent = ""; };
$("#bRun").onclick = async () => {
  await ensureBtForm();
  const body = {start: $("#bFrom").value, end: $("#bTo").value, name: $("#bName").value, config: readForm($("#bForm")),
                alerts_csv: alertsCsv, alert_side: $("#bSide").value};
  if (!alertsCsv && (!body.start || !body.end)) return toast("Pick a date range");
  try { await api("/api/backtest", {method: "POST", body}); pollBt(); } catch (e) { $("#bStat").textContent = "Not started: " + e.message; toast(e.message, 6000); }
};
$("#bCancel").onclick = async () => { await api("/api/backtest/cancel", {method: "POST"}); };
async function pollBt() {
  const s = await api("/api/backtest");
  const run = s.state === "RUNNING";
  $("#bRun").disabled = run || $("#bRun").title !== ""; $("#bCancel").style.display = run ? "" : "none";
  $("#bBar").style.width = run && s.total ? (100 * s.done / s.total) + "%" : s.state === "DONE" ? "100%" : "0";
  $("#bStat").textContent = run ? `running ${s.done}/${s.total} ${s.sym}` : s.state === "ERROR" ? "error: " + s.error : s.state === "IDLE" ? "" : s.state.toLowerCase();
  clearTimeout(bTimer);
  if (run) bTimer = setTimeout(pollBt, 1200);
  else if (s.state === "DONE" && s.run_id && (!runData || runData.id !== s.run_id)) { await showRun(s.run_id); loadRuns(); }
}
async function loadRuns() {
  await ensureBtForm(); pollBt();
  const r = await api("/api/runs");
  $("#runs tbody").innerHTML = r.runs.length ? r.runs.map(x => { const s = x.summary;
    return `<tr class="click ${runData && runData.id === x.id ? "sel" : ""}" data-run="${x.id}">${td(x.id, "l")}${td(esc(x.name), "l")}${td(x.created.slice(0, 16).replace("T", " "), "l")}
    ${td(x.config.instrument, "l")}${td(x.config.direction + (s.alerts ? ` · ${s.alerts} alerts` : ""), "l")}${td(s.trades, "num")}${td(N(s.win_rate, 1), "num")}${td(N(s.avg_r), "num")}${td(s.profit_factor ?? "—", "num")}
    ${td(INR(s.max_drawdown), "num dn")}${td(SINR(s.net), "num " + cls(s.net))}${td(SINR(s.eq_net), "num " + cls(s.eq_net))}${td(SINR(s.opt_net), "num " + cls(s.opt_net))}
    ${td(`<button class="small" data-del="${x.id}">Delete</button>`)}</tr>`; }).join("") : `<tr><td colspan="14" class="empty">No runs yet</td></tr>`;
}
$("#runs").onclick = async e => {
  const del = e.target.closest("[data-del]");
  if (del) { e.stopPropagation(); if (confirm("Delete this run?")) { await api("/api/runs/" + del.dataset.del, {method: "DELETE"}); loadRuns(); } return; }
  const tr = e.target.closest("[data-run]"); if (tr) { await showRun(+tr.dataset.run); loadRuns(); }
};
async function showRun(id) {
  runData = await api("/api/runs/" + id);
  const R = runData.result, s = R.summary, m = R.meta, c = runData.config;
  $("#bRes").style.display = "block";
  $("#rTitle").textContent = `#${runData.id} ${runData.name} — ${c.instrument === "OPT" ? "ATM options" : "equity MIS"}, ${c.direction}, ${c.tf}m`;
  $("#rCsv").href = `/api/runs/${runData.id}/trades.csv`;
  $("#rKpis").innerHTML = [["Net P&L", SINR(s.net), cls(s.net)], ["Return on capital", P(s.return_pct), cls(s.return_pct)], ["Trades", s.trades, ""],
    ["Win rate", N(s.win_rate, 1) + "%", ""], ["Avg R", N(s.avg_r), cls(s.avg_r)], ["Sum R", N(s.sum_r, 1), cls(s.sum_r)], ["Profit factor", s.profit_factor ?? "—", ""],
    ["Max drawdown", INR(s.max_drawdown), "dn"], ["Sharpe (daily)", s.sharpe ?? "—", ""], ["Avg win", INR(s.avg_win), "up"], ["Avg loss", INR(s.avg_loss), "dn"],
    ["Best day", SINR(s.best_day), "up"], ["Worst day", SINR(s.worst_day), "dn"], ["Win days", `${s.win_days}/${s.days}`, ""], ["Avg hold", N(s.avg_hold_min, 0) + " min", ""]]
    .map(([l, v, cc]) => `<div class="kpi"><div class="l">${l}</div><div class="v ${cc}">${v}</div></div>`).join("");
  $("#rNote").innerHTML = `${m.start} → ${m.end} · ${m.stocks} stocks · ${m.alerts ? `trades taken only from the uploaded alert file (${m.alerts.rows} alerts, ${m.alerts.side}) · ` : ""}${m.trading_days} trading days · ${m.base_tf}-minute Kite candles. Equity fills are candle prices ± slippage. ` +
    `<b>Option prices are MODELLED</b> (Black-Scholes, IV = realised vol × ${c.iv_mult}, floor ${c.iv_floor_pct}%; strike steps and lot sizes as listed on ${m.lot_sizes_as_of || "—"}); Kite has no history for expired contracts. ` +
    `When a candle touches both stop and target the stop is assumed. All figures net of charges.` + (m.missing && m.missing.length ? ` No data for: ${m.missing.join(", ")}.` : "");
  curveState = ["#rCurve", "#rTip", R.curve.map(r => r.day), [
    {name: "Equity MIS", color: "#8b98a7", values: R.curve.map(r => r.eq_cum), width: 1.5},
    {name: "ATM options", color: "#c38bff", values: R.curve.map(r => r.opt_cum), width: 1.5},
    {name: "Chosen", color: "#4c9aff", values: R.curve.map(r => r.cum), width: 2.5}]];
  drawCurve(...curveState);
  const e = R.equity, o = R.options;
  const rows = [["Trades", e.trades, o.trades], ["Net P&L", SINR(e.net), SINR(o.net)], ["Win rate", N(e.win_rate, 1) + "%", N(o.win_rate, 1) + "%"],
    ["Avg trade", SINR(e.avg), SINR(o.avg)], ["Avg win", INR(e.avg_win), INR(o.avg_win)], ["Avg loss", INR(e.avg_loss), INR(o.avg_loss)],
    ["Profit factor", e.profit_factor ?? "—", o.profit_factor ?? "—"], ["Max drawdown", INR(e.max_drawdown), INR(o.max_drawdown)],
    ["Best trade", SINR(e.best), SINR(o.best)], ["Worst trade", SINR(e.worst), SINR(o.worst)], ["Charges", INR(e.charges), INR(o.charges)],
    ["Avg capital per trade", "margin " + INR(c.margin_per_trade), "premium " + INR(o.avg_premium)]];
  $("#rCmp tbody").innerHTML = rows.map(r => `<tr>${td(r[0], "l")}${td(r[1], "num")}${td(r[2], "num")}</tr>`).join("");
  const f = R.signals;
  $("#rFun tbody").innerHTML = [["Signals found", f.total], ["Passed strategy filters", f.passed_filters], ["Taken (after risk limits)", f.taken]].map(r => `<tr>${td(r[0], "l")}${td(r[1], "num")}</tr>`).join("") +
    Object.entries(f.rejected_by_filters).map(([k, v]) => `<tr>${td("<span class='mut'>filtered: " + esc(k) + "</span>", "l")}${td(v, "num")}</tr>`).join("") +
    Object.entries(f.skipped_by_risk).map(([k, v]) => `<tr>${td("<span class='mut'>risk: " + esc(k.toLowerCase().replaceAll("_", " ")) + "</span>", "l")}${td(v, "num")}</tr>`).join("");
  const bds = {by_side: "Side", by_time: "Entry time", by_stop: "Stop distance", by_move: "Early move", by_exit: "Exit reason", by_weekday: "Weekday", by_month: "Month", by_strong: "Break candle", top_symbols: "Best stocks", bottom_symbols: "Worst stocks"};
  const sel = $("#rBd"), cur = sel.value || "by_side";
  sel.innerHTML = Object.entries(bds).map(([k, l]) => `<option value="${k}" ${k === cur ? "selected" : ""}>${l}</option>`).join("");
  sel.onchange = renderBd; renderBd(); renderTrades();
}
function renderBd() {
  const rows = runData.result[$("#rBd").value] || [];
  $("#rBdT tbody").innerHTML = rows.length ? rows.map(r => `<tr>${td(esc(r.key), "l")}${td(r.trades, "num")}${td(N(r.win_rate, 1), "num")}${td(N(r.avg_r), "num " + cls(r.avg_r))}${td(N(r.sum_r, 1), "num " + cls(r.sum_r))}
    ${td(r.profit_factor ?? "—", "num")}${td(SINR(r.net), "num " + cls(r.net))}${td(SINR(r.eq_net), "num " + cls(r.eq_net))}${td(SINR(r.opt_net), "num " + cls(r.opt_net))}</tr>`).join("") : `<tr><td colspan="9" class="empty">—</td></tr>`;
}
function renderTrades() {
  if (!runData) return;
  const f = $("#rFilt").value, sd = $("#rSide").value, q = $("#rSym").value.trim().toUpperCase();
  let t = runData.result.trades.filter(x => (f === "all" || (f === "taken" ? x.taken : !x.taken)) && (!sd || x.side === sd) && (!q || x.sym.includes(q)));
  t.sort((a, b) => (a[sortK] > b[sortK] ? 1 : a[sortK] < b[sortK] ? -1 : 0) * sortDir);
  const shown = t.slice(0, 1500);
  $("#rTr tbody").innerHTML = shown.length ? shown.map(x => `<tr>${td(x.day, "l")}${td(esc(x.sym), "l")}${td(`<span class="tag ${x.side.toLowerCase()}">${x.side}</span>`, "l")}${td(x.entry_t, "l")}
    ${td(N(x.entry), "num")}${td(N(x.stop_pct), "num")}${td(N(x.move_pct), "num")}${td(x.exit_t, "l")}${td(esc(x.exit_reason), "l")}${td(N(x.r_mult), "num " + cls(x.r_mult))}${td(N(x.mfe_r), "num")}
    ${td(x.eq_qty, "num")}${td(SINR(x.eq_net), "num " + cls(x.eq_net))}${td(x.opt_kind ? `${x.opt_strike} ${x.opt_kind}` : esc(x.opt_note), "l")}${td(x.opt_lots || "—", "num")}
    ${td(N(x.opt_in), "num")}${td(N(x.opt_out), "num")}${td(SINR(x.opt_net), "num " + cls(x.opt_net))}${td(esc(x.skip).toLowerCase().replaceAll("_", " "), "l mut")}</tr>`).join("")
    + (t.length > shown.length ? `<tr><td colspan="19" class="empty">${t.length - shown.length} more — download the CSV</td></tr>` : "")
    : `<tr><td colspan="19" class="empty">No trades</td></tr>`;
}
["#rFilt", "#rSide"].forEach(s => $(s).onchange = renderTrades); $("#rSym").oninput = renderTrades;
$$("#rTr th.sort").forEach(th => th.onclick = () => { const k = th.dataset.k; sortDir = sortK === k ? -sortDir : 1; sortK = k; renderTrades(); });
$("#rApply").onclick = async () => {
  if (!runData || !confirm("Replace the live strategy settings with this run's settings?")) return;
  try { await api("/api/config", {method: "PUT", body: {changes: runData.config}}); await getCfgMeta(); toast("Live settings updated"); } catch (e) { toast(e.message, 6000); }
};

// ---------- start ----------
async function start() {
  const me = await fetch("/api/me").then(r => r.json());
  if (me.auth && !me.authed) return showLogin();
  $("#login").style.display = "none"; $("#app").style.display = "block";
  connect();
  drawChart();
  setInterval(() => { if (tab === "trades") loadJournal(); }, 30000);
}
start();
