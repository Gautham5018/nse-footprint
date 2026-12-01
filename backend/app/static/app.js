'use strict';
// OrderFlow footprint UI — plain JS, canvas rendering, one WebSocket. Data values are always set as text, never HTML.
const $ = (s) => document.querySelector(s);
const el = (tag, attrs = {}, ...kids) => {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === 'class') n.className = v; else if (k === 'text') n.textContent = v;
    else if (k.startsWith('on')) n.addEventListener(k.slice(2), v); else n.setAttribute(k, v);
  }
  for (const c of kids) if (c != null) n.append(c);
  return n;
};
const C = { bg: '#0E1116', grid: '#1A2029', cell: '#1A1F27', buyImb: '#1F4E8C', sellImb: '#8A4316', zone: 'rgba(58,46,92,.55)',
  fg: '#E6E9EE', muted: '#9AA4B2', buy: '#4C9AFF', buyT: '#7DB4FF', sell: '#FF8A3D', sellT: '#FFB070', zoneT: '#B9A6FF', axis: '#2E3641' };
const fmt = (n, d = 2) => n == null ? '—' : Number(n).toLocaleString('en-IN', { minimumFractionDigits: d, maximumFractionDigits: d });
const fmtI = (n) => n == null ? '—' : Math.round(n).toLocaleString('en-IN');
const fmtK = (n) => n >= 1e6 ? (n / 1e6).toFixed(1) + 'M' : n >= 1e4 ? (n / 1e3).toFixed(0) + 'k' : n >= 1e3 ? (n / 1e3).toFixed(1) + 'k' : String(n);
const sgn = (n) => (n > 0 ? '+' : '') + fmtI(n);
const hhmm = (iso) => iso ? iso.slice(11, 16) : '';

const S = { sym: '', tf: 3, bars: [], live: null, snap: null, status: null, ws: null, follow: true, center: null,
  colW: 112, rowH: 18, scroll: 0, dirty: true, hover: null, instruments: [] };

// ---------- auth ----------
async function api(path, opts = {}) {
  const r = await fetch(path, { credentials: 'same-origin', headers: { 'Content-Type': 'application/json' }, ...opts });
  if (r.status === 401) { showLogin(); throw new Error('login required'); }
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(j.detail || r.statusText);
  return j;
}
function showLogin() { $('#login').hidden = false; $('#app').hidden = true; }
$('#loginForm').addEventListener('submit', async (e) => {
  e.preventDefault();
  const f = new FormData(e.target);
  try { await api('/api/login', { method: 'POST', body: JSON.stringify({ username: f.get('username'), password: f.get('password') }) }); start(); }
  catch (err) { $('#loginErr').textContent = err.message; }
});
function toast(msg) { const t = $('#toast'); t.textContent = msg; t.hidden = false; clearTimeout(toast.t); toast.t = setTimeout(() => (t.hidden = true), 3500); }

// ---------- boot ----------
async function start() {
  const me = await api('/api/me');
  if (me.auth && !me.authed) return showLogin();
  $('#login').hidden = true; $('#app').hidden = false;
  const st = await api('/api/status');
  S.instruments = st.instruments;
  buildControls(st);
  renderStatus(st);
  connect();
  loadJournal();
  setInterval(loadJournal, 30000);
  loadPnl(); setInterval(loadPnl, 30000);
}

function buildControls(st) {
  const sel = $('#sym');
  sel.replaceChildren(...st.instruments.map((i) => el('option', { value: i.name, text: i.name })));
  S.sym = S.sym || localStorage.getItem('fp_sym') || (st.instruments[0] || {}).name || '';
  if (!st.instruments.find((i) => i.name === S.sym) && st.instruments[0]) S.sym = st.instruments[0].name;
  sel.value = S.sym;
  sel.onchange = () => { S.sym = sel.value; localStorage.setItem('fp_sym', S.sym); resub(); };
  const tfs = [1, 3, 5, 15];
  S.tf = +(localStorage.getItem('fp_tf') || 3);
  $('#tfs').replaceChildren(...tfs.map((tf) => el('button', { text: tf + 'm', class: tf === S.tf ? 'on' : '',
    onclick: (e) => { S.tf = tf; localStorage.setItem('fp_tf', tf); [...$('#tfs').children].forEach((b) => b.classList.remove('on')); e.target.classList.add('on'); resub(); } })));
}

function resub() {
  S.bars = []; S.live = null; S.follow = true; S.scroll = 0; S.dirty = true;
  if (S.ws && S.ws.readyState === 1) S.ws.send(JSON.stringify({ sym: S.sym, tf: S.tf }));
}

// ---------- websocket ----------
function connect() {
  if (!S.sym && S.instruments.length === 0) { setTimeout(async () => { const st = await api('/api/status'); S.instruments = st.instruments; buildControls(st); renderStatus(st); connect(); }, 3000); return; }
  const url = `${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/ws?sym=${encodeURIComponent(S.sym)}&tf=${S.tf}`;
  const ws = new WebSocket(url);
  S.ws = ws;
  ws.onmessage = (m) => {
    const d = JSON.parse(m.data);
    if (d.type === 'init') { S.bars = d.snap.bars || []; }
    const snap = d.snap || {};
    if (snap.sym && snap.sym !== S.sym) return;
    if (snap.bars && d.type !== 'init') mergeBars(snap.bars);
    S.live = snap.live; S.snap = snap; S.dirty = true;
    renderTop(snap); renderDepth(snap);
    if (d.status) renderStatus(d.status);
  };
  ws.onclose = (e) => { if (e.code === 4401) return showLogin(); $('#feed').textContent = 'reconnecting…'; setTimeout(connect, 1500); };
}
function mergeBars(nb) {
  const idx = new Map(S.bars.map((b, i) => [b.t, i]));
  for (const b of nb) { if (idx.has(b.t)) S.bars[idx.get(b.t)] = b; else S.bars.push(b); }
  S.bars.sort((a, b) => (a.t < b.t ? -1 : 1));
  if (S.bars.length > 400) S.bars.splice(0, S.bars.length - 400);
}

// ---------- side panels ----------
function renderTop(s) {
  $('#ltp').textContent = s.ltp != null ? fmt(s.ltp) : '—';
  $('#ltpTime').textContent = s.ts ? s.ts.slice(11, 19) : '';
  const inst = S.instruments.find((i) => i.name === S.sym);
  if (inst) {
    $('#rowInfo').textContent = `Row ${inst.row} · ${inst.kind === 'FUT' ? 'lot ' + inst.lot_size + ' · ' + inst.tradingsymbol : 'NSE cash'}`;
    $('#stopPts').textContent = `= ${fmt(+$('#stopRows').value * inst.row)} pts`;
  }
}

function renderDepth(s) {
  const asks = (s.asks || []).slice(0, 5).reverse(), bids = (s.bids || []).slice(0, 5);
  const mx = Math.max(1, ...asks.map((a) => a[1]), ...bids.map((b) => b[1]));
  const row = (lv, side) => el('div', { class: 'depthrow mono' },
    el('div', { class: 'fill', style: `width:${(lv[1] / mx * 100).toFixed(0)}%;background:${side === 'a' ? '#3A2414' : '#14273F'}` }),
    el('span', { class: side === 'a' ? 'sellc' : 'buyc', text: fmt(lv[0]) }), el('span', { text: fmtI(lv[1]) + (lv[2] ? ` · ${lv[2]}` : '') }));
  const spread = asks.length && bids.length ? fmt(s.asks[0][0] - s.bids[0][0]) : '—';
  $('#depth').replaceChildren(...asks.map((a) => row(a, 'a')), el('div', { class: 'spread mono', text: `Spread ${spread}` }), ...bids.map((b) => row(b, 'b')));
  $('#tbq').textContent = fmtI(s.tbq); $('#tsq').textContent = fmtI(s.tsq);
  const tot = (s.tbq || 0) + (s.tsq || 0);
  $('#tbqBar').style.width = tot ? (s.tbq / tot * 100).toFixed(1) + '%' : '50%';
}

function renderStatus(st) {
  S.status = st;
  if (st.instruments && st.instruments.length && st.instruments.length !== S.instruments.length) { S.instruments = st.instruments; buildControls(st); resub(); }
  const f = st.feed || {};
  const pill = $('#feed');
  pill.textContent = (f.state || '').replaceAll('_', ' ').toLowerCase();
  pill.className = 'pill ' + (['STREAMING', 'REPLAY', 'SIMULATED'].includes(f.state) ? 'ok' : 'warn');
  $('#mPaper').classList.toggle('on', st.mode === 'paper');
  $('#mLive').classList.toggle('on', st.mode === 'live');
  $('#auto').checked = !!st.auto;
  const tag = $('#modeTag'); tag.textContent = st.mode.toUpperCase(); tag.className = 'tag ' + st.mode;
  const b = $('#banner');
  let msg = '', live = false;
  if (st.killed) msg = 'Kill switch active for today — entries blocked. ';
  if (f.state === 'SIMULATED') msg += 'SIMULATED FEED — synthetic ticks for testing the screen, not market data. ';
  if (f.state === 'WAITING_FOR_KITE_LOGIN') msg += 'Waiting for today\'s Kite login (log in once in the trading agent). ';
  if (f.state && f.state.startsWith('REPLAY')) msg += `Replay of recorded ticks: ${f.note}. `;
  if (st.mode === 'live') { msg += 'LIVE MODE — orders go to Zerodha. '; live = true; }
  if (st.auto) msg += st.mode === 'live' ? 'Auto-trade is ON with real orders.' : 'Auto-trade is ON (paper).';
  b.textContent = msg; b.hidden = !msg; b.classList.toggle('live', live);
  if (st.killed) { const r = el('button', { class: 'btn sm', text: 'Resume entries', onclick: async () => { await api('/api/resume', { method: 'POST' }); toast('Entries resumed'); } }); b.append(' ', r); }
  renderSignals(st.signals || []);
  renderPositions(st);
  const rk = st.risk || {};
  $('#sizeNote').textContent = `Sizing: ₹${fmtI(rk.risk_per_trade)} risk per trade at the stop · daily loss limit ₹${fmtI(rk.max_daily_loss)} · max ${rk.max_open_positions} open · entries ${rk.no_entries_before}–${rk.no_entries_after}`;
}

function levels(s) {
  return el('div', { class: 'lv mono' }, ...[['Entry ref', s.ref], ['Stop', s.stop], ['T1', s.t1], ['T2', s.t2]].map(([k, v]) => el('div', {}, el('span', { text: k }), fmt(v))));
}
function renderSignals(sigs) {
  const pend = sigs.filter((s) => s.status === 'PENDING');
  alertNew(pend);
  $('#sigCount').textContent = pend.length ? `${pend.length} active` : 'none active';
  const box = $('#signals');
  const items = sigs.slice(0, 8).map((s) => {
    const card = el('div', { class: 'sig' + (s.status === 'PENDING' ? ' pending' : '') },
      el('div', { class: 'top' }, el('b', { text: `${s.sym} · ${s.setup.replaceAll('_', ' ').toLowerCase()}` }),
        el('span', { class: 'tag ' + s.side.toLowerCase(), text: s.side })),
      el('div', { class: 'small', style: 'color:#C3CAD4', text: s.reason }),
      levels(s),
      el('div', { class: 'row-between small muted' }, el('span', { class: 'mono', text: `${hhmm(s.ts)} · ${s.tf}m${s.oi_context ? ' · ' + s.oi_context.replace('_', ' ').toLowerCase() : ''}` }),
        el('span', { text: s.status.replace('BLOCKED:', 'blocked: ').replaceAll('_', ' ').toLowerCase() })));
    if (s.status === 'PENDING') {
      card.append(el('div', { class: 'row2' },
        el('button', { class: 'btn sm ' + (s.side === 'LONG' ? 'buy' : 'sell'), text: `Take ${s.side.toLowerCase()}`, onclick: async () => {
          try { const r = await api(`/api/signals/${s.id}/take`, { method: 'POST' }); toast(r.message); } catch (e) { toast(e.message); } } }),
        el('button', { class: 'btn sm', text: 'Skip', onclick: () => api(`/api/signals/${s.id}/skip`, { method: 'POST' }) })));
    }
    return card;
  });
  box.replaceChildren(...(items.length ? items : [el('p', { class: 'muted small', text: 'No signals yet today. They appear here when a setup completes on a closed bar.' })]));
}

function renderPositions(st) {
  const pos = st.positions || [];
  const tot = (st.pnl.realised || 0) + (st.pnl.unrealised || 0);
  const p = $('#pnl'); p.textContent = `₹${sgn(tot)}`; p.style.color = tot >= 0 ? C.buyT : C.sellT;
  const items = pos.map((x) => el('div', { class: 'pos' },
    el('div', {}, el('b', { text: `${x.sym} ` }), el('span', { class: 'tag ' + x.side.toLowerCase(), text: x.side }), ' ',
      el('span', { class: 'tag ' + x.mode, text: x.mode.toUpperCase() })),
    el('b', { class: 'mono', style: `color:${x.upnl >= 0 ? C.buyT : C.sellT}`, text: `₹${sgn(x.upnl)}` }),
    el('div', { class: 'small muted mono', text: `${x.open_units} @ ${fmt(x.entry)} · SL ${fmt(x.stop)} · T1 ${fmt(x.t1)}${x.t1_done ? ' ✓' : ''} · T2 ${fmt(x.t2)} · ${x.status.toLowerCase()}` }),
    el('button', { class: 'btn sm', text: 'Exit', onclick: async () => { try { await api(`/api/positions/${x.id}/exit`, { method: 'POST' }); } catch (e) { toast(e.message); } } })));
  $('#positions').replaceChildren(...(items.length ? items : [el('p', { class: 'muted small', text: `No open positions. Realised today ₹${sgn(st.pnl.realised)}.` })]));
}

// ---------- controls ----------
$('#mPaper').onclick = async () => { try { await api('/api/mode', { method: 'POST', body: JSON.stringify({ mode: 'paper' }) }); toast('Paper mode'); } catch (e) { toast(e.message); } };
$('#mLive').onclick = () => {
  const rk = (S.status || {}).risk || {};
  $('#riskList').replaceChildren(...[`Risk per trade ₹${fmtI(rk.risk_per_trade)} (position size from stop distance)`, `Daily loss limit ₹${fmtI(rk.max_daily_loss)}`,
    `Max ${rk.max_open_positions} open positions, ${rk.max_trades_per_day} trades/day`, `Square-off at ${rk.square_off_at}; kill switch flattens everything`,
    'Exchange-side stop-limit order placed after every fill'].map((t) => el('li', { text: t })));
  $('#liveConfirm').value = ''; $('#liveErr').textContent = '';
  $('#liveDlg').showModal();
};
$('#liveGo').onclick = async (e) => {
  e.preventDefault();
  try { await api('/api/mode', { method: 'POST', body: JSON.stringify({ mode: 'live', confirm: $('#liveConfirm').value }) }); $('#liveDlg').close(); toast('LIVE mode on'); }
  catch (err) { $('#liveErr').textContent = err.message; }
};
$('#auto').onchange = async (e) => {
  const on = e.target.checked;
  if (on && (S.status || {}).mode === 'live' && !window.confirm('Auto-trade in LIVE mode places real orders on every signal. Continue?')) { e.target.checked = false; return; }
  try { await api('/api/auto', { method: 'POST', body: JSON.stringify({ on }) }); toast(on ? 'Auto-trade on' : 'Auto-trade off'); } catch (err) { toast(err.message); }
};
const order = (side) => async () => {
  try { const r = await api('/api/order', { method: 'POST', body: JSON.stringify({ sym: S.sym, side, stop_rows: +$('#stopRows').value }) }); toast(r.message); }
  catch (e) { toast(e.message); }
};
$('#buyBtn').onclick = order('LONG'); $('#sellBtn').onclick = order('SHORT');
$('#killBtn').onclick = async () => { const r = await api('/api/kill', { method: 'POST' }); toast(`Kill switch: ${r.closed} position(s) closed, paper mode, entries blocked`); };
$('#stopRows').oninput = () => S.snap && renderTop(S.snap);
document.querySelectorAll('.tabs button').forEach((b) => b.onclick = () => {
  document.querySelectorAll('.tabs button').forEach((x) => x.setAttribute('aria-selected', x === b));
  document.querySelectorAll('.tabpane').forEach((p) => (p.hidden = p.id !== 'tab-' + b.dataset.tab));
  const t = b.dataset.tab;
  if (t === 'pnl') loadPnl(); else if (t === 'backtest') loadBacktest(); else if (t !== 'rules') loadJournal();
});

async function loadJournal() {
  let j; try { j = await api('/api/journal'); } catch { return; }
  const th = (...h) => el('tr', {}, ...h.map((x) => el('th', { text: x })));
  const stats = el('table', {}, el('thead', {}, th('Setup', 'Mode', 'Trades', 'Win rate', 'Avg R', 'Profit factor', 'P&L ₹')),
    el('tbody', {}, ...(j.stats.length ? j.stats.map((s) => el('tr', {}, ...[s.setup.replaceAll('_', ' ').toLowerCase(), s.mode, s.trades, s.win_rate + '%', s.avg_r ?? '—', s.profit_factor ?? '—', sgn(s.pnl)].map((v) => el('td', { text: String(v) }))))
      : [el('tr', {}, el('td', { colspan: 7, class: 'muted', text: 'No closed trades yet. Hit rates build up from paper and live trades.' }))])));
  const trades = el('table', {}, el('thead', {}, th('Day', 'Instrument', 'Setup', 'Side', 'Mode', 'Units', 'Entry', 'Exit', 'Reason', 'P&L ₹')),
    el('tbody', {}, ...j.trades.slice(0, 100).map((t) => el('tr', {}, ...[t.day, t.sym, t.setup.replaceAll('_', ' ').toLowerCase(), t.side, t.mode, t.units, fmt(t.entry), fmt(t.exit_px), (t.exit_reason || '').toLowerCase(), sgn(t.pnl)].map((v) => el('td', { text: String(v) }))))));
  $('#tab-journal').replaceChildren(el('div', { class: 'tw' }, stats), el('h2', { text: 'Closed trades', style: 'margin:12px 0 6px' }), el('div', { class: 'tw' }, trades));
  const evRows = j.events.map((e) => el('tr', {},
    el('td', { class: 'mono', text: e.ts.slice(11, 19) }), el('td', { text: e.kind }), el('td', { text: e.sym || '' }),
    el('td', { style: 'text-align:left;white-space:normal', text: Object.entries(e.payload).map(([k, v]) => `${k}=${v}`).join(' · ') })));
  const evTable = el('table', {}, el('thead', {}, th('Time', 'Event', 'Instrument', 'Details')), el('tbody', {}, ...evRows));
  $('#tab-events').replaceChildren(el('div', { class: 'tw' }, evTable));
}

// ---------- footprint canvas ----------
const cv = $('#fp'), cw = $('#cw'), ctx = cv.getContext('2d');
const AXIS = 76, HEAD = 20, DV = 34, CVD = 64;
function resize() { const r = cw.getBoundingClientRect(), d = devicePixelRatio || 1; cv.width = r.width * d; cv.height = r.height * d; ctx.setTransform(d, 0, 0, d, 0, 0); S.dirty = true; }
new ResizeObserver(resize).observe(cw);

function geom() {
  const W = cw.clientWidth, H = cw.clientHeight;
  return { W, H, plotR: W - AXIS, plotT: HEAD, plotB: H - DV - CVD - 6 };
}
function allBars() { return S.live ? S.bars.filter((b) => b.t !== S.live.t).concat([S.live]) : S.bars; }

function draw() {
  requestAnimationFrame(draw);
  if (!S.dirty) return;
  S.dirty = false;
  const g = geom(), bars = allBars(), snap = S.snap || {};
  const row = snap.row || (bars[0] || {}).row || 1;
  ctx.fillStyle = C.bg; ctx.fillRect(0, 0, g.W, g.H);
  if (!bars.length) { ctx.fillStyle = C.muted; ctx.font = '13px Inter'; ctx.fillText('Waiting for ticks…', 20, 40); return; }
  if (S.follow || S.center == null) S.center = snap.ltp ?? bars[bars.length - 1].c;
  const mid = (g.plotT + g.plotB) / 2;
  const yOf = (p) => mid - (p - S.center) / row * S.rowH;
  const pOfTop = S.center + (mid - g.plotT) / S.rowH * row, pOfBot = S.center - (g.plotB - mid) / S.rowH * row;
  const nVis = Math.max(1, Math.floor(g.plotR / S.colW));
  const end = bars.length - S.scroll, startI = Math.max(0, end - nVis);
  const vis = bars.slice(startI, end);
  const xOf = (i) => g.plotR - (vis.length - i) * S.colW;
  S.layout = { vis, xOf, yOf, row, g };

  ctx.save(); ctx.beginPath(); ctx.rect(0, g.plotT, g.plotR, g.plotB - g.plotT); ctx.clip();
  // grid
  ctx.strokeStyle = C.grid; ctx.lineWidth = 1;
  const step = row * Math.max(1, Math.round(60 / S.rowH));
  for (let p = Math.floor(pOfBot / step) * step; p <= pOfTop; p += step) { const y = Math.round(yOf(p)) + .5; ctx.beginPath(); ctx.moveTo(0, y); ctx.lineTo(g.plotR, y); ctx.stroke(); }
  // signal zones
  const sigs = ((S.status || {}).signals || []).filter((s) => s.sym === S.sym && s.zone && s.zone !== 'null');
  for (const s of sigs) {
    const z = JSON.parse(s.zone); const i = vis.findIndex((b) => b.t === s.bar_t); if (i < 0) continue;
    const x0 = xOf(Math.max(0, i - 2)), x1 = Math.min(g.plotR, xOf(i) + S.colW * 4);
    ctx.fillStyle = C.zone; ctx.fillRect(x0, yOf(z[1]), x1 - x0, yOf(z[0]) - yOf(z[1]));
  }
  // bars
  const showText = S.colW >= 84 && S.rowH >= 13;
  ctx.textAlign = 'center'; ctx.textBaseline = 'middle';
  ctx.font = `${Math.min(12, S.rowH - 5)}px "JetBrains Mono", monospace`;
  vis.forEach((b, i) => {
    const x = xOf(i), w = S.colW - 4;
    const maxCell = Math.max(1, ...b.cells.map((c) => c[1] + c[2]));
    for (const c of b.cells) {
      const [p, bid, ask, imb, rb, ra] = c;
      const y0 = yOf(p + row), y1 = yOf(p);
      if (y1 < g.plotT - S.rowH || y0 > g.plotB + S.rowH) continue;
      const h = Math.max(1, y1 - y0 - 1);
      ctx.fillStyle = imb === 1 ? C.buyImb : imb === -1 ? C.sellImb : C.cell; ctx.fillRect(x + 5, y0, w - 5, h);
      if (!imb) { ctx.fillStyle = 'rgba(154,164,178,.10)'; ctx.fillRect(x + 5, y0, (w - 5) * (bid + ask) / maxCell, h); }
      if (p === b.poc) { ctx.strokeStyle = C.fg; ctx.lineWidth = 1; ctx.strokeRect(x + 5.5, y0 + .5, w - 6, h - 1); }
      if (rb) { ctx.fillStyle = C.zoneT; ctx.beginPath(); ctx.arc(x + 9, y0 + h / 2, 2.2, 0, 7); ctx.fill(); }
      if (ra) { ctx.fillStyle = C.zoneT; ctx.beginPath(); ctx.arc(x + w - 4, y0 + h / 2, 2.2, 0, 7); ctx.fill(); }
      if (showText) { ctx.fillStyle = imb ? '#FFFFFF' : C.fg; ctx.fillText(`${fmtK(bid)} × ${fmtK(ask)}`, x + 5 + (w - 5) / 2, y0 + h / 2 + .5); }
    }
    // candle strip
    const up = b.c >= b.o;
    ctx.fillStyle = '#3A4350'; ctx.fillRect(x + 1, yOf(b.h + row), 1, yOf(b.l) - yOf(b.h + row));
    ctx.fillStyle = up ? C.buy : C.sell;
    const yt = yOf(Math.max(b.o, b.c) + row), yb = yOf(Math.min(b.o, b.c));
    ctx.fillRect(x, yt, 3, Math.max(2, yb - yt));
  });
  // positions
  for (const p of ((S.status || {}).positions || []).filter((p) => p.sym === S.sym && p.entry)) {
    const line = (v, col, label) => { const y = Math.round(yOf(v + row / 2)) + .5; ctx.strokeStyle = col; ctx.setLineDash([5, 4]); ctx.beginPath(); ctx.moveTo(0, y); ctx.lineTo(g.plotR, y); ctx.stroke(); ctx.setLineDash([]);
      ctx.fillStyle = col; ctx.textAlign = 'left'; ctx.font = '11px Inter'; ctx.fillText(label, 6, y - 7); };
    line(p.entry, C.fg, `${p.side} ${p.open_units} @ ${fmt(p.entry)}`); line(p.stop, C.sell, 'Stop'); line(p.t1, C.buyT, 'T1'); line(p.t2, C.buyT, 'T2');
  }
  // ltp
  if (snap.ltp != null) { const y = Math.round(yOf(snap.ltp + row / 2)) + .5; ctx.strokeStyle = 'rgba(230,233,238,.5)'; ctx.beginPath(); ctx.moveTo(0, y); ctx.lineTo(g.plotR, y); ctx.stroke(); }
  ctx.restore();

  // header times + bottom panes
  ctx.textAlign = 'center'; ctx.font = '11px "JetBrains Mono", monospace';
  const cvds = vis.map((b) => b.cvd), cmin = Math.min(...cvds, 0), cmax = Math.max(...cvds, 0), crng = cmax - cmin || 1;
  const cy = (v) => g.H - 6 - (v - cmin) / crng * (CVD - 12);
  vis.forEach((b, i) => {
    const x = xOf(i) + S.colW / 2;
    ctx.fillStyle = b.closed ? C.muted : C.fg; ctx.fillText(hhmm(b.t) + (b.closed ? '' : ' •'), x, HEAD / 2);
    ctx.fillStyle = b.d >= 0 ? C.buyT : C.sellT; ctx.fillText('Δ ' + sgn(b.d), x, g.plotB + 14);
    ctx.fillStyle = C.muted; ctx.fillText('V ' + fmtK(b.v), x, g.plotB + 28);
  });
  ctx.strokeStyle = C.axis; ctx.beginPath(); ctx.moveTo(0, g.plotB + 36.5); ctx.lineTo(g.W, g.plotB + 36.5); ctx.stroke();
  ctx.strokeStyle = C.axis; ctx.setLineDash([3, 3]); ctx.beginPath(); ctx.moveTo(0, cy(0)); ctx.lineTo(g.plotR, cy(0)); ctx.stroke(); ctx.setLineDash([]);
  ctx.strokeStyle = C.buy; ctx.lineWidth = 2; ctx.beginPath();
  vis.forEach((b, i) => { const x = xOf(i) + S.colW / 2; i ? ctx.lineTo(x, cy(b.cvd)) : ctx.moveTo(x, cy(b.cvd)); }); ctx.stroke(); ctx.lineWidth = 1;
  ctx.textAlign = 'left'; ctx.fillStyle = C.muted; ctx.fillText('CVD ' + sgn(vis[vis.length - 1].cvd), g.plotR + 6, g.H - CVD / 2);

  // price axis
  ctx.fillStyle = C.bg; ctx.fillRect(g.plotR, 0, AXIS, g.plotB);
  ctx.strokeStyle = C.axis; ctx.beginPath(); ctx.moveTo(g.plotR + .5, 0); ctx.lineTo(g.plotR + .5, g.plotB); ctx.stroke();
  ctx.fillStyle = C.muted; ctx.textAlign = 'left';
  for (let p = Math.floor(pOfBot / step) * step; p <= pOfTop; p += step) { const y = yOf(p + row / 2); if (y > g.plotT && y < g.plotB) ctx.fillText(fmt(p, row < 1 ? 2 : 0), g.plotR + 6, y); }
  if (snap.ltp != null) { const y = yOf(snap.ltp + row / 2); ctx.fillStyle = C.fg; ctx.fillRect(g.plotR + 1, y - 9, AXIS - 2, 18); ctx.fillStyle = C.bg; ctx.font = '600 11px "JetBrains Mono", monospace'; ctx.fillText(fmt(snap.ltp), g.plotR + 6, y + .5); }
}
requestAnimationFrame(draw);

// pan / zoom / hover
let drag = null;
cw.addEventListener('pointerdown', (e) => { drag = { x: e.clientX, y: e.clientY, scroll: S.scroll, center: S.center }; cw.setPointerCapture(e.pointerId); });
cw.addEventListener('pointermove', (e) => {
  if (drag) {
    const row = (S.snap || {}).row || 1;
    S.scroll = Math.max(0, Math.min(allBars().length - 1, drag.scroll + Math.round((e.clientX - drag.x) / S.colW)));
    const dy = e.clientY - drag.y; if (Math.abs(dy) > 3) { S.follow = false; S.center = drag.center + dy / S.rowH * row; }
    S.dirty = true; return;
  }
  hover(e);
});
cw.addEventListener('pointerup', () => (drag = null));
cw.addEventListener('pointerleave', () => { $('#tip').hidden = true; });
cw.addEventListener('wheel', (e) => { e.preventDefault(); if (e.ctrlKey || e.metaKey) zoom(e.deltaY < 0 ? 1 : -1); else { S.follow = false; S.center = (S.center || 0) - Math.sign(e.deltaY) * ((S.snap || {}).row || 1) * 2; S.dirty = true; } }, { passive: false });
cw.addEventListener('dblclick', () => { S.follow = true; S.scroll = 0; S.dirty = true; });
function zoom(d) { S.rowH = Math.max(8, Math.min(30, S.rowH + d * 2)); S.colW = Math.max(40, Math.min(180, S.colW + d * 12)); S.dirty = true; }
$('#zIn').onclick = () => zoom(1); $('#zOut').onclick = () => zoom(-1); $('#zFit').onclick = () => { S.follow = true; S.scroll = 0; S.dirty = true; };
function hover(e) {
  const L = S.layout, tip = $('#tip'); if (!L) return;
  const r = cw.getBoundingClientRect(), x = e.clientX - r.left, y = e.clientY - r.top;
  const i = L.vis.findIndex((b, k) => x >= L.xOf(k) && x < L.xOf(k) + S.colW);
  if (i < 0 || y < L.g.plotT || y > L.g.plotB) { tip.hidden = true; return; }
  const b = L.vis[i];
  const c = b.cells.find((c) => y >= L.yOf(c[0] + L.row) && y < L.yOf(c[0]));
  tip.replaceChildren(el('div', { class: 'mono', text: `${hhmm(b.t)} · O ${fmt(b.o)} H ${fmt(b.h)} L ${fmt(b.l)} C ${fmt(b.c)}` }),
    el('div', { class: 'mono', text: `Δ ${sgn(b.d)} · Vol ${fmtI(b.v)} · CVD ${sgn(b.cvd)}` }),
    c ? el('div', { class: 'mono', text: `${fmt(c[0])}: sell ${fmtI(c[1])} × buy ${fmtI(c[2])} (Δ ${sgn(c[2] - c[1])})${c[4] || c[5] ? ` · refills bid ${c[4]} ask ${c[5]}` : ''}` }) : null);
  tip.hidden = false;
  tip.style.left = Math.min(x + 14, r.width - tip.offsetWidth - 4) + 'px'; tip.style.top = Math.max(0, y - 60) + 'px';
}

start().catch(() => showLogin());

// ---------- alerts ----------
const seenSig = new Set(); let sigInit = false;
$('#alerts').checked = localStorage.getItem('fp_alerts') === '1';
$('#alerts').onchange = async (e) => {
  localStorage.setItem('fp_alerts', e.target.checked ? '1' : '0');
  if (e.target.checked && 'Notification' in window && Notification.permission === 'default') await Notification.requestPermission();
  if (e.target.checked) beep();
};
function beep() {
  try { const a = new (window.AudioContext || window.webkitAudioContext)(); const o = a.createOscillator(), g = a.createGain();
    o.frequency.value = 880; g.gain.setValueAtTime(.15, a.currentTime); g.gain.exponentialRampToValueAtTime(.001, a.currentTime + .4);
    o.connect(g).connect(a.destination); o.start(); o.stop(a.currentTime + .4); } catch {}
}
function alertNew(pend) {
  const fresh = pend.filter((s) => !seenSig.has(s.id));
  fresh.forEach((s) => seenSig.add(s.id));
  if (!sigInit) { sigInit = true; return; }
  if (!fresh.length || !$('#alerts').checked) return;
  beep();
  for (const s of fresh) {
    const msg = `${s.sym} ${s.side} · ${s.setup.replaceAll('_', ' ').toLowerCase()} · SL ${fmt(s.stop)} T1 ${fmt(s.t1)}`;
    toast('New signal: ' + msg);
    if ('Notification' in window && Notification.permission === 'granted' && document.hidden) new Notification('OrderFlow signal', { body: msg, tag: 'sig' + s.id });
  }
}

// ---------- P&L charts ----------
function periodChart(box, rows, labelKey) {
  const wrap = el('div', { class: 'pchart' }), c = el('canvas', { role: 'img', 'aria-label': 'P&L per period with cumulative line' });
  wrap.append(c); box.append(wrap);
  requestAnimationFrame(() => {
    const W = wrap.clientWidth, H = wrap.clientHeight, d = devicePixelRatio || 1; c.width = W * d; c.height = H * d;
    const g = c.getContext('2d'); g.setTransform(d, 0, 0, d, 0, 0);
    if (!rows.length) { g.fillStyle = C.muted; g.font = '12px Inter'; g.fillText('No closed trades in this view yet.', 10, 24); return; }
    const L = 64, R = 10, T = 10, B = 24, n = rows.length;
    const vals = rows.flatMap((r) => [r.pnl, r.cum, 0]); const lo = Math.min(...vals), hi = Math.max(...vals), rng = hi - lo || 1;
    const y = (v) => T + (hi - v) / rng * (H - T - B), bw = (W - L - R) / n;
    g.font = '11px "JetBrains Mono", monospace'; g.fillStyle = C.muted; g.textAlign = 'right';
    for (let k = 0; k <= 4; k++) { const v = lo + rng * k / 4; g.fillText('₹' + fmtK(Math.abs(Math.round(v))) .replace(/^/, v < 0 ? '−' : ''), L - 6, y(v) + 4);
      g.strokeStyle = C.grid; g.beginPath(); g.moveTo(L, Math.round(y(v)) + .5); g.lineTo(W - R, Math.round(y(v)) + .5); g.stroke(); }
    g.strokeStyle = C.axis; g.beginPath(); g.moveTo(L, Math.round(y(0)) + .5); g.lineTo(W - R, Math.round(y(0)) + .5); g.stroke();
    const barW = Math.max(1, Math.min(48, bw * .7));
    rows.forEach((r, i) => { g.fillStyle = r.pnl >= 0 ? C.buy : C.sell; const x = L + i * bw + (bw - barW) / 2; g.fillRect(x, Math.min(y(r.pnl), y(0)), barW, Math.abs(y(r.pnl) - y(0)) || 1); });
    g.strokeStyle = C.fg; g.lineWidth = 1.5; g.beginPath();
    rows.forEach((r, i) => { const x = L + i * bw + bw / 2; i ? g.lineTo(x, y(r.cum)) : g.moveTo(x, y(r.cum)); }); g.stroke();
    g.fillStyle = C.muted; g.textAlign = 'center'; const every = Math.ceil(n / Math.max(1, Math.floor((W - L) / 70)));
    rows.forEach((r, i) => { if (i % every === 0) g.fillText(String(r[labelKey]).slice(labelKey === 'period' && r.period.length === 10 ? 5 : 0), L + i * bw + bw / 2, H - 6); });
  });
}
function summaryChips(sm) {
  const chip = (k, v, col) => el('div', { class: 'chip' }, el('span', { text: k }), el('b', { class: 'mono', style: col ? `color:${col}` : '', text: v }));
  return el('div', { class: 'chips' }, chip('Total P&L', '₹' + sgn(sm.pnl), sm.pnl >= 0 ? C.buyT : C.sellT), chip('Trades', fmtI(sm.trades)),
    chip('Win rate', sm.win_rate + '%'), chip('Profit factor', sm.profit_factor ?? '—'), chip('Avg win / loss', `₹${fmtI(sm.avg_win)} / ₹${fmtI(sm.avg_loss)}`),
    chip('Max drawdown', '₹' + sgn(sm.max_drawdown), C.sellT));
}
function simpleTable(headers, rows) {
  const head = el('thead', {}, el('tr', {}, ...headers.map((h) => el('th', { text: h }))));
  const body = el('tbody', {}, ...rows.map((r) => el('tr', {}, ...r.map((v) => el('td', { text: String(v) })))));
  return el('div', { class: 'tw' }, el('table', {}, head, body));
}
function periodTable(rows) {
  const th = (...h) => el('tr', {}, ...h.map((x) => el('th', { text: x })));
  return el('div', { class: 'tw' }, el('table', {}, el('thead', {}, th('Period', 'Trades', 'Won', 'Lost', 'Win rate', 'Best ₹', 'Worst ₹', 'P&L ₹', 'Cumulative ₹')),
    el('tbody', {}, ...rows.slice().reverse().map((r) => el('tr', {}, ...[r.period, r.trades, r.wins, r.losses, r.win_rate + '%', sgn(r.best), sgn(r.worst), sgn(r.pnl), sgn(r.cum)]
      .map((v, i) => el('td', { text: String(v), style: i === 7 ? `color:${r.pnl >= 0 ? C.buyT : C.sellT}` : '' })))))));
}
const P = { mode: 'paper', per: 'daily' };
for (const [id, key] of [['#pnlMode', 'mode'], ['#pnlPer', 'per']]) $(id).querySelectorAll('button').forEach((b) => b.onclick = () => {
  P[key] = b.dataset.v; $(id).querySelectorAll('button').forEach((x) => x.classList.toggle('on', x === b)); loadPnl(); });
async function loadPnl() {
  if ($('#tab-pnl').hidden) return;
  let r; try { r = await api('/api/pnl?mode=' + P.mode); } catch { return; }
  const box = $('#pnlBody'); box.replaceChildren(summaryChips(r.summary));
  periodChart(box, r[P.per], 'period'); box.append(periodTable(r[P.per]));
}

// ---------- backtest ----------
let btPoll = null;
async function loadBacktest() {
  const [d, b] = await Promise.all([api('/api/backtest/days'), api('/api/backtest')]);
  const rk = (S.status || {}).risk || {};
  if (!$('#btRisk').value) $('#btRisk').value = rk.risk_per_trade || 2000;
  if (!$('#btLoss').value) $('#btLoss').value = rk.max_daily_loss || 5000;
  $('#btDays').replaceChildren(...(d.days.length ? [el('label', {}, el('input', { type: 'checkbox', id: 'btAll', onchange: (e) => $('#btDays').querySelectorAll('input[data-day]').forEach((x) => (x.checked = e.target.checked)) }), 'All days')]
    .concat(d.days.slice().reverse().map((x) => el('label', {}, el('input', { type: 'checkbox', 'data-day': x.day }), `${x.day} · ${x.mb} MB`)))
    : [el('span', { class: 'muted', text: 'No recorded days yet. Recording starts with the first live session after your Kite login.' })]));
  if (!$('#btSetups').children.length) $('#btSetups').replaceChildren(...d.setups.map((s) => el('label', {}, el('input', { type: 'checkbox', 'data-setup': s, checked: '' }), s.replaceAll('_', ' ').toLowerCase())));
  renderBt(b);
}
function renderBt(b) {
  const st = b.status || {};
  $('#btStatus').textContent = st.state === 'RUNNING' ? `Running… ${st.done}/${st.total} days${st.current ? ' (last ' + st.current + ')' : ''}` :
    st.state === 'ERROR' ? 'Error: ' + st.error : st.state === 'DONE' ? 'Done.' : '';
  $('#btRun').disabled = st.state === 'RUNNING';
  if (st.state === 'RUNNING' && !btPoll) btPoll = setInterval(async () => { const x = await api('/api/backtest'); renderBt(x); if (x.status.state !== 'RUNNING') { clearInterval(btPoll); btPoll = null; } }, 2000);
  const r = b.result, box = $('#btResult');
  if (!r) { box.replaceChildren(); return; }
  const p = r.params, th = (...h) => el('tr', {}, ...h.map((x) => el('th', { text: x })));
  box.replaceChildren(el('span', { class: 'label', text: r.label }),
    el('p', { class: 'muted small', text: `${p.days.length} day(s) ${p.days[0]} → ${p.days[p.days.length - 1]} · ${p.strategy_tf}m signals · risk ₹${fmtI(p.risk.risk_per_trade)}/trade · ${r.signals} signals · ${r.seconds}s${r.cancelled ? ' · CANCELLED (partial)' : ''}` }),
    summaryChips(r.report.summary));
  periodChart(box, r.report.daily, 'period');
  const setupRows = r.setups.map((s) => [s.setup.replaceAll('_', ' ').toLowerCase(), s.trades, s.win_rate + '%', s.avg_r ?? '—', s.profit_factor ?? '—', sgn(s.pnl)]);
  const tradeRows = r.trades.slice().reverse().map((t) => [t.day, t.sym, t.setup.replaceAll('_', ' ').toLowerCase(), t.side, t.units, fmt(t.entry), fmt(t.stop0), fmt(t.exit_px), (t.exit_reason || '').toLowerCase(), sgn(t.pnl)]);
  box.append(el('h2', { text: 'By setup', style: 'margin:8px 0 6px' }), simpleTable(['Setup', 'Trades', 'Win rate', 'Avg R', 'Profit factor', 'P&L ₹'], setupRows));
  box.append(el('h2', { text: 'Daily', style: 'margin:12px 0 6px' }), periodTable(r.report.daily));
  box.append(el('h2', { text: 'Trades', style: 'margin:12px 0 6px' }), simpleTable(['Day', 'Instrument', 'Setup', 'Side', 'Units', 'Entry', 'Stop', 'Exit', 'Reason', 'P&L ₹'], tradeRows));
}
$('#btRun').onclick = async () => {
  const days = [...$('#btDays').querySelectorAll('input[data-day]:checked')].map((x) => x.dataset.day);
  const setups = [...$('#btSetups').querySelectorAll('input[data-setup]:checked')].map((x) => x.dataset.setup);
  if (!days.length) return toast('Pick at least one recorded day');
  if (!setups.length) return toast('Pick at least one setup');
  try {
    await api('/api/backtest', { method: 'POST', body: JSON.stringify({ days, setups, strategy_tf: +$('#btTf').value,
      risk: { risk_per_trade: +$('#btRisk').value, max_daily_loss: +$('#btLoss').value } }) });
    renderBt(await api('/api/backtest'));
  } catch (e) { toast(e.message); }
};
$('#btCancel').onclick = () => api('/api/backtest/cancel', { method: 'POST' });
