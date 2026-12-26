# EXPERIMENT_03 (combined brain on 5-minute bars): result write-up

**Date:** 2026-11-05. **Status:** discovery sample only; sealed sample NOT opened. **Verdict: NULL.**
Run: `exp03_A_5min_ens_20261105T232237Z`. Declaration: `declarations/EXPERIMENT_03_ENS.md` (frozen by hash before any result). Numbers below are read from `declarations/results/summary_A_5min_ens.json` and `result_cards_A_5min_ens.csv`.

**The answer in one paragraph.** We took the two models from EXPERIMENT_02 and let the system buy only when both agreed the bar was in their own top 5% (or top 2%), only when the measured round-trip cost was 3 bp or less, and held for one or two hours. None of the four settings passed the gate. The two pickiest settings (top 2%) made a small positive amount after costs on average and beat the cost hurdle, but neither passes the statistics: after correcting for having tried 97 things in total, the best one is indistinguishable from luck (Reality Check p = 0.77; deflated Sharpe ratio far below the 0.95 needed). This is the honest prior. The idea was chosen after seeing EXPERIMENT_02 on the same data, so even a pass would only have been a hypothesis.

## The four trials (Universe A, April 2018 to October 2024, 1,659 trading days)
| Rule | Trades | Time in a trade | Net per day (bp) | Gross per trade / round-trip cost (bp) | Net-positive at 2x cost / 1-bar delay | Alpha vs market (bp/day, 95% range) | Reality Check p (needs < 0.05) |
|---|---|---|---|---|---|---|---|
| ens_h12_q05 | 64,827 | 4.8% | +0.25 | 3.2 / 2.2 | no / yes | -0.11 (-1.22 to +1.01) | 0.83 |
| ens_h12_q02 | 28,099 | 2.0% | +0.40 | 5.8 / 2.2 | **yes** / yes | +0.21 (-0.64 to +1.07) | 0.77 |
| ens_h24_q05 | 46,690 | 6.1% | +0.19 | 3.2 / 2.2 | no / yes | -0.36 (-1.23 to +0.52) | 0.86 |
| ens_h24_q02 | 20,830 | 2.6% | +0.34 | 6.3 / 2.2 | **yes** / yes | -0.00 (-0.73 to +0.72) | 0.80 |

(bp = 1/100 of a percent of the money traded. "Net" is after the measured trading cost. Sharpe ratio per day: 0.013, 0.029, 0.008, 0.020.)

**Reading.**
- The cost cap did its job: the round-trip cost fell from about 2.7 bp (EXPERIMENT_02) to about 2.2 bp, and the pickiest settings keep about 6 bp per trade before costs. They stay net-positive when costs double, which the EXPERIMENT_02 settings did not.
- That is the only good news. No setting has an alpha against the market whose 95% range sits above zero, the deflated Sharpe ratio at K = 97 is about 0.00 (about 0.08 to 0.22 even at the lower and upper estimates of the effective number of independent trials, 3 to 4), and the cumulative Reality Check across all 39 confirmatory trials gives p = 0.665 for the best column (the older EXPERIMENT_02 `ml_gbt_q02`, not a new one). Run on its own, the best new trial gives p = 0.77 after adjustment.
- Gates A (costs) and B (headroom) pass for the two top-2% settings; the statistics gate (D), the baselines item (E) and the Reality Check (F) fail for all four. Zero trials pass the pre-sealed items.
- The always-long baseline has a daily Sharpe ratio of -0.05 and the last-sign baseline -1.53, so beating them is not informative.

## What is not shown here
A per-year breakdown was not computed for this experiment. EXPERIMENT_02's profit lived in one year (April 2019 to March 2020); whether the same is true here is unchecked. Do not claim robustness across years.

## Counting
K on the 5-minute track: 93 -> **97 of 300**. The noise audit of the whole pipeline (`declarations/M4_NULL_AUDIT_ens.json`) passed before this run: the full statistical gate passed in 0 of 50 noise worlds (the limit is 5%).

## Decision
Per the declaration: write up the null. No second ML round without a new declared idea. Sealed sample stays closed. Paper only; nothing here is evidence of profit.
