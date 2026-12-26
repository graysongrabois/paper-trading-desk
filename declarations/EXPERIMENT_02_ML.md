# EXPERIMENT_02 — boosted trees and random forest on 5-minute bars, declared before any model sees real data

**Status: DECLARED 2026-11-05 by the build session (Sonnet 5.5) from `ML_EXPERIMENT_SPEC.md` (written by the Fable session), without changes of substance.
The sha256 of this file is written to the registry before any real-data fit. Any later edit is a change record and counts toward K.** Tags: [I] inference.

## Question
Can a model that reads recent price, volume and time-of-day say "the next hour is worth trading" often enough, and only when its confidence is in the top
few percent, to beat the measured trading cost? The 29 simple rules traded constantly and all lost at 5-minute speed; this family is selective.
**Honest prior: no edge** (Gaona: 3 of 24 stocks net-positive by 0.2-1.5 bp per trade). A clean null is a valid result.

## Rationale
Selectivity (few, high-confidence trades pay the cost less often) and information the 29 rules never saw (bar volume, time of day, today's VWAP, overnight gap).

## Fixed design
- **Track / universe:** 5-minute, Universe A (point-in-time top 150, 321-symbol union), long-only, flat overnight, existing session rules (15:50 entry cutoff, 15:55 forced exit),
  existing measured cost schedule, existing variants (cost x0.5/1/2/3, delay 0/1/2); primary `cost1_delay0`. No B or P runs.
- **Models (no hyperparameter search; `random_state=7`):**
  - `gbt` = `HistGradientBoostingClassifier(max_iter=300, max_depth=4, learning_rate=0.05, min_samples_leaf=200, l2_regularization=1.0, early_stopping=False)`.
  - `rf` = `RandomForestClassifier(n_estimators=300, max_depth=8, min_samples_leaf=200, max_features="sqrt", max_samples=0.5, n_jobs=4)`.
- **Declared deviation from Gaona:** gbt is scikit-learn's histogram gradient boosting (same algorithm family as XGBoost's `hist` method) because the XGBoost package does not load on this Mac without a system OpenMP library that can clash with scikit-learn's.
- **Label (entry bar t):** y = 1 if the return from the open of bar t+1 to the open of bar t+13 (12 bars = 1 hour; cut short at the forced-exit bar if first) exceeds 2 x the round-trip cost
  (`CostSchedule.per_bar_bp` at the entry bar plus the exit bar). Rows the engine would refuse (entry bar not on the same day, or opening at/after the entry cutoff) are not training rows.
- **Features (all trailing through the close of bar t):** log returns over 1, 3, 6, 12, 39, 78 bars; return since today's open; overnight gap; std of 1-bar returns over 12 and 78 bars;
  position of the close in the 78-bar high-low range; close/SMA20 - 1; close/SMA100 - 1; bar volume / mean volume of the previous 78 bars; volume of the last 12 bars vs the 78 before them;
  close / today's VWAP - 1; bars since the session open (0-77); round-trip cost in bp for this bar. Rows with any missing feature are skipped (position 0).
- **Walk-forward (7 folds):** 12-month test periods starting 2018-04-01 (last: 2024-04-01 .. 2024-10-31). Each fold trains on the 24 months before it: fit on the first 21 months, thresholds on the last 3 months, no refit.
  Evaluation window 2018-04-01 .. 2024-10-31. The sealed sample (>= 2024-11-01) is never read.
- **Training sample:** in-universe rows only (point-in-time membership), a fixed 7% sample chosen by a seeded hash of (symbol, bar time), capped at 400k rows per fold (the lowest hash values).
- **Settings (3 per model -> 6 trials):** trade only when the probability is at or above the threshold that the top 10%, 5% or 2% of predictions reached in the 3-month threshold window.
  Position = `_enter_hold(p >= threshold, 12)`. Rule ids: `ml_gbt_q10`, `ml_gbt_q05`, `ml_gbt_q02`, `ml_rf_q10`, `ml_rf_q05`, `ml_rf_q02`.
- **Live model:** one extra fit per model on 2022-11-01 .. 2024-10-31 (21 + 3 split); serves every bar dated 2024-11-01 or later; frozen, never retrained during trading hours (R15.2).
- **K:** 6 new confirmatory trials on the 5-minute track: 87 -> 93 of 300. DSR uses the cumulative track K (93) and the cross-trial variance (with the existing floor) of the cumulative
  Universe-A 5-minute confirmatory set. PBO and the Reality Check use the cumulative Universe-A 5-minute matrix (29 old + 6 new trials) on the common dates 2018-04-01 .. 2024-10-31.
- **Gate:** the existing `GATE` in `scripts/run_experiment.py`, unchanged, plus Reality Check p < 0.05 (White's test, stationary bootstrap B = 2000, mean block 10 trading days; blocks 5 and 20 reported;
  statistic: mean daily net return versus cash). Adding a test can only make the gate stricter. Trade share and lift over always-long are reported.
- **Criterion (R5.12):** unchanged, `net_sharpe_daily_DSR2026`.

## Judgment calls (conservative readings; written before any real-data result)
1. **Feature count.** The brief says 17 features but its list has 18 items. All 18 are used: 17 price/volume/time features (`ml/features.py`) plus the round-trip cost in bp, added from the cost schedule (2 x the half-spread at the bar's close price and time-of-day bucket).
2. **VWAP:** today's VWAP is the volume-weighted typical price (h+l+c)/3 (the function is not given the bar VWAP).
3. **"Last 12 bars vs the previous 78":** mean volume of bars t-11..t over the mean of the 78 bars before those (t-89..t-12).
4. **Windows are in bars**, not minutes, like the 29 rules; missing bars on thin names are not filled.
5. **Day-bounded holds:** the 12-bar hold restarts each session day, so a hold never chains across the overnight (the engine would drop the carried signal anyway).
6. **Exit not on the same day** (a missing late bar): the row is not eligible for training.
7. **Threshold = the (1-q) quantile of predicted probabilities** of in-universe eligible sample rows in the 3-month threshold window; the signal is `p >= threshold`.
8. **Architecture addendum** is a separate file (`ARCHITECTURE_ADDENDUM_2026-11-05.md`) so the frozen ARCHITECTURE.md keeps its hash.
9. **Reality Check** is also run retrospectively on EXPERIMENT_01 (`declarations/results/reality_check_exp01.json`); that changes no EXPERIMENT_01 verdict.

## Stop rule
If no trial passes the gate: write the null in plain English and stop. No second ML round on 5-minute bars without a new declared idea.
If a trial passes every pre-sealed item, stop and tell the user: the sealed look for the 5-minute track needs a separately designed step.
A great-looking result is a suspected leak until the leak tests (look-ahead, shuffled labels, fold hygiene, parity) pass again; it is reported as a hypothesis, never as profit.
