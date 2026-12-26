# EXPERIMENT_11: the swing track's first family, "label first, then hold for days"

Written 2026-11-08 (Opus session at the owner's instruction "do all of it"), frozen by hash in the registry before the declared run.
**Not reviewed by Fable before freezing** (MASTER_PLAN §12 item 5 asks for that; the owner asked for the whole plan to be done in this
session). This is stated so a later review can weigh it.

## 1. Question
On 2016-04-01 .. 2024-10-31 (the discovery sample; the sealed sample stays closed), does buying stocks whose 20-session trend label is
bullish and that sit above their 50-session average, and holding them for a few sessions under an ATR bracket, beat (i) holding the same
slots, (ii) the market's return (alpha), and (iii) the same rule with random entry days, after the measured costs?

## 2. Where the idea came from (and why that matters)
From the 2026-11-07/08 paper rehearsals (895 trades, Oct 12 .. Nov 6 2026; `run_history/REHEARSAL_BATCH_2026-11-07.md` and the what-if of
2026-11-08): the trend label separated five-session outcomes (no ML, bought at the open: bullish +140 bp, bearish -170, every week), names
opening more than 1% down lost, and tight fixed stops were hit by noise. That window is inside the sealed dates but is not research data and
is not read here. The 2016-2024 bars were not used to choose the rule. **Caveat:** EXPERIMENT_01 already tested 29 price rules on the same
daily bars (including trend-following ones); the swing track has its own K budget (MASTER_PLAN §4a, 30), so this family is not deflated
by those 29. A reader who counts them jointly should treat any pass with more suspicion.

## 3. The family (code: `src/aise/engine/swing_rules.py`, `declared_swing_family()`, committed b3fa6f8 before any result was seen)
Signal at the close of session t, using sessions up to t only:
- close_t / close_{t-20} - 1 > +2% (the project's label, `regime.py` ret20_pm2pct_v1);
- close_t > mean of the last 50 closes;
- a valid ATR(14) (simple mean of the true range over 14 sessions);
- trial 4 only: volume_t >= 1.5 x the mean volume of the previous 20 sessions ("unusual volume").
Entry: the next session's open, unless it opens more than 1% below close_t (the order is not sent; counted).
Bracket from the fill: stop = 1 x ATR/close_t, target = 2 x ATR/close_t. Exit at the open, inside the session (stop first if both), or after
`max_sessions` held at the next open (`engine/swing.py` contract, unchanged).

| trial | rule_id | max_sessions | extra |
|---|---|---|---|
| 1 | sw_label_t2 | 2 | |
| 2 | sw_label_t5 | 5 | |
| 3 | sw_label_t10 | 10 | |
| 4 | sw_label_t5_vol15 | 5 | volume >= 1.5 x its 20-session average |

## 4. Counting
**K_swing = 5:** one exploratory timing look at sw_label_t5 (2026-11-08, before freezing: +3.3 bp per trade net, daily Sharpe 0.011, 35,076
trades, exposure 32%), recorded as an exploratory swing trial, plus the four declared trials. DSR is computed at K = 5. Budget 30.

## 5. Setup
Universe A: the point-in-time top-150 monthly lists (`load_monthly_lists`), the names with stored daily split-adjusted bars (321), 150 equal
slots, an entry only on a session the name is in the list that month. Costs: the measured half-spread at the 09:30 slot for the price bucket,
both sides (`CostSchedule` "daily"). Sensitivities per trial: cost x0.5, x2, x3, and the entry one session late. Market for alpha: Ken French
daily Mkt-RF + RF (HAC 5 lags). Random-entry baseline for the best trial: 100 draws, the same number of entries per symbol on random sessions
where the name is in the list and has an ATR, the same brackets.

## 6. Gate (all items must pass; `src/aise/stats/swing_gate.py`)
a. net per day > 0 at x1 cost, at x2 cost and one session late; b. gross per trade >= 2 x cost per trade; d. DSR(K=5) >= 0.95,
DSR(upper effective K) >= 0.90, PBO <= 0.10, MinTRL <= sample length; e. Sharpe above the same slots' buy-and-hold, alpha's 95% interval above
zero, Sharpe above the random-entry 95th percentile; f. Reality Check per-column adjusted p < 0.05.
**Precondition:** `declarations/M4_NULL_AUDIT_swing.json` says PASS (full statistical gate in at most 5% of 50 no-edge worlds).

## 7. What happens next, whatever the result
The write-up (`declarations/results/WRITEUP_SWING_EXP11.md`) reports every trial, the per-year split, the exit reasons, the gap-through-stop
losses and the random-entry comparison in plain English. A pass makes a **candidate**, not a strategy: the sealed sample is opened only on the
owner's explicit go, and paper trading of swing positions needs the overnight-carry live path, its review and a dry run first. A null is
written up as a null; changing the rule after seeing it is a new declaration with new K.

## 8. Known limitations
Dividends are not modeled (split-adjusted bars), which slightly understates long holding; stop fills assume the stop price (gap opens are
modeled); the pool is an unaudited community membership list with survivors where identity was unresolved; daily bars are SIP-based research
bars, the live feed is IEX.
