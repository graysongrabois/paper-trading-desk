// Per-stock owner controls: Sell now, Hold, Never buy (and lifting them). The server side is viewer/control.py (the owner_call control), enforced by
// live/owner.py in the runner. Every call is logged as an operator event and shows up in the Activity tab as a "user override".
// Two clicks for Sell now and for Buy now (the first arms it). Buy now (2026-11-08) is ONE share of a watchlist stock you do not hold, through every
// safety check, and it puts an automatic Hold on it (you bought it for your own reason). Overnight: carry or sell at the close (live/carry.py).
import { esc } from './fmt.js';
import * as CT from './controls.js';

let ctx = null;                       // { S, toast, render }
const U = { armed: null, busy: false, ver: 0 };
export function init(c) { ctx = c; }

const st = S => S.status || {};
const own = S => Object.assign({ hold: [], never_buy: [], sell_now: [], buy_now: [] }, (st(S).console || {}).owner || {});
const carry = S => (st(S).console || {}).carry || { mode: 'OFF', calls: {}, proposals: {}, carried: [] };
export const isLive = S => { const s = st(S); return !!(s.runner && s.runner.alive) && ['RUNNING', 'PAUSED'].includes((s.console || {}).status); };
export const isHeld = (S, sym) => ((st(S).runner || {}).held || []).includes(sym);
export const ver = S => [U.armed, U.busy, U.ver, JSON.stringify(own(S)), JSON.stringify(carry(S)), ((st(S).runner || {}).held || []).join(',')].join('|');

export function badge(S, sym) {
  const o = own(S), b = [];
  if (o.hold.includes(sym)) b.push('<span class="tag ovr" title="You said hold it. The rule\'s exit is refused; the 15:55 close and the end-of-day close-out still sell.">USER OVERRIDE · HOLD</span>');
  if (o.never_buy.includes(sym)) b.push('<span class="tag ovr" title="You said never buy it today.">USER OVERRIDE · NO BUY</span>');
  if (o.sell_now.some(r => r.symbol === sym)) b.push('<span class="tag ovr" title="Your sell-now call is waiting for the runner\'s next cycle.">SELLING…</span>');
  if (o.buy_now.some(r => r.symbol === sym)) b.push('<span class="tag ovr" title="Your buy-now call is waiting for the runner\'s next cycle (one share).">BUYING…</span>');
  const c = carry(S), pr = (c.proposals || {})[sym];
  if ((c.carried || []).includes(sym)) b.push('<span class="tag held" title="Carried overnight: a protective stop rests at the broker.">CARRIED</span>');
  else if (pr) b.push(`<span class="tag ${pr.carry ? 'buy' : ''}" title="${esc(pr.why || '')}">${pr.carry ? 'WILL CARRY' : 'SELLS AT CLOSE'}</span>`);
  return b.join(' ');
}

// The three buttons for one stock. Disabled with a reason when the runner is not going (a stopped session would not read the call).
export function buttons(S, sym, compact) {
  const live = isLive(S), held = isHeld(S, sym), o = own(S), off = live && !U.busy ? '' : 'disabled';
  const why = live ? '' : 'The session must be running or paused.';
  const sell = U.armed === sym
    ? `<button class="btn small danger" data-act="owner-sell" data-s="${esc(sym)}" ${off}>Confirm: sell ${esc(sym)} now</button><button class="btn small" data-act="owner-disarm">Cancel</button>`
    : `<button class="btn small" data-act="owner-arm" data-s="${esc(sym)}" ${held && live && !U.busy ? '' : 'disabled'} title="${held ? esc(why || 'Sell it at the runner\'s next cycle (about 20 seconds), through the same safety checks.') : 'You do not hold it right now.'}">Sell now</button>`;
  const hold = o.hold.includes(sym)
    ? `<button class="btn small on" data-act="owner-release" data-s="${esc(sym)}" ${off} title="Let the rule sell it again">Lift hold</button>`
    : `<button class="btn small" data-act="owner-hold" data-s="${esc(sym)}" ${off} title="${esc(why || 'Do not sell it on the rule\'s say-so (for example you think it is still going up). The close-out and the safety stops still sell it.')}">Hold</button>`;
  const never = o.never_buy.includes(sym)
    ? `<button class="btn small on" data-act="owner-allow" data-s="${esc(sym)}" ${off} title="Let the machine buy it again">Allow buys</button>`
    : `<button class="btn small" data-act="owner-never" data-s="${esc(sym)}" ${off} title="${esc(why || 'The machine will not buy it again today. Does not sell it if you hold it.')}">Never buy</button>`;
  const buy = held ? '' : (U.armed === 'buy:' + sym
    ? `<button class="btn small primary" data-act="owner-buy" data-s="${esc(sym)}" ${off}>Confirm: buy 1 ${esc(sym)}</button><button class="btn small" data-act="owner-disarm">Cancel</button>`
    : `<button class="btn small" data-act="owner-arm-buy" data-s="${esc(sym)}" ${live && !U.busy && (st(S).console || {}).status === 'RUNNING' ? '' : 'disabled'} title="${esc(why || 'Buy ONE share at the runner\'s next cycle, through every safety check; it is then held against the rule\'s exits until you lift the Hold.')}">Buy now</button>`);
  const c = carry(S), m = c.mode || 'OFF', call = (c.calls || {})[sym];
  const night = !held || m === 'OFF' ? '' : (call === 'APPROVE'
    ? `<button class="btn small on" data-act="carry-clear" data-s="${esc(sym)}" ${off} title="You approved carrying it overnight. Click to undo.">Carry ✓</button>`
    : call === 'SKIP'
      ? `<button class="btn small on" data-act="carry-clear" data-s="${esc(sym)}" ${off} title="You said sell it at the close. Click to undo.">Sell at close ✓</button>`
      : `<button class="btn small" data-act="carry-approve" data-s="${esc(sym)}" ${off} title="Keep it overnight (a stop rests at the broker). Mode ${esc(m)}; inside your limits.">Carry</button><button class="btn small" data-act="carry-skip" data-s="${esc(sym)}" ${off} title="Sell it at the close as usual.">Sell at close</button>`);
  return `<span class="own-btns ${compact ? 'compact' : ''}">${buy}${sell}${hold}${never}${night}</span>`;
}

// The overnight switch (one per session). OFF = today's behaviour exactly; ASK = it proposes, you approve each stock, no answer = sell;
// AUTO = it decides inside your limits (never over a weekend without you); MANUAL = only your own calls. Works only if the runner allows carry.
export function carrySwitch(S) {
  const m = carry(S).mode || 'OFF', off = U.busy ? 'disabled' : '';
  return `<span class="carry-switch" data-tip="carry-mode" title="Overnight holds">Overnight: ${['OFF', 'ASK', 'AUTO', 'MANUAL'].map(x =>
    `<button class="btn small ${x === m ? 'on' : ''}" data-act="carry-mode" data-m="${x}" ${off}>${x === 'OFF' ? 'Off' : x[0] + x.slice(1).toLowerCase()}</button>`).join('')}</span>`;
}

async function call(name, sym) {
  if (U.busy) return;
  U.busy = true; U.armed = null; U.ver++; ctx.render();
  const r = await CT.ownerCall(name, sym);
  U.busy = false; U.ver++; ctx.toast(r.message, r.ok ? 'ok' : 'bad'); ctx.render();
}

async function carryCall(body) {
  if (U.busy) return;
  U.busy = true; U.ver++; ctx.render();
  const r = await CT.carryCall(body);
  U.busy = false; U.ver++; ctx.toast(r.message, r.ok ? 'ok' : 'bad'); ctx.render();
}

export function handle(act, el) {
  const s = el && el.dataset ? el.dataset.s : null;
  switch (act) {
    case 'owner-arm': U.armed = s; U.ver++; ctx.render(); return true;
    case 'owner-disarm': U.armed = null; U.ver++; ctx.render(); return true;
    case 'owner-sell': call('SELL_NOW', s); return true;
    case 'owner-arm-buy': U.armed = 'buy:' + s; U.ver++; ctx.render(); return true;
    case 'owner-buy': call('BUY_NOW', s); return true;
    case 'carry-mode': carryCall({ what: 'mode', mode: el.dataset.m }); return true;
    case 'carry-approve': carryCall({ what: 'call', call: 'APPROVE', symbol: s }); return true;
    case 'carry-skip': carryCall({ what: 'call', call: 'SKIP', symbol: s }); return true;
    case 'carry-clear': carryCall({ what: 'call', call: 'CLEAR', symbol: s }); return true;
    case 'owner-hold': call('HOLD', s); return true;
    case 'owner-release': call('RELEASE_HOLD', s); return true;
    case 'owner-never': call('NEVER_BUY', s); return true;
    case 'owner-allow': call('ALLOW_BUY', s); return true;
    default: return false;
  }
}
