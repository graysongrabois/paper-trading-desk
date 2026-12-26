// Stock: candles (lightweight-charts), the analyst's zoom replay on a scrubber, its levels and fib lines, buy/sell notes,
// the ML probability ribbon, and the forecast-fan panel ("no model yet" with its three counters in place). Read-only.
import { $, api, esc, bp, usd, cls, chrome, initPanels, lw, CHART_OPTS, planBlock, etClock } from './ds.js';

chrome('stock');
initPanels();

const C = { up: '#2ebd85', down: '#f6465d', ink: '#e6ebf2', blue: '#4c8dff', violet: '#a78bfa', cyan: '#22d3ee', warn: '#f0b90b', fib: '#8fa3c4', level: '#c9b07a' };
const q = new URLSearchParams(location.search);
const S = { run: q.get('run'), sym: q.get('symbol'), sid: q.get('session') ? +q.get('session') : null, data: null, detail: null, step: 0, playing: false, timer: null,
  hist: new Map(), key: null, lines: [], showAfter: false, LW: null, chart: null, candles: null, markers: null, rib: null, ribP: null, ribT: null, nav: 0 };

const lineColor = l => l === 'target' ? C.up : l === 'stop' ? C.down : l === 'entry' ? C.blue : /^(min|max|window)/.test(l) ? C.level : /^fib/.test(l) ? C.fib : /box/.test(l) ? C.warn : l.startsWith('bollinger') ? C.cyan : C.violet;

async function init() {
  S.LW = await lw();
  const runs = (await api('/api/runs')).runs.filter(r => r.kind !== 'replay');
  if (!S.run) S.run = runs.length ? runs[0].run_id : null;
  $('runsel').innerHTML = runs.map(r => `<option value="${esc(r.run_id)}" ${r.run_id === S.run ? 'selected' : ''}>${esc(r.friendly)}</option>`).join('');
  $('runsel').onchange = e => { S.run = e.target.value; S.sym = null; S.sid = null; loadStock(); };
  $('symsel').onchange = e => { S.sym = e.target.value; S.sid = null; loadStock(); };
  $('after').onchange = e => { S.showAfter = e.target.checked; draw(); };
  document.addEventListener('keydown', e => { if (e.target.closest('input[type=text],select')) return; if (e.key === 'ArrowLeft') go(S.step - 1); else if (e.key === 'ArrowRight') go(S.step + 1); });
  if (!S.run) { $('replay').innerHTML = '<div class="empty">No runs yet.</div>'; return; }
  await loadStock();
}

async function loadStock() {
  clearInterval(S.timer); S.playing = false; S.detail = null; S.step = 0; S.key = null;
  let d;
  try {
    d = await api('/api/stock?run=' + encodeURIComponent(S.run) + '&symbol=' + encodeURIComponent(S.sym || ''));
    S.sym = d.symbol;
  } catch (e) { $('stockhead').textContent = 'Could not load this run: ' + e.message; return; }
  S.data = d;
  $('symsel').innerHTML = d.symbols.map(s => `<option ${s === S.sym ? 'selected' : ''}>${esc(s)}</option>`).join('');
  $('stockhead').textContent = d.friendly || '';
  history.replaceState(null, '', `/stock?run=${encodeURIComponent(S.run)}&symbol=${encodeURIComponent(S.sym)}${S.sid ? '&session=' + S.sid : ''}`);
  buildCharts(); renderFan(d.fan); renderNotes(d);
  if (S.sid == null && d.sessions.length) S.sid = d.sessions[d.sessions.length - 1].id;
  await openSession(S.sid);
}

function buildCharts() {
  const LW = S.LW, el = $('chart'), rel = $('ribbon');
  for (const x of [S.chart, S.rib]) if (x) x.remove();
  el.innerHTML = ''; rel.innerHTML = '';
  S.chart = LW.createChart(el, { ...CHART_OPTS(LW), timeScale: { ...CHART_OPTS(LW).timeScale, timeVisible: true, secondsVisible: false } });
  S.candles = S.chart.addSeries(LW.CandlestickSeries, { upColor: C.up, downColor: C.down, borderVisible: false, wickUpColor: C.up, wickDownColor: C.down, priceLineVisible: false });
  S.markers = LW.createSeriesMarkers(S.candles, []);
  S.rib = LW.createChart(rel, { ...CHART_OPTS(LW), timeScale: { ...CHART_OPTS(LW).timeScale, timeVisible: true, secondsVisible: false } });
  S.ribP = S.rib.addSeries(LW.LineSeries, { color: C.violet, lineWidth: 2, priceFormat: { type: 'custom', formatter: v => v.toFixed(0) + '%' }, priceLineVisible: false });
  S.ribT = S.rib.addSeries(LW.LineSeries, { color: C.cyan, lineWidth: 1, lineStyle: LW.LineStyle.Dashed, priceLineVisible: false, lastValueVisible: false });
  S.chart.timeScale().subscribeVisibleTimeRangeChange(r => { if (r) { try { S.rib.timeScale().setVisibleRange(r); } catch (e) { /* range not ready */ } } });
  const rb = S.data.ribbon;
  $('ribnote').textContent = rb && rb.p ? 'solid: the ML\'s chance · dashed: the chance it needs' : 'this run has no ML ribbon';
}

// ---------------------------------------------------------------- bars for a step
async function barsFor(tf, asofIso) {
  const key = `${S.sym}|${tf}|${asofIso}`;
  if (S.hist.has(key)) return S.hist.get(key);
  let b = null;
  try { b = await api(`/api/history?symbol=${encodeURIComponent(S.sym)}&tf=${tf}&to=${encodeURIComponent(asofIso)}`); S.histErr = null; }
  catch (e) { S.histErr = e.message; }
  S.hist.set(key, b);
  return b;
}

function runBars() { const d = S.data; return { tf: '5min', t: d.t, o: d.o, h: d.h, l: d.l, c: d.c }; }

async function openSession(id) {
  S.sid = id; S.detail = null; S.step = 0; clearInterval(S.timer); S.playing = false;
  if (id == null) { renderReplay(); await draw(); return; }
  try { S.detail = await api('/api/desk/session?id=' + id); } catch (e) { S.detailErr = e.message; }
  renderReplay(); await go(0);
}

async function go(i) {
  const d = S.detail; if (!d || !d.steps.length) { await draw(); return; }
  S.step = Math.max(0, Math.min(d.steps.length - 1, i));
  renderReplay(); await draw();
}

// ---------------------------------------------------------------- drawing
async function draw() {
  const me = ++S.nav, d = S.data, det = S.detail, step = det && det.steps[S.step];
  const tf = step && step.tf ? step.tf : '5min';
  let b = null, src = 'run';
  if (det && !S.showAfter) {
    b = await barsFor(tf, det.asof);                                                  // what the analyst could see: history up to its moment
    if (b) src = 'history';
  }
  if (me !== S.nav) return;
  if (!b) {
    b = runBars(); src = 'run';
    if (det && !S.showAfter) b = cut(b, det.asof_ts);                                  // the run's own bars, cut at the analyst's moment
  }
  const note = [];
  if (tf !== '5min' && src === 'run') note.push('The daily history could not be loaded' + (S.histErr ? ' (' + S.histErr + ')' : '') + ', so the 5-minute chart is shown instead.');
  else if (det && !S.showAfter && src === 'run' && S.histErr) note.push('History from the data source is unavailable (' + S.histErr + '); showing the run\'s own bars.');
  if (det && !S.showAfter) note.push('Nothing after the analyst\'s moment (' + etClock(det.asof_ts) + ' ET) is drawn.');
  if (S.showAfter) note.push('Showing the whole day, including what happened after the analyst looked.');
  $('chartnote').textContent = note.join(' ');
  const key = `${tf}|${src}|${b.t.length}|${b.t[b.t.length - 1]}`;
  if (S.key !== key) {
    S.candles.setData(b.t.map((t, k) => ({ time: t, open: b.o[k], high: b.h[k], low: b.l[k], close: b.c[k] })));
    S.chart.applyOptions({ timeScale: { timeVisible: tf === '5min' } });
    S.key = key;
  }
  for (const l of S.lines) S.candles.removePriceLine(l);
  S.lines = (step ? step.lines : []).map(l => S.candles.createPriceLine({ price: l.price, color: lineColor(l.label), axisLabelVisible: true, title: l.label,
    lineWidth: 1, lineStyle: /entry|target|stop/.test(l.label) ? S.LW.LineStyle.Solid : S.LW.LineStyle.Dashed }));
  // markers: the run's buys and sells (5-minute view only), never past the cut
  const have = new Set(b.t), cutTs = det && !S.showAfter ? det.asof_ts : Infinity, mk = [];
  if (tf === '5min') for (const t of d.trades) {
    if (t.entry_ts != null && have.has(t.entry_ts) && t.entry_ts < cutTs) mk.push({ time: t.entry_ts, position: 'belowBar', shape: 'arrowUp', color: C.up, text: 'BUY' });
    if (t.exit_ts != null && have.has(t.exit_ts) && t.exit_ts < cutTs) mk.push({ time: t.exit_ts, position: 'aboveBar', shape: 'arrowDown', color: C.down, text: 'SELL ' + usd(t.net_usd) });
  }
  if (det && tf === '5min' && have.has(b.t[b.t.length - 1])) mk.push({ time: b.t[b.t.length - 1], position: 'aboveBar', shape: 'circle', color: C.violet, text: 'analyst here' });
  S.markers.setMarkers(mk.sort((x, y) => x.time - y.time));
  // ribbon: only where the run has it, only up to the cut
  const rb = d.ribbon, rp = [], rt = [];
  if (rb && rb.p && tf === '5min') d.t.forEach((t, k) => { if (t < cutTs && rb.p[k] != null) { rp.push({ time: t, value: rb.p[k] }); if (rb.thr && rb.thr[k] != null) rt.push({ time: t, value: rb.thr[k] }); } });
  S.ribP.setData(rp); S.ribT.setData(rt);
  // the window the analyst looked at
  let from = step && step.t_from, to = step && step.t_to;
  if (from == null) { const n = Math.min(78, b.t.length); from = b.t[b.t.length - n]; to = b.t[b.t.length - 1]; }
  try { S.chart.timeScale().setVisibleRange({ from, to: tf === 'daily' ? to : to + 300 }); } catch (e) { S.chart.timeScale().fitContent(); }
}

function cut(b, ts) {
  let n = b.t.length; while (n > 0 && b.t[n - 1] + 300 > ts) n--;
  return { tf: b.tf, t: b.t.slice(0, n), o: b.o.slice(0, n), h: b.h.slice(0, n), l: b.l.slice(0, n), c: b.c.slice(0, n) };
}

// ---------------------------------------------------------------- side panels
function renderReplay() {
  const el = $('replay'), d = S.data;
  if (!d.sessions.length) { el.innerHTML = '<div class="empty">The analyst has not looked at this stock in this run.</div>'; return; }
  const opts = d.sessions.map(s => `<option value="${s.id}" ${s.id === S.sid ? 'selected' : ''}>${etClock(s.asof_ts, false)} · ${s.ml_bought ? 'ML BUY' : 'routine'} · ${s.action ? s.action.toUpperCase() : s.status || 'open'}</option>`).join('');
  const det = S.detail, steps = det ? det.steps : [], st = steps[S.step];
  const scrub = steps.length ? `<input id="scrub" type="range" min="0" max="${steps.length - 1}" value="${S.step}" aria-label="Step through the analyst's session">
      <div class="row" style="justify-content:space-between"><button id="pv" class="btn" type="button">◀</button><span class="mono mute">step ${S.step + 1} of ${steps.length}</span>
      <button id="pl" class="btn" type="button">${S.playing ? 'Pause' : 'Play'}</button><button id="nx" class="btn" type="button">▶</button></div>
      <p><span class="tag ai">${esc(st.name)}${st.view ? ' ' + esc(st.view) : ''}</span> ${esc(st.text)}</p>` : (det ? '<p class="mute">This session made no tool calls.</p>' : '<p class="mute">Loading…</p>');
  el.innerHTML = `<div class="row"><select id="sessel">${opts}</select></div>${scrub}${det ? planBlock(det.plan) : ''}
    ${det && det.said && det.said[0] ? `<div class="said">“${esc(det.said[0].slice(0, 400))}”</div>` : ''}`;
  $('sessel').onchange = e => openSession(+e.target.value);
  if (steps.length) {
    $('scrub').oninput = e => { stopPlay(); go(+e.target.value); };
    $('pv').onclick = () => { stopPlay(); go(S.step - 1); }; $('nx').onclick = () => { stopPlay(); go(S.step + 1); };
    $('pl').onclick = () => (S.playing ? stopPlay() : play());
  }
}

function stopPlay() { S.playing = false; clearInterval(S.timer); const b = $('pl'); if (b) b.textContent = 'Play'; }
function play() {
  const n = S.detail ? S.detail.steps.length : 0; if (!n) return;
  if (S.step >= n - 1) S.step = -1;
  S.playing = true;
  const adv = () => { if (S.step >= n - 1) { stopPlay(); return; } go(S.step + 1); };
  adv(); S.timer = setInterval(adv, 2400);
}

function renderNotes(d) {
  const el = $('notes');
  if (!d.trades.length) { el.innerHTML = '<div class="empty">No trades in this stock in this run.</div>'; return; }
  el.innerHTML = `<div class="notes">${d.trades.map(t => `
    <div class="note buy"><div class="lab">Bought ${etClock(t.entry_ts)} ET at ${t.entry_px}</div>${esc(t.buy_note || '')}</div>
    <div class="note sell"><div class="lab">Sold ${etClock(t.exit_ts)} ET at ${t.exit_px} · <span class="${cls(t.net_usd)}">${usd(t.net_usd)}</span> after costs of $${(t.cost_usd ?? 0).toFixed(3)}</div>${esc(t.sell_note || '')}</div>`).join('')}</div>`;
}

function renderFan(f) {
  const cone = `<svg viewBox="0 0 300 150" preserveAspectRatio="none" aria-hidden="true"><path d="M20 75 L280 20 M20 75 L280 130 M20 75 L280 75" stroke="#2e3947" stroke-dasharray="4 4" fill="none"/></svg>`;
  $('fan').innerHTML = `<div class="fan">${cone}<div class="msg">${esc(f.status_text)}</div></div>
    <div class="counters">${f.counters.map(c => `<div class="counter"><div><div>${esc(c.label)}</div><div class="mute" style="font-size:11px">${esc(c.target)}</div></div><div class="v">${esc(c.text)}</div></div>`).join('')}</div>
    <p class="mute" style="margin:10px 0 0">Horizons it will forecast: ${f.horizons_bars.join(', ')} bars ahead. Until it exists and passes its own test, nothing here is a forecast.</p>`;
}

init().catch(e => { $('stockhead').textContent = 'Could not start: ' + e.message; });
