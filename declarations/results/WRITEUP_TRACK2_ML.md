# EXPERIMENT_02 (ML on 5-minute bars): result write-up

**Date:** 2026-11-05. **Status:** discovery sample only; sealed sample NOT opened. **Verdict: NULL.**

**The answer in one paragraph.** We trained two kinds of model (boosted trees and a random forest) to say "the next hour is worth trading" using recent price, volume and time of day, and let them trade only when they were most confident (top 10%, 5% or 2% of their predictions). Over April 2018 to October 2024, none of the six settings passed the gate. Only the two most selective settings (top 2%) made a small positive amount after costs on average, and that disappears when costs are doubled; most of it comes from a single year (2019). The most selective boosted-trees setting looks best on paper (0.6 bp per day after costs), yet once we correct for having tried 93 things in total, it is indistinguishable from luck (Reality Check p = 0.66). This is the result the research papers predicted, and the instrument handled it the right way: the noise audit showed it does not invent edges, and it did not invent one here.

## What was tested
Six pre-declared rules, `ml_gbt_q10/q05/q02` and `ml_rf_q10/q05/q02`, long-only, 5-minute bars, Universe A (point-in-time top 150, 321 names), flat overnight, measured trading costs, fills at the next bar's open. Walk-forward: seven 12-month test periods starting April 2018; each model trained on the 24 months before its test period (21 months to learn, 3 months to set the "top x%" cut-off, then frozen). Declaration: `declarations/EXPERIMENT_02_ML.md` (frozen before any real-data fit). Total trials on this track: **K = 93 of 300**.

## The six trials
| Rule | Share of time in a trade | Net per day (bp) | Gross per trade / round-trip cost (bp) | Net-positive at 1x / 2x cost / 1-bar delay | DSR at K=93 (needs 0.95) | Reality Check p (needs < 0.05) |
|---|---|---|---|---|---|---|
| ml_gbt_q10 | 17.9% | -1.01 | 1.7 / 2.8 | no / no / no | 0.00 | 1.00 |
| ml_gbt_q05 | 10.0% | -0.08 | 2.6 / 2.8 | no / no / no | 0.00 | 0.94 |
| ml_gbt_q02 | 4.5% | +0.62 | 5.2 / 2.7 | yes / **no** / yes | 0.00 | 0.66 |
| ml_rf_q10 | 15.6% | -0.96 | 1.4 / 2.7 | no / no / no | 0.00 | 1.00 |
| ml_rf_q05 | 8.9% | -0.27 | 2.1 / 2.7 | no / no / no | 0.00 | 0.97 |
| ml_rf_q02 | 4.3% | +0.22 | 3.8 / 2.7 | yes / **no** / yes | 0.00 | 0.84 |

(bp = 1/100 of a percent of the money traded. "Net" is after the measured trading cost.)

**Reading.** The more selective the model, the better it did (the pattern the idea predicted), but the best case earns about 5 bp per trade against a 2.7 bp round-trip cost. That thin margin vanishes at 2x cost, so it would not survive a slightly worse fill. No setting has a statistically positive alpha against the market, and the Reality Check, the test that accounts for picking the best of many tries, gives p between 0.66 and 1.00. The naive "best one alone" test would have said p = 0.20, still not significant, which is why the Reality Check sits in the gate.

## Does any edge live in one year? (per-fold, net bp per day)
| Test period | ml_gbt_q05 | ml_gbt_q02 | ml_rf_q05 | Always-long, same stocks |
|---|---|---|---|---|
| Apr 2018 - Mar 2019 | -1.4 | -0.5 | -2.1 | -8.2 |
| Apr 2019 - Mar 2020 | **+4.9** | **+5.8** | **+3.0** | -0.4 |
| Apr 2020 - Mar 2021 | +1.0 | +1.2 | +1.7 | -1.1 |
| Apr 2021 - Mar 2022 | -0.6 | -0.0 | -1.3 | -6.3 |
| Apr 2022 - Mar 2023 | -1.8 | -1.0 | -0.5 | -3.4 |
| Apr 2023 - Mar 2024 | -0.5 | -0.1 | -0.7 | -4.6 |
| Apr 2024 - Oct 2024 | -3.5 | -2.3 | -3.3 | -8.0 |

The only clearly positive period is April 2019 to March 2020 (which includes the March 2020 crash, an unusual market). In the other six periods the models lose or break even, and the most recent period is the worst. An edge that appears in one year out of seven and disappears afterwards is what noise looks like. Note that "always-long" (hold every stock all day, paying costs) loses money on this track, so the models beat it, but beating a strategy that loses to costs is not the bar.

## Checks that make the null trustworthy
- **Planted-edge test:** on synthetic data with a known +15 bp pattern, both models find it and finish net-positive with PSR > 0.95. The pipeline can see a real edge.
- **Noise audit of the whole pipeline:** 50 fake worlds with no predictability, full ML pipeline each (sample, training, thresholds, trading, statistics, Reality Check): 0 of 50 passed the full gate (limit: 5%). Reality Check rejected 0 of 50; the naive best-of-six test would have rejected 3 of 50 (6%), which is why the stricter test is in the gate. See `declarations/M4_NULL_AUDIT_ml.json`.
- **Leak tests:** features cannot see the future (prefix equals full, future bars never change a row); labels match hand-built timing examples (including forced exit and early-close days); shuffled labels destroy the planted edge; no training or threshold row is dated on or after its test period or in the sealed sample; the event-clock engine equals the vectorized engine to 1e-9 for an ML rule; fits repeat exactly.
- **Retrospective Reality Check on EXPERIMENT_01** (`reality_check_exp01.json`): on the 5-minute track, p = 1.00 (A and B); on the daily track, p ~ 0.01 for universes A and B, because long-only daily rules inherit the 2016-2024 market rise. That does not change the Track 1 verdict (no rule beat buy-and-hold or had alpha). Block length 10 days is this project's inference; Sullivan used B = 500.

## What this does not say
It says nothing about other horizons, 1-minute bars, short positions, other features, larger models, or stocks outside this pool. It does not say ML cannot work; it says this pre-declared design, trained honestly, found nothing it could keep after costs. The stop rule applies: **no second ML round on 5-minute bars without a new declared idea.** The sealed sample stays unopened (and is still refused for the 5-minute track).

## Declared deviations and judgment calls
Histogram gradient boosting instead of the XGBoost package (same algorithm family; XGBoost does not load on this Mac). The brief said 17 features but listed 18; all 18 were used. Full list in the declaration. The ML family's `trade_share` counts about 1% extra bars (a March 2018 warm-up month) and the random same-trade-count baseline was not run for this family (report-only item, not in the gate).

## Needs a Fable review
1. Whether the noise audit's use of 17 symbols and 3 folds (not the full 320 names and 7 folds) is enough, or whether the full pipeline should be audited once at full size.
2. Whether the Reality Check's per-column single-step adjusted p-value (used so each rule is judged on its own) is the right gate form, versus the family-level p only.
3. Live use (Stage 6) is not built: it waits for the Smallville session to commit.
