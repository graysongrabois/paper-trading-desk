// The Scout tab: what the Scout picked before each open, the four facts behind every pick, how complete its data was, and the scoreboard.
// Everything shown was logged by the Scout (logs/scout/); this file only draws it. Read-only: nothing here can change a watchlist or an order.
import { esc, icon } from './fmt.js';
import * as CT from './controls.js';
import * as OWN from './owner.js';

const $ = id => document.getElementById(id);
const FACTORS = [
  ['gap', 'Overnight gap', 'How far the price moved before the open, compared with yesterday\'s close'],
  ['relvol', 'Early volume', 'Shares traded before the open, against this stock\'s own usual amount at the same time'],
  ['sector', 'Sector vs market', 'The stock\'s sector fund against the whole market'],
  ['spread', 'Cost to trade', 'The measured half-spread for its price: cheaper ranks higher'],
];
const D = { days: [], day: null, detail: null, board: null, err: null, loaded: false, ver: 0, poll: null, scroll: 0, sig: '', lead: null, ck: '', busy: false, rm: null };
let ctx = null;

export const ver = () => D.ver;
const bump = () => { D.ver++; ctx && ctx.render(); };

export function init(c) {
  ctx = c;
  document.addEventListener('change', e => { if (e.target.id === 'scout-day') pick(e.target.value); if (e.target.id === 'scout-lead') { D.lead = e.target.value; D.ver++; ctx.render(); } });
  D.poll = setInterval(() => { if (ctx.S.tab === 'scout') load().catch(() => {}); }, 15000);
}

// ---------------------------------------------------------------- data
async function load(day = D.day) {
  let j;
  try { j = await ctx.api('/api/scout' + (day ? '?day=' + encodeURIComponent(day) : '')); }
  catch (e) { if (D.err !== String(e.message)) { D.err = String(e.message); bump(); } return; }
  const sig = JSON.stringify([j.selected, j.detail && j.detail.stamp, j.days.length, j.scoreboard.paired_days, j.detail && (j.detail.leads || []).map(l => [l.stamp, !!l.outcomes])]);
  const changed = sig !== D.sig || D.err;
  Object.assign(D, { days: j.days, day: j.selected, detail: j.detail, board: j.scoreboard, err: null, loaded: true, sig });
  if (changed) bump();
}
function pick(day) { if (day && day !== D.day) { D.day = day; D.sig = ''; load(day).catch(() => {}); } }

// ---------------------------------------------------------------- small formatters
const MINUS = '−';
const sg = (x, d = 1) => (x == null ? '—' : (x < 0 ? MINUS : '+') + Math.abs(x).toFixed(d));
const tone = x => (x == null || Math.abs(x) < 0.05 ? '' : x > 0 ? 'up' : 'down');
const dayLabel = d => { try { return new Date(d + 'T12:00:00').toLocaleDateString('en-US', { weekday: 'short', month: 'short', day: 'numeric' }); } catch (e) { return d; } };
const clock = asof => (asof ? String(asof).slice(11, 16) + ' ET' : '');
const nfmt = n => (n == null ? '—' : Number(n).toLocaleString('en-US'));

function value(key, r) {
  if (key === 'gap') return r.gap_pct == null ? null : `<span class="${tone(r.gap_pct)}">${sg(r.gap_pct)}%</span>`;
  if (key === 'relvol') return r.relvol == null ? null : `${r.relvol.toFixed(1)}× usual`;
  if (key === 'sector') return r.sector_vs_spy_pct == null ? null : `<span class="${tone(r.sector_vs_spy_pct)}">${sg(r.sector_vs_spy_pct)}%</span>${r.sector ? ` <span class="mute">${esc(r.sector_fund || '')}</span>` : ''}`;
  return r.half_spread_bp == null ? null : `${r.half_spread_bp.toFixed(1)} bp`;
}

// one factor row: a bar for the percentile rank among the day's eligible names, or a hatched "no data" bar when the fact was missing
function factorRow(key, name, r) {
  const part = (r.rank_parts || {})[key], v = value(key, r);
  const basis = key === 'sector' && r.sector_basis && v ? ` title="Measured over: ${esc(r.sector_basis)}"` : '';
  return `<div class="sc-f ${part == null ? 'miss' : ''}"${basis}><span class="sc-fn">${esc(name)}</span>
    <span class="sc-bar"><i style="width:${part == null ? 0 : Math.round(part * 100)}%"></i></span>
    <span class="sc-fv num">${part == null ? '<span class="mute">no data</span>' : v}</span></div>`;
}

const used = r => Object.keys(r.rank_parts || {}).length;

// ---------------------------------------------------------------- the overlay
function pickCard(r) {
  const n = used(r), thin = n <= 1;
  return `<article class="sc-card ${thin ? 'thin' : ''}">
    <header><span class="sc-rank num">#${r.rank}</span><b class="sc-sym">${esc(r.symbol)}</b>
      <span class="mute num">$${(+r.price).toFixed(2)}</span><span class="spacer"></span>
      <span class="sc-score num" title="Average of the available ranks, 0 to 100">${Math.round((r.score || 0) * 100)}</span></header>
    <div class="sc-scorebar"><i style="width:${Math.round((r.score || 0) * 100)}%"></i></div>
    <p class="sc-sent">${esc((r.sentence || '').replace(new RegExp('^' + r.symbol + ': '), ''))}</p>
    <div class="sc-fs">${FACTORS.map(([k, name]) => factorRow(k, name, r)).join('')}</div>
    ${thin ? `<div class="sc-warn">Scored on ${n} of 4 facts. ${n === 0 ? 'Nothing to rank on.' : 'The rest were missing, so this rank rests on one fact.'}</div>` : n < 4 ? `<div class="sc-note mute">Scored on ${n} of 4 facts.</div>` : ''}
    ${watchBtn(r.symbol, 'up', 'scout')}</article>`;
}

function coverage(d) {
  const c = d.coverage, n = c.n || 0;
  const rows = FACTORS.map(([k, name]) => {
    const have = c[k] || 0, share = n ? have / n : 0;
    return `<div class="sc-cov ${share < 0.5 ? 'low' : ''}"><span class="sc-fn">${esc(name)}</span><span class="sc-bar"><i style="width:${Math.round(share * 100)}%"></i></span>
      <span class="num">${nfmt(have)}<span class="mute"> of ${nfmt(n)}</span></span></div>`;
  }).join('');
  const low = FACTORS.filter(([k]) => n && (c[k] || 0) / n < 0.5).map(([, name]) => name.toLowerCase());
  return `<section class="sc-panel" data-tip="scout-coverage"><h3>Was the data there?</h3>${rows}
    ${low.length ? `<p class="sc-warn">Thin on this day: ${esc(low.join(', '))}. Picks lean on the facts that were available, so read the cards with that in mind.</p>`
      : '<p class="mute sc-small">All four facts were available for most names.</p>'}</section>`;
}

function funnel(d) {
  const step = (n, label, cls = '') => `<div class="sc-step ${cls}"><b class="num">${nfmt(n)}</b><span>${label}</span></div>`;
  return `<div class="sc-funnel" data-tip="scout-funnel">${step(d.n_universe, 'in the universe')}<span class="sc-arrow">${icon('fwd')}</span>${step(d.n_eligible, 'eligible')}<span class="sc-arrow">${icon('fwd')}</span>${step(d.n_picks, 'picked', 'hot')}
    <span class="sc-arrow dim">${icon('fwd')}</span>${step((d.control || []).length, 'random control', 'ctl')}</div>`;
}

function ranked(d) {
  const picked = new Set(d.picks.map(p => p.symbol));
  const rows = d.ranked.map(r => {
    const seg = FACTORS.map(([k, name]) => { const p = (r.rank_parts || {})[k]; return `<i class="${p == null ? 'x' : ''}" style="--v:${p == null ? 0 : p}" title="${esc(name)}: ${p == null ? 'no data' : Math.round(p * 100) + 'th percentile'}"></i>`; }).join('');
    return `<tr class="${picked.has(r.symbol) ? 'pk' : ''}"><td class="n mute">${r.rank}</td><td><b>${esc(r.symbol)}</b>${picked.has(r.symbol) ? ' <span class="tag held">PICKED</span>' : ''}</td>
      <td class="n num">${Math.round((r.score || 0) * 100)}</td><td><span class="sc-seg">${seg}</span></td><td class="n num">${r.gap_pct == null ? '<span class="mute">—</span>' : `<span class="${tone(r.gap_pct)}">${sg(r.gap_pct)}%</span>`}</td>
      <td class="n num">${r.relvol == null ? '<span class="mute">—</span>' : r.relvol.toFixed(1) + '×'}</td><td class="n num">${r.sector_vs_spy_pct == null ? '<span class="mute">—</span>' : `<span class="${tone(r.sector_vs_spy_pct)}">${sg(r.sector_vs_spy_pct)}%</span>`}</td>
      <td class="n num">${r.half_spread_bp == null ? '—' : r.half_spread_bp.toFixed(1)}</td></tr>`;
  }).join('');
  return `<section class="sc-panel" data-tip="scout-ranked"><h3>The ranking <span class="mute">top ${d.ranked.length} of ${nfmt(d.n_eligible)}</span></h3>
    <div class="sc-tw"><table><tr><th class="n">#</th><th>Stock</th><th class="n">Score</th><th>Four ranks</th><th class="n">Gap</th><th class="n">Volume</th><th class="n">Sector</th><th class="n">Spread bp</th></tr>${rows}</table></div></section>`;
}

function side(d) {
  const ctl = (d.control || []).map(r => `<li><b>${esc(r.symbol)}</b> <span class="mute num">$${(+r.price).toFixed(2)} · rank ${r.rank} of ${nfmt(d.n_eligible)}</span></li>`).join('');
  const ex = (d.excluded || []).map(g => `<li><span class="num">${g.n}</span> ${esc(g.reason)} <span class="mute">${esc(g.examples.slice(0, 3).join(', '))}${g.n > 3 ? '…' : ''}</span></li>`).join('');
  const w = d.weights || {}, pl = d.price_limits || [];
  return `<section class="sc-panel" data-tip="scout-control"><h3>Random control group</h3>
      <p class="mute sc-small">${esc(d.control_rule || '')}. The scoreboard later asks whether the picks did better than these.</p><ul class="sc-list">${ctl || '<li class="mute">none</li>'}</ul></section>
    <section class="sc-panel" data-tip="scout-excluded"><h3>Left out</h3><ul class="sc-list">${ex || '<li class="mute">nothing</li>'}</ul></section>
    <section class="sc-panel" data-tip="scout-settings"><h3>How this run was set up</h3><div class="kvs">
      <span>Weights</span><span>gap ${Math.round((w.gap || 0) * 100)} · volume ${Math.round((w.relvol || 0) * 100)} · sector ${Math.round((w.sector || 0) * 100)} · spread ${Math.round((w.spread || 0) * 100)}</span>
      <span>Price filter</span><span>$${pl[0] ?? '?'} to $${pl[1] ?? '?'}</span><span>Pre-open window</span><span>${esc(d.window_et || '—')} ET</span>
      <span>Data</span><span>${esc(d.source || '—')}</span><span>Took</span><span>${d.seconds != null ? d.seconds.toFixed(0) + ' s' : '—'}</span><span>Version</span><span>${esc(d.version || '—')}</span></div></section>`;
}

function board(b) {
  if (!b) return '';
  const n = b.paired_days || 0, need = b.min_paired_days || 20, pct = Math.min(100, Math.round(100 * n / need));
  let body;
  if (b.error) body = `<p class="warn">The scoreboard could not be read: ${esc(b.error)}</p>`;
  else if (!b.enough) {
    body = `<p>Not enough data yet. No difference is shown until ${need} days have been rehearsed twice: once on the Scout's picks and once on a random control group.</p>
      <div class="sc-prog"><span class="sc-bar"><i style="width:${pct}%"></i></span><span class="num">${n} of ${need} paired days</span></div>
      <p class="mute sc-small">Make more days with <code>.venv/bin/python scripts/rehearse_many.py --scout --days 10</code>. ${b.pairs_without_control ? `${b.pairs_without_control} Scout run${b.pairs_without_control === 1 ? '' : 's'} so far had no control run.` : ''}</p>`;
  } else {
    const hold = b.mean_diff_hold_bp_per_name == null ? '' :
      `<p><b>Held all day instead</b> (buy at the engine's first bar, sell at the close): picks minus control <b class="num ${tone(b.mean_diff_hold_bp_per_name)}">${sg(b.mean_diff_hold_bp_per_name, 1)} bp</b> a name a day; picks better on <b>${b.days_picked_better_hold}</b> of ${n} days. This judges the picker without the 5-minute rule's exits.</p>`;
    const bear = !b.bearish_days ? '' :
      `<p><b>The bearish ban, tested</b> on ${b.bearish_days} days with a third group (names the Scout refused as bearish): held all day they made <b class="num ${tone(b.mean_bearish_hold_bp_per_name)}">${sg(b.mean_bearish_hold_bp_per_name, 1)} bp</b> a name a day, against picks ${sg(b.mean_picked_hold_bp_per_name, 1)} and control ${sg(b.mean_control_hold_bp_per_name, 1)}; on the 5-minute rule ${sg(b.mean_bearish_bp_per_name, 1)} bp.</p>`;
    body = `<div class="sc-big"><b class="num ${tone(b.mean_diff_bp_per_name)}">${sg(b.mean_diff_bp_per_name, 2)} bp</b><span class="mute">picked minus control, per name per day, after costs (the 5-minute rule)</span></div>
      <p>The picks did better on <b>${b.days_picked_better}</b> of <b>${n}</b> days.</p>${hold}${bear}<p class="mute sc-small">A description of one setting of one picker on one stretch of days, not evidence of an edge. A negative number means random names from the same eligible pool did better than the ranking.</p>`;
  }
  return `<section class="sc-panel" data-tip="scout-board"><h3>Scoreboard: picked vs random</h3>${body}</section>`;
}


// ---------------------------------------------------------------- your controls (watchlist; the per-stock controls are not built yet)
const cons = () => ((ctx.S.status || {}).console) || {};
const wl = () => cons().watchlist || [];
const stopped = () => (cons().status || 'STOPPED') === 'STOPPED';
const editable = () => ['STOPPED', 'RUNNING', 'PAUSED'].includes(cons().status || 'STOPPED');      // the list can change while the session runs too
const LOCK = 'The session is ending, so the list cannot change now.';

function watchBtn(sym, direction, src) {
  if (direction === 'down') return `<div class="sc-act mute sc-small">The desk only buys, so a stock expected to fall is not offered for the watchlist.</div>`;
  const on = wl().includes(sym), ok = editable() && !D.busy;
  return `<div class="sc-act" data-tip="scout-add">${on
    ? `<button class="btn small on" data-act="scout-unwatch" data-s="${esc(sym)}" ${ok ? '' : 'disabled'} title="${ok ? 'Take it off the runner\'s watchlist' : esc(LOCK)}">✓ On the watchlist · Remove</button>`
    : `<button class="btn small" data-act="scout-watch" data-s="${esc(sym)}" data-src="${esc(src)}" ${ok ? '' : 'disabled'} title="${ok ? 'Add it to the runner\'s watchlist (checked against live prices). The runner picks it up within about 20 seconds once the session runs.' : esc(LOCK)}">+ Add to the watchlist</button>`}</div>`;
}

function controlsPanel(d) {
  const L = (d.leads || []).find(x => x.stamp === D.lead) || (d.leads || [])[0];
  const lead = L ? (L.report.picks || []).filter(p => p.direction === 'up' || !p.direction).map(p => p.symbol) : [];
  const scout = d.picks.map(p => p.symbol);
  const ok = editable() && !D.busy, list = wl();
  const bulk = (which, label, syms) => { const add = syms.filter(x => !list.includes(x)); return `<button class="btn small" data-act="scout-watch-all" data-which="${which}" ${ok && add.length ? '' : 'disabled'}
    title="${add.length ? 'Add ' + esc(add.join(', ')) : 'All of these are already on the list'}">+ ${label} (${add.length})</button>`; };
  const chips = list.map(x => `<span class="sc-chip"><b>${esc(x)}</b><button data-act="scout-unwatch" data-s="${esc(x)}" ${ok ? '' : 'disabled'} aria-label="Remove ${esc(x)}" title="${ok ? 'Remove' : esc(LOCK)}">${icon('x')}</button></span>`).join('');
  const status = cons().status || 'STOPPED', run = OWN.isLive(ctx.S);
  const ask = D.rm ? `<div class="sc-rm">Take <b>${esc(D.rm)}</b> off the list. You hold it now. The machine will not buy it again today.
      <button class="btn small" data-act="scout-rm-keep">Keep the position until the close</button><button class="btn small danger" data-act="scout-rm-sell">Sell it now</button><button class="btn small" data-act="scout-rm-cancel">Cancel</button></div>` : '';
  const rows = !run ? '' : `<div class="sc-k">Your call on each stock <span class="mute">logged as a user override</span></div>
    <div class="sc-own">${list.map(x => `<div class="sc-orow"><b>${esc(x)}</b>${OWN.isHeld(ctx.S, x) ? '<span class="tag held">HELD</span>' : '<span class="mute">not held</span>'}${OWN.badge(ctx.S, x)}${OWN.buttons(ctx.S, x)}</div>`).join('') || '<span class="mute">Add a stock first.</span>'}</div>`;
  const lockLine = stopped() ? 'The session is stopped, so you can change the list. Nothing trades until you press Start.'
    : editable() ? `The session is ${esc(status.toLowerCase())}. You can add or remove stocks now; the runner picks up the change within about 20 seconds. A stock you take off gets no new buys.`
    : `The session is ${esc(status.toLowerCase().replace('_', ' '))}. ${esc(LOCK)}`;
  return `<section class="sc-panel sc-ctl" data-tip="scout-controls"><h3>Your controls <span class="mute">what you can do with these names</span></h3>
    <div class="sc-k">The watchlist: the stocks the runner follows <span class="mute num">${list.length} of 30</span></div>
    <div class="sc-chips">${chips || '<span class="mute">Empty. Add names from the cards below.</span>'}</div>${ask}
    <p class="sc-lock ${editable() ? '' : 'sc-warn'}">${lockLine}</p>
    <div class="sc-bulk">${lead.length ? bulk('lead', 'Add the Lead\'s buy picks', lead) : ''}${bulk('scout', 'Add the rule-based Scout\'s picks', scout)}</div>${rows}
    <div class="sc-can" data-tip="scout-coming">
      <div><span class="tag buy">WORKS NOW</span> <b>Sell now</b> (about 20 seconds, same safety checks), <b>Hold</b> (the rule's exit is refused; the 15:55 close, the end-of-day close-out and the safety stops still sell), <b>Never buy</b> (no new buys of that stock), and <b>No new buys</b> for everything: the Pause button in the top bar. Each call is a logged <b>user override</b>. <b>Buy now</b> (one share, every safety check, then held until you lift it) and <b>overnight holds</b> are in the Positions tab.</div>
      ${run ? '' : '<div class="mute sc-small">The per-stock buttons appear here once a session is running or paused.</div>'}
    </div></section>`;
}

async function change(next, source, removed) {
  if (D.busy) return;
  if (next.length > 30) { ctx.toast('The watchlist holds at most 30 stocks.', 'warn'); return; }
  if (!next.length) { ctx.toast('The list cannot be emptied from here. Use Stocks in the top bar.', 'warn'); return; }
  D.busy = true; D.ver++; ctx.render();
  const r = await CT.setWatchlist(next, source, removed);
  D.busy = false; D.ver++; ctx.toast(r.message, r.ok ? 'ok' : 'bad'); ctx.render();
}

// ---------------------------------------------------------------- the Lead agent's report
const DIR = { up: ['UP', 'up', 'a candidate to buy'], down: ['DOWN', 'down', 'the desk would avoid it'], unclear: ['UNCLEAR', '', 'could go either way'] };
const CONF = [['event_real', 'The event is real'], ['exposure', 'The company is exposed'], ['impact_size', 'The impact is big'], ['not_priced_in', 'Not already priced in'], ['timing', 'The timing is right']];
const LEVEL = { low: 1, medium: 2, high: 3 };
const TIER = { held: 'HELD', watch: 'WATCHLIST', carried: 'FROM LAST LOOK', news: 'NEWS', quant: 'UNUSUAL ACTIVITY' };
const STANCE = { hold: 'HOLD', watch_closely: 'WATCH CLOSELY', exit: 'EXIT' };
const etTime = iso => { try { return new Date(iso).toLocaleString('en-US', { timeZone: 'America/New_York', weekday: 'short', hour: '2-digit', minute: '2-digit', hour12: false }); } catch (e) { return ''; } };
const bp = x => (x == null ? '—' : sg(x, 0) + ' bp');
const ver2 = L => String(L.prompt_version || '').replace(/^lead_/, '').split('_')[0];
const lookLabel = L => `${ver2(L)} · ${String(L.asof_et || '').slice(11, 16)}${L.look && L.look.index > 1 ? ' · follow-up look' : ''}`;

function confBlock(c) {
  return `<div class="sc-conf" data-tip="scout-confidence">${CONF.map(([k, name]) => { const n = LEVEL[(c || {})[k]] || 0;
    return `<div class="sc-cf"><span>${esc(name)}</span><span class="sc-pips l${n}" title="${esc((c || {})[k] || 'not given')}"><i></i><i></i><i></i></span></div>`; }).join('')}</div>`;
}

function leadCard(p, L) {
  const d = DIR[p.direction] || ['—', '', ''], hl = L.headlines || {};
  const o = ((L.outcomes || {}).lead || {}).names || [], x = o.find(n => n.symbol === p.symbol);
  const ev = (p.evidence || []).map(e => { const h = hl[e.article_id]; return `<li><span class="mute num">${h ? esc(etTime(h.created_at)) : ''}</span> ${h ? esc(h.headline) : '<span class="mute">headline not on file</span>'}<div class="mute sc-why">${esc(e.why)}</div></li>`; }).join('');
  const after = !x ? '' : x.sign === 0 ? '<div class="sc-after"><span class="tag">AFTER THE DAY</span> <span class="mute">not scored (unclear direction); moved ' + bp(x.ret_bp) + '</span></div>'
    : `<div class="sc-after"><span class="tag">AFTER THE DAY</span> <span class="num ${tone(x.signed_bp)}">${bp(x.signed_bp)}</span><span class="mute"> open to close${x.sign < 0 ? ' as a short' : ''}</span>
       <span class="mute">· vs market</span> <span class="num ${tone(x.vs_spy_bp)}">${bp(x.vs_spy_bp)}</span></div>`;
  return `<article class="sc-card sc-lc">
    <header>${p.rank ? `<span class="sc-rank num" title="The agent's conviction order: 1 is strongest">#${p.rank}</span>` : ''}<b class="sc-sym">${esc(p.symbol)}</b><span class="tag sc-dir ${d[1]}" title="${esc(d[2])}">${d[0]}</span><span class="tag">${esc(p.basis)}</span><span class="tag">${esc(p.horizon)}</span>${(L.tiers || {})[p.symbol] ? `<span class="tag ai" title="Where the name came from in the agent's priority order">${esc(TIER[L.tiers[p.symbol]] || L.tiers[p.symbol])}</span>` : ''}</header>
    <p class="sc-thesis">${esc(p.thesis)}</p>
    <div class="sc-k">What happened</div><p>${esc(p.catalyst)}</p>
    <div class="sc-k">Evidence</div><ul class="sc-ev">${ev || '<li class="mute">no headline cited (a quant-based pick)</li>'}</ul>
    ${p.second_order ? `<div class="sc-k">Knock-on effects</div><p>${esc(p.second_order)}</p>` : ''}
    <div class="sc-k">The case against</div><p>${esc(p.counter_evidence)}</p>
    <div class="sc-k">Wrong if</div><p>${esc(p.invalidation)}</p>
    ${p.watch_for_at_open ? `<div class="sc-k">Watch at the open</div><p>${esc(p.watch_for_at_open)}</p>` : ''}
    ${p.data_gaps ? `<div class="sc-k">What is missing</div><p class="mute">${esc(p.data_gaps)}</p>` : ''}
    ${confBlock(p.confidence)}${after}${watchBtn(p.symbol, p.direction, 'lead')}</article>`;
}

function leadBoard(L) {
  const O = L.outcomes; if (!O) return `<p class="mute sc-small" data-tip="scout-outcomes">Not scored yet. After the close: <code>.venv/bin/python scripts/run_lead.py --day ${esc(D.day)} --outcomes</code></p>`;
  const row = (name, g, tipc) => `<tr><td>${name}</td><td class="n num">${g.n}${g.n_listed != null && g.n_listed !== g.n ? `<span class="mute"> of ${g.n_listed}</span>` : ''}</td><td class="n num ${tone(g.mean_net_bp)}">${bp(g.mean_net_bp)}</td>
    <td class="mute">${g.names.map(n => n.sign === 0 ? `<span title="unclear direction: listed, not scored">(${esc(n.symbol)} ${sg(n.ret_bp, 0)})</span>` : esc(n.symbol) + ' ' + sg(n.signed_bp, 0) + (n.sign < 0 ? ' short' : '')).join(' · ')}</td></tr>`;
  return `<div class="sc-ob" data-tip="scout-outcomes"><div class="sc-k"><span class="tag">AFTER THE DAY</span> The agent never saw this. Open to close, after cost.</div>
    <div class="sc-tw"><table><tr><th>Group</th><th class="n">Names</th><th class="n">Average</th><th>Each name (bp, open to close, in the call's direction)</th></tr>
      ${row('Lead agent', O.lead)}${O.lead_top3 ? row('Lead top 3 by its own rank', O.lead_top3) : ''}${row('Rule-based Scout picks', O.scout)}${row('Random control', O.control)}${row('Lead passed over', O.passed_over)}
      <tr><td>The market (SPY)</td><td class="n num">1</td><td class="n num ${tone(O.spy_bp)}">${bp(O.spy_bp)}</td><td class="mute">before cost</td></tr></table></div>
    <p class="mute sc-small">${esc(O.note)}</p></div>`;
}

function leadSection(d) {
  const leads = d.leads || [];
  if (!leads.length) return `<section class="sc-panel sc-lead" data-tip="scout-lead"><h3>Lead agent <span class="mute">AI, reads headlines</span></h3><p class="mute">No Lead report for this day. <code>.venv/bin/python scripts/run_lead.py --day ${esc(d.day)}</code></p></section>`;
  const L = leads.find(x => x.stamp === D.lead) || leads[0], R = L.report || { picks: [], passed_over: [], market_context: '' }, nw = L.news || {};
  const picker = leads.length > 1 ? `<select id="scout-lead" class="sel" aria-label="Report version">${leads.map(x => `<option value="${esc(x.stamp)}" ${x.stamp === L.stamp ? 'selected' : ''}>${esc(lookLabel(x))} · $${(x.cost_usd || 0).toFixed(2)} · ${(x.report || { picks: [] }).picks.length} picks</option>`).join('')}</select>` : '';
  const notice = ver2(L) === 'v1' ? 'First version of the instructions. It had no direction field, so every pick is scored as a buy.'
    : ver2(L) === 'v2' ? 'Second version of the instructions. It was changed after the first version\'s day-level results had been seen, so its scores are not clean evidence.'
    : 'Third version: held names and the watchlist first, unusual price and volume activity, a conviction rank. It was fixed before the 8-day holdout test (notes/LEAD_EVAL_PREREGISTRATION_2026-11-07.md). A day that is in that test still describes one day, not an edge.';
  const follow = L.look && L.look.index > 1;
  const held = (R.held_review || []).map(h => `<li><b>${esc(h.symbol)}</b> <span class="tag">${esc(STANCE[h.stance] || h.stance)}</span> <span class="mute">${esc(h.what_changed || '')} ${esc(h.why || '')}</span></li>`).join('');
  const passed = (R.passed_over || []).map(q => { const x = (((L.outcomes || {}).passed_over || {}).names || []).find(n => n.symbol === q.symbol);
    return `<li><b>${esc(q.symbol)}</b> <span class="mute">${esc(q.why)}</span>${x ? ` <span class="tag">AFTER THE DAY</span> <span class="num ${tone(x.ret_bp)}">${bp(x.ret_bp)}</span>` : ''}</li>`; }).join('');
  return `<section class="sc-panel sc-lead" data-tip="scout-lead"><h3>Lead agent <span class="mute">AI that reads the overnight headlines and the Scout's table</span><span class="spacer"></span>${picker}</h3>
    <div class="sc-meta mute"><span>${esc(L.model)} · effort ${esc(L.effort)}</span><span>$${(L.cost_usd || 0).toFixed(3)} · ${L.seconds ?? '?'} s</span><span>${nfmt(nw.n_articles)} headlines read, ${nfmt(nw.n_names_with_news)} names with news, ${nfmt(nw.n_names_shown)} shown</span><span>newest ${esc(etTime(nw.newest_headline))} ET</span>${follow ? `<span class="tag ai" title="A follow-up look reads only what was published since the last look">NEW SINCE ${esc(etTime(L.look.since).split(' ').pop())}: ${nfmt(nw.n_articles)} of ${nfmt(nw.n_articles_total)}</span>` : ''}${L.est_input_tokens ? `<span>about ${nfmt(L.est_input_tokens)} tokens in</span>` : ''}</div>
    ${nw.truncated ? '<p class="sc-warn">The headline read hit its size cap: the newest headlines may be missing.</p>' : ''}
    ${L.status !== 'ok' ? `<p class="sc-warn">This run did not finish: ${esc(L.status)} ${esc(L.note || '')}</p>` : ''}
    <p class="sc-ctx">${esc(R.market_context)}</p><p class="sc-label">${esc(notice)}</p>
    ${(L.violations || []).length ? `<p class="sc-warn" title="${esc(L.violations.join('\n'))}">${L.violations.length} claim${L.violations.length === 1 ? '' : 's'} removed because the input did not support ${L.violations.length === 1 ? 'it' : 'them'} (hover for the list).</p>` : ''}
    ${held ? `<div class="sc-k" data-tip="scout-held">Held positions: the agent's review</div><ul class="sc-list sc-pass">${held}</ul>` : ''}
    <div class="sc-grid sc-lgrid">${R.picks.map(p => leadCard(p, L)).join('') || '<p class="mute">It picked nothing. That is a valid answer.</p>'}</div>
    ${passed ? `<div class="sc-k" data-tip="scout-passed">Looked at, then passed over</div><ul class="sc-list sc-pass">${passed}</ul>` : ''}
    ${leadBoard(L)}</section>`;
}

function paint() {
  let o = $('scoutview');
  if (!o) { o = document.createElement('div'); o.id = 'scoutview'; $('chartwrap').appendChild(o); }
  if (!o.hidden && o._v === D.ver) return;                                          // nothing changed: leave the DOM (and the open dropdown) alone
  o.hidden = false; o._v = D.ver;
  const keep = o.scrollTop;
  const d = D.detail;
  let h = `<div class="sc-head" data-tip="scout-status"><span class="lab">Scout</span><span class="tag ai">SHADOW · PROPOSES ONLY</span>`;
  if (D.days.length) {
    h += `<select id="scout-day" class="sel" aria-label="Day">${D.days.map(x => `<option value="${esc(x.day)}" ${x.day === D.day ? 'selected' : ''}>${esc(dayLabel(x.day))}</option>`).join('')}</select>`;
    if (d) h += `<span class="mute num">picks as of ${esc(clock(d.asof_et))}</span>`;
  }
  h += `<span class="spacer"></span><button class="tbtn" data-act="scout-close" title="Close the Scout view" aria-label="Close">${icon('x')}</button></div>`;
  if (D.err) h += `<div class="sc-body"><p class="warn">The Scout view could not load: ${esc(D.err)}.</p><p class="mute">If the cockpit was started before this tab existed, restart it (./scripts/start_cockpit.sh).</p></div>`;
  else if (!D.loaded) h += '<div class="sc-body mute">Loading…</div>';
  else if (!d) h += `<div class="sc-body"><div class="sc-empty"><h3>The Scout has not run yet</h3><p>It ranks the whole universe before the open and proposes 5 to 8 names, each with one plain sentence.</p>
      <p class="mute"><code>.venv/bin/python scripts/run_scout.py</code></p></div>${board(D.board)}</div>`;
  else {
    h += `<div class="sc-body">${controlsPanel(d)}${leadSection(d)}<h2 class="sc-h2">Rule-based Scout <span class="mute">no AI: four plain facts, ranked</span></h2><p class="sc-label">${esc(d.label || '')}</p>${funnel(d)}
      <div class="sc-grid" data-tip="scout-picks">${d.picks.map(pickCard).join('')}</div>
      <div class="sc-legend mute">Each bar is the stock's rank among the ${nfmt(d.n_eligible)} eligible names (full bar = top of the list). A missing fact is left out and the others are re-weighted.</div>
      <div class="sc-row">${coverage(d)}${board(D.board)}</div>${ranked(d)}<div class="sc-row sc-row3">${side(d)}</div></div>`;
  }
  o.innerHTML = h; o.scrollTop = keep;
}

function hide() { const o = $('scoutview'); if (o) o.hidden = true; }

// ---------------------------------------------------------------- the dock tab (a one-line summary; the detail is above)
export function tab(S) {
  if (D.err) return `<div class="pad"><p class="warn">The Scout tab could not load: ${esc(D.err)}.</p></div>`;
  if (!D.loaded) return '<div class="pad mute">Loading…</div>';
  const b = D.board || {}, d = D.detail;
  const chips = D.days.slice(0, 12).map(x => `<button class="dv-chip ${x.day === D.day ? 'sel' : ''}" data-act="scout-day" data-day="${esc(x.day)}">${esc(dayLabel(x.day))}</button>`).join('');
  return `<div class="sc-dock"></div><div class="sumline" data-tip="scout-status"><span class="lab">Scout (shadow: proposes only)</span>
      ${d ? `<span><b>${d.picks.length}</b> picks for ${esc(dayLabel(d.day))}: ${d.picks.map(p => `<b>${esc(p.symbol)}</b>`).join(' ')}</span>` : '<span class="mute">no Scout run yet</span>'}
      ${(d && (d.leads || [])[0]) ? `<span>Lead agent (${esc(ver2(d.leads[0]))}): <b>${(d.leads[0].report || { picks: [] }).picks.map(p => esc(p.symbol)).join(' ') || 'no picks'}</b></span>` : ''}
      <span class="mute">scoreboard: ${b.paired_days ?? 0} of ${b.min_paired_days ?? 20} paired days${b.enough ? '' : ' (not enough yet)'}</span></div>
    ${chips ? `<div class="pad dv-chips">${chips}</div>` : ''}`;
}

// ---------------------------------------------------------------- wiring
export function sync(S) {
  if (S.tab !== 'scout') { hide(); return; }
  const c = (S.status || {}).console || {}, ck = (c.status || '') + '|' + (c.watchlist || []).join(',') + '|' + OWN.ver(S);
  if (ck !== D.ck) { D.ck = ck; D.ver++; }                                          // the session was started or stopped, or the list changed (here or in the top bar)
  if (!D.loaded && !D.err) load().catch(() => {});
  paint();
}

export function handle(act, el) {
  switch (act) {
    case 'scout-day': pick(el.dataset.day); return true;
    case 'scout-close': ctx.S.tab = 'positions'; ctx.render(); return true;
    case 'scout-watch': change([...wl(), el.dataset.s].filter((x, i, a) => a.indexOf(x) === i), el.dataset.src || 'scout'); return true;
    case 'scout-unwatch': {
      const x = el.dataset.s;
      if (OWN.isLive(ctx.S) && OWN.isHeld(ctx.S, x)) { D.rm = x; D.ver++; ctx.render(); return true; }      // you hold it: ask what to do with the position first
      change(wl().filter(y => y !== x), 'scout_tab'); return true;
    }
    case 'scout-rm-cancel': D.rm = null; D.ver++; ctx.render(); return true;
    case 'scout-rm-keep': case 'scout-rm-sell': { const x = D.rm; D.rm = null; change(wl().filter(y => y !== x), 'scout_tab', act === 'scout-rm-sell' ? 'sell' : 'keep'); return true; }
    case 'scout-watch-all': {
      const d = D.detail || {}, L = (d.leads || []).find(x => x.stamp === D.lead) || (d.leads || [])[0];
      const syms = el.dataset.which === 'lead' ? (L ? L.report.picks.filter(p => p.direction === 'up' || !p.direction).map(p => p.symbol) : []) : (d.picks || []).map(p => p.symbol);
      change([...wl(), ...syms].filter((x, i, a) => a.indexOf(x) === i), el.dataset.which); return true;
    }
    default: return false;
  }
}
