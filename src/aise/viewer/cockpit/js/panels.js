// Everything on the screen except the chart canvas. Pure rendering from the state; no money arithmetic (see viewer/cockpit.py).
import { usd, money, pct, px, cls, esc, vol, mmss, unitVal, icon } from './fmt.js';
import { lineDefs, TONE } from './chart.js';
import { controlsHtml } from './controls.js';
import * as DESK from './desk.js';
import * as SCOUT from './scout.js';
import * as OWN from './owner.js';

const $ = id => document.getElementById(id);
function put(el, key, html) { if (el._k === key) return false; el._k = key; el.innerHTML = html(); return true; }
const MODE = { dry: 'DRY RUN', paper: 'PAPER', rehearsal: 'REHEARSAL', replay: 'REPLAY', other: 'RUN' };
const MONEY_WORD = d => (d && (d.kind === 'paper') ? 'paper' : 'pretend');

export function lastBar(A, k) { while (k >= 0 && A.c[k] == null) k--; return k; }
export function safetyAsOf(d, K) {
  let soft = 0, crit = 0, halted = false;
  for (const m of d.markers) { if (m.k > K) continue; if (m.kind === 'blocked') soft++; else if (m.kind === 'halt') { crit++; halted = true; } }
  return { soft, crit, halted };
}

// ---------------------------------------------------------------- top bar
export function top(S) {
  const d = S.data, st = S.status || {}, K = S.K, live = st.live || {};
  const run = S.runs.find(r => r.run_id === S.runId);
  const P = d && d.n_bars ? d.portfolio : null;
  const saf = d && d.n_bars ? safetyAsOf(d, K) : { soft: 0, crit: 0, halted: false };
  const alerts = (live.alerts || []).join('|');
  const key = [S.runId, d && d.etag, K, S.runs.length, (st.console || {}).status, (st.runner || {}).alive, (st.runner || {}).run_id, live.is_live, (st.market || {}).open, alerts, S.feedOk,
    S.pending && S.pending.cmd, (st.console || {}).watchlist + '', S.learn].join('~');
  put($('top'), key, () => {
    const kind = d ? d.kind : (run ? run.kind : 'other');
    let h = `<div class="brand">COCKPIT</div>
      <button class="runbtn" data-act="runs" data-tip="run" title="Pick a run"><span>${esc(d ? d.friendly : run ? run.friendly : 'No run yet')}</span>${icon('down')}</button>`;
    if (d) h += `<span class="pill mode ${kind}" data-tip="mode" title="${esc(d.mode)}">${MODE[kind] || 'RUN'}</span>
      <button class="pill brain" data-act="brain" data-tip="brain" title="What decides the buys">${icon('brain')}<span>${esc(d.rule.name)}</span></button>`;
    if (P) {
      const net = P.net[K], hold = P.hold[K];
      h += `<div class="pnl" data-tip="net" title="Gain or loss so far, after trading costs. ${d.dry ? 'Pretend money: nothing was bought.' : 'Paper money at the broker.'}">
          <span class="lab">Net · ${MONEY_WORD(d)} · after costs</span>
          <span class="big ${cls(net)}">${usd(net)}<small>${pct(P.net_pct[K])}</small></span></div>
        <button class="sparkbtn" data-act="tab" data-t="pnl" data-tip="spark" title="Your result over the run so far. Click for the full chart.">${spark(P.net, K)}</button>
        <div class="kv" data-tip="hold" title="What simply holding these stocks since the first bar would have made"><span class="lab">Just holding</span><span class="v ${cls(hold)}">${usd(hold)} ${pct(P.hold_pct[K])}</span></div>
        <div class="kv" data-tip="costs" title="${d.dry ? 'Estimated from the measured spread table' : 'From real paper fills'}"><span class="lab">Costs</span><span class="v">${money(P.costs[K])}</span></div>`;
    }
    h += '<div class="spacer"></div>';
    if (d) {
      const sandbox = kind === 'dry' || kind === 'paper';
      const runnerDead = (live.alerts || []).some(a => /STOPPED/.test(a));
      const dataBad = (live.alerts || []).some(a => /No new 5-minute bar/.test(a)) || !S.feedOk;
      const L = (c, name, tip) => `<span class="light ${c}" title="${esc(tip)}"><i></i><span>${name}</span></span>`;
      h += '<div class="lights" data-tip="lights">'
        + L(runnerDead ? 'bad' : live.is_live ? 'ok' : '', 'Runner', runnerDead ? 'The runner has stopped' : live.is_live ? (sandbox ? 'The sandbox runner is alive' : 'This rehearsal is still playing') : 'This run has finished')
        + L(dataBad ? 'bad' : (live.is_live && (kind === 'rehearsal' || (st.market || {}).open)) ? 'ok' : '', 'Data', dataBad ? 'No fresh data is arriving' : live.is_live ? 'Bars are arriving' : 'Not live')
        + L(saf.crit ? 'bad' : saf.soft ? 'warn' : 'ok', 'Safety', saf.crit ? 'A safety halt happened' : saf.soft ? `${saf.soft} order(s) were skipped by a safety check` : 'No order has been blocked')
        + L(d.log.chain_ok === false ? 'bad' : 'ok', 'Log', d.log.chain_ok === false ? 'The tamper-proof log chain is BROKEN' : `${d.log.records} records, tamper-proof chain intact`)
        + '</div><div class="count" id="count" data-tip="count"></div>';
    }
    h += `<div class="ctl">${controlsHtml(S)}</div>
      <button class="learnbtn ${S.learn ? 'on' : ''}" data-act="learn" data-tip="learn" title="Learn mode: put a ? next to everything and explain it">?</button>`;
    return h;
  });
  tickCount(S);
}

// The net result so far as a tiny line (scaling for display only; the values are the server's).
function spark(arr, K) {
  if (K < 1) return '';
  let lo = 0, hi = 0;
  for (let i = 0; i <= K; i++) { const v = arr[i]; if (v == null) continue; if (v < lo) lo = v; if (v > hi) hi = v; }
  const W = 76, H = 26, span = (hi - lo) || 1, y = v => (H - 3 - (v - lo) / span * (H - 6)).toFixed(1);
  let pts = '';
  for (let i = 0; i <= K; i++) if (arr[i] != null) pts += `${(i / K * W).toFixed(1)},${y(arr[i])} `;
  return `<svg class="spark" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" aria-hidden="true"><line class="z" x1="0" x2="${W}" y1="${y(0)}" y2="${y(0)}"/><polyline class="${cls(arr[K])}" points="${pts}"/></svg>`;
}

export function tickCount(S) {
  const el = $('count'); if (!el) return;
  const st = S.status || {}, live = st.live || {}, M = st.market || {};
  if (live.is_live && S.data && S.data.kind !== 'rehearsal' && M.open && M.seconds_to_bar_close != null) {
    const left = M.seconds_to_bar_close - (performance.now() - S.statusAt) / 1000;
    el.innerHTML = left > 0 ? `next bar <b>${mmss(left)}</b>` : 'deciding…';
  } else el.textContent = '';
}

// ---------------------------------------------------------------- alerts
export function alerts(S) {
  const st = S.status || {}, out = [];
  for (const a of ((st.live || {}).alerts || [])) out.push(['', a]);
  if (!S.feedOk) out.push(['', 'The cockpit lost contact with its local server. Check that start_cockpit.sh is still running.']);
  const r = st.runner || {};
  if (r.alive && r.run_id && r.run_id !== S.runId) out.push(['info', `A live session is running now. <button class="btn small" data-act="pick-run" data-id="${esc(r.run_id)}">Show it</button>`, true]);
  put($('alerts'), JSON.stringify(out), () => out.map(([c, t, raw]) => `<div class="al ${c}">${raw ? t : esc(t)}</div>`).join(''));
}

// ---------------------------------------------------------------- stocks rail
export function rail(S) {
  const d = S.data, K = S.K;
  put($('rail'), [S.runId, d && d.etag, K, S.sym].join('~'), () => {
    if (d && !d.n_bars && (d.order || []).length)      // started but no bar decided yet: show the chosen list so it is clear what is being watched
      return `<div class="phead"><span class="lab" data-tip="rail">Stocks (${d.order.length})</span><span class="lab">waiting for the first bar</span></div>` +
        d.order.map(s => `<div class="row"><div class="r1"><b>${esc(s)}</b><span class="px mute">warming up</span></div></div>`).join('');
    if (!d || !d.n_bars) return '<div class="phead"><span class="lab">Stocks</span></div><div class="pad mute">No stocks yet.</div>';
    const conds = d.rule.conditions;
    return `<div class="phead"><span class="lab" data-tip="rail">Stocks</span><span class="lab" data-tip="near" title="One bar per condition the brain needs. A bar fills as the condition gets closer and turns solid when it is met.">${conds.length ? 'how close to a buy' : ''}</span></div>` + d.order.filter(s => d.symbols[s]).map(s => {
      const A = d.symbols[s], k = lastBar(A, K);
      if (k < 0) return `<button class="row ${s === S.sym ? 'sel' : ''}" data-act="sym" data-s="${s}"><div class="r1"><b>${s}</b><span class="px mute">no bar yet</span></div></button>`;
      const held = A.pos[K];
      const pl = held ? A.open[K] : A.total[K];
      return `<button class="row ${s === S.sym ? 'sel' : ''}" data-act="sym" data-s="${s}">
        <div class="r1"><b>${s}</b>${held ? '<span class="tag held">HELD</span>' : ''}<span class="px">${px(A.c[k])}</span></div>
        <div class="r2"><span class="${cls(A.chg[k])}" title="Change since the first bar of the day">${pct(A.chg[k])} today</span>
          <span class="pl ${cls(pl)}" title="${held ? 'Open gain or loss after the entry cost' : 'Finished trades in this stock'}">${held || Math.abs(pl || 0) > 0.004 ? usd(pl) : ''}</span></div>${conds.length ? nearHtml(conds, A, k) : ''}</button>`;
    }).join('');
  });
}

// "How close to a buy": one small bar per condition (filled share = the server's `near`, 100 only when met) and the condition holding it back.
function nearHtml(conds, A, k) {
  let worst = null, all = true;
  const bars = conds.map((c, i) => {
    const C = A.cond[c.key], n = C.near ? C.near[k] : null, met = C.met[k];
    if (!met) { all = false; if (n != null && (!worst || n < worst.n)) worst = { c, n, v: C.value[k], need: C.needed[k] }; }
    return `<span class="nb ${'abc'[i] || 'c'} ${met ? 'met' : ''}" title="${esc(c.label)}: ${met ? 'met' : n == null ? 'not enough history yet' : `${unitVal(C.value[k], c.unit)}, needs ${unitVal(C.needed[k], c.unit)}`}"><i style="width:${n == null ? 0 : n}%"></i></span>`;
  }).join('');
  let txt = '<span class="nt">warming up</span>';
  if (all) txt = '<span class="nt ai">all conditions met</span>';
  else if (worst) {
    const c = worst.c;
    const t = c.unit === '%' ? `${worst.v.toFixed(1)} of ${worst.need.toFixed(1)}%` : c.unit === '$' ? (worst.n <= 0 ? '1%+ away' : ((100 - worst.n) / 100).toFixed(2) + '% away')
      : c.sense === '<=' ? `${worst.v.toFixed(1)} bp, limit ${worst.need.toFixed(1)}` : `${worst.v.toFixed(0)} of ${worst.need.toFixed(0)} bp`;
    txt = `<span class="nt">${esc(c.short || c.label)} ${t}</span>`;
  }
  return `<div class="r3">${bars}${txt}</div>`;
}

// ---------------------------------------------------------------- chart header, legends, empty and past states
export function chartHead(S) {
  const d = S.data;
  if (!d || !d.n_bars || !d.symbols[S.sym]) { put($('charthead'), 'none', () => ''); return; }
  const A = d.symbols[S.sym], k = lastBar(A, Math.min(S.hover ?? S.pin ?? S.K, S.K));
  put($('charthead'), [S.runId, d.etag, S.sym, k, S.K].join('~'), () => {
    const mood = A.mood[k] ? ` · mood: ${S.sym} ${A.mood[k]}${d.market_mood[k] ? ', market ' + d.market_mood[k] : ''}` : '';
    const o = d.has_ohlc && A.o[k] != null ? `<b>O</b>${px(A.o[k])} <b>&nbsp;H</b>${px(A.h[k])} <b>&nbsp;L</b>${px(A.l[k])} ` : '';
    return `<span class="sym" data-tip="chart">${S.sym}</span><span class="lab">${d.track === 'daily' ? 'daily' : '5-min'} bars · ${esc((S.status || {}).feed || 'iex').toUpperCase()}</span>
      <span class="ohlc" data-tip="ohlc">${k >= 0 ? `<b>${d.clock.et[k]}</b>${o}<b>&nbsp;C</b>${px(A.c[k])} ${A.v[k] != null ? '<b>&nbsp;Vol</b>' + vol(A.v[k]) : ''} <span class="${cls(A.chg[k])}">&nbsp;${pct(A.chg[k])}</span>` : ''}<span class="mute" title="Market mood is a description only; it never changes a decision">${esc(mood)}</span></span>
      <span class="spacer"></span>
      ${d.has_ohlc ? '' : '<span class="lab warn" title="Runs made before 2026-11-05 logged closing prices only">closing prices only (older run)</span>'}
      <button class="btn small ghost" data-act="ovmenu" data-tip="overlays" title="Choose what is drawn on the chart">${icon('layers')} Overlays</button>
      <button class="btn small ghost" data-act="fit" data-tip="fit" title="Show the whole run">${icon('fit')} Fit</button>`;
  });
}

export function legend(S, chart) {
  const d = S.data, L = $('legend'), PL = $('panelegend');
  if (!d || !d.n_bars || !d.symbols[S.sym]) { L.innerHTML = PL.innerHTML = ''; return; }
  const A = d.symbols[S.sym], k = lastBar(A, Math.min(S.hover ?? S.K, S.K));
  const defs = lineDefs(d, S.sym).filter(x => S.view.ov[x.key]);
  let h = defs.map((x, i) => `<button class="lg" data-act="ov" data-key="${x.key}" ${i ? '' : 'data-tip="lines"'} title="Click to hide"><i style="background:${x.color}"></i>${esc(x.label)} <b>${px(A.ov[x.key][k])}</b></button>`).join('');
  if (S.view.shadeYes) h += `<span class="lg" data-tip="shadeyes"><i class="box" style="background:rgba(167,139,250,.35)"></i>shaded: ${esc(d.rule.shade)}</span>`;
  if (S.view.shadeHeld) h += `<span class="lg" data-tip="shadeheld"><i class="box" style="background:rgba(76,141,255,.35)"></i>shaded: held</span>`;
  L.innerHTML = h;
  const spec = d.rule.pane, top = chart.paneTop();
  if (!spec || top == null) { PL.innerHTML = ''; return; }
  PL.style.top = top + 'px';
  PL.innerHTML = `<span class="lgt" data-tip="pane" title="${esc(spec.help || spec.title)}">${esc(spec.title)}</span>` + spec.series.filter(s => A.pane[s.key]).map(s =>
    `<span class="lg"><i class="${s.style === 'threshold' ? 'dash' : ''}" style="background:${TONE[s.tone]};border-color:${TONE[s.tone]}"></i>${esc(s.label)} <b>${unitVal(A.pane[s.key][k], spec.unit)}</b></span>`).join('')
    + (spec.strip && A.pane[spec.strip.key] ? `<span class="lg"><i class="box" style="background:rgba(34,211,238,.6)"></i>strip: ${esc(spec.strip.label)}</span>` : '');
}

export function overlayState(S) {
  const d = S.data, st = S.status || {}, E = $('empty'), F = $('pastflag');
  let empty = '';
  if (!S.runs.length && !d) empty = `<h3>No session yet</h3><p>Set up a dry-run session, or rehearse a past day to see everything working with the market closed. Nothing here can spend real money.</p><button class="btn primary" data-act="setup">${icon('plus')} Set up a session</button>`;
  else if (d && !d.n_bars) empty = d.kind === 'rehearsal' && !d.log.records
    ? '<h3>Warming up</h3><p>The rehearsal is loading the past days it needs and, for a model brain, running the models over them. The first bar usually appears within a minute or two.</p>'
    : `<h3>Waiting for the first bar</h3><p>${esc((st.live || {}).now_text || 'This run has not decided on any bar yet.')}</p>`;
  else if (!d) empty = '<p>Loading…</p>';
  E.hidden = !empty; if (empty && E._k !== empty) { E._k = empty; E.innerHTML = empty; }
  const past = d && d.n_bars && S.K < d.n_bars - 1;
  F.hidden = !past; $('app').classList.toggle('past', !!past);
  if (past) F.innerHTML = `<span data-tip="past">Viewing the past: ${d.clock.et[S.K]} ET</span> <button class="btn small" data-act="latest">Jump to latest</button>`;
}

// ---------------------------------------------------------------- trade replay banner
// One finished trade in focus. Nothing about the exit is written until the viewer clock has reached it.
export function tradeFlag(S) {
  const F = $('tradeflag'), d = S.data, t = d && S.focus != null ? d.trades[S.focus] : null;
  $('chartwrap').classList.toggle('focus', !!t);
  if (!t) { F.hidden = true; F._k = null; return; }
  F.hidden = false;
  const done = t.exit_k <= S.K, inAt = t.entry_k ?? t.exit_k, n = d.trades.length;
  F.className = done ? (t.net_usd >= 0 ? 'win' : 'loss') : '';
  put(F, [S.runId, S.focus, done, S.K >= inAt, n].join('~'), () => `<span class="lab" data-tip="focus">Trade replay</span><b>${t.symbol}</b>
    ${S.K >= inAt ? `<span>bought ${t.entry_et} @ ${px(t.entry_px)}</span>` : '<span class="mute">not bought yet at this point</span>'}
    ${done ? `<span>→ sold ${t.exit_et} @ ${px(t.exit_px)}</span><b class="${cls(t.net_usd)}">${usd(t.net_usd, 3)} (${pct(t.net_pct)})</b><span class="mute ell" title="Costs $${t.cost_usd.toFixed(3)}, already taken out of the result">sold because ${esc(t.why)}</span>` : S.K >= inAt ? '<span class="mute">→ still open at this point</span>' : ''}
    <span class="spacer"></span>
    <button class="btn small" data-act="focus-pin" data-k="${inAt}">Why it bought</button><button class="btn small" data-act="focus-pin" data-k="${t.exit_k}" ${done ? '' : 'disabled'}>Why it sold</button>
    <button class="btn small" data-act="focus-play" title="Watch this trade bar by bar">${icon('play')} Play it</button>
    <button class="tbtn" data-act="focus-step" data-d="-1" title="Previous trade" ${S.focus > 0 ? '' : 'disabled'}>${icon('back')}</button>
    <button class="tbtn" data-act="focus-step" data-d="1" title="Next trade" ${S.focus < n - 1 ? '' : 'disabled'}>${icon('fwd')}</button>
    <button class="tbtn" data-act="focus-close" title="Close the replay (Esc)">${icon('x')}</button>`);
}

// ---------------------------------------------------------------- why panel
function verdict(action, reason) {
  if (action === 'BUY') return ['BUY', 'BUY'];
  if (action === 'SELL') return ['SELL', 'SELL'];
  if (reason === 'SIGNAL') return ['HOLD', 'HOLDING · staying in'];
  if (reason === 'SESSION_CLOSE') return ['HOLD', 'NO NEW BUYS · near the close'];
  return ['HOLD', 'NO TRADE'];
}

function condHtml(d, A, k) {
  return d.rule.conditions.map((c, i) => {
    const v = A.cond[c.key].value[k], need = A.cond[c.key].needed[k], met = A.cond[c.key].met[k];
    const word = c.sense === '<=' ? 'limit' : c.sense === '<' ? 'needs below' : c.unit === '$' ? 'vs' : 'needs';
    const vals = v == null ? 'not enough history yet' : `${unitVal(v, c.unit)} · ${word} ${unitVal(need, c.unit)}`;
    const gauge = (c.unit === '%' || (c.unit === 'bp' && c.sense === '<=')) && v != null && need
      ? `<div class="gauge ${'abc'[i] || 'c'}"><div class="fill" style="width:${Math.max(2, Math.min(100, v / need * 70)).toFixed(1)}%"></div><div class="need" title="what it needs"></div></div>` : '';
    return `<div class="cond"><div class="c1"><span class="${met ? 'ok' : 'no'}">${met ? '✓' : '✗'}</span><span class="nm">${esc(c.label)}</span><span class="vals">${vals}</span></div>${gauge}</div>`;
  }).join('');
}

export function why(S) {
  const d = S.data, W = $('why');
  if (!d || !d.n_bars || !d.symbols[S.sym]) { put(W, 'none', () => '<div class="phead"><span class="lab">Why</span></div><div class="pad mute">Pick a run to see the reason behind every decision.</div>'); return; }
  const A = d.symbols[S.sym], K = S.K, k = lastBar(A, Math.min(S.pin ?? K, K));
  const id = k >= 0 ? A.id[k] : null, chain = id ? S.decisions.get(id) : null;
  put(W, [S.runId, d.etag, S.sym, k, K, S.pin, chain ? 1 : 0].join('~'), () => {
    if (k < 0) return '<div class="phead"><span class="lab">Why</span></div><div class="pad mute">No bar for this stock yet.</div>';
    const [vc, vt] = verdict(A.action[k], A.reason[k]);
    let h = `<div class="phead"><span class="lab" data-tip="why">Why · ${S.sym} · ${d.clock.et[k]} bar${d.track !== 'daily' && d.clock.day[k] ? ' · ' + d.clock.day[k] : ''}</span>
      ${S.pin != null ? `<button class="btn small" data-act="unpin" data-tip="pin" title="Back to the latest bar (Esc)">pinned ${icon('x')}</button>` : '<span class="lab">latest</span>'}</div><div class="body">
      <span class="verdict ${vc}" data-tip="verdict">${vt}</span>`;
    const blocked = chain && chain.checks.some(c => !c.passed && c.k <= K);
    if (blocked) h += ' <span class="verdict BLOCKED">ORDER BLOCKED</span>';
    h += `<p class="say">${esc(A.text[k])}</p>`;
    if (d.rule.conditions.length) h += `<div class="sec"><span class="lab"><span data-tip="vote">The vote · ${A.met[k] ?? 0} of ${d.rule.conditions.length} conditions met</span></span>${condHtml(d, A, k)}</div>`;
    // what happened next, only as far as the viewer clock has reached
    if (chain) {
      const steps = [];
      for (const c of chain.checks) if (c.k <= K) steps.push(`<div class="step"><span class="mk ${c.passed ? 'ok' : c.sev === 'bad' ? 'no' : 'soft'}">${c.passed ? '✓' : '✗'}</span><span>${esc(c.text.replace(/^\S+ \S+: /, 'Safety checks: ').replace(/^\S+ \S+ blocked/, 'Blocked'))}
        ${c.subs.length ? `<details class="more"><summary>${c.subs.length} checks</summary>${c.subs.map(x => `<div class="step"><span class="mk ${x.ok ? 'ok' : 'no'}">${x.ok ? '✓' : '✗'}</span><small>${esc(x.phrase || x.name)}</small></div>`).join('')}</details>` : ''}</span></div>`);
      for (const o of chain.orders) if (o.k <= K) steps.push(`<div class="step"><span class="mk dot">●</span><span>${esc(o.text.replace(/^\S+: /, ''))}<br><small>cost ${o.cost_est ? 'about ' : ''}$${(o.cost_usd || 0).toFixed(3)} (${(o.cost_bp || 0).toFixed(1)} bp${o.cost_est ? ', estimated from the measured spread table' : ''})</small></span></div>`);
      const t = chain.trade;
      if (t && t.exit_k <= K) steps.push(`<div class="step"><span class="mk ${t.net_usd >= 0 ? 'ok' : 'no'}">${t.net_usd >= 0 ? '▲' : '▼'}</span><span>Trade result: in at ${px(t.entry_px)}, out at ${px(t.exit_px)}, costs $${t.cost_usd.toFixed(3)}, net <b class="${cls(t.net_usd)}">${usd(t.net_usd, 3)} (${pct(t.net_pct)})</b><br><small>sold because ${esc(t.why)}</small></span></div>`);
      else if (chain.action === 'BUY' && chain.orders.some(o => o.k <= K)) steps.push('<div class="step"><span class="mk dot">○</span><span class="mute">Result: still open at this point in the run.</span></div>');
      if (steps.length) h += `<div class="sec"><span class="lab"><span data-tip="next">What happened next</span></span>${steps.join('')}</div>`;
    } else if (A.action[k] !== 'HOLD') h += '<div class="sec mute">Loading the order details…</div>';
    // position as of the viewer clock
    h += `<div class="sec"><span class="lab"><span data-tip="position">Position · as of ${d.clock.et[K]}</span></span>`;
    if (A.pos[K]) {
      const bars = K - (A.entry_k[K] ?? K), left = d.rule.hold_bars != null ? d.rule.hold_bars - bars : null;
      h += `<div class="kvs"><span>Holding</span><span>${d.qty} share${d.qty === 1 ? '' : 's'}${d.dry ? ' (pretend)' : ''}</span><span>In at</span><span>${px(A.entry[K])}</span><span>Price now</span><span>${px(A.c[lastBar(A, K)])}</span>
        <span>Open gain / loss</span><span class="${cls(A.open[K])}">${usd(A.open[K])} (${pct(A.open_pct[K])})</span>
        <span title="Entry price plus the cost of getting in and out">Break-even (about)</span><span>${px(A.be[K])}</span>
        <span>Held for</span><span>${bars} bar${bars === 1 ? '' : 's'}</span>${left != null ? `<span>Timed exit</span><span>${left > 0 ? `after ${left} more bar${left === 1 ? '' : 's'}` : 'due now'}</span>` : ''}</div>`;
    } else h += `<div class="kvs"><span>Not held</span><span></span><span>Finished trades in ${S.sym}</span><span class="${cls(A.total[K])}">${usd(A.total[K])}</span></div>`;
    h += '</div>';
    if (chain) {
      const models = Object.entries(chain.models || {}).map(([m, x]) => `${m} model file ${x.file_hash}`).join(' · ');
      const nums = Object.entries(chain.numbers || {});
      h += `<div class="sec"><span class="lab"><span data-tip="record">Record</span></span><div class="prov">decided ${esc(String(chain.committed_at).replace('T', ' ').slice(0, 19))} UTC · fingerprint ${chain.hash}${models ? ' · ' + esc(models) : ''}</div>
        ${nums.length ? `<details class="more"><summary>Every number the brain stored for this bar (${nums.length})</summary><div class="kvs" style="margin-top:6px">${nums.map(([n, v]) => `<span>${esc(n)}</span><span>${v}</span>`).join('')}</div></details>` : ''}</div>`;
    }
    return h + '</div>';
  });
}

// ---------------------------------------------------------------- timeline
export function timeline(S) {
  const d = S.data, T = $('timeline'), n = d ? d.n_bars : 0;
  const built = put(T, [S.runId, n, d ? d.markers.length : 0].join('~'), () => {
    if (!n) return '<span class="mute" style="padding-left:4px">The timeline appears with the first bar.</span>';
    const mk = d.markers.filter(m => m.kind !== 'operator' || true).map(m => `<i class="mk ${m.kind}" style="left:${(n > 1 ? m.k / (n - 1) * 100 : 0).toFixed(2)}%" title="${esc(d.clock.et[m.k] + ' · ' + m.text)}"></i>`).join('');
    return `<button class="tbtn" data-act="start" data-tip="tl-start" title="Back to the first bar">${icon('start')}</button>
      <button class="tbtn" data-act="step" data-d="-1" data-tip="tl-back" title="Back one bar (←)">${icon('back')}</button>
      <button class="tbtn" data-act="play" id="playbtn" data-tip="tl-play" title="Play or pause (space)">${icon('play')}</button>
      <button class="tbtn" data-act="step" data-d="1" data-tip="tl-fwd" title="Forward one bar (→)">${icon('fwd')}</button>
      <button class="tbtn" data-act="nexttrade" data-tip="tl-next" title="Next trade (T)">${icon('next')}</button>
      <select class="sel" id="speed" data-tip="speed" title="Replay speed">${[[2, 'slow'], [8, 'normal'], [30, 'fast']].map(([v, t]) => `<option value="${v}" ${S.speed === v ? 'selected' : ''}>${t}</option>`).join('')}</select>
      <div class="scrub" data-tip="scrub"><div class="track"></div><div class="done" id="done"></div>${mk}<input type="range" id="scrub" min="0" max="${n - 1}" step="1" value="${S.K}" aria-label="Viewer clock"></div>
      <span class="tlab" id="tlab"></span><button class="livebtn" data-act="latest" id="livebtn" data-tip="live"></button>`;
  });
  if (!n) return;
  const input = $('scrub');
  if (built || document.activeElement !== input || +input.value !== S.K) input.value = S.K;
  $('done').style.width = (n > 1 ? S.K / (n - 1) * 100 : 100) + '%';
  $('tlab').innerHTML = `<b>${d.clock.et[S.K]}</b> ET${d.track !== 'daily' ? ' · ' + d.clock.day[S.K] : ''} · bar ${S.K + 1} of ${n}`;
  $('playbtn').innerHTML = icon(S.playing ? 'pause' : 'play'); $('playbtn').classList.toggle('on', S.playing);
  const live = ((S.status || {}).live || {}).is_live, atEnd = S.K >= n - 1, lb = $('livebtn');
  lb.textContent = atEnd ? (live ? '● LIVE' : 'LATEST') : 'JUMP TO LATEST'; lb.classList.toggle('on', atEnd && !!live);
}

// ---------------------------------------------------------------- dock
const TABS = [['positions', 'Positions'], ['pnl', 'P&L'], ['trades', 'Trades'], ['activity', 'Activity'], ['safety', 'Safety'], ['report', 'Report'], ['analyst', 'Analyst'], ['scout', 'Scout']];

export function dock(S) {
  const d = S.data, D = $('dock'), K = S.K;
  D.classList.toggle('closed', !S.dock);
  const saf = d && d.n_bars ? safetyAsOf(d, K) : { soft: 0, crit: 0 };
  const nTr = d ? d.trades.filter(t => t.exit_k <= K).length : 0;
  // the P&L tab holds a live chart, so its shell is rebuilt only when the tab strip changes; the chart itself follows K (pnl.js)
  const key = S.tab === 'pnl' && d && d.n_bars ? [S.runId, 'pnl', S.dock, nTr, saf.soft, saf.crit].join('~')
    : [S.runId, d && d.etag, K, S.tab, S.dock, S.showHolds, S.sym, S.focus, (S.status || {}).audit && S.status.audit.verdict, DESK.ver(), SCOUT.ver(), OWN.ver(S)].join('~');
  put(D, key, () => {
    let h = '<div class="tabs">' + TABS.map(([id, name]) => `<button class="tab ${S.tab === id ? 'sel' : ''}" data-act="tab" data-t="${id}" data-tip="tab-${id}">${esc(name)}${id === 'trades' && nTr ? ` <span class="lab">${nTr}</span>` : ''}${id === 'safety' && (saf.soft + saf.crit) ? ` <span class="badge ${saf.crit ? 'bad' : ''}">${saf.soft + saf.crit}</span>` : ''}</button>`).join('')
      + `<span class="spacer"></span><button class="tbtn" data-act="dock" data-tip="dockhide" title="${S.dock ? 'Hide' : 'Show'} this panel">${icon(S.dock ? 'down' : 'up')}</button></div><div class="dbody">`;
    if (S.tab === 'analyst') return h + DESK.tab(S) + '</div>';
    if (S.tab === 'scout') return h + SCOUT.tab(S) + '</div>';
    if (!d || !d.n_bars) return h + '<div class="pad mute">Nothing to show yet.</div></div>';
    if (S.tab === 'pnl') return h + '<div class="pnlwrap"><div class="sumline" id="pnlsum"></div><div id="pnlchart"></div></div></div>';
    h += ({ positions, trades, activity, safety, report }[S.tab] || positions)(S, d, K);
    return h + '</div>';
  });
}

function positions(S, d, K) {
  const P = d.portfolio, lim = ((S.status || {}).limits || {}).max_gross_exposure;
  const rows = d.order.filter(s => d.symbols[s]).map(s => {
    const A = d.symbols[s], k = lastBar(A, K), held = A.pos[K];
    const mine = OWN.isLive(S) && S.status.runner.run_id === S.runId;       // your calls apply to the run that is going right now
    return `<tr class="click" data-act="sym" data-s="${s}"><td><b>${s}</b></td><td>${held ? '<span class="tag held">HELD</span>' : '<span class="mute">not held</span>'} ${OWN.badge(S, s)}</td>
      ${OWN.isLive(S) ? `<td class="own-cell" data-tip="owner-calls">${mine ? OWN.buttons(S, s, true) : ''}</td>` : ''}
      <td class="n">${held ? px(A.entry[K]) : '—'}</td><td class="n">${k >= 0 ? px(A.c[k]) : '—'}</td>
      <td class="n ${held ? cls(A.open[K]) : 'mute'}">${held ? usd(A.open[K]) : '—'}</td><td class="n ${held ? cls(A.open_pct[K]) : 'mute'}">${held ? pct(A.open_pct[K]) : '—'}</td>
      <td class="n">${held ? px(A.be[K]) : '—'}</td><td class="n ${cls(A.total[K])}">${usd(A.total[K])}</td><td class="n ${k >= 0 ? cls(A.chg[k]) : ''}">${k >= 0 ? pct(A.chg[k]) : '—'}</td>
      <td class="n">${d.rule.conditions.length && k >= 0 ? (A.met[k] ?? 0) + ' / ' + d.rule.conditions.length : '—'}</td><td class="ell mute" title="${k >= 0 ? esc(A.text[k]) : ''}">${k >= 0 ? esc(A.text[k]) : ''}</td></tr>`;
  }).join('');
  const ownTh = OWN.isLive(S) ? '<th>Your call</th>' : '';
  return `${OWN.isLive(S) ? `<div class="carry-bar">${OWN.carrySwitch(S)}</div>` : ''}<table><tr><th>Stock</th><th>Status</th>${ownTh}<th class="n">In at</th><th class="n">Price</th><th class="n">Open gain / loss</th><th class="n">Open %</th><th class="n">Break-even</th><th class="n">Stock total</th><th class="n">Today</th><th class="n">Conditions met</th><th>Latest decision</th></tr>${rows}
    <tr class="tot"><td>Total</td><td>${P.held[K]} held</td>${OWN.isLive(S) ? '<td></td>' : ''}<td></td><td></td><td class="n ${cls(P.open[K])}">${usd(P.open[K])}</td><td></td><td></td><td class="n ${cls(P.net[K])}">${usd(P.net[K])}</td><td></td><td></td>
    <td class="mute">money in stocks ${money(P.exposure[K], 0)}${lim ? ' of the ' + money(lim, 0) + ' limit' : ''} · costs so far ${money(P.costs[K])} · finished trades ${P.trades[K]}</td></tr></table>`;
}

function trades(S, d, K) {
  const list = d.trades.map((t, i) => ({ ...t, i })).filter(t => t.exit_k <= K).reverse();
  if (!list.length) return '<div class="pad mute">No finished trades yet. A trade appears here when a stock that was bought has been sold.</div>';
  const wins = list.filter(t => t.net_usd > 0).length, P = d.portfolio;
  return `<div class="sumline"><span><b>${list.length}</b> finished trade${list.length === 1 ? '' : 's'}</span><span>total after costs <b class="${cls(P.realized[K])}">${usd(P.realized[K])}</b></span><span><b>${wins}</b> gained · <b>${list.length - wins}</b> lost</span><span>Click a trade to replay it on the chart.</span>
      ${list.length < 30 ? '<span class="warn">Too few trades to mean anything (under 30). Read these as a check that the machinery works, not as a result.</span>' : ''}</div>
    <table><tr><th>Stock</th><th>Bought</th><th>Sold</th><th class="n">Cost</th><th class="n">Net result</th><th>Why it sold</th><th>Mood when bought</th></tr>` + list.map(t =>
    `<tr class="click ${S.focus === t.i ? 'cur' : ''}" data-act="trade" data-i="${t.i}" title="Replay this trade on the chart"><td><b>${t.symbol}</b></td><td class="n">${t.entry_et} @ ${px(t.entry_px)}</td><td class="n">${t.exit_et} @ ${px(t.exit_px)}</td><td class="n">$${t.cost_usd.toFixed(3)}</td>
      <td class="n ${cls(t.net_usd)}"><b>${usd(t.net_usd, 3)}</b> (${pct(t.net_pct)})</td><td>${esc(t.why)}</td><td class="mute">${t.regime ? esc((t.regime.market ? 'market ' + t.regime.market : '') + (t.regime.stock ? ' · ' + t.symbol + ' ' + t.regime.stock : '')) : '—'}</td></tr>`).join('') + '</table>';
}

function activity(S, d, K) {
  const list = [];
  for (let i = d.events.length - 1; i >= 0 && list.length < 300; i--) {
    const e = d.events[i];
    if (e.k > K || (!S.showHolds && e.kind === 'decision' && e.action === 'HOLD') || (e.kind === 'bar' && e.sev !== 'warn' && !S.showHolds)) continue;
    list.push(e);
  }
  return `<div class="sumline"><span>Everything that happened, newest first.</span><button class="btn small" data-act="holds" data-tip="holds">${S.showHolds ? 'Hide' : 'Show'} every "nothing to do" decision</button></div>`
    + (list.map(e => `<div class="ev ${e.sev}" data-act="ev" data-k="${e.k}" data-s="${esc(e.symbol || '')}"><span class="tm">${e.et}</span><span class="tx">${esc(e.text)}</span></div>`).join('') || '<div class="pad mute">Nothing but routine decisions so far.</div>');
}

function safety(S, d, K) {
  const list = d.events.filter(e => e.k <= K && ((e.kind === 'check' && !e.passed) || (e.kind === 'reconcile' && !e.ok) || e.kind === 'breaker' || e.kind === 'problem')).reverse();
  if (!list.length) return '<div class="pad okline">Nothing has been blocked and the books have always matched. Every order that a safety check stops will appear here as a card: what it tried, what stopped it, the evidence, and what to do.</div>';
  return '<div class="cards">' + list.map(e => {
    const bad = e.sev === 'bad';
    const title = e.kind === 'check' ? `${e.symbol} ${e.side} blocked` : e.kind === 'reconcile' ? 'The books did not match' : e.kind === 'breaker' ? 'Safety stop' : (e.symbol ? e.symbol + ': ' : '') + 'Problem';
    const tried = e.kind === 'check' ? `${e.side || ''} ${e.qty || ''} ${e.symbol || ''}` : e.kind === 'reconcile' ? 'the end-of-bar check that our records, the engine and the broker agree' : (e.symbol || 'the system');
    const stopped = (e.reasons && e.reasons.length ? e.reasons.join('; ') : e.text);
    const ev = (e.evidence || []).map(x => esc(JSON.stringify(x))).join('\n');
    const todo = bad ? 'Everything was cancelled and closed, and the run has stopped. Read the evidence, then set up a new session when you are ready.' : 'Nothing. This one order was skipped and the system carried on; that is the safety layer working.';
    return `<div class="card ${bad ? 'bad' : ''}" data-act="ev" data-k="${e.k}" data-s="${esc(e.symbol || '')}"><h4><span>${esc(title)}</span><span class="lab">${e.et} ET</span></h4>
      <div class="q">What it tried</div>${esc(tried)}<div class="q">What stopped it</div>${esc(stopped)}<div class="q">What you should do</div>${todo}
      ${ev ? `<details class="more"><summary>Evidence (recorded values)</summary><code>${ev}</code></details>` : ''}</div>`;
  }).join('') + '</div>';
}

function report(S, d, K) {
  const P = d.portfolio, A = (S.status || {}).audit, nSym = d.order.filter(s => d.symbols[s]).length, saf = safetyAsOf(d, K);
  const dec = d.events.filter(e => e.k <= K && e.kind === 'decision').length, chk = d.events.filter(e => e.k <= K && e.kind === 'check').length;
  return `<div class="pad"><h4 style="margin-top:0">Recap <span class="lab" style="text-transform:none">· written by plain code from the log, not by an AI</span></h4>
    <p>${d.dry ? 'Pretend' : 'Paper'} run on ${nSym} stock${nSym === 1 ? '' : 's'} with the ${esc(d.rule.name.toLowerCase())}: ${dec} decisions and ${P.trades[K]} finished trade${P.trades[K] === 1 ? '' : 's'}.
      Net <b class="${cls(P.net[K])}">${usd(P.net[K])} (${pct(P.net_pct[K])})</b> after about ${money(P.costs[K])} of costs, against <b class="${cls(P.hold[K])}">${usd(P.hold[K])} (${pct(P.hold_pct[K])})</b> for just holding.
      The safety layer ran ${chk} order checks and stopped ${saf.soft + saf.crit}${saf.halted ? '; the run ended in a safety halt.' : '.'}</p>
    <p><button class="btn" data-act="replay" data-tip="replaybtn">${icon('play')} Replay this run from the start</button></p>
    <h4>Independent audit</h4>${A ? `<p><b>${esc(A.verdict)}</b>${A.stale ? ' (the log has grown since)' : ''} · critical ${A.counts.critical}, high ${A.counts.high}, medium ${A.counts.medium}</p>${A.top.map(f => `<div class="ev bad"><span class="tx">${esc(f.severity)} · ${esc(f.message)}</span></div>`).join('') || '<p class="okline">No critical or high findings.</p>'}`
      : '<p class="mute">Not audited yet. The audit runs by itself when a run ends.</p>'}
    <h4>The brain</h4><p>${esc(d.rule.text)}</p>
    <p class="mute">A sandbox run is a check that the machinery is honest and safe. It is never evidence of profit.</p></div>`;
}

// ---------------------------------------------------------------- footer
export function foot(S) {
  const d = S.data, st = S.status || {}, tr = st.trials || {};
  const rule = d && S.rules ? S.rules.find(r => r.id === d.rule.id) : null;
  put($('foot'), [S.runId, d && d.etag, JSON.stringify(tr), rule && rule.id, st.audit && st.audit.verdict].join('~'), () => {
    const tested = rule && rule.tested ? `this brain tested at ${rule.tested.net_bp_day >= 0 ? '+' : '−'}${Math.abs(rule.tested.net_bp_day).toFixed(2)} bp a day after costs and ${rule.tested.passed ? 'passed' : 'did not pass'}` : '';
    return `<span data-tip="honesty"><b>Paper only · ${d && !d.dry ? 'paper' : 'pretend'} money · a sandbox is never evidence of profit</b></span>
      ${tested ? `<span data-tip="tested">${tested}</span>` : ''}
      ${Object.keys(tr).length ? `<span data-tip="trials" title="Every rule ever tested counts, because the more you try, the more likely one looks good by luck">trials used ${Object.entries(tr).map(([t, n]) => `${n} of 300 (${esc(t)})`).join(', ')}</span>` : ''}
      <span class="spacer"></span>${d && st.audit ? `<span data-tip="audit">audit ${esc(st.audit.verdict)}</span>` : ''}
      <span>charts by <a href="https://www.tradingview.com/" target="_blank" rel="noopener">TradingView</a> Lightweight Charts</span>
      <button class="btn small ghost" data-act="help" data-tip="help" title="How to read this screen (?)">${icon('help')} Help</button>`;
  });
}
