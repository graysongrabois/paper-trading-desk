# EXPERIMENT_11 (swing track, "label first, then hold for days"): result write-up

**Date:** 2026-11-08. **Status:** discovery sample only (2016-04-01 .. 2024-10-31); sealed sample NOT opened. **Verdict: NULL** (and worse than random timing).
Run `exp11_A_swing_20261108T181634Z`; declaration `declarations/EXPERIMENT_11_SWING.md` (frozen by hash `eea1def5…` before the run); numbers from
`summary_swing_exp11.json` and `result_cards_swing_exp11.json`. K_swing = 5 of 30 (one exploratory timing look + four declared trials). Noise audit PASS
(0 of 50 no-edge worlds passed the full gate; `M4_NULL_AUDIT_swing.json`).

**The answer in one paragraph.** We bought stocks whose last 20 sessions were up more than 2% (the project's "bullish" label) and that sat above
their 50-day average, skipped the buy when the next morning opened more than 1% lower, protected each position with a stop one average day's range
below and a target two ranges above, and held for up to 2, 5 or 10 sessions (and, as a fourth setting, only when volume was unusual). Over eight and
a half years and 120,000+ trades in the top 150 US stocks, none of the four settings beat simply holding the same stocks, none had a market alpha above
zero, and the best one (hold up to 10 sessions) did worse than **every one of 100 runs that bought the same stocks on random days with the same
stops and targets**. The rehearsal pattern that suggested this idea (three weeks of autumn 2026) did not survive a long sample.

| trial | trades | net per trade (bp) | gross / cost (bp) | Sharpe per year | alpha per day (bp, 95% range) | DSR (K=5) | Reality Check p |
|---|---|---|---|---|---|---|---|
| sw_label_t2 (up to 2 sessions) | 51,332 | -1.5 | 5.2 / 6.7 | -0.17 | -1.05 (-1.87 .. -0.23) | 0.01 | 0.94 |
| sw_label_t5 | 35,076 | +3.3 | 10.0 / 6.7 | 0.18 | -0.68 (-1.67 .. +0.32) | 0.16 | 0.32 |
| sw_label_t10 | 28,776 | +6.0 | 12.7 / 6.7 | 0.25 | -0.60 (-1.68 .. +0.48) | 0.25 | 0.22 |
| sw_label_t5_vol15 (unusual volume) | 8,160 | -7.0 | -0.3 / 6.7 | -0.34 | -0.37 (-0.67 .. -0.06) | 0.00 | 0.89 |
| *buy-and-hold, same slots* | | | | *0.70* | | | |
| *same stocks, random days, t10 brackets (100 runs)* | | | | *0.66 mean, 0.78 at the 95th percentile* | | | |

(bp = 1/100 of a percent. Sharpe per year = daily Sharpe x sqrt(252). Costs are the measured opening spread, both sides, about 6.7 bp a round trip.)

**Reading.**
- **Costs are not the main problem.** Even before costs the longer holds earn only 10-13 bp a trade; the market itself drifted up more than that while
  the rule was out of it (exposure 25-36% of the slots).
- **The entry timing hurts.** Random entry days in the same names, with the same brackets, did better 100 times out of 100. Buying right after a strong
  month is, on average over 2016-2024, slightly bad timing for the next one to ten sessions. That fits a long-known effect: over horizons of about a
  month, last month's winners tend to give some back (short-term reversal; Jegadeesh 1990, Lehmann 1990) [S2: cited from memory, not re-read for
  this note]. The project's label is a 20-session return, which is exactly that horizon. [I]
- **Unusual volume made it worse**, not better (-7 bp a trade), on this sample.
- **Holding longer helped a little** (t2 < t5 < t10), which is the market's drift showing through, not the rule.
- Years: no setting was positive in 2018 or 2022 (the two down years); the best years were 2017 and 2019. No year shows a strong edge.
- Gap risk is real but not the story: 2,147 of t10's trades opened through their stop (gap losses); the worst single gap lost about 30%.
- The skipped gap-down entries (3,000-5,000 per trial) were never bought; whether skipping them helped is not measured separately (that would be a
  new trial).

## What this does and does not say
It says this declared rule, in large US stocks over 2016-2024, has no edge and worse timing than chance. It does NOT say that trend labels are useless
for *avoiding* trades (the rehearsals' bearish names still lost; a "skip bearish" filter is a different question), and it says nothing about small
stocks, news-driven entries, or other holding rules. Changing the rule now (for example, buying after a weak month, which the reversal effect would
suggest) is a new idea with new K, declared before any data is read.

## Counting and stop rule
K_swing 5 of 30. Per the stop rule: no second swing round on the same idea without a new declared reason. The sealed sample stays closed.
