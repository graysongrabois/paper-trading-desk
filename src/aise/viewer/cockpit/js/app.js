// Cockpit wiring: state, polling, the viewer clock K, clicks and keys.
// K is a bar index. Everything on screen is drawn from array entries at or before K, so nothing from the future is ever shown.
import { Chart, lineDefs } from './chart.js';
import * as UI from './panels.js';
import * as CT from './controls.js';
import * as PNL from './pnl.js';
import * as LEARN from './learn.js';
import * as DESK from './desk.js';
import * as SCOUT from './scout.js';
import * as OWN from './owner.js';
import { esc, icon } from './fmt.js';

const $ = id => document.getElementById(id);
const S = { runs: [], rules: null, runId: null, data: null, etag: null, status: null, statusAt: 0, K: 0, sym: null, pin: null, hover: null,
  playing: false, speed: 8, tab: 'positions', dock: true, showHolds: false, decisions: new Map(), feedOk: true, fails: 0, pending: null,
  view: { ov: {}, shadeYes: true, shadeHeld: true, markers: true, posLines: true }, pop: null,
  focus: null, zoom: false, playUntil: null, learn: false };                       // focus = index of the trade being replayed
let chart = null, chartSig = '', chainTimer = null, acc = 0;

async function api(path) { const r = await fetch(path); if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || r.status); return r.json(); }
function toast(text, kind = '') { const t = document.createElement('div'); t.className = 'toast ' + kind; t.textContent = text; $('toasts').appendChild(t); setTimeout(() => t.remove(), kind === 'bad' || kind === 'warn' ? 9000 : 5000); }

// ---------------------------------------------------------------- data
async function loadRuns() {
  const j = await api('/api/runs');
  S.runs = j.runs;
  if (!S.runId && (j.default || j.runs.length)) selectRun(j.default || j.runs[0].run_id);
  else render();
}

function selectRun(id) {
  if (id === S.runId) return;
  Object.assign(S, { runId: id, data: null, etag: null, pin: null, hover: null, playing: false, focus: null, playUntil: null, decisions: new Map(), status: S.status ? { ...S.status, live: null, audit: null } : null });
  if (chart) chart.destroy();
  chartSig = '';
  render(); pollData(); pollStatus();
}

function initView(d) {
  let saved = null;
  try { saved = JSON.parse(localStorage.getItem('cockpit.view.' + d.rule.family) || 'null'); } catch (e) { /* ignore */ }
  const ov = {};
  for (const l of d.rule.lines) ov[l.key] = true;
  S.view = { ov: { ...ov, ...((saved && saved.ov) || {}) }, shadeYes: saved ? saved.shadeYes !== false : true, shadeHeld: saved ? saved.shadeHeld !== false : true,
    markers: saved ? saved.markers !== false : true, posLines: saved ? saved.posLines !== false : true };
}
function saveView() { if (S.data) localStorage.setItem('cockpit.view.' + S.data.rule.family, JSON.stringify(S.view)); }

async function pollData() {
  const id = S.runId; if (!id) return;
  const r = await fetch('/api/cockpit?run=' + encodeURIComponent(id), { headers: S.etag ? { 'If-None-Match': S.etag } : {} });
  if (id !== S.runId || r.status === 304) return;
  if (!r.ok) throw new Error('data ' + r.status);
  const d = await r.json(), first = !S.data, oldN = S.data ? S.data.n_bars : 0;
  S.etag = r.headers.get('ETag'); S.data = d;
  if (!S.sym || !d.symbols[S.sym]) S.sym = d.order.find(s => d.symbols[s]) || null;
  if (first) { S.K = Math.max(0, d.n_bars - 1); initView(d); }
  else if (S.K >= oldN - 1 && !S.playing) S.K = Math.max(0, d.n_bars - 1);       // at the latest bar: keep following
  S.K = Math.min(S.K, Math.max(0, d.n_bars - 1));
  render();
}

async function pollStatus() {
  const id = S.runId;
  const st = await api('/api/status' + (id ? '?run=' + encodeURIComponent(id) : ''));
  if (id !== S.runId) return;
  S.status = st; S.statusAt = performance.now();
  CT.checkPending(S);
  UI.top(S); UI.alerts(S); UI.timeline(S); UI.foot(S); UI.overlayState(S);
  if (S.tab === 'scout') SCOUT.sync(S);
  if (S.tab === 'report' || S.tab === 'positions') UI.dock(S);
}

async function tick() {
  try { await Promise.all([pollStatus(), pollData()]); S.fails = 0; if (!S.feedOk) { S.feedOk = true; render(); } }
  catch (e) { if (++S.fails >= 3 && S.feedOk) { S.feedOk = false; render(); } }
}

function watchForNewRun(prefix) {
  const known = new Set(S.runs.map(r => r.run_id)); let tries = 0;
  const t = setInterval(async () => {
    try { const j = await api('/api/runs'); S.runs = j.runs; const fresh = j.runs.find(r => r.run_id.startsWith(prefix) && !known.has(r.run_id)); if (fresh) { clearInterval(t); selectRun(fresh.run_id); } } catch (e) { /* keep trying */ }
    if (++tries > 60) clearInterval(t);
  }, 1500);
}

// ---------------------------------------------------------------- chart sync and render
function syncChart() {
  const d = S.data;
  if (!d || !d.n_bars || !S.sym || !d.symbols[S.sym]) { if (chart.chart) chart.destroy(); chartSig = ''; return; }
  const A = d.symbols[S.sym];
  const sig = [S.runId, S.sym, d.has_ohlc, Object.keys(A.ov).join(','), Object.keys(A.pane).join(',')].join('|');
  if (sig !== chartSig) { chart.load(d, S.sym, S.view); chartSig = sig; }
  else { chart.data = d; chart.A = A; chart.ts = d.clock.ts; chart.tsToK = new Map(d.clock.ts.map((t, i) => [t, i])); }
  const t = S.focus != null ? d.trades[S.focus] : null;
  chart.setFocus(t);
  chart.setK(S.K, S.view);
  if (t && S.zoom) { const a = t.entry_k ?? t.exit_k, pad = Math.max(6, Math.round((t.exit_k - a) * 0.6)); chart.zoomTo(a - pad, t.exit_k + pad); }
  S.zoom = false;
}

function render() {
  if (S.pin != null && S.pin > S.K) S.pin = null;
  if (S.focus != null && !(S.data && S.data.trades[S.focus] && S.data.trades[S.focus].symbol === S.sym)) S.focus = null;
  S.learn = LEARN.isOn();
  syncChart();
  DESK.sync(S);
  SCOUT.sync(S);
  UI.top(S); UI.alerts(S); UI.rail(S); UI.chartHead(S); UI.overlayState(S); UI.tradeFlag(S); UI.why(S); UI.timeline(S); UI.dock(S); UI.foot(S);
  PNL.sync(S);
  requestAnimationFrame(() => { UI.legend(S, chart); LEARN.afterRender(); });
  if (S.pop) drawPop();
  wantChain();
}

function wantChain() {
  const d = S.data; if (!d || !d.n_bars || !S.sym || !d.symbols[S.sym]) return;
  const A = d.symbols[S.sym], k = UI.lastBar(A, Math.min(S.pin ?? S.K, S.K)), id = k >= 0 ? A.id[k] : null;
  if (!id || S.decisions.has(id) || (S.playing && S.pin == null)) return;
  clearTimeout(chainTimer);
  chainTimer = setTimeout(async () => {
    const run = S.runId;
    try { const c = await api(`/api/decision?run=${encodeURIComponent(run)}&id=${encodeURIComponent(id)}`); if (run === S.runId) { S.decisions.set(id, c); UI.why(S); } } catch (e) { /* shown as loading */ }
  }, 140);
}

function setK(k) {
  const n = S.data ? S.data.n_bars : 0; if (!n) return;
  k = Math.max(0, Math.min(n - 1, k));
  if (k === S.K) return;
  S.K = k; render();
}
// Trade replay: put one finished trade in focus (box on the chart, banner, Why pinned to the entry).
function focusTrade(i, zoom = true) {
  const d = S.data, t = d && d.trades[i]; if (!t) return;
  Object.assign(S, { playing: false, playUntil: null, focus: i, sym: t.symbol, K: Math.max(S.K, t.exit_k), pin: t.entry_k ?? t.exit_k, zoom });
  render();
}
function setSym(s) { if (s && s !== S.sym && S.data && S.data.symbols[s]) { S.sym = s; S.hover = null; render(); } }
function jumpTrade(dir) {
  const d = S.data; if (!d) return;
  const ks = [...new Set(d.markers.filter(m => m.kind === 'buy' || m.kind === 'sell').map(m => m.k))].sort((a, b) => a - b);
  const k = dir > 0 ? ks.find(x => x > S.K) : [...ks].reverse().find(x => x < S.K);
  if (k == null) { toast(dir > 0 ? 'No later trade in this run.' : 'No earlier trade in this run.'); return; }
  const m = d.markers.find(x => x.k === k && (x.kind === 'buy' || x.kind === 'sell'));
  S.playing = false; if (m && m.symbol) S.sym = m.symbol; S.K = k; S.pin = k; render();
}

// ---------------------------------------------------------------- popovers
function openPop(type, anchor) { if (S.pop && S.pop.type === type) return closePop(); S.pop = { type, anchor }; drawPop(); }
function closePop() { S.pop = null; $('pop').hidden = true; }
function drawPop() {
  const p = $('pop'), d = S.data, t = S.pop.type; let h = '';
  if (t === 'runs') {
    h = S.runs.map(r => `<button class="popitem ${r.run_id === S.runId ? 'sel' : ''}" data-act="pick-run" data-id="${esc(r.run_id)}"><b>${esc(r.friendly)}${r.live ? ' · live' : ''}</b>
      <span class="${r.audit === 'PASS' ? 'up' : r.audit === 'FAIL' ? 'down' : 'warn'}">${r.audit ? 'audit ' + esc(r.audit) : ''}</span>
      <small>${esc(r.rule || 'no rule recorded')}${r.trades != null ? ' · ' + r.trades + ' trade' + (r.trades === 1 ? '' : 's') : ''}</small><small>${r.net_usd != null ? (r.net_usd < 0 ? '−' : '+') + '$' + Math.abs(r.net_usd).toFixed(2) : ''}</small></button>`).join('')
      + `<button class="popitem" data-act="setup"><b>${icon('plus')} Set up a new session or rehearsal</b></button>`;
  } else if (t === 'brain' && d) {
    const r = (S.rules || []).find(x => x.id === d.rule.id);
    h = `<div class="poppad"><span class="lab">What decides the buys in this run</span><p style="margin-top:6px"><b>${esc(d.rule.name)}</b> <span class="mute">· ${esc(d.rule.id)}</span></p><p>${esc(d.rule.text)}</p>
      ${r && r.tested ? `<p class="warn">How it tested on history: ${r.tested.net_bp_day >= 0 ? '+' : '−'}${Math.abs(r.tested.net_bp_day).toFixed(2)} bp a day after costs. It ${r.tested.passed ? 'passed' : 'did not pass'} the tests, so treat this run as a check of the machinery, not a way to make money.</p>` : ''}
      <p class="mute" style="margin:0">One share per stock (${d.dry ? 'pretend' : 'paper'}). The brain is chosen when a session is launched and cannot change mid-run.</p></div>`;
  } else if (t === 'ovmenu' && d) {
    const defs = lineDefs(d, S.sym), grp = (g, title) => { const l = defs.filter(x => x.group === g); return l.length ? `<div class="pophead lab">${title}</div>` + l.map(x => `<button class="chk ${S.view.ov[x.key] ? 'on' : ''}" data-act="ov" data-key="${x.key}"><span class="box">${S.view.ov[x.key] ? '✓' : ''}</span><i style="background:${x.color}"></i>${esc(x.label)}</button>`).join('') : ''; };
    const flag = (k, label) => `<button class="chk ${S.view[k] ? 'on' : ''}" data-act="flag" data-key="${k}"><span class="box">${S.view[k] ? '✓' : ''}</span>${label}</button>`;
    h = grp('brain', "The brain's own lines") + grp('context', 'What the model reads (inputs, not the decision)')
      + '<div class="pophead lab">Shading and marks</div>' + flag('shadeYes', `Shade bars where: ${esc(d.rule.shade)}`) + flag('shadeHeld', 'Shade bars where the stock was held') + flag('markers', 'Buy, sell and blocked marks') + flag('posLines', 'Entry and break-even lines')
      + grp('other', 'Other values logged with every decision');
  }
  p.innerHTML = h; p.hidden = false;
  const a = S.pop.anchor.getBoundingClientRect(), w = p.offsetWidth;
  p.style.top = (a.bottom + 6) + 'px'; p.style.left = Math.max(8, Math.min(a.left, window.innerWidth - w - 8)) + 'px';
}

// ---------------------------------------------------------------- clicks
function act(name, el) {
  const d = S.data;
  switch (name) {
    case 'runs': return openPop('runs', el);
    case 'brain': return openPop('brain', el);
    case 'ovmenu': return openPop('ovmenu', el);
    case 'pick-run': closePop(); return selectRun(el.dataset.id);
    case 'sym': return setSym(el.dataset.s);
    case 'tab': S.tab = el.dataset.t; S.dock = true; return render();
    case 'focus-close': S.focus = null; S.playUntil = null; return render();
    case 'focus-pin': S.playing = false; S.playUntil = null; S.pin = Math.min(+el.dataset.k, S.K); return render();
    case 'focus-step': return focusTrade(S.focus + (+el.dataset.d));
    case 'focus-play': { const t = d.trades[S.focus]; if (!t) return; S.pin = null; S.K = Math.max(0, (t.entry_k ?? t.exit_k) - 3); S.playUntil = Math.min(d.n_bars - 1, t.exit_k + 1); S.playing = true; S.zoom = true; return render(); }
    case 'tour': if (CT.sheetOpen()) CT.closeSheet(); return LEARN.handle(name, el);
    case 'dock': S.dock = !S.dock; return render();
    case 'holds': S.showHolds = !S.showHolds; return render();
    case 'unpin': S.pin = null; return render();
    case 'latest': S.playing = false; S.playUntil = null; S.pin = null; return setK(1e9);
    case 'start': S.playing = false; return setK(0);
    case 'step': S.playing = false; return setK(S.K + (+el.dataset.d));
    case 'play': if (d && S.K >= d.n_bars - 1) S.K = 0; S.playing = !S.playing; S.playUntil = null; S.pin = null; return render();
    case 'replay': S.pin = null; S.focus = null; S.playUntil = null; S.K = 0; S.playing = true; return render();
    case 'nexttrade': return jumpTrade(1);
    case 'fit': return chart.fit();
    case 'ov': S.view.ov[el.dataset.key] = !S.view.ov[el.dataset.key]; chart.setVisible(el.dataset.key, S.view.ov[el.dataset.key]); saveView(); return render();
    case 'flag': S.view[el.dataset.key] = !S.view[el.dataset.key]; saveView(); return render();
    case 'trade': return focusTrade(+el.dataset.i);
    case 'ev': { const k = +el.dataset.k; S.playing = false; if (el.dataset.s && d.symbols[el.dataset.s]) S.sym = el.dataset.s; S.pin = Math.min(k, S.K); return render(); }
    default: if (DESK.handle(name, el) || OWN.handle(name, el) || SCOUT.handle(name, el) || LEARN.handle(name, el)) return; if (name === 'setup' || name === 'help' || name === 'stocks') closePop(); return CT.handle(name, el);
  }
}

document.addEventListener('click', e => {
  const el = e.target.closest('[data-act]');
  if (S.pop && !e.target.closest('#pop') && !(el && ['runs', 'brain', 'ovmenu'].includes(el.dataset.act))) closePop();
  LEARN.clickedOutside(e.target);
  if (el && !el.disabled) act(el.dataset.act, el);
});
document.addEventListener('input', e => { if (e.target.id === 'scrub') { S.playing = false; setK(+e.target.value); } });
document.addEventListener('change', e => { if (e.target.id === 'speed') S.speed = +e.target.value; });
document.addEventListener('keydown', e => {
  if (e.key === 'Escape') {
    if (LEARN.tipOpen()) return LEARN.handle('tip-close'); if (CT.sheetOpen()) return CT.closeSheet(); if (S.pop) return closePop();
    if (S.tab === 'scout') { S.tab = 'positions'; return render(); }
    if (S.focus != null) { S.focus = null; S.playUntil = null; S.pin = null; return render(); }
    if (S.pin != null) { S.pin = null; render(); } return;
  }
  if (e.target.closest('input,textarea,select') || CT.sheetOpen() || e.metaKey || e.ctrlKey || e.altKey) return;
  const d = S.data, syms = d ? d.order.filter(s => d.symbols[s]) : [], i = syms.indexOf(S.sym);
  const k = e.key;
  if (k === 'ArrowLeft') { S.playing = false; setK(S.K - 1); } else if (k === 'ArrowRight') { S.playing = false; setK(S.K + 1); }
  else if (k === 'ArrowUp') setSym(syms[Math.max(0, i - 1)]); else if (k === 'ArrowDown') setSym(syms[Math.min(syms.length - 1, i + 1)]);
  else if (k === ' ') act('play'); else if (k === 't' || k === 'T') jumpTrade(e.shiftKey ? -1 : 1); else if (k === 'l' || k === 'L') act('latest');
  else if (k >= '1' && k <= '8') { S.tab = ['positions', 'pnl', 'trades', 'activity', 'safety', 'report', 'analyst', 'scout'][+k - 1]; S.dock = true; render(); }
  else if (k === '?') CT.handle('help'); else return;
  e.preventDefault();
});
window.addEventListener('resize', () => requestAnimationFrame(() => UI.legend(S, chart)));

// ---------------------------------------------------------------- start
chart = new Chart($('chart'), {
  onHover: k => { const h = k != null && k <= S.K ? k : null; if (h !== S.hover) { S.hover = h; UI.chartHead(S); UI.legend(S, chart); } },
  onClick: k => {
    if (k > S.K) return;
    const ti = S.data.trades.findIndex(t => t.symbol === S.sym && t.exit_k <= S.K && (t.exit_k === k || t.entry_k === k));   // a click on a trade's arrow puts that trade in focus
    if (ti >= 0) S.focus = ti;
    S.pin = k; S.playing = false; S.playUntil = null; render();
  },
});
PNL.init({ onClick: k => { if (k > S.K) return; const ti = S.data.trades.findIndex(t => t.exit_k === k); if (ti >= 0) return focusTrade(ti); S.pin = k; S.playing = false; render(); } });
LEARN.init({ render: () => render() });
DESK.init({ S, api, toast, render: () => render() });
SCOUT.init({ S, api, toast, render: () => render() });
OWN.init({ S, toast, render: () => render() });
try { if (!localStorage.getItem('cockpit.learn.seen')) { localStorage.setItem('cockpit.learn.seen', '1'); setTimeout(() => toast('New here? Press the ? at the top right. It explains every button, and there is a two-minute tour.'), 1500); } } catch (e) { /* no storage */ }
CT.initControls({ S, api, toast, refresh: () => tick(), selectRun, watchForNewRun, render });
CT.bindHold(); CT.bindSheetInputs();
setInterval(() => {                                     // replay: advance the viewer clock, never the engine
  if (!S.playing || !S.data) return;
  acc += (S.playUntil != null ? 3 : S.speed) * 0.05;                       // one trade is played slowly, about three bars a second
  if (acc < 1) return;
  const step = Math.floor(acc); acc -= step;
  const n = S.data.n_bars, end = S.playUntil != null ? Math.min(S.playUntil, n - 1) : n - 1;
  if (S.K + step >= end) {
    S.playing = false; S.K = end;
    const t = S.playUntil != null && S.focus != null ? S.data.trades[S.focus] : null;
    if (t) S.pin = Math.min(t.exit_k, end);                                 // finish on the reason it sold
    S.playUntil = null; render();
  } else setK(S.K + step);
}, 50);
setInterval(tick, 2000);
setInterval(() => loadRuns().catch(() => {}), 15000);
setInterval(() => UI.tickCount(S), 1000);
render();
api('/api/rules').then(j => { S.rules = j.rules; render(); }).catch(() => {});
loadRuns().catch(() => { S.feedOk = false; render(); });
pollStatus().catch(() => {});
