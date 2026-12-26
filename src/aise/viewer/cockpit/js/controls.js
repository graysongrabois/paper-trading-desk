// Human controls: the session buttons in the top bar, the set-up sheet, confirmations and help.
// Every control goes to POST /control/* (viewer/control.py), which logs it as an operator event. There are no buy or sell buttons.
import { esc, icon } from './fmt.js';

let app = null;                      // { S, api, toast, refresh, selectRun, watchForNewRun, render }
export function initControls(a) { app = a; }

const WORD = { START: 'Start', PAUSE: 'Pause', RESUME: 'Resume', STOP: 'Stop', EMERGENCY_STOP: 'Emergency stop', BREAKER_RESET: 'Reset' };
const U = { open: false, mode: 'live', rule: null, entry: 'cross', symbols: '', checks: null, reason: '', delay: 1, clean: true, busy: false, err: '', suggest: [], onlyStocks: false };

async function post(path, body) {
  const r = await fetch(path, { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Cockpit-Token': window.COCKPIT_TOKEN }, body: JSON.stringify(body) });
  let j = {}; try { j = await r.json(); } catch (e) { /* empty body */ }
  return { ok: r.ok, status: r.status, ...j };
}
const who = () => localStorage.getItem('cockpit.who') || 'operator';

// One change to the runner's watchlist, from anywhere on the page (the Scout tab uses this). The server checks every name against live prices and
// refuses the change unless the session is stopped. Returns { ok, message } and never throws.
export async function setWatchlist(symbols, source, removedAction) {
  const r = await post('/control/watchlist', { symbols, override: {}, who: who(), source, removed_action: removedAction || 'keep' });
  if (r.ok) {
    app.refresh();
    const gone = (r.removed || []).length ? ` ${(r.removed || []).join(', ')} off: no new buys${(r.held_kept || []).length ? `; you still hold ${r.held_kept.join(', ')} until the close or until you sell it` : ''}.` : '';
    return { ok: true, message: `Watchlist saved: ${(r.watchlist || symbols).join(', ')}.${gone}` };
  }
  const bad = Object.entries(r.checks || {}).filter(([, c]) => !c.ok).map(([s, c]) => `${s}: ${(c.reasons || []).join('; ') || 'failed the check'}`);
  return { ok: false, message: bad.length ? `Not saved. ${bad.join(' | ')}. Use Stocks in the top bar to add one anyway with a typed reason.` : (r.error || 'The watchlist was not changed.') };
}

// One per-stock call from the owner: SELL_NOW | HOLD | RELEASE_HOLD | NEVER_BUY | ALLOW_BUY (viewer/control.py -> live/owner.py). Returns { ok, message }; never throws.
const CALL_WORD = { SELL_NOW: 'Sell now', BUY_NOW: 'Buy now (1 share)', HOLD: 'Hold', RELEASE_HOLD: 'Hold lifted', NEVER_BUY: 'Never buy', ALLOW_BUY: 'Buying allowed again' };
export async function ownerCall(call, symbol) {
  const r = await post('/control/owner_call', { call, symbol, who: who() });
  if (!r.ok) return { ok: false, message: r.error || `${CALL_WORD[call]} was refused.` };
  app.refresh();
  return { ok: true, message: `${CALL_WORD[call]} · ${symbol}: logged as a user override. The runner reads it within about 20 seconds.` };
}

// Overnight carry: { what: 'mode'|'call'|'envelope', ... } -> /control/carry. Never throws.
export async function carryCall(body) {
  const r = await post('/control/carry', { ...body, who: who() });
  if (!r.ok) return { ok: false, message: r.error || 'Refused.' };
  app.refresh();
  const word = body.what === 'mode' ? `Overnight mode: ${body.mode}` : body.what === 'call' ? `${body.symbol}: ${({ APPROVE: 'carry overnight', SKIP: 'sell at the close', CLEAR: 'call cleared' })[body.call]}` : 'Overnight limits saved';
  return { ok: true, message: `${word}. Logged. It applies only if the runner was started with overnight holds allowed.` };
}

// ---------------------------------------------------------------- top-bar cluster
export function controlsHtml(S) {
  const st = S.status;
  if (!st || !st.console) return '';
  const r = st.runner || {}, c = st.console, status = c.status || 'STOPPED', wait = S.pending ? 'disabled' : '';
  if (!r.alive) return `<button class="btn primary" data-act="setup" data-tip="setup" title="Launch a dry run, or rehearse a past day">${icon('plus')} Set up a session</button>`;
  let h = `<span class="state ${status}" data-tip="state" title="${r.dry_run ? 'Dry run: decisions and checks are real, no orders are sent' : 'Paper orders are enabled'}">${r.dry_run ? 'DRY RUN' : 'PAPER'} · ${status.replace('_', ' ')}</span>`;
  const noList = !(c.watchlist || []).length;
  if (status === 'STOPPED') h += `<button class="btn" data-act="stocks" data-tip="stocksbtn" title="Choose the stocks to watch">Stocks${noList ? '' : ' (' + c.watchlist.length + ')'}</button>
    <button class="btn primary" data-act="cmd" data-cmd="START" data-tip="start" ${wait} ${noList ? 'disabled title="Choose the stocks first"' : 'title="Let the brain start deciding"'}>${icon('play')} Start</button>`;
  if (status === 'RUNNING') h += `<button class="btn" data-act="cmd" data-cmd="PAUSE" data-tip="pause" ${wait} title="No new buys; exits are still allowed">${icon('pause')} Pause</button>`;
  if (status === 'PAUSED') h += `<button class="btn primary" data-act="cmd" data-cmd="RESUME" data-tip="resume" ${wait}>${icon('play')} Resume</button>`;
  if (status === 'RUNNING' || status === 'PAUSED') h += `<button class="btn" data-act="cmd" data-cmd="STOP" data-tip="stop" ${wait} title="End this run: close everything and run the audit">${icon('stop')} Stop</button>`;
  if (status !== 'EMERGENCY_STOP' && status !== 'STOPPING') h += `<button class="btn estop" data-hold="EMERGENCY_STOP" data-tip="estop" title="Press and hold: cancel and close everything now"><i class="fill"></i><span>${icon('power')}</span><span>Emergency</span></button>`;
  return h;
}

// ---------------------------------------------------------------- commands and their three-step feedback
export async function command(cmd) {
  const S = app.S;
  const r = await post('/control/command', { cmd, who: who() });
  if (!r.ok) { app.toast(r.error || `${WORD[cmd]} was refused.`, 'bad'); return; }
  S.pending = { cmd, at: performance.now() };
  app.toast(`${WORD[cmd]} sent and logged. Waiting for the runner to confirm…`);
  app.refresh();
}

export function checkPending(S) {
  const p = S.pending, st = S.status;
  if (!p || !st) return;
  const r = st.runner || {}, c = st.console || {};
  const done = { START: r.status === 'RUNNING', RESUME: r.status === 'RUNNING', PAUSE: r.status === 'PAUSED',
    STOP: !r.alive || r.status === 'STOPPING' || !!st.halted, EMERGENCY_STOP: !r.alive || r.status === 'EMERGENCY_STOP' || !!st.halted, BREAKER_RESET: c.status === 'STOPPED' }[p.cmd];
  if (done) {
    S.pending = null;
    app.toast({ START: 'The runner confirmed: it is now deciding on every new bar.', RESUME: 'The runner confirmed: back to normal.', PAUSE: 'The runner confirmed: paused. No new buys; exits still allowed.',
      STOP: 'The runner confirmed the stop. Everything is closed and the audit is running.', EMERGENCY_STOP: 'The runner confirmed the emergency stop. Everything is cancelled and closed.', BREAKER_RESET: 'Reset done.' }[p.cmd], 'ok');
  } else if (performance.now() - p.at > 30000) {
    S.pending = null;
    app.toast(`No answer from the runner 30 seconds after ${WORD[p.cmd]}. Check the Runner light; the command is in the log.`, 'warn');
  }
}

function confirmSheet(title, bodyHtml, okLabel, okAct, danger) {
  openSheet(`<div class="modal narrow" role="dialog" aria-label="${esc(title)}"><header><h2>${esc(title)}</h2></header><div class="mbody">${bodyHtml}</div>
    <footer><button class="btn" data-act="sheet-close">Cancel</button><button class="btn ${danger ? 'estop' : 'primary'}" data-act="${okAct}"><span>${esc(okLabel)}</span></button></footer></div>`);
}

function askCommand(cmd) {
  const S = app.S, st = S.status || {}, r = st.runner || {}, c = st.console || {};
  const live = S.runs.find(x => x.run_id === r.run_id) || {};
  const brain = (S.rules || []).find(x => x.id === live.rule);
  const lim = st.run_id === r.run_id ? (st.limits || {}) : {};
  if (cmd === 'START') return confirmSheet('Start deciding?', `<div class="review"><div class="kvs">
      <span>Mode</span><span>${r.dry_run ? 'Dry run (no orders are sent)' : 'PAPER orders (fake money at the broker)'}</span>
      <span>Brain</span><span>${esc(brain ? brain.name + ' · ' + brain.id : live.rule || 'see the Brain pill')}</span>
      <span>Stocks</span><span>${esc((c.watchlist || []).join(', '))}</span>
      ${lim.max_symbol_exposure ? `<span>Most money in one stock</span><span>$${lim.max_symbol_exposure}</span><span>Daily loss stop</span><span>$${lim.daily_loss_limit}</span>` : ''}</div></div>
      <div id="start-trend" style="margin-top:8px">${trendBadges(c.watchlist || [])}</div>
      <p class="mute" style="margin:10px 0 0">From the next 5-minute bar the brain decides by itself. You can pause or stop at any time.</p>`, 'Start', 'cmd-go:START'),
    loadTrend(c.watchlist || [], () => { const el = document.getElementById('start-trend'); if (el) el.innerHTML = trendBadges(c.watchlist || []); });
  if (cmd === 'STOP') return confirmSheet('Stop this run?', '<p style="margin:0">Stopping ends the run: anything held is closed, the independent audit runs, and you will need to set up a new session to continue.</p>', 'Stop the run', 'cmd-go:STOP');
  if (cmd === 'EMERGENCY_STOP') return confirmSheet('Emergency stop?', '<p style="margin:0">Cancels every open order and closes everything now. A manual restart is needed afterwards.</p>', 'Emergency stop', 'cmd-go:EMERGENCY_STOP', true);
  return command(cmd);
}

// press-and-hold for the emergency control (a click from the keyboard opens a confirmation instead)
let holdTimer = null;
export function bindHold() {
  document.addEventListener('pointerdown', e => {
    const b = e.target.closest('[data-hold]'); if (!b) return;
    b.classList.add('holding');
    holdTimer = setTimeout(() => { b.classList.remove('holding'); holdTimer = null; command(b.dataset.hold); }, 620);
  });
  const cancel = () => { if (holdTimer) { clearTimeout(holdTimer); holdTimer = null; app.toast('Keep the Emergency button pressed for half a second to use it.'); } document.querySelectorAll('.holding').forEach(x => x.classList.remove('holding')); };
  document.addEventListener('pointerup', cancel); document.addEventListener('pointercancel', cancel);
  document.addEventListener('click', e => { const b = e.target.closest('[data-hold]'); if (b && e.detail === 0) askCommand(b.dataset.hold); });
}

// ---------------------------------------------------------------- sheets
export function openSheet(html) { const s = document.getElementById('sheet'); s.innerHTML = html; s.hidden = false; const f = s.querySelector('.modal.narrow footer .btn:last-child') || s.querySelector('.modal'); if (f) { f.tabIndex = f.tabIndex < 0 ? -1 : f.tabIndex; f.focus({ preventScroll: true }); } }
export function closeSheet() { const s = document.getElementById('sheet'); s.hidden = true; s.innerHTML = ''; U.open = false; }
export const sheetOpen = () => !document.getElementById('sheet').hidden;

const symList = () => [...new Set(U.symbols.toUpperCase().split(/[\s,]+/).filter(Boolean))];

// ---------------------------------------------------------------- trend labels (bullish / sideways / bearish by the project's one definition)
// The 2026-11-07 rehearsals lost most of their money in bearish names, so the label is shown wherever a list is about to be used.
const TREND = { labels: {}, pending: new Set(), note: '' };
export async function loadTrend(syms, after) {
  const need = syms.filter(s => !(s in TREND.labels) && !TREND.pending.has(s));
  if (!need.length) return;
  need.forEach(s => TREND.pending.add(s));
  try {
    const r = await app.api('/api/trend?symbols=' + encodeURIComponent(need.join(',')));
    Object.assign(TREND.labels, r.labels || {});
    TREND.note = r.error ? `Trend labels unavailable: ${r.error}` : '';
  } catch (e) { TREND.note = 'Trend labels unavailable right now.'; }
  need.forEach(s => TREND.pending.delete(s));
  if (after) after();
}
export function trendBadges(syms) {
  if (!syms.length) return '';
  const one = s => {
    const t = TREND.labels[s];
    if (t === undefined) return `<span class="tbadge mute">${esc(s)} <small>${TREND.pending.has(s) ? 'checking…' : 'no label'}</small></span>`;
    if (!t || !t.trend) return `<span class="tbadge mute">${esc(s)} <small>too little history</small></span>`;
    const cls = t.trend === 'bullish' ? 'up' : t.trend === 'bearish' ? 'down' : '';
    const z = t.prev_move_z != null && Math.abs(t.prev_move_z) >= 2 ? ` · unusual move yesterday (${Math.abs(t.prev_move_z).toFixed(1)}x usual)` : '';
    return `<span class="tbadge ${cls}">${esc(s)} <small>${t.trend.toUpperCase()} ${t.ret20_pct >= 0 ? '+' : '−'}${Math.abs(t.ret20_pct).toFixed(1)}% / 20 sessions${t.above_sma50 === false ? ' · below 50-day avg' : ''}${t.midterm ? ` · medium term ${t.midterm === 'rising' ? 'RISING' : t.midterm}` : ''}${z}</small></span>`;
  };
  const bears = syms.filter(s => (TREND.labels[s] || {}).trend === 'bearish');
  const warn = bears.length ? `<p class="warn sc-small" style="margin:6px 0 0">${esc(bears.join(', '))}: labelled bearish. In the 2026-11 rehearsals the brain lost 24–86 bp a trade in falling names and holding them lost more. The Scout would not list ${bears.length === 1 ? 'it' : 'them'}.</p>` : '';
  return `<div class="tbadges">${syms.map(one).join('')}</div>${warn}${TREND.note ? `<p class="mute sc-small">${esc(TREND.note)}</p>` : ''}`;
}

function setupHtml() {
  const S = app.S, rules = S.rules || [], alive = ((S.status || {}).runner || {}).alive;
  const groups = [...new Set(rules.map(r => r.group))];
  const tested = r => (r.tested ? `tested: ${r.tested.net_bp_day >= 0 ? '+' : '−'}${Math.abs(r.tested.net_bp_day).toFixed(2)} bp a day after costs · ${r.tested.passed ? 'passed' : 'did not pass'}` : 'not tested as a whole');
  const brainStep = U.onlyStocks ? '' : `<div class="lab grp"><span data-tip="s-brain"><span class="stepno">1</span>The brain</span></div>` + groups.map(g => {
    const list = rules.filter(r => r.group === g), open = g !== 'Simple rules' || list.some(r => r.id === U.rule);
    return `<details ${open ? 'open' : ''}><summary class="lab" style="cursor:pointer;margin:8px 0 6px">${esc(g)} (${list.length})</summary>` + list.map(r =>
      `<button class="opt ${r.id === U.rule ? 'sel' : ''}" data-act="pick-rule" data-id="${r.id}"><span class="rd"></span><span><b>${esc(r.id)}</b></span><small>${esc(r.text)}</small><span class="tested">${tested(r)}</span></button>`).join('') + '</details>';
  }).join('');
  const syms = symList();
  const sug = U.suggest.map(x => `<button class="chip ${syms.includes(x.symbol) ? 'in' : ''}" data-act="chip" data-s="${x.symbol}" title="${esc(x.why)}">${x.symbol}<small>${esc(x.badge)}</small></button>`).join('');
  const checks = U.checks ? Object.entries(U.checks).map(([s, c]) => `<div class="checkrow"><b>${esc(s)}</b><span class="${c.ok ? 'up' : 'warn'}">${c.ok ? 'passes' : esc((c.reasons || []).join('; '))}</span></div>`).join('') : '';
  const failing = U.checks ? Object.entries(U.checks).filter(([, c]) => !c.ok).map(([s]) => s) : [];
  const stocksStep = `<div class="lab grp"><span data-tip="s-stocks"><span class="stepno">${U.onlyStocks ? 1 : 2}</span>The stocks (${U.mode === 'live' ? '3 to 5 liquid names work best' : 'up to 8'})</span></div>
    <input class="field" id="symfield" value="${esc(U.symbols)}" placeholder="AAPL, MSFT, JPM" autocomplete="off" spellcheck="false">
    <div class="chips">${sug}</div>
    <div class="lab" style="margin-top:8px">Trend of each name (20 completed sessions)</div>${trendBadges(syms)}
    ${U.mode === 'live' ? `<div style="margin-top:8px"><button class="btn small" data-act="check-syms" data-tip="s-check" ${U.busy ? 'disabled' : ''}>Check these against live prices</button></div>${checks}
      ${failing.length ? `<div style="margin-top:8px"><span class="lab">Use ${esc(failing.join(', '))} anyway? Type the reason (it is logged)</span><input class="field" id="reasonfield" value="${esc(U.reason)}" placeholder="for example: market is closed, prices are stale"></div>` : ''}` : ''}`;
  const extra = U.onlyStocks ? '' : U.mode === 'live'
    ? `<div class="lab grp"><span class="stepno">3</span>How it buys</div><div class="seg" data-tip="s-entry"><button class="${U.entry === 'cross' ? 'sel' : ''}" data-act="entry" data-v="cross">Buy at once</button><button class="${U.entry === 'patient' ? 'sel' : ''}" data-act="entry" data-v="patient">Wait briefly for a better price</button></div>
       <p class="mute" style="margin:6px 0 0">${U.entry === 'cross' ? 'Pays the full gap between the buy and sell price straight away.' : 'Rests the order near the middle price for up to 20 seconds, then decides whether paying the gap is still acceptable.'}</p>`
    : `<div class="lab grp"><span class="stepno">3</span>Speed</div><div class="seg" data-tip="s-speed">${[[0, 'Instant'], [1, 'One second a bar'], [4, 'Four seconds a bar']].map(([v, t]) => `<button class="${U.delay === v ? 'sel' : ''}" data-act="delay" data-v="${v}">${t}</button>`).join('')}</div>
       <div style="margin-top:8px"><button class="chk ${U.clean ? '' : 'on'}" data-act="planted" data-tip="s-planted" style="padding-left:0;width:auto"><span class="box">${U.clean ? '' : '✓'}</span>Plant three problems on purpose, to watch the safety layer react</button></div>`;
  const rule = rules.find(r => r.id === U.rule);
  const review = U.onlyStocks ? '' : `<div class="lab grp"><span class="stepno">4</span>Review</div><div class="review"><div class="kvs">
      <span>Mode</span><span>${U.mode === 'live' ? 'Dry run: real decisions and checks, no orders sent' : 'Rehearsal: a real past day replayed, nothing live'}</span>
      <span>Brain</span><span>${esc(rule ? rule.name + ' · ' + rule.id : 'pick one')}</span><span>Stocks</span><span>${esc(syms.join(', ') || 'pick some')}</span></div></div>`;
  const go = U.onlyStocks ? 'Save the stocks' : U.mode === 'live' ? 'Launch (it waits for your Start)' : 'Start the rehearsal';
  return `<div class="modal" role="dialog" aria-label="Set up a session"><header><h2>${U.onlyStocks ? 'Stocks to watch' : 'Set up a session'}</h2>
      ${U.onlyStocks ? '' : `<div class="seg" data-tip="s-mode"><button class="${U.mode === 'live' ? 'sel' : ''}" data-act="mode" data-v="live" ${alive ? 'disabled title="A runner is already running"' : ''}>Live dry run</button><button class="${U.mode === 'rehearse' ? 'sel' : ''}" data-act="mode" data-v="rehearse">Rehearse a past day</button></div>`}</header>
    <div class="mbody">${brainStep}${stocksStep}${extra}${review}${U.err ? `<p class="down" style="margin:10px 0 0">${esc(U.err)}</p>` : ''}</div>
    <footer><span class="note">${U.mode === 'live' && !U.onlyStocks ? 'Paper orders cannot be launched from this screen; that stays in the terminal until the live path is reviewed.' : ''}</span>
      <button class="btn" data-act="sheet-close">Cancel</button><button class="btn primary" data-act="setup-go" data-tip="s-go" ${U.busy || !syms.length || (!U.onlyStocks && !U.rule) ? 'disabled' : ''}>${U.busy ? 'Working…' : go}</button></footer></div>`;
}

function redraw() { loadTrend(symList(), () => { if (U.open) redraw(); }); const el = document.getElementById('symfield'); const pos = el ? el.selectionStart : null; const body = document.querySelector('#sheet .mbody'), top = body ? body.scrollTop : 0;
  document.getElementById('sheet').innerHTML = setupHtml(); const b2 = document.querySelector('#sheet .mbody'); if (b2) b2.scrollTop = top;
  const e2 = document.getElementById('symfield'); if (e2 && pos != null && document.activeElement !== e2 && redraw.focusField) { e2.focus(); e2.setSelectionRange(pos, pos); } redraw.focusField = false; }

export async function openSetup(onlyStocks = false) {
  const S = app.S, c = (S.status || {}).console || {}, alive = ((S.status || {}).runner || {}).alive;
  Object.assign(U, { open: true, onlyStocks, mode: onlyStocks || !alive ? 'live' : 'rehearse', err: '', checks: null, busy: false, reason: '',
    rule: U.rule || localStorage.getItem('cockpit.rule') || 'ens_h12_q05', symbols: U.symbols || (c.watchlist && c.watchlist.length ? c.watchlist.join(', ') : 'AAPL, MSFT, JPM, KO, PEP') });
  if (onlyStocks && c.watchlist && c.watchlist.length) U.symbols = c.watchlist.join(', ');
  openSheet(setupHtml());
  loadTrend(symList(), () => { if (U.open) redraw(); });
  if (!U.suggest.length) { try { U.suggest = (await app.api('/api/watchlist/suggest')).suggest || []; if (U.open) redraw(); } catch (e) { /* suggestions are optional */ } }
}

async function setupGo() {
  const syms = symList();
  U.busy = true; U.err = ''; redraw();
  try {
    if (U.mode === 'rehearse' && !U.onlyStocks) {
      const r = await post('/control/rehearse', { rule: U.rule, symbols: syms, delay: U.delay, clean: U.clean, who: who() });
      if (!r.ok) throw new Error(r.error || 'The rehearsal could not start.');
      localStorage.setItem('cockpit.rule', U.rule);
      closeSheet(); app.toast('Rehearsal starting. It fetches a past day first; the new run opens by itself in a few seconds.', 'ok'); app.watchForNewRun('rehearsal');
      return;
    }
    const failing = U.checks ? Object.entries(U.checks).filter(([, c]) => !c.ok).map(([s]) => s) : [];
    const override = {}; if (U.reason.trim().length >= 5) failing.forEach(s => { override[s] = U.reason.trim(); });
    const w = await post('/control/watchlist', { symbols: syms, override, who: who() });
    U.checks = w.checks || U.checks;
    if (!w.ok) throw new Error(w.error || 'Some stocks did not pass the live price check. Fix the list, or type a reason to use them anyway.');
    if (U.onlyStocks) { closeSheet(); app.toast(`Stocks saved: ${syms.join(', ')}.`, 'ok'); app.refresh(); return; }
    const l = await post('/control/launch', { rule: U.rule, entry: U.entry, who: who() });
    if (!l.ok) throw new Error(l.error || 'The runner could not be launched.');
    localStorage.setItem('cockpit.rule', U.rule);
    closeSheet(); app.toast('Runner launching as a dry run. It waits, stopped, for your Start.', 'ok'); app.watchForNewRun('sandbox');
  } catch (e) { U.err = e.message; U.busy = false; redraw(); }
}

async function openHelp() {
  let h = { checks: [], breakers: [] };
  try { h = await app.api('/api/help'); } catch (e) { /* the static part still helps */ }
  openSheet(`<div class="modal" role="dialog" aria-label="Help"><header><h2>How to read the cockpit</h2><button class="tbtn" data-act="sheet-close">${icon('x')}</button></header><div class="mbody">
    <p>This is a <b>sandbox with fake money</b>. Its job is to show that the machinery is honest and safe, not to make money. Only you can press Start.</p>
    <p><button class="btn small primary" data-act="tour">Take the guided tour (2 minutes)</button></p>
    <table><tr><th>Where</th><th>What it tells you</th></tr>
    <tr><td>Top bar</td><td class="wrap">The mode, the brain that decides, your gain or loss after costs next to "just holding", four status lights and the session controls.</td></tr>
    <tr><td>Stocks (left)</td><td class="wrap">Each stock: held or not, price, change today, gain or loss, and "how close to a buy": one small bar per condition the brain needs, filling as it gets closer and solid when met.</td></tr>
    <tr><td>Chart</td><td class="wrap">Finished 5-minute candles only. Violet and cyan are the brain's analysis. Violet shading = bars where the brain said yes; blue shading = bars where the stock was held. ▲ buy, ▼ sell, ■ blocked or halted. The dashed blue line is your entry.</td></tr>
    <tr><td>Why (right)</td><td class="wrap">Click any candle. You get the decision in one sentence, each condition with its number and what it needed, the safety checks, the order, its cost and the result.</td></tr>
    <tr><td>Timeline</td><td class="wrap">Drag to look at any moment. Nothing after that moment is shown. An amber frame means you are viewing the past.</td></tr>
    <tr><td>Bottom panel</td><td class="wrap">Positions, the P&amp;L line (your result over the run, a dot per finished trade), finished trades, everything that happened, every blocked order with its evidence, and the day's report with the independent audit.</td></tr>
    <tr><td>Trade replay</td><td class="wrap">Click a trade in the Trades tab or a dot on the P&amp;L line. The chart zooms to it with a green (gained) or red (lost) box from entry to exit, and buttons for why it bought, why it sold, and playing it bar by bar.</td></tr>
    <tr><td>Learn mode</td><td class="wrap">The <b>?</b> at the top right puts a ? next to every control. Click one for what it is, why it is there and what pressing it does, or take the two-minute tour.</td></tr></table>
    <h4>Keys</h4><p class="mute">↑ ↓ change stock · ← → one bar · space play / pause · T next trade · L latest · 1 to 6 bottom tabs · Esc unpin or close · ? this help</p>
    <h4>Colours</h4><p class="mute">Green and red mean money, price direction and safety only. Violet and cyan mean the brain's analysis. Amber means caution.</p>
    <h4>What the safety checks mean</h4><p class="mute">A <b>skip</b> stops one order and the system carries on. A <b>halt</b> cancels everything, closes everything and needs you to restart.</p>
    <table><tr><th>Check</th><th>When</th><th>What it asks</th><th>If it fails</th></tr>${h.checks.map(c => `<tr><td>${esc(c.name)}</td><td>${esc(c.when)}</td><td class="wrap">${esc(c.asks)}</td><td class="wrap ${c.type.startsWith('halt') ? 'down' : 'warn'}">${esc(c.type)}</td></tr>`).join('')}</table>
    <h4>Hard limits that halt everything</h4><p class="mute">${h.breakers.map(esc).join(' · ')}</p>
    <h4>Words</h4><p class="mute"><b>bp</b>: one hundredth of one percent. <b>Bar</b>: five minutes of trading (open, high, low, close). <b>Dry run</b>: real decisions, no orders. <b>Paper</b>: fake money at a real broker. <b>Break-even</b>: the entry price plus the cost of getting in and out.</p>
    </div></div>`);
}

// ---------------------------------------------------------------- click routing (called by app.js for acts it does not own)
export function handle(act, el) {
  if (act === 'setup') return openSetup(false);
  if (act === 'stocks') return openSetup(true);
  if (act === 'help') return openHelp();
  if (act === 'sheet-close') return closeSheet();
  if (act === 'cmd') return askCommand(el.dataset.cmd);
  if (act.startsWith('cmd-go:')) { closeSheet(); return command(act.split(':')[1]); }
  if (act === 'mode') { U.mode = el.dataset.v; U.checks = null; U.err = ''; return redraw(); }
  if (act === 'pick-rule') { U.rule = el.dataset.id; return redraw(); }
  if (act === 'entry') { U.entry = el.dataset.v; return redraw(); }
  if (act === 'delay') { U.delay = +el.dataset.v; return redraw(); }
  if (act === 'planted') { U.clean = !U.clean; return redraw(); }
  if (act === 'chip') { const s = el.dataset.s, list = symList(); U.symbols = (list.includes(s) ? list.filter(x => x !== s) : [...list, s]).join(', '); U.checks = null; return redraw(); }
  if (act === 'check-syms') { U.busy = true; redraw(); return app.api('/api/watchlist/check?symbols=' + encodeURIComponent(symList().join(','))).then(j => { U.checks = j.checks; }).catch(e => { U.err = 'Could not reach the price feed: ' + e.message; }).finally(() => { U.busy = false; redraw(); }); }
  if (act === 'setup-go') return setupGo();
  return false;
}

export function bindSheetInputs() {
  document.getElementById('sheet').addEventListener('input', e => {
    if (e.target.id === 'symfield') { U.symbols = e.target.value; U.checks = null; const b = document.querySelector('[data-act="setup-go"]'); if (b) b.disabled = !symList().length; }
    if (e.target.id === 'reasonfield') U.reason = e.target.value;
  });
  document.getElementById('sheet').addEventListener('pointerdown', e => { if (e.target.id === 'sheet') closeSheet(); });
}
