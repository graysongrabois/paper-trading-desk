// Shared bits of the makeover screens: the navigation, learn-mode tips for every panel, chart loader, equity chart, number formatting.
// Read-only: nothing here sends anything anywhere except GET requests for data. Money shown is what the server computed.
export const MINUS = '−';
export const esc = t => String(t ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
export const bp = (x, d = 1) => (x == null ? '—' : (x < 0 ? MINUS : '+') + Math.abs(x).toFixed(d) + ' bp');
export const usd = (x, d = 2) => (x == null ? '—' : (x < 0 ? MINUS : '+') + '$' + Math.abs(x).toFixed(d));
export const cls = x => (x == null || Math.abs(x) < 0.005 ? 'flat' : x > 0 ? 'up' : 'down');
export const $ = id => document.getElementById(id);
export const BOOKS = [
  ['ml_only', 'ML only', 'var(--book-1)', '#8fa3c4'],
  ['ml_plus_veto', 'ML + veto', 'var(--book-2)', '#a78bfa'],
  ['ml_entry_llm_plan', 'ML entry, analyst plan', 'var(--book-3)', '#22d3ee'],
];

export async function api(path) {
  const r = await fetch(path);
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || String(r.status));
  return r.json();
}

// ---------------------------------------------------------------- learn mode: [what it is, why it is here, what to look for]
export const TIPS = {
  equity: ['One line per shadow book, across every rehearsal day in order. Each point is one finished trade; the line is the running total of its result after costs, in basis points (1 bp = 0.01%).',
    'The three books take the same ML buys and differ only in what the analyst may change: nothing (ML only), a veto, or the exit plan. Whichever line ends higher is the one worth a closer look, if the gap is big.',
    'A flat stretch means no trades. A few days of trades is noise, not a verdict. The counter beside each name says how many trades it rests on.'],
  today: ['The latest day with scored trades: for each book the result, the number of trades and what trading cost. Under it, the pretend-money run the engine itself reported for that run.',
    'A return without its trade count and costs can mislead, so they always travel together.', 'Costs are already taken out of every result. If the trade count is small, treat the number as an anecdote.'],
  feed: ['Every session the analyst has run, newest first: each tool it used, what it said, and the plan it wrote with its reason and the thing that would prove it wrong. New sessions appear by themselves.',
    'The thinking should be visible, not just the answer. You can check whether the reasons match the plan, and whether the analyst is calm or just agreeing with the ML.',
    'A pulsing dot means the analyst is working right now. Its plan changes no order in shadow mode.'],
  candles: ['Five-minute candles (green closed up, red closed down), the analyst\'s lines for the step you are on, and the buys and sells the run made.',
    'This is the chart the analyst was looking at, so you can see what it saw.', 'Nothing after the moment the analyst looked is drawn unless you tick "show what happened next". The lower strip is the ML ribbon.'],
  ribbon: ['The ML\'s chance, bar by bar, that the next hour beats the trading cost (solid line), against the chance it needs before it will buy (dashed).',
    'A buy happens only when the solid line is above the dashed one at a fresh moment. This shows how close it came the rest of the time.', 'Long stretches just under the dashed line mean the ML was nearly buying and did not.'],
  replay: ['The analyst\'s session as a scrubber. Drag it (or press the arrow keys) to move step by step: each zoom, level check, comparison and ML read, ending with the plan.',
    'It lets you re-live the analyst\'s reasoning one move at a time instead of trusting a summary.', 'On each step the chart jumps to the window the analyst looked at and draws the lines it put down. Read the plan\'s wrong-if line last.'],
  notes: ['The buys and sells on this stock in this run, each with the plain reason the system wrote when it acted, and its result after costs.',
    'Notes are written at the moment of the decision, before the result is known, so they cannot be rewritten afterwards.', 'Compare the reason on the buy with how the trade ended.'],
  fan: ['A forecast fan is a cone showing where a model thinks the price is going and how unsure it is. It is not built yet, so the panel says so and does not draw one.',
    'The fan is an experiment of its own (EXPERIMENT_10) and has to prove itself before anyone leans on it. The three counters are its report card, held in place so they cannot be forgotten.',
    'Band hit rate: how often the real price stayed inside the band (80% is the target). Median direction: how often the middle line pointed the right way. No-skill band: a plain volatility band it has to beat.'],
  picker: ['Choose a batch of rehearsal days: past days replayed through the real pipeline with the analyst reviewing each one with names and dates hidden.',
    'A batch keeps the days together so the books can be compared across all of them.', 'Pick one, then step through its days. The first half are practice days, the second half exam days.'],
  stepper: ['Step day by day through the batch. Each button is one day, oldest first. PRACTICE days are the ones the prompt and tools may be tweaked on; EXAM days are looked at once, after tweaking stops.',
    'Looking at exam days over and over turns them into practice days and spoils the test.', 'Go in order. Watch whether the books pull apart as days are added, or just wander.'],
  daycurve: ['The same equity lines as the Command screen, but only up to the day you have stepped to.', 'So you can watch the story build one day at a time rather than seeing the ending first.',
    'Compare the three lines at the right edge. A gap that opens and stays is more interesting than one that flips back and forth.'],
  daytable: ['This day only: for each book the result, the trades and the costs, plus the pretend-money result the engine reported and its audit verdict.',
    'The books are the scoreboard; the audit says the engine\'s own record is intact.', 'An audit that is not PASS is a reason to distrust that day before anything else.'],
  daysessions: ['The analyst\'s sessions for this day: when, which stock, why it looked, its verdict and how each book did on it once scored.',
    'It ties the reasons to the outcomes, which is the point of a rehearsal.', 'Click a row to open that stock on the Stock screen with its replay.'],
};

export function initPanels() {
  const learn = readLearn();
  document.body.classList.toggle('learn', learn);
  for (const p of document.querySelectorAll('.panel[data-panel]')) addTip(p);
  const btn = $('learnbtn');
  if (btn) {
    btn.classList.toggle('on', learn);
    btn.onclick = () => { const on = !document.body.classList.contains('learn'); document.body.classList.toggle('learn', on); btn.classList.toggle('on', on); writeLearn(on); };
  }
}

export function addTip(p) {
  if (p.querySelector(':scope > .tip')) return;
  const key = p.dataset.panel, t = TIPS[key];
  if (!t) { console.error('no learn-mode tip for panel', key); return; }
  const h = p.querySelector(':scope > h2');
  const tip = document.createElement('div');
  tip.className = 'tip';
  tip.innerHTML = `<p><b>What it is.</b> ${esc(t[0])}</p><p><b>Why it is here.</b> ${esc(t[1])}</p><p><b>What to look for.</b> ${esc(t[2])}</p>`;
  const q = document.createElement('button');
  q.className = 'qbtn'; q.type = 'button'; q.textContent = '?'; q.setAttribute('aria-label', 'Explain this panel');
  q.onclick = () => { tip.classList.toggle('open'); q.classList.toggle('open'); };
  h.appendChild(q);
  h.after(tip);
}

function readLearn() { try { return localStorage.getItem('cockpit.ds.learn') === '1'; } catch (e) { return false; } }
function writeLearn(on) { try { localStorage.setItem('cockpit.ds.learn', on ? '1' : '0'); } catch (e) { /* no storage */ } }

// ---------------------------------------------------------------- the page frame (strip + nav)
export function chrome(active) {
  const top = document.getElementById('chrome');
  const tabs = [['command', '/command', 'Command'], ['stock', '/stock', 'Stock'], ['rehearsal', '/rehearsal', 'Rehearsal days'], ['run', '/', 'Run (classic)']];
  top.innerHTML = `<nav class="nav"><span class="brand">COCKPIT</span>${tabs.map(([k, h, t]) => `<a class="tab ${k === active ? 'on' : ''}" href="${h}">${t}</a>`).join('')}
    <span class="spacer"></span><button id="learnbtn" class="learnbtn" type="button" title="Show a plain-English explanation on every panel">Learn mode</button></nav>`;
}

// ---------------------------------------------------------------- charts
// lightweight-charts comes from a pinned CDN version; if it cannot be reached the same version vendored with the cockpit is used.
export function lw() {
  return new Promise((resolve, reject) => {
    let tries = 0, injected = false;
    const t = setInterval(() => {
      if (window.LightweightCharts) { clearInterval(t); resolve(window.LightweightCharts); return; }
      if (window.__lwFailed && !injected) { injected = true; const s = document.createElement('script'); s.src = '/vendor/lightweight-charts.standalone.production.js'; document.head.appendChild(s); }
      if (++tries > 200) { clearInterval(t); reject(new Error('the chart library did not load')); }
    }, 50);
  });
}

export const CHART_OPTS = (LW) => ({
  autoSize: true,
  layout: { background: { type: 'solid', color: 'transparent' }, textColor: '#8b98a9', fontSize: 11, fontFamily: 'ui-monospace, "SF Mono", Menlo, monospace' },
  grid: { vertLines: { color: '#141a22' }, horzLines: { color: '#141a22' } },
  rightPriceScale: { borderColor: '#232c38' },
  timeScale: { borderColor: '#232c38', rightOffset: 3, minBarSpacing: 1.5 },
  crosshair: { mode: LW.CrosshairMode.Normal, vertLine: { color: '#4a5668', labelBackgroundColor: '#2a3442' }, horzLine: { color: '#4a5668', labelBackgroundColor: '#2a3442' } },
});

// Equity lines. x is the trade's place in the shared time order; the axis shows the day each trade belongs to.
export async function equityChart(el, curves, opts = {}) {
  const LW = await lw();
  if (el._chart) { el._chart.remove(); el._chart = null; }
  const pts = Object.values(curves).flatMap(c => c.points);
  if (!pts.length) { el.innerHTML = '<div class="empty">No scored trades yet. A trade is scored after its day is over; the lines start at the first one.</div>'; return; }
  el.innerHTML = '';
  const dayAt = new Map(pts.map(p => [p.x, p.day]));
  const T = x => 86400 * (x + 1);
  const chart = LW.createChart(el, { ...CHART_OPTS(LW),
    localization: { timeFormatter: t => { const d = dayAt.get(Math.round(t / 86400) - 1); return d ? d.slice(5) : ''; } },
    timeScale: { ...CHART_OPTS(LW).timeScale, tickMarkFormatter: t => { const d = dayAt.get(Math.round(t / 86400) - 1); return d ? d.slice(5) : ''; } } });
  el._chart = chart;
  for (const [key, , , hex] of BOOKS) {
    const c = curves[key]; if (!c || !c.points.length) continue;
    const s = chart.addSeries(LW.LineSeries, { color: hex, lineWidth: 2, lineType: LW.LineType.WithSteps, priceFormat: { type: 'custom', formatter: v => v.toFixed(0) + ' bp' }, lastValueVisible: true, priceLineVisible: false });
    s.setData([{ time: T(c.points[0].x) - 1, value: 0 }, ...c.points.map(p => ({ time: T(p.x), value: p.cum_bp }))]);
  }
  chart.timeScale().fitContent();
  if (opts.after) opts.after(chart);
}

export function legend(curves) {
  return BOOKS.map(([k, name, css]) => {
    const c = curves[k] || { trades: 0, total_bp: 0, cost_bp: 0 };
    return `<span><i class="dot" style="background:${css}"></i><b>${esc(name)}</b> <span class="n ${cls(c.total_bp)}">${bp(c.total_bp, 0)}</span> <span class="mute n">${c.trades} trade${c.trades === 1 ? '' : 's'} · costs ${c.cost_bp.toFixed(1)} bp</span></span>`;
  }).join('');
}

export function planBlock(p) {
  if (!p || !p.action) return '';
  const nums = p.action === 'buy' ? `entry ${p.entry_price ?? 'next open'} · target ${p.target_price} · stop ${p.stop_price} · limit ${p.time_limit_minutes} min` : '';
  const ck = p.checks && typeof p.checks === 'object' ? Object.entries(p.checks).map(([k, v]) => `${v === true ? '✓' : '✗'} ${esc(k.replace(/_/g, ' '))}`).join(' · ') : '';
  return `<div class="plan"><span class="tag ${p.action === 'buy' ? 'buy' : 'pass'}">${p.action === 'buy' ? 'BUY PLAN' : 'PASS'}</span> <b>${esc(p.confidence || '')}</b>
    ${p.agrees_with_ml === true ? '<span class="mute">· agrees with the ML</span>' : p.agrees_with_ml === false ? '<span class="mute">· disagrees with the ML</span>' : ''}
    ${nums ? `<div class="nums">${esc(nums)}</div>` : ''}${ck ? `<div class="nums">${ck}</div>` : ''}
    <p><b>Reason.</b> ${esc(p.reason || '')}</p>${p.wrong_if ? `<p class="wrong"><b>Wrong if.</b> ${esc(p.wrong_if)}</p>` : ''}</div>`;
}

export function etClock(secs, withDate = true) {
  const d = new Date(secs * 1000), p = n => String(n).padStart(2, '0');
  return (withDate ? `${p(d.getUTCMonth() + 1)}-${p(d.getUTCDate())} ` : '') + `${p(d.getUTCHours())}:${p(d.getUTCMinutes())}`;
}
