// Learn mode: a small "?" next to every control and readout. Click one to see what it is, why it is there and what
// pressing it does. "Take the tour" walks through the main ones in order. Nothing here changes the run; it only explains.
import { esc } from './fmt.js';

const $ = id => document.getElementById(id);
let app = null, on = false, cur = null, tour = null, sig = '', timer = null;

// id: [title, what it is, why it is there, what happens if you press it (optional)]
const TIPS = {
  intro: ['Learn mode is on', 'Every blue ? on the screen explains the thing next to it. Click any of them. Nothing you click in a ? box can change the run.',
    'There is a lot on this screen. You only need five things to start: your result, the stock list, the chart, the Why panel and the timeline. The tour shows them in that order.'],
  learn: ['Learn mode', 'Turns the ? marks on and off.', 'So the explanations are there when you want them and out of the way when you do not.', 'Shows or hides every ?. Your choice is remembered.'],
  run: ['Which run you are looking at', 'A run is one session: a live dry run, a rehearsal of a past day, or an older replay. The name says which, and when.',
    'Every run keeps its own tamper-proof log, so you can reopen any of them later and see exactly what happened.', 'Opens the list of runs. Pick one to load it. Looking at a run never changes it.'],
  mode: ['The mode', 'DRY RUN: real prices and real decisions, but no order is sent anywhere. REHEARSAL: a real past day played back. PAPER: fake money at a real broker.',
    'So you always know whether anything on screen could reach a broker. Nothing here ever uses real money.'],
  brain: ['The brain', 'The rule or model that decides when to buy and sell in this run.', 'The brain is fixed when a session starts and cannot change mid-run, so a result always belongs to one known brain.',
    'Shows what this brain does in plain words and how it scored when it was tested on history.'],
  net: ['Your result so far', 'Gain or loss across all stocks, after trading costs. It counts finished trades plus anything still held, valued at the latest price.',
    'This is the one number that says how the run is going. In a dry run it is pretend money on one share per stock, so the percentage matters more than the dollars.'],
  spark: ['Your result as a tiny chart', 'The same number as beside it, drawn over the run so far.', 'A number tells you where you are; the line tells you how you got there.', 'Opens the P&L tab with the full-size version.'],
  hold: ['Just holding', 'What you would have made by buying every stock at the first bar and doing nothing.', 'It is the honest yardstick. A brain that makes less than this added nothing by trading.'],
  costs: ['Costs', 'What the trades have cost so far: mostly the gap between the buying price and the selling price.', 'Costs are what usually turn a small edge into a loss, so they are always shown and always already taken out of your result.'],
  lights: ['Four health lights', 'Runner: the program that decides is alive. Data: fresh prices are arriving. Safety: nothing has been blocked (amber = an order was skipped, red = everything halted). Log: the tamper-proof record is intact.',
    'If all four are green or grey you do not need to do anything. Red means look at the red bar or the Safety tab.'],
  count: ['Time to the next decision', 'The brain decides once per five-minute bar, a few seconds after the bar closes.', 'So you know when something can next happen. Between bars nothing changes.'],
  setup: ['Set up a session', 'The way to begin: a live dry run, or a rehearsal of a past day.', 'A rehearsal lets you watch everything work when the market is closed.',
    'Opens a form: pick the brain, pick the stocks, review, launch. A live session then waits, stopped, until you press Start.'],
  state: ['What the session is doing', 'STOPPED: waiting for you. RUNNING: deciding on every bar. PAUSED: no new buys. EMERGENCY STOP: everything cancelled and closed.', 'So you never have to guess whether it is trading.'],
  stocksbtn: ['Stocks to watch', 'The list of stocks the brain is allowed to trade in this session.', 'The brain only ever looks at stocks you chose. Each one is checked against live prices before it is accepted.', 'Opens the stock list so you can change it. Only possible while stopped.'],
  start: ['Start', 'Lets the brain begin deciding.', 'Nothing trades until you press this. After any crash or restart it goes back to stopped and waits for you again.',
    'Shows a summary to confirm. Then, from the next five-minute bar, the brain decides by itself. You can pause or stop at any time.'],
  pause: ['Pause', 'Stops new buys. Stocks already held can still be sold.', 'For when you want it to stop adding risk without dumping what it holds.', 'Takes effect at the next bar. Resume undoes it.'],
  resume: ['Resume', 'Back to normal after a pause.', '', 'The brain may buy again from the next bar.'],
  stop: ['Stop', 'Ends the run in an orderly way.', 'This is the normal way to finish a session.', 'Asks you to confirm. Then anything held is closed, the independent audit runs, and you need to set up a new session to continue.'],
  estop: ['Emergency stop', 'Cancels every open order and closes everything immediately.', 'For when something looks wrong and you want out now. It is deliberately hard to press by accident.',
    'Press and hold for half a second. A manual restart is needed afterwards.'],
  rail: ['The stock list', 'One row per stock: its price, whether it is HELD, how far it has moved today, and your gain or loss in it.', 'It is the overview. The chart shows one stock at a time; this shows all of them.', 'Click a row (or use the up and down arrow keys) to put that stock on the chart.'],
  near: ['How close to a buy', 'One small bar per condition the brain needs. A bar fills as that condition gets closer and turns solid when it is met. The words name the condition holding things back.',
    'A buy needs every condition at once. This shows which stock is nearly there, so you know where to look before anything happens. It is a readout of logged numbers, not a forecast.'],
  chart: ['The chart', 'Each candle is five minutes of real trading: green closed higher, red closed lower. ▲ is a buy, ▼ a sell with its result, ■ a blocked order or a halt. The dashed blue line is your entry price.',
    'Violet and cyan lines are the brain\'s own analysis, drawn from the numbers it stored when it decided. Nothing is predicted and no future bar is ever drawn.', 'Click any candle to see why the brain did what it did on that bar. Drag to move, scroll to zoom.'],
  ohlc: ['The bar under the pointer', 'Time, then Open, High, Low, Close: the first, highest, lowest and last price in those five minutes. Vol is shares traded. The percentage is the change since the day\'s first bar.',
    'Move the pointer over the chart and these numbers follow it.'],
  overlays: ['Overlays', 'Chooses which lines, shading and marks are drawn on the chart.', 'So you can clear the chart down to plain candles, or add any other value the brain logged.', 'Opens a list of tick boxes. Your choice is remembered for this kind of brain.'],
  fit: ['Fit', 'Zooms out to show the whole run.', 'A quick way back after zooming or replaying a trade.', 'Resets the zoom. It does not move the viewer clock.'],
  lines: ['The brain\'s lines', 'Each entry names one line on the chart and its value at the bar under the pointer.', 'These are the numbers the brain actually used or read, not decoration.', 'Click one to hide it.'],
  shadeyes: ['Violet shading', 'Bars where the brain\'s conditions were all met.', 'It shows at a glance when the brain wanted in, whether or not an order followed.'],
  shadeheld: ['Blue shading', 'Bars where the stock was held.', 'Compare it with the violet: held without violet usually means a timed exit is counting down.'],
  pane: ['The analysis pane', 'The lower chart shows the brain\'s own measure. For a model that is its confidence, as a solid line, against the dashed line it must beat. For the combined brain there are two models and a strip showing when the cost was low enough.',
    'A model does not predict a price path, so there is nothing honest to draw on the candles. Its confidence against its threshold is the honest picture.'],
  past: ['You are viewing the past', 'The amber frame means the screen is showing an earlier moment, not the latest one.', 'So you never mistake a replay for now.', 'Jump to latest returns to the newest bar.'],
  focus: ['Trade replay', 'One finished trade: the box runs from the bar it was bought to the bar it was sold, between the entry and exit price. Green box = gained after costs, red = lost.',
    'A single trade is the easiest way to understand the brain: why it got in, what happened, why it got out.', 'Why it bought / Why it sold show the reason for each end. Play runs it forward bar by bar. The arrows step to the previous or next trade. ✕ closes the replay.'],
  why: ['The Why panel', 'The reason behind the decision on one bar of one stock: by default the latest bar, or any candle you click.', 'Every decision is stored with its reason before the result is known, so this can never be rewritten afterwards.'],
  pin: ['Pinned', 'The panel is locked to a candle you clicked.', '', 'Unpins it, so the panel follows the latest bar again (Esc does the same).'],
  verdict: ['The decision', 'BUY, SELL, HOLDING or NO TRADE for this bar, with one sentence saying why.', 'One action per stock per bar, never more.'],
  vote: ['The vote', 'Each condition the brain needs, the number it saw, and the number it needed. ✓ means met. The thin bar shows how close it was; the white tick is the target.', 'A buy needs every ✓. This shows exactly which condition said no.'],
  next: ['What happened next', 'The safety checks the order went through, the order itself, its cost, and the final result of the trade.', 'A decision is only a wish. This shows what actually happened to it, and only as far as the viewer clock has reached.'],
  position: ['Your position in this stock', 'Whether you hold it, the price you got in at, the gain or loss right now, and the break-even price (entry plus the cost of getting in and out).', 'Break-even is the price it must pass before the trade makes anything.'],
  record: ['The record', 'When this decision was written down, and its fingerprint in the tamper-proof log.', 'It is the proof that the decision was made before the outcome was known.'],
  'tl-start': ['Back to the start', '', '', 'Moves the viewer clock to the first bar of the run.'],
  'tl-back': ['Back one bar', '', '', 'Moves the viewer clock back five minutes (left arrow key).'],
  'tl-play': ['Play', 'Replays the run forward from where the viewer clock is.', 'Watching a day in a minute or two shows the rhythm of the decisions.', 'Starts or pauses the replay (space bar). It moves only what you see; the real run is not affected.'],
  'tl-fwd': ['Forward one bar', '', '', 'Moves the viewer clock forward five minutes (right arrow key).'],
  'tl-next': ['Next trade', '', 'Most bars are "nothing to do". This skips to the interesting ones.', 'Jumps to the next buy or sell and shows its reason (T key; Shift+T goes back).'],
  speed: ['Replay speed', 'How fast Play runs.', '', 'Choose slow, normal or fast.'],
  scrub: ['The timeline', 'The whole run from left to right. Marks show buys (▲), sells (▼), blocked orders (◆) and halts (■).', 'It is the viewer clock. Everything on screen shows the run as it stood at this moment, and nothing later is ever shown.', 'Drag it to look at any moment.'],
  live: ['Latest', 'Shows whether you are at the newest bar. LIVE means the run is still going and the screen is following it.', '', 'Jumps back to the newest bar.'],
  'tab-positions': ['Positions', 'A table of every stock: held or not, entry price, gain or loss, break-even, and the latest decision.', 'The same facts as the stock list, with more columns.', 'Shows the table. Click a row to chart that stock.'],
  'tab-pnl': ['P&L', 'Your result after costs, drawn over the whole run, with a dot at every finished trade and a dashed line for just holding.', 'It shows when the money was made or lost, not only the total.', 'Shows the chart. Click a dot to replay that trade.'],
  'tab-trades': ['Trades', 'One row per finished trade: when it bought, when it sold, the cost, the result and why it sold.', 'A trade is the unit that makes or loses money.', 'Shows the list. Click a row to replay that trade on the chart.'],
  'tab-activity': ['Activity', 'Everything that happened, newest first, in plain sentences.', 'It is the full diary of the run.', 'Shows the list. Click a line to jump to that moment.'],
  'tab-safety': ['Safety', 'One card for every order the safety layer stopped: what it tried, what stopped it, the evidence, and what you should do.', 'A blocked order is the system working, not failing. A number here means there is something to read.', 'Shows the cards.'],
  'tab-report': ['Report', 'A plain recap of the run and the verdict of the independent audit.', 'The audit is a separate program that re-checks the whole log without trusting the live system.', 'Shows the report, with a button to replay the run.'],
  'tab-scout': ['Scout', 'Each morning before the open, a plain program ranks the whole stock universe and proposes 5 to 8 names to watch, with one sentence each.', 'It is the front door to the system: it decides which stocks the rest of the system looks at. It uses no AI model, only arithmetic you can check, and it never places an order.', 'Opens the Scout view above this panel. The days it ran are listed here.'],
  'scout-lead': ['Lead agent', 'An AI model that reads the overnight headlines for the whole universe and the rule-based Scout\'s table, and writes a short report: which names are worth watching, why, what would prove the idea wrong, and what to look at after the open.', 'The Scout only knows numbers. The Lead knows what happened (an earnings beat, a downgrade, a takeover letter). Everything it knows is in the input that was logged, and anything it cites that was not in that input is removed.', 'The box at the top right switches between versions of its instructions.'],
  'scout-confidence': ['Five kinds of confidence', 'The agent rates five separate questions low, medium or high: is the event real, is the company really exposed, is the impact big, is it not already in the price, is the timing right.', 'One overall number hides the weak spot. A real event that is already priced in is not an opportunity.'],
  'scout-outcomes': ['After the day', 'What the stocks actually did from the 09:30 open to the close, after trading costs, for the Lead\'s picks, the rule-based Scout\'s picks, the random control group and the market. The agent never saw this.', 'To check the agent\'s judgment against reality. One day of a few names is noise, not evidence, so look for a pattern over many days before believing any of it.'],
  'scout-held': ['Held positions', 'Stocks the desk already owns come first in the agent\'s input. For each it says whether to hold, watch closely or exit, and what changed since the last look.', 'Owned names matter more than new ideas, and a follow-up look only needs to say what changed. Today the 5-minute desk closes everything each day, so this is empty until positions can be carried.'],
  'scout-passed': ['Passed over', 'Names the agent looked at and rejected, with its reason, and what they did afterwards.', 'If the rejected names do as well as the picks, the agent\'s judgment is adding nothing.'],
  'scout-controls': ['Your controls', 'What you can do with these names. Today that is the watchlist: the stocks the runner follows. Add a pick from any card, add a whole group at once, or take a name off with its x.', 'The Scout and the Lead only propose. This is where you decide. Every change is checked against live prices and logged with where the name came from.', 'Adding changes the list only. Nothing trades until you press Start. The list can only change while the session is stopped, because taking a held stock off a running list could close everything.'],
  'scout-add': ['Add to the watchlist', 'Puts this stock on the list the runner follows, after checking its live price and spread against the desk\'s rules.', 'So a name you like from the report can get into the session in one click.', 'If the check fails, a message says why. To use it anyway, use Stocks in the top bar and type a reason.'],
  'scout-coming': ['What you can do now', 'Sell now sells one stock at the runner\'s next cycle (about 20 seconds) through the same safety checks. Hold stops the rule from selling it until you lift it; the 15:55 close, the end-of-day close-out and the safety stops still sell. Never buy stops new buys of that stock. Each one is logged as a user override and scored later in your own scoreboard.', 'Buy now buys one share, through every safety check, and holds it until you lift the Hold. Taking a stock off the list stops new buys of it; you choose whether its position stays until the close or is sold now.'],
  'owner-calls': ['Your call', 'Buy now (one share of a watchlist stock you do not hold), Sell now, Hold or Never buy for this one stock, and, when overnight holds are on, Carry or Sell at close. The first click on Buy now or Sell now only arms it; the second one sends it. A Buy now is then held against the rule\'s exits until you lift the Hold. Everything here is logged as a user override and shown in the Activity tab.', 'The runner reads your call within about 20 seconds. If the market is closed, the session is paused, or the stock is held (for a buy) or not held (for a sale), it says so and does nothing.'],
  'carry-mode': ['Overnight holds', 'Off = everything is sold before the 4 pm bell, as always. Ask = from 3:40 pm it proposes which stocks to keep overnight and you press Carry or Sell at close for each; no answer = sold. Auto = it decides inside your limits (at most 2 stocks, 3 nights, a stop 1-4% below, never over a weekend without you). Manual = only your own Carry calls.', 'A kept stock has a stop order resting at the broker all night, so a closed Mac or a stopped runner cannot leave it unprotected. Emergency stop and every safety stop still sell it. Works only when the runner was started with overnight holds allowed.'],
  'scout-status': ['The Scout\'s status', 'Which day you are looking at, and when the Scout made its picks. SHADOW means it only proposes: nothing trades from this list until you put the names on the console yourself.', 'So you can tell a proposal from an action.', 'The day box switches to another day the Scout ran.'],
  'scout-picks': ['The picks', 'One card per proposed stock. The big number is its score out of 100. Each bar below it is the stock\'s rank on one fact, among every eligible name that day: a full bar means top of the list. Green and red numbers are price moves, not advice.', 'The cards show why a name was chosen, in the same four facts for every name, so you can see when a pick is thin.', 'Amber text means the pick rests on fewer than four facts.'],
  'scout-funnel': ['The funnel', 'How many stocks the Scout started with, how many passed the price and history filters, how many it picked, and the size of the random control group.', 'To show how selective the pick is. Six out of a couple of hundred is a very small slice.'],
  'scout-coverage': ['Was the data there?', 'For each of the four facts, how many eligible names it could be worked out for. Before the open many stocks have not traded yet, so the gap and early volume are often missing.', 'A fact that is missing for most names cannot rank them. When that happens, the picks lean on whatever facts were left, and the amber note says so.'],
  'scout-ranked': ['The ranking', 'The top of the full list. The four small bars are the stock\'s rank on gap, early volume, sector and trading cost; a dashed bar means that fact was missing. The score is the weighted average of the facts that were available.', 'So you can see how close the next name was, and how the picks differ from the ones just below them.'],
  'scout-control': ['The random control group', 'The same number of stocks, drawn at random from the eligible names the Scout did not pick, the same way every time for a given day.', 'To have something to compare against. Picks that beat a random draw by the same rule would be interesting; picks that do not would mean the Scout adds nothing.'],
  'scout-excluded': ['Left out', 'Stocks the Scout did not consider, and why: usually the price is outside the allowed range, or there is not enough history.', 'So nothing disappears silently.'],
  'scout-settings': ['How this run was set up', 'The weights, the price filter, the pre-open window, the data source and the version of the Scout that made these picks.', 'So any day can be traced back to exactly the setting that produced it.'],
  'scout-board': ['Scoreboard: picked vs random', 'On each rehearsal day the same trading rule runs twice: on the Scout\'s picks and on the random control group. This compares the two after costs, per stock, day by day.', 'It is how we find out whether the Scout adds anything. It shows nothing until 20 days have been paired, because a few days are luck.'],
  'tab-analyst': ['Analyst', 'The AI analyst\'s sessions for this run. It looks at a stock the way you do: zooms out and in, puts lines and averages on the chart, compares with other stocks, reads the ML model, then makes a plan or passes.', 'It runs on its own in a separate process and changes no decision and no order. Its plans are scored afterwards so we can learn whether it adds anything.', 'Shows the list. Click a session to replay every zoom it made.'],
  'desk-status': ['The desk process', 'Whether the analyst process is running, and how many sessions and dollars it has used today against its daily caps.', 'The analyst costs real money per session, so the caps are enforced and shown. Nothing here can start or stop it.'],
  'dv-rows': ['Analyst sessions', 'One row per session: when (the bar it looked at), the stock, why it looked (an ML buy, or a routine check), its verdict, whether it agrees with the ML model, and the result once the day is over.', 'The result is the plan scored with the same fill rules and costs as the engine. One result means nothing; hundreds might.', 'Click a row to replay the session on the chart.'],
  'dv-chart': ['The replay chart', 'The chart moves to each window the analyst looked at and draws the lines it put down, labelled. Dimmer candles are from before this run started: they come from the data source, so the analyst (and you) can scroll back as far as it did.', 'So you can see exactly what it saw, not a summary of it.', 'Drag to scroll back in time, scroll to zoom.'],
  'dv-steps': ['The steps', 'One chip per thing the analyst did, in order: zoom, levels, box, indicator, compare, ML read, then the plan.', 'The order shows how it reasoned. A red chip is a call that failed or a plan the checker rejected.', 'Click a chip to jump to that step.'],
  'dv-step': ['What this step did', 'A plain sentence for the step on screen: what the analyst asked for and the numbers that came back.', 'Every price in its plan must be one of these numbers; it can never type its own.'],
  'dv-play': ['Play', 'Steps through the whole session automatically, about every two and a half seconds.', 'Watching it in order is the quickest way to follow its thinking.', 'Starts or pauses. The arrow keys step by hand; Esc closes the replay.'],
  'dv-plan': ['The plan', 'Its decision: a buy with an entry, a target, a stop and a time limit, or a pass. Then its reason in plain English and what would prove it wrong.', 'In shadow mode the plan is only recorded and scored. It is not acted on.'],
  'dv-close': ['Close the replay', '', 'Takes you back to the run\'s own chart.', 'Closes the replay. The session stays in the list.'],
  dockhide: ['Hide the bottom panel', '', 'Gives the chart more room.', 'Hides or shows the panel.'],
  pnlread: ['Reading the P&L chart', 'Green area above zero is gain, red below is loss. Move the pointer over the chart to read any moment.', 'Finished trades and still-open positions are shown separately, because an open gain is not yours until it is sold.'],
  holds: ['Show every decision', 'Most decisions are "nothing to do", so they are hidden.', '', 'Shows or hides them.'],
  replaybtn: ['Replay this run', '', '', 'Goes back to the first bar and plays the run forward.'],
  honesty: ['The honesty line', 'A reminder that this is a sandbox. A good day here is not evidence that the brain makes money.', 'Every brain tested so far failed its tests on history. The screen proves the machinery is safe and honest; it does not prove profit.'],
  tested: ['How this brain tested', 'Its average result per day on years of history, after costs, and whether it passed the tests.', 'One day on this screen is far too little to judge a brain. This number is the real evidence.'],
  trials: ['Trials used', 'How many rules have ever been tested, out of a budget of 300.', 'The more rules you try, the more likely one looks good by luck. Counting every try keeps the results honest.'],
  audit: ['Audit verdict', 'PASS, REVIEW or FAIL from the independent audit of this run.', 'FAIL means do not trust this run until you understand why.'],
  help: ['Help', 'A one-page reference: what each area shows, the keys, and what every safety check means.', '', 'Opens the reference.'],
  's-mode': ['Live or rehearsal', 'Live dry run: today\'s real prices, no orders sent. Rehearsal: a real past day played back, available any time.', 'Start with a rehearsal if the market is closed or you just want to see it work.', 'Switches the form between the two.'],
  's-brain': ['Choosing the brain', 'Each option says what it does and how it tested on history.', 'The combined brain buys only when two models agree and the cost is low. The simple rules are easier to follow on the chart.', 'Click one to select it.'],
  's-stocks': ['Choosing the stocks', 'Type symbols or click the suggestions.', 'Big, heavily traded stocks cost least to trade. Three to five is plenty to watch.'],
  's-check': ['Check against live prices', 'Tests each stock against the rules for a tradeable stock: price, trading volume, and the gap between buying and selling price.', 'A stock that fails would cost too much to trade.', 'Runs the check and shows the result for each stock.'],
  's-entry': ['How it buys', 'Buy at once pays the full gap between buying and selling price. Waiting briefly tries for a better price first.', 'It only changes the cost of getting in, never the decision.', 'Selects one.'],
  's-speed': ['Rehearsal speed', 'How long each five-minute bar takes to play.', '', 'Selects one. Instant finishes in seconds.'],
  's-planted': ['Planted problems', 'Adds three deliberate faults: a stale price, a late bar, and a phantom position that triggers a halt.', 'So you can watch the safety layer catch them.', 'Turns them on or off.'],
  's-go': ['Launch', 'Starts what you set up.', 'A live session launches stopped and waits for your Start. A rehearsal starts playing by itself. Neither can send a real order.', 'Launches and opens the new run on this screen.'],
};
const TOUR = ['net', 'hold', 'mode', 'brain', 'rail', 'near', 'chart', 'pane', 'why', 'vote', 'scrub', 'tl-play', 'tab-pnl', 'tab-trades', 'tab-safety', 'lights', 'setup', 'start', 'estop', 'honesty'];

export function init(a) {
  app = a;
  try { on = localStorage.getItem('cockpit.learn') === '1'; } catch (e) { /* off */ }
  document.body.classList.toggle('learn', on);
  window.addEventListener('resize', () => { layout(true); place(); });
  document.addEventListener('scroll', () => layout(true), true);
  if (on) startTimer();
}
export const isOn = () => on;
export const tipOpen = () => cur != null;

function startTimer() { clearInterval(timer); timer = setInterval(() => layout(false), 500); }
function visible(el) {
  const r = el.getBoundingClientRect();
  if (r.width < 2 || r.height < 2) return null;
  const x = Math.min(Math.max(r.left + Math.min(r.width / 2, 40), 0), innerWidth - 1), y = Math.min(Math.max(r.top + r.height / 2, 0), innerHeight - 1);
  if (r.bottom < 0 || r.top > innerHeight || r.right < 0 || r.left > innerWidth) return null;
  const hit = document.elementFromPoint(x, y);
  return hit && el.contains(hit) ? r : null;
}
const find = id => [...document.querySelectorAll(`[data-tip="${id}"]`)].find(visible) || null;

// Draw one "?" at the top-right corner of every explained element that is actually visible right now.
export function layout(force) {
  const L = $('learnlayer');
  if (!on) { if (L.innerHTML) L.innerHTML = ''; sig = ''; return; }
  L.style.display = 'none';                                       // so the badges never hide what they are measuring
  const out = [], seen = new Set();
  for (const el of document.querySelectorAll('[data-tip]')) {
    const id = el.dataset.tip; if (!TIPS[id] || seen.has(id)) continue;
    const r = visible(el); if (!r) continue;
    seen.add(id);
    out.push([id, Math.round(Math.min(Math.max(r.right - 9, 2), innerWidth - 18)), Math.round(Math.min(Math.max(r.top - 7, 2), innerHeight - 18))]);
  }
  L.style.display = '';
  const s = JSON.stringify(out);
  if (s === sig && !force) return;
  sig = s;
  L.innerHTML = out.map(([id, x, y]) => `<button class="qb ${cur === id ? 'cur' : ''}" data-act="tip" data-id="${id}" style="left:${x}px;top:${y}px" aria-label="Explain: ${esc(TIPS[id][0])}">?</button>`).join('');
}

function place() {
  const T = $('tip'), R = $('tipring');
  T.hidden = true; R.hidden = true;                                 // out of the way first, so the box never hides its own target
  if (cur == null) return;
  const el = cur === 'intro' ? find('learn') : find(cur), r = el ? el.getBoundingClientRect() : null;
  T.hidden = false;
  const w = T.offsetWidth, h = T.offsetHeight;
  if (!r) { R.hidden = true; T.style.left = Math.round((innerWidth - w) / 2) + 'px'; T.style.top = Math.round((innerHeight - h) / 2) + 'px'; return; }
  R.hidden = false;
  Object.assign(R.style, { left: (r.left - 4) + 'px', top: (r.top - 4) + 'px', width: (r.width + 8) + 'px', height: (r.height + 8) + 'px' });
  let top = r.bottom + 12; if (top + h > innerHeight - 8) top = r.top - h - 12;
  if (top < 8) top = Math.max(8, Math.min(innerHeight - h - 8, r.top));
  let left = r.left + r.width / 2 - w / 2;
  if (top < r.bottom && top + h > r.top) left = r.right + 14 + w < innerWidth ? r.right + 14 : r.left - w - 14;      // beside a tall element, not over it
  const side = el.closest('#rail, #why');                           // explain a side panel from beside it, so the panel stays readable
  if (side) { const b = side.getBoundingClientRect(); left = side.id === 'rail' ? b.right + 10 : b.left - w - 10; top = Math.max(8, Math.min(innerHeight - h - 8, r.top - 6)); }
  T.style.left = Math.round(Math.max(8, Math.min(innerWidth - w - 8, left))) + 'px'; T.style.top = Math.round(top) + 'px';
}

function show(id) {
  const t = TIPS[id]; if (!t) return;
  cur = id;
  const row = (label, text) => (text ? `<div class="tq">${label}</div><p>${esc(text)}</p>` : '');
  const steps = tour ? tour.list : null, i = steps ? steps.indexOf(id) : -1;
  $('tip').innerHTML = `<div class="th"><b>${esc(t[0])}</b><button class="tbtn" data-act="tip-close" aria-label="Close">✕</button></div>
    ${row('What it is', t[1])}${row('Why it is there', t[2])}${row(id === 'intro' ? '' : 'If you press it', t[3])}
    <div class="tf">${steps && i >= 0
      ? `<span class="mute">${i + 1} of ${steps.length}</span><span class="spacer"></span><button class="btn small" data-act="tour-step" data-d="-1" ${i ? '' : 'disabled'}>Back</button>
         <button class="btn small primary" data-act="${i < steps.length - 1 ? 'tour-step' : 'tip-close'}" data-d="1">${i < steps.length - 1 ? 'Next' : 'Done'}</button>`
      : `<button class="btn small ${id === 'intro' ? 'primary' : ''}" data-act="tour">Take the tour (2 minutes)</button><span class="spacer"></span>${id === 'intro' ? '<button class="btn small" data-act="tip-close">Explore by myself</button>' : ''}`}</div>`;
  layout(true); place();
}
function close() { cur = null; tour = null; place(); layout(true); }

function startTour() {
  $('tip').hidden = true; $('tipring').hidden = true;
  const list = TOUR.filter(find);
  if (!list.length) return;
  tour = { list }; show(list[0]);
}

export function toggle() {
  on = !on;
  try { localStorage.setItem('cockpit.learn', on ? '1' : '0'); } catch (e) { /* not remembered */ }
  document.body.classList.toggle('learn', on);
  if (on) { startTimer(); layout(true); show('intro'); } else { clearInterval(timer); close(); }
  app.render();
}

export function handle(act, el) {
  if (act === 'learn') return toggle(), true;
  if (act === 'tip') { tour = null; if (cur === el.dataset.id) close(); else show(el.dataset.id); return true; }
  if (act === 'tip-close') return close(), true;
  if (act === 'tour') { if (!on) toggle(); return startTour(), true; }
  if (act === 'tour-step') { const i = tour ? tour.list.indexOf(cur) + (+el.dataset.d) : -1; if (tour && tour.list[i]) show(tour.list[i]); return true; }
  return false;
}
export function afterRender() { if (on) requestAnimationFrame(() => { layout(false); if (cur != null) place(); }); }
export function clickedOutside(target) { if (cur != null && !tour && !target.closest('#tip') && !target.closest('#learnlayer')) close(); }
