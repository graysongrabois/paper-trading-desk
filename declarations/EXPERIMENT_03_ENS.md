# EXPERIMENT_03 — the combined brain: both models must agree, low toll only, one- and two-hour holds

**Declared 2026-11-05, before any EXPERIMENT_03 model fit or result.** Frozen by hash in the registry. Nothing below may change after a
result is seen. Paper only; the sealed sample (dates >= 2024-11-01) is never read.

## Where this idea comes from (said plainly, because it matters for how to read the result)
This design was written **after** seeing EXPERIMENT_02 on the same discovery data. EXPERIMENT_02 showed that the pickier a model was, the
more each trade earned before costs, and that its only net-positive settings were the pickiest two. It also showed that the profit lived in
one test year (April 2019 to March 2020) and that the most recent period was the worst. So this experiment is a follow-up chosen with
knowledge of the data. That is allowed only because (a) every trial is counted (K goes from 93 to 97 and the deflated Sharpe ratio and the
Reality Check are computed on the cumulative set), (b) the gate is unchanged, and (c) the sealed sample stays the final judge. A pass here
would be a hypothesis, not evidence of profit. Honest prior: still no edge after costs.

## What is being tested
Three ideas at once, as one framework:
1. **Agreement.** Enter only when the boosted-tree model and the random forest each put the bar in their own top q% of predictions.
2. **Low toll only.** Enter only when the measured round-trip cost at the decision bar is at most **3.0 bp**. The number was read off the
   measured cost table (`data/raw/quotes/schedule_measured.json`) before any result: it admits stocks under $200 after roughly 10:00-11:00
   and excludes stocks above $200 and the opening half hour, where the round trip costs 3 to 16 bp.
3. **Slower holds.** One-hour holds (12 bars) and two-hour holds (24 bars).

## Fixed design
- Track / universe / costs / fills: 5-minute track, Universe A (point-in-time top 150), long-only, flat overnight, existing session rules,
  measured cost schedule, variants cost x0.5/1/2/3 and delay 0/1/2, primary `cost1_delay0`. Evaluation window 2018-04-01 .. 2024-10-31.
- **Models:** exactly the EXPERIMENT_02 recipes (same 18 inputs, same hyperparameters, seed 7, same seven walk-forward folds with 21
  months to fit and 3 months to set thresholds, same 7% training sample capped at 400k rows per fold).
  - One-hour rules use the **EXPERIMENT_02 model files unchanged** (`models/exp02`).
  - Two-hour rules use new fits of the same recipes on a **two-hour label**: y = 1 if the return from the open of bar t+1 to the open of
    bar t+25 (cut short at the forced-exit bar) exceeds 2 x the round-trip cost. Files in `models/exp03_h24`, sample in
    `data/derived/exp03/train_sample_h24.parquet`.
- **Entry:** p_gbt >= its threshold AND p_rf >= its threshold AND round-trip cost at this bar <= 3.0 bp. Thresholds are the q05 or q02
  thresholds each model fixed on its own 3-month threshold window. No new thresholds are estimated.
- **Position:** `_enter_hold(entry, hold)` restarted each session day; hold = 12 or 24 bars.
- **Trials (4):** `ens_h12_q05`, `ens_h12_q02`, `ens_h24_q05`, `ens_h24_q02`. No other variant is run. K on the 5-minute track: 93 -> 97.
- **Statistics:** DSR at the cumulative K (97) with the cross-trial variance (floored) of the cumulative Universe-A 5-minute confirmatory
  set; PBO and the Reality Check on the cumulative matrix (29 + 6 + 4 = 39 columns) over the common dates. Criterion unchanged
  (`net_sharpe_daily_DSR2026`); Reality Check statistic: mean daily net return versus cash, B = 2000, mean block 10 days.
- **Gate:** the existing `GATE` unchanged plus Reality Check adjusted p < 0.05. Report per-fold results so a one-year edge is visible.
- **Noise audit first:** `scripts/null_audit_ens.py` runs this whole pipeline (both label horizons, all fits, thresholds, agreement, cost
  cap, simulation, statistics, Reality Check) in 50 no-edge worlds; the experiment is blocked unless the full gate passes in <= 5% of them.
- **Live model:** as in EXPERIMENT_02, one extra fit per model on 2022-11-01 .. 2024-10-31 serves dates >= 2024-11-01 in the sandbox.

## Stop rule
If no trial passes every pre-sealed gate item: write the null. No third round of price-and-volume models on 5-minute bars. The next idea
would have to bring new information (for example news or earnings dates) or a different horizon, be declared first, and count toward K.

## Judgment calls
- The cost cap uses the cost table's price and time-of-day buckets, not a per-stock liquidity measure; it is a proxy for "cheap to trade".
- A rule that never trades in a noise world is counted as failing every statistical item (it has no Sharpe ratio).
- Training rows for the two-hour label are the same sampled bars as EXPERIMENT_02 wherever the bar is eligible; only the label differs.
- Execution improvements discussed with the user (patient orders, retrying a bad quote) are live-path changes; they are **not** part of
  this experiment and cannot be tested on history. Costs here are the same full measured spread as in every earlier experiment.
