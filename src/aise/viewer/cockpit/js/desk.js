// The Analyst tab: the sessions the desk's analyst has run for this run, and a replay of every zoom it made.
// A session is a list of steps (zoom, levels, box, indicator, compare, ML read, plan). Each step moves a chart to the window the analyst
// looked at and draws the lines it put down. History comes from the data source (/api/history), not from the run, so the chart can
// scroll back past the moment the run started; bars from before the run are dimmer. Read-only: nothing here can place or change an order.
import { esc, icon } from './fmt.js';

const $ = id => document.getElementById(id);
const LW = window.LightweightCharts;
const C = { up: '#2ebd85', down: '#f6465d', ink: '#e6ebf2', mute: '#8b98a9', line: '#232c38', blue: '#4c8dff', violet: '#a78bfa', cyan: '#22d3ee', warn: '#f0b90b' };
const DIM = { up: 'rgba(46,189,133,.32)', down: 'rgba(246,70,93,.32)' };
const STEP_MS = 2600;

const D = { sessions: [], triggers: [], desk: { alive: false }, log: false, err: null, loaded: false, run: null, sel: null, detail: null, detailErr: null, step: 0,
  playing: false, bars: new Map(), barsErr: null, loading: false, ver: 0, runStart: null, chart: null, series: null, lines: [], markers: null, timer: null, poll: null };
let ctx = null, nav = 0;

export const ver = () => D.ver;
const bump = () => { D.ver++; ctx && ctx.render(); };

export function init(c) {
  ctx = c;
  document.addEventListener('keydown', onKey, true);                                  // capture: while a session is open the arrows step it, not the run's clock
  D.poll = setInterval(() => { if (wanted()) load().catch(() => {}); }, 4000);
}

const wanted = () => !!ctx && !!ctx.S.runId && (ctx.S.tab === 'analyst' || D.sel != null);

// ---------------------------------------------------------------- data
async function load() {
  const run = ctx.S.runId; if (!run) return;
  let j;
  try { j = await ctx.api('/api/desk?run=' + encodeURIComponent(run)); }
  catch (e) { if (D.err !== String(e.message)) { D.err = String(e.message); D.ver++; ctx.render(); } return; }
  if (run !== ctx.S.runId) return;
  const sig = JSON.stringify([j.sessions.map(s => [s.id, s.status, s.scored]), j.desk && j.desk.alive, j.desk && j.desk.sessions, j.triggers.length]);
  const changed = sig !== D.sig || D.err;
  D.sig = sig; D.err = null; D.sessions = j.sessions; D.triggers = j.triggers; D.desk = j.desk || { alive: false }; D.log = j.log; D.loaded = true;
  if (changed) bump();
}

async function open(id) {
  D.sel = id; D.detail = null; D.detailErr = null; D.step = 0; D.playing = false; clearInterval(D.timer);
  show(); bump();
  try { D.detail = await ctx.api('/api/desk/session?id=' + id); } catch (e) { D.detailErr = String(e.message); }
  if (D.sel !== id) return;
  await goto(0);
}

function close() {
  D.sel = null; D.detail = null; D.playing = false; clearInterval(D.timer);
  if (D.chart) { D.chart.remove(); D.chart = null; D.series = null; D.lines = []; D.markers = null; }
  const o = $('deskview'); if (o) o.hidden = true;
  bump();
}

async function bars(sym, tf) {
  const key = `${D.detail.id}|${sym}|${tf}`;
  if (D.bars.has(key)) return D.bars.get(key);
  D.loading = true; paintFoot();
  try {
    const b = await ctx.api(`/api/history?symbol=${encodeURIComponent(sym)}&tf=${tf}&to=${encodeURIComponent(D.detail.asof)}`);
    D.bars.set(key, b); D.barsErr = null; return b;
  } catch (e) { D.barsErr = String(e.message); return null; }
  finally { D.loading = false; }
}

// ---------------------------------------------------------------- the step viewer
const stepTitle = s => ({ plan_rejected: 'plan rejected', submit_plan: 'plan', ml_signal: 'ML read' }[s.name] || s.name) + (s.view ? ' ' + s.view : '') + (s.back ? ` (back ${s.back})` : '');

function show() {
  let o = $('deskview');
  if (!o) {
    o = document.createElement('div'); o.id = 'deskview';
    o.innerHTML = `<div class="dv-head"></div><div class="dv-main"><div id="dv-chart" data-tip="dv-chart"></div><div id="dv-note"></div></div><div class="dv-foot"></div>`;
    $('chartwrap').appendChild(o);
  }
  o.hidden = false;
  if (!D.chart) {
    D.chart = LW.createChart($('dv-chart'), {
      autoSize: true,
      layout: { background: { type: 'solid', color: 'transparent' }, textColor: C.mute, fontSize: 11, fontFamily: '-apple-system, BlinkMacSystemFont, "SF Pro Text", Inter, system-ui, sans-serif' },
      grid: { vertLines: { color: '#141a22' }, horzLines: { color: '#141a22' } },
      rightPriceScale: { borderColor: C.line },
      timeScale: { borderColor: C.line, timeVisible: true, secondsVisible: false, rightOffset: 3, minBarSpacing: 1.5 },
      crosshair: { mode: LW.CrosshairMode.Normal, vertLine: { color: '#4a5668', labelBackgroundColor: '#2a3442' }, horzLine: { color: '#4a5668', labelBackgroundColor: '#2a3442' } },
    });
    D.series = D.chart.addSeries(LW.CandlestickSeries, { upColor: C.up, downColor: C.down, borderVisible: false, wickUpColor: C.up, wickDownColor: C.down, priceLineVisible: false });
    D.markers = LW.createSeriesMarkers(D.series, []);
    D.cur = null;
  }
  paintHead(); paintFoot();
}

const dayET = secs => new Date(secs * 1000).toISOString().slice(0, 10);           // ET wall-clock seconds: the UTC reading IS the New York wall clock

function dimmed(b, i) {
  const rs = D.runStart; if (rs == null) return false;
  return b.tf === 'daily' ? b.t[i] < dayET(rs) : b.t[i] < rs;
}

function stepTarget(s) {
  // Which chart a step shows. Steps without a window (compare, ML read, the plan) stay on the stock's latest day.
  const d = D.detail;
  if (s.tf && s.t_from != null) return { sym: s.symbol, tf: s.tf, from: s.t_from, to: s.t_to };
  return { sym: d.symbol, tf: '5min', from: null, to: null };
}

async function goto(i) {
  const d = D.detail; if (!d || !d.steps.length) { paintFoot(); paintHead(); return; }
  D.step = Math.max(0, Math.min(d.steps.length - 1, i));
  const s = d.steps[D.step], tg = stepTarget(s), me = ++nav;
  paintHead(); paintFoot();
  const b = await bars(tg.sym, tg.tf);
  if (D.detail !== d || me !== nav) return;                                         // the user moved on while the bars were loading
  if (!b || !b.t.length) { paintFoot(); noteText(D.barsErr ? 'Could not load the history for this step: ' + D.barsErr : 'No bars came back for this step.'); return; }
  noteText('');
  const key = `${tg.sym}|${tg.tf}`;
  if (D.cur !== key) {                                                              // new stock or timeframe: load its candles once
    D.series.setData(b.t.map((t, k) => {
      const up = b.c[k] >= b.o[k], dim = dimmed(b, k);
      return { time: t, open: b.o[k], high: b.h[k], low: b.l[k], close: b.c[k], ...(dim ? { color: DIM[up ? 'up' : 'down'], wickColor: DIM[up ? 'up' : 'down'], borderColor: DIM[up ? 'up' : 'down'] } : {}) };
    }));
    D.chart.applyOptions({ timeScale: { timeVisible: tg.tf === '5min' } });
    D.cur = key;
  }
  D.markers.setMarkers([{ time: b.t[b.t.length - 1], position: 'aboveBar', shape: 'arrowDown', color: C.violet, text: 'analyst looks here' }]);
  for (const l of D.lines) D.series.removePriceLine(l);
  D.lines = s.lines.map(l => D.series.createPriceLine({ price: l.price, color: lineColor(l.label), lineWidth: 1, lineStyle: /entry|target|stop/.test(l.label) ? LW.LineStyle.Solid : LW.LineStyle.Dashed, axisLabelVisible: true, title: l.label }));
  // the window the analyst looked at; anything left of it is history it could have scrolled back to
  let from = tg.from, to = tg.to;
  if (from == null) { const n = Math.min(78, b.t.length); from = b.t[b.t.length - n]; to = b.t[b.t.length - 1]; }
  try { D.chart.timeScale().setVisibleRange({ from, to: tg.tf === 'daily' ? to : to + 300 }); } catch (e) { D.chart.timeScale().fitContent(); }
  const rs = D.runStart;
  const before = rs != null && dimmed(b, 0);
  noteText(before ? 'Dimmer bars are from before this run started. They come from the data source, so the chart can scroll back as far as the analyst did.' : '');
  paintFoot();
}

function lineColor(label) {
  if (label === 'target') return C.up;
  if (label === 'stop') return C.down;
  if (label === 'entry') return C.blue;
  if (/^(min|max)$/.test(label)) return '#c9b07a';
  if (/^fib/.test(label)) return '#8fa3c4';
  if (/box/.test(label)) return C.warn;
  return label.startsWith('bollinger') ? C.cyan : C.violet;
}

function noteText(t) { const n = $('dv-note'); if (n) { n.textContent = t; n.hidden = !t; } }

function etClock(secs, withDate = false) {
  const d = new Date(secs * 1000), p = n => String(n).padStart(2, '0');
  return (withDate ? `${p(d.getUTCMonth() + 1)}-${p(d.getUTCDate())} ` : '') + `${p(d.getUTCHours())}:${p(d.getUTCMinutes())}`;
}

function paintHead() {
  const h = document.querySelector('#deskview .dv-head'); if (!h) return;
  const d = D.detail, row = D.sessions.find(s => s.id === D.sel);
  const who = d || row;
  h.innerHTML = `<span class="lab">Analyst session</span><b>${esc(who ? who.symbol : '')}</b><span class="mute">${who ? esc(etClock(who.asof_ts, true)) + ' ET' : ''}</span>
    <span class="tag ${who && who.kind === 'ml_buy' ? 'held' : ''}">${who && who.kind === 'ml_buy' ? 'ML BUY' : 'ROUTINE LOOK'}</span>
    <span class="spacer"></span><button class="btn small ghost" data-act="dv-close" data-tip="dv-close" aria-label="Close the replay">${icon('x')} Close</button>`;
}

function planBox(d) {
  const p = d.plan || {};
  if (!p.action) return `<div class="dv-plan"><b class="mute">No plan.</b> ${esc(d.note || 'The session ended without one; the ML decision stands.')}</div>`;
  const nums = p.action === 'buy' ? `entry ${p.entry_price ?? 'next open'} · target ${p.target_price} · stop ${p.stop_price} · time limit ${p.time_limit_minutes} min` : '';
  const ck = p.checks && typeof p.checks === 'object' ? Object.keys(p.checks) : [];
  const checks = ck.length ? `<div class="mute">Checks: ${ck.map(k => `${p.checks[k] === true ? '✓' : '✗'} ${esc(k.replace(/_/g, ' '))}`).join(' · ')}</div>` : '';
  const o = d.outcome;
  const res = o ? `<div class="mute dv-res">Scored afterwards (net of cost): ${o.plan && o.plan.net_bp != null ? 'its plan ' + signed(o.plan.net_bp) + ' bp (' + esc(o.plan.exit_reason) + ')' : o.plan ? 'its plan: ' + esc(o.plan.status) : 'no plan trade'}${o.ml && o.ml.net_bp != null ? ' · the ML hold ' + signed(o.ml.net_bp) + ' bp' : ''}. One result is not evidence of skill.</div>`
    : '<div class="mute dv-res">Not scored yet: results are filled in after the trading day is over.</div>';
  return `<div class="dv-plan" data-tip="dv-plan"><span class="tag ${p.action === 'buy' ? 'held' : ''}">${p.action === 'buy' ? 'BUY PLAN' : 'PASS'}</span> <b>${esc(p.confidence || '')}</b> ${p.agrees_with_ml === true ? '· agrees with the ML' : p.agrees_with_ml === false ? '· disagrees with the ML' : ''}
    ${nums ? `<div class="mute">${esc(nums)}</div>` : ''}${checks}<p>${esc(p.reason || '')}</p>${p.wrong_if ? `<p class="mute">Wrong if: ${esc(p.wrong_if)}</p>` : ''}${res}</div>`;
}
const signed = x => (x >= 0 ? '+' : '−') + Math.abs(x).toFixed(1);

function paintFoot() {
  const f = document.querySelector('#deskview .dv-foot'); if (!f) return;
  const d = D.detail;
  if (D.detailErr) { f.innerHTML = `<div class="pad warn">Could not load this session: ${esc(D.detailErr)}</div>`; return; }
  if (!d) { f.innerHTML = '<div class="pad mute">Loading…</div>'; return; }
  if (!d.steps.length) { f.innerHTML = planBox(d); return; }
  const s = d.steps[D.step], last = D.step === d.steps.length - 1;
  const chips = d.steps.map((x, i) => `<button class="dv-chip ${i === D.step ? 'sel' : ''} ${x.error ? 'bad' : ''}" data-act="dv-step" data-i="${i}" title="${esc(x.text)}">${i + 1} ${esc(stepTitle(x))}</button>`).join('');
  const cmp = s.compare ? `<div class="dv-cmp">${s.compare.map(c => `<span><b>${esc(c.symbol)}</b> <span class="${c.change_pct >= 0 ? 'up' : 'down'}">${signed(c.change_pct)}%</span></span>`).join('')}</div>` : '';
  f.innerHTML = `<div class="dv-ctl"><button class="tbtn" data-act="dv-prev" aria-label="Previous step">${icon('back')}</button>
      <button class="tbtn ${D.playing ? 'on' : ''}" data-act="dv-play" data-tip="dv-play" aria-label="${D.playing ? 'Pause' : 'Play'} the replay">${icon(D.playing ? 'pause' : 'play')}</button>
      <button class="tbtn" data-act="dv-next" aria-label="Next step">${icon('fwd')}</button>
      <div class="dv-chips" data-tip="dv-steps">${chips}</div>${D.loading ? '<span class="mute">loading history…</span>' : ''}</div>
    <div class="dv-text ${s.error ? 'warn' : ''}" data-tip="dv-step">${esc(s.text)}${cmp}</div>
    ${last || s.name === 'submit_plan' ? planBox(d) : (d.said && d.said[0] && D.step === 0 ? `<div class="mute dv-said">The analyst said: ${esc(d.said[0].slice(0, 280))}</div>` : '')}`;
}

// ---------------------------------------------------------------- the tab
export function tab(S) {
  const head = deskHead();
  if (D.err) return head + `<div class="pad"><p class="warn">The analyst tab could not load: ${esc(D.err)}.</p><p class="mute">If you started the cockpit before this tab existed, restart it (./scripts/start_cockpit.sh).</p></div>`;
  if (!D.loaded) return head + '<div class="pad mute">Loading…</div>';
  if (!D.sessions.length) {
    return head + `<div class="pad"><p>No analyst sessions for this run yet.</p><p class="mute">The analyst works in a separate process that watches the run: <code>.venv/bin/python scripts/run_desk.py</code>. It reads the run's log and changes no decision and no order.${D.log ? '' : ' (No desk log exists yet.)'}</p></div>`;
  }
  const rows = D.sessions.slice().reverse().map(s => {
    const verdict = s.action === 'buy' ? `<span class="tag held">BUY</span>` : s.action === 'pass' ? '<span class="tag">PASS</span>' : `<span class="tag">${esc(s.status || 'open')}</span>`;
    const res = s.scored ? (s.plan_net_bp != null ? `<span class="${s.plan_net_bp >= 0 ? 'up' : 'down'}">${signed(s.plan_net_bp)} bp</span>` : '<span class="mute">no trade</span>') : '<span class="mute">not scored</span>';
    return `<tr class="click ${s.id === D.sel ? 'cur' : ''}" data-act="dv-open" data-id="${s.id}"><td class="num">${esc(etClock(s.asof_ts, true))}</td><td><b>${esc(s.symbol)}</b></td>
      <td>${s.kind === 'ml_buy' ? '<span class="tag held">ML BUY</span>' : '<span class="mute">routine look</span>'}</td><td>${verdict} <span class="mute">${esc(s.confidence || '')}</span></td>
      <td class="mute">${s.ml_bought ? (s.agrees_with_ml === true ? 'agrees' : s.action === 'pass' ? 'vetoes' : s.agrees_with_ml === false ? 'disagrees' : '') : ''}</td><td class="n">${res}</td>
      <td class="n mute">${s.tool_calls ?? ''}</td><td class="ell mute" title="${esc(s.reason)}">${esc(s.reason)}</td></tr>`;
  }).join('');
  return head + `<table data-tip="dv-rows"><tr><th>As of (ET)</th><th>Stock</th><th>Why it looked</th><th>Verdict</th><th>vs the ML</th><th class="n">Result</th><th class="n">Steps</th><th>Reason</th></tr>${rows}</table>`;
}

function deskHead() {
  const k = D.desk || {}, n = D.sessions.length, buys = D.sessions.filter(s => s.action === 'buy').length, passes = D.sessions.filter(s => s.action === 'pass').length;
  const status = k.alive ? `<span class="up">● desk running</span> <span class="mute">${k.sessions_today_utc ?? 0} of ${k.max_sessions ?? '?'} sessions · $${(k.usd_today_utc ?? 0).toFixed(2)} of $${(k.max_usd ?? 0).toFixed(2)} today</span>`
    : '<span class="mute">○ desk not running</span>';
  const skipped = D.triggers.length ? `<span class="warn" title="${esc(D.triggers.slice(0, 8).map(t => t.symbol + ': ' + t.reason).join('\n'))}">${D.triggers.length} skipped</span>` : '';
  return `<div class="sumline" data-tip="desk-status"><span class="lab">Analyst (shadow: changes nothing)</span>${status}<span>${n} session${n === 1 ? '' : 's'} · ${buys} buy plans · ${passes} passes</span>${skipped}</div>`;
}

// ---------------------------------------------------------------- wiring
export function sync(S) {
  if (D.run !== S.runId) {                                                           // another run: forget the old one's sessions
    const had = D.run != null;
    Object.assign(D, { run: S.runId, sessions: [], triggers: [], loaded: false, sig: null });
    if (had && D.sel != null) close();
    D.bars.clear();
    if (wanted()) load().catch(() => {});
  } else if (S.tab === 'analyst' && !D.loaded && !D.err) load().catch(() => {});
  D.runStart = S.data && S.data.clock && S.data.clock.ts && S.data.clock.ts.length ? S.data.clock.ts[0] : null;
}

export function handle(act, el) {
  switch (act) {
    case 'dv-open': open(+el.dataset.id); return true;
    case 'dv-close': close(); return true;
    case 'dv-step': D.playing = false; clearInterval(D.timer); goto(+el.dataset.i); return true;
    case 'dv-prev': D.playing = false; clearInterval(D.timer); goto(D.step - 1); return true;
    case 'dv-next': D.playing = false; clearInterval(D.timer); goto(D.step + 1); return true;
    case 'dv-play': play(); return true;
    default: return false;
  }
}

function play() {
  const d = D.detail; if (!d || !d.steps.length) return;
  if (D.playing) { D.playing = false; clearInterval(D.timer); paintFoot(); return; }
  if (D.step >= d.steps.length - 1) D.step = -1;
  D.playing = true; paintFoot();
  const advance = () => { if (!D.playing) return; if (D.step >= d.steps.length - 1) { D.playing = false; clearInterval(D.timer); paintFoot(); return; } goto(D.step + 1); };
  advance(); D.timer = setInterval(advance, STEP_MS);
}

function onKey(e) {
  if (D.sel == null || e.target.closest('input,textarea,select') || e.metaKey || e.ctrlKey || e.altKey) return;
  const stop = () => { e.stopImmediatePropagation(); e.preventDefault(); };
  if (e.key === 'Escape') { stop(); close(); }
  else if (e.key === 'ArrowLeft') { stop(); D.playing = false; clearInterval(D.timer); goto(D.step - 1); }
  else if (e.key === 'ArrowRight') { stop(); D.playing = false; clearInterval(D.timer); goto(D.step + 1); }
  else if (e.key === ' ') { stop(); play(); }
}
