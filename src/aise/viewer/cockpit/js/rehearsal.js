// Rehearsal days: pick a batch, step through its days oldest first. The books and the equity lines are drawn only up to the day you are on.
import { $, api, esc, bp, usd, cls, chrome, initPanels, equityChart, legend, etClock, BOOKS } from './ds.js';

chrome('rehearsal');
initPanels();

const S = { batches: [], id: new URLSearchParams(location.search).get('batch'), b: null, i: 0 };

async function init() {
  const j = await api('/api/batches');
  S.batches = j.batches;
  if (!S.batches.length) { $('batchinfo').textContent = 'No rehearsal runs yet.'; $('daytable').innerHTML = $('daysessions').innerHTML = '<div class="empty">No rehearsal days yet.</div>'; return; }
  if (!S.id || !S.batches.some(b => b.id === S.id)) S.id = S.batches[0].id;
  $('batchsel').innerHTML = S.batches.map(b => `<option value="${esc(b.id)}" ${b.id === S.id ? 'selected' : ''}>${esc(b.first_day)} → ${esc(b.last_day)} · ${b.days} day${b.days === 1 ? '' : 's'} · ${esc(b.rule || '?')} · ${b.scout ? 'Scout picks' : b.symbols.length + ' stocks'}</option>`).join('');
  $('batchsel').onchange = e => { S.id = e.target.value; load(); };
  $('prev').onclick = () => show(S.i - 1); $('next').onclick = () => show(S.i + 1);
  document.addEventListener('keydown', e => { if (e.target.closest('select')) return; if (e.key === 'ArrowLeft') show(S.i - 1); else if (e.key === 'ArrowRight') show(S.i + 1); });
  await load();
}

async function load() {
  history.replaceState(null, '', '/rehearsal?batch=' + encodeURIComponent(S.id));
  S.b = await api('/api/batch?id=' + encodeURIComponent(S.id));
  const info = S.batches.find(b => b.id === S.id);
  $('batchinfo').textContent = `${S.b.scout ? 'Scout picks, different each day (' + S.b.symbols.length + ' names in all)' : S.b.symbols.join(', ')} · ${S.b.note}`;
  S.i = Math.max(0, S.b.days.length - 1);
  show(S.i);
}

async function show(i) {
  const days = S.b.days; S.i = Math.max(0, Math.min(days.length - 1, i));
  const d = days[S.i];
  $('daylab').textContent = `day ${d.n} of ${days.length} · ${d.day} · ${d.kind}`;
  $('prev').disabled = S.i === 0; $('next').disabled = S.i === days.length - 1;
  $('chips').innerHTML = days.map((x, k) => `<button class="chip ${x.kind.toLowerCase()} ${k === S.i ? 'cur' : ''}" data-i="${k}" type="button" title="${esc(x.day)} · ${x.kind}">${x.n}</button>`).join('');
  $('chips').querySelectorAll('.chip').forEach(c => { c.onclick = () => show(+c.dataset.i); });
  // equity only up to the day we are on
  const upto = {};
  for (const [k] of BOOKS) {
    const c = S.b.curves[k], pts = c.points.filter(p => p.day <= d.day);
    upto[k] = { ...c, points: pts, trades: pts.length, total_bp: pts.length ? pts[pts.length - 1].cum_bp : 0, cost_bp: c.cost_bp };
  }
  await equityChart($('equity'), upto);
  $('eqlegend').innerHTML = legend({ ...upto, ...Object.fromEntries(BOOKS.map(([k]) => [k, { ...upto[k], cost_bp: costUpTo(k, d.day) }])) });
  const rows = BOOKS.map(([k, name, css]) => { const b = d.books[k];
    return `<tr><td><i class="dot" style="background:${css}"></i>${esc(name)}</td><td class="n ${cls(b.trades ? b.net_bp : 0)}">${b.trades ? bp(b.net_bp) : '—'}</td><td class="n">${b.trades}</td><td class="n">${b.cost_bp.toFixed(1)} bp</td><td class="n ${cls(d.cum_bp[k])}">${bp(d.cum_bp[k], 0)}</td></tr>`; }).join('');
  $('daytable').innerHTML = `<table><tr><th>Book</th><th class="n">Result</th><th class="n">Trades</th><th class="n">Costs</th><th class="n">Total so far</th></tr>${rows}</table>
    <div class="body mute">Engine's own run for this day: <b class="${cls(d.engine_net_usd)} n">${d.engine_net_usd == null ? '—' : usd(d.engine_net_usd)}</b> on ${d.engine_trades ?? '—'} trades (pretend money, 1 share each) · audit <b>${esc(d.audit || 'unknown')}</b> · ${d.kind === 'EXAM' ? 'an exam day: look once' : 'a practice day'}</div>`;
  $('daysessions').innerHTML = d.sessions.length ? `<table><tr><th>As of (ET)</th><th>Stock</th><th>Why it looked</th><th>Verdict</th><th class="n">ML only</th><th class="n">Plan</th><th>Reason</th></tr>${d.sessions.map(s => `
    <tr class="click" data-run="${esc(d.run_id)}" data-sym="${esc(s.symbol)}" data-id="${s.id}"><td class="n">${esc(etClock(s.asof_ts))}</td><td><b>${esc(s.symbol)}</b></td>
    <td>${s.ml_bought ? '<span class="tag buy">ML BUY</span>' : '<span class="mute">routine look</span>'}</td>
    <td><span class="tag ${s.action === 'buy' ? 'buy' : s.action === 'pass' ? 'pass' : ''}">${esc((s.action || s.status || 'open').toUpperCase())}</span> <span class="mute">${esc(s.confidence || '')}</span></td>
    <td class="n ${cls(s.ml_net_bp)}">${s.scored && s.ml_net_bp != null ? bp(s.ml_net_bp) : '<span class="mute">—</span>'}</td>
    <td class="n ${cls(s.plan_net_bp)}">${s.scored && s.plan_net_bp != null ? bp(s.plan_net_bp) : '<span class="mute">—</span>'}</td><td class="ell mute" title="${esc(s.reason)}">${esc(s.reason)}</td></tr>`).join('')}</table>`
    : '<div class="empty">The analyst ran no sessions on this day.</div>';
  $('daysessions').querySelectorAll('tr.click').forEach(r => { r.onclick = () => { location.href = `/stock?run=${encodeURIComponent(r.dataset.run)}&symbol=${encodeURIComponent(r.dataset.sym)}&session=${r.dataset.id}`; }; });
}

function costUpTo(k, day) { const c = S.b.curves[k]; return S.b.days.filter(x => x.day <= day).reduce((a, x) => a + x.books[k].cost_bp, 0); }

init().catch(e => { $('batchinfo').textContent = 'Could not load: ' + e.message; });
