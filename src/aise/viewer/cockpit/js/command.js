// Command: equity per shadow book, today's P&L with trades and costs, and the live desk feed (the analyst's tool calls, words and plans).
import { $, api, esc, bp, usd, cls, chrome, initPanels, equityChart, legend, planBlock, etClock, BOOKS } from './ds.js';

chrome('command');
initPanels();

const cards = new Map();          // session id -> {sig, el}
let after = 0, sigEq = '';

async function loadCommand() {
  const c = await api('/api/command');
  const sig = JSON.stringify([c.books, c.today, c.engine, c.counts]);
  renderDesk(c);
  if (sig === sigEq) return;
  sigEq = sig;
  await equityChart($('equity'), c.books);
  $('eqlegend').innerHTML = legend(c.books);
  $('eqnote').textContent = `${c.days.length} day${c.days.length === 1 ? '' : 's'} · unit: ${c.unit}${c.enough ? '' : ' · too few sessions for a comparison'}`;
  renderToday(c);
}

function renderDesk(c) {
  const d = c.desk || {};
  $('deskstate').innerHTML = d.alive ? `<span class="up">● desk running</span> · ${d.sessions_today_utc ?? 0}/${d.max_sessions ?? '?'} sessions · $${(d.usd_today_utc ?? 0).toFixed(2)} of $${(d.max_usd ?? 0).toFixed(2)} today`
    : `○ desk not running · ${c.counts.sessions} session${c.counts.sessions === 1 ? '' : 's'} logged, ${c.counts.scored} scored`;
}

function renderToday(c) {
  const t = c.today, e = c.engine;
  $('todaylab').textContent = t.day ? `latest scored day ${t.day}` : 'no scored day yet';
  const rows = BOOKS.map(([k, name, css]) => {
    const b = (t.books || {})[k] || { trades: 0, net_bp: 0, cost_bp: 0 };
    return `<div class="card"><div class="lab"><i class="dot" style="background:${css}"></i>${esc(name)}</div>
      <div class="big ${cls(b.trades ? b.net_bp : 0)}">${b.trades ? bp(b.net_bp, 1) : '—'}</div>
      <div class="sub n">${b.trades} trade${b.trades === 1 ? '' : 's'} · costs ${b.cost_bp.toFixed(1)} bp (already taken out)</div></div>`;
  }).join('');
  const eng = e && !e.error ? `<div class="card"><div class="lab">Engine run · ${esc(e.friendly || e.run_id)}</div>
      <div class="big ${cls(e.net_usd)}">${usd(e.net_usd)}</div>
      <div class="sub n">${e.trades} trade${e.trades === 1 ? '' : 's'} · costs $${(e.costs_usd ?? 0).toFixed(2)} · pretend money, ${e.dry ? 'dry run' : 'paper'}</div></div>`
    : `<div class="card"><div class="lab">Engine run</div><div class="big mute">—</div><div class="sub">${e && e.error ? esc(e.error) : 'no run yet'}</div></div>`;
  $('today').innerHTML = `<div class="cards">${rows}${eng}</div><p class="mute" style="margin:10px 0 0">Books are in basis points per trade (every trade the same size). The engine card is dollars on one share per stock. A handful of trades is an anecdote, not evidence.</p>`;
}

// ---------------------------------------------------------------- the feed
function cardHtml(s) {
  const kind = s.kind === 'ml_buy' ? 'ML BUY' : 'ROUTINE LOOK';
  const calls = s.steps.map(x => `<li class="${x.error ? 'err' : ''}"><span class="nm">${esc(x.name)}</span>${esc(x.text)}</li>`).join('');
  const said = (s.said || []).map(t => `<div class="said">“${esc(t.slice(0, 600))}”</div>`).join('');
  const status = s.running ? '<span class="pulse" title="working now"></span><span class="mute">working…</span>' : `<span class="mute">${esc(s.status || '')}${s.seconds ? ' · ' + s.seconds.toFixed(0) + ' s' : ''}</span>`;
  const o = s.outcome;
  const res = o ? `<div class="mute n" style="margin-top:6px">Scored afterwards: plan ${o.plan && o.plan.net_bp != null ? bp(o.plan.net_bp) : 'no trade'} · ML hold ${o.ml && o.ml.net_bp != null ? bp(o.ml.net_bp) : '—'}</div>` : '';
  return `<div class="fhead"><b>${esc(s.symbol)}</b><span class="mute n">${esc(etClock(s.asof_ts))} ET</span><span class="tag ${s.kind === 'ml_buy' ? 'buy' : ''}">${kind}</span>${status}
      <span style="flex:1"></span><a href="/stock?run=${encodeURIComponent(s.run_id || '')}&symbol=${encodeURIComponent(s.symbol)}&session=${s.id}">replay on Stock ▸</a></div>
    <ul class="calls">${calls || '<li class="mute">no tool calls yet</li>'}</ul>${said}${planBlock(s.plan)}${s.plan && s.plan.action ? '' : (s.note ? `<div class="mute">${esc(s.note)}</div>` : '')}${res}`;
}

async function loadFeed() {
  const j = await api('/api/feed?after=' + after);
  const feed = $('feed');
  if (!j.sessions.length && !cards.size) { feed.innerHTML = `<div class="empty">${j.log ? 'No analyst sessions yet.' : 'No desk log yet.'} The analyst writes here as it works.</div>`; return; }
  if (cards.size === 0) feed.innerHTML = '';
  for (const s of j.sessions) {
    const sig = JSON.stringify([s.steps.length, s.said.length, s.status, s.plan, s.outcome]);
    let c = cards.get(s.id);
    if (!c) { c = { el: document.createElement('div'), sig: '' }; c.el.className = 'fcard'; cards.set(s.id, c); feed.prepend(c.el); }   // newest on top
    if (c.sig !== sig) { c.sig = sig; c.el.classList.toggle('running', !!s.running); c.el.innerHTML = cardHtml(s); }
  }
  const running = j.sessions.filter(x => x.running).map(x => x.id);                // keep asking for a session until it has finished
  after = Math.max(after, running.length ? Math.min(...running) - 1 : j.max_done_id);
}

const safe = f => () => f().catch(e => { $('feed').dataset.err = e.message; });
safe(loadCommand)(); safe(loadFeed)();
setInterval(safe(loadCommand), 10000);
setInterval(safe(loadFeed), 3000);
