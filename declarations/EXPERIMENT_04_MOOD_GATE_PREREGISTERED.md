# EXPERIMENT_04 (PRE-REGISTERED, NOT RUN): trade the ML models only after a Bearish market mood

**Status: PRE-REGISTERED 2026-11-05 by the build session. Nothing here has been run. No trial exists. K is unchanged (97 of 300 on the 5-minute track).**
Purpose of writing it now: the lead was found by slicing EXPERIMENT_02's results by market mood on the discovery data (`run_history/REGIME_REPORT.md`, `HANDOFF_REGIME_SMALLVILLE.md`). A pattern found by looking is a hypothesis. Fixing the test in advance, before any new data is seen, is what lets a later result mean something.

## The hypothesis (fixed)
The ML rules `ml_gbt_q02` and `ml_rf_q02` (EXPERIMENT_02, frozen models, thresholds as trained) earn a net profit after costs **only on days whose market mood is Bearish** (definition `ret20_pm2pct_v1`, label as of the previous trading day's close, SPY), and trade nothing on other days.
Evidence so far (discovery period, 360 Bearish-mood days): +4.39 bp/day net for `ml_gbt_q02` (raw p = 0.079), +2.9 for `ml_rf_q02`; negative in Bullish and Sideways moods; Bonferroni-adjusted p = 1.0 over 540 cells. It is one pattern counted six times, and the Bearish days include the 2020 crash and rebound. **Prior: more likely a rebound artifact than a durable edge.**

## What counts as a test (all fixed in advance)
- **Two trials only** (`mood_gate_gbt_q02`, `mood_gate_rf_q02`): K would go 97 -> 99. No other models, thresholds, mood windows or cut-offs may be tried; a variant is a new declaration and more K.
- **Data it must be tested on: data not used to find the pattern.** The discovery period 2016-04 to 2024-10 is spent for this question. Two clean sources: (1) the **sealed sample 2024-11-01 .. 2026-10-30**, which needs its own designed single look (chunked path for the 5-minute track does not exist yet; refused until built, and the one look must not be wasted on a weak test); (2) **forward data** collected after 2026-11-06 (sandbox days and, if the user upgrades the Alpaca plan, full-market bars).
- **Minimum sample before any verdict: 100 Bearish-mood trading days** in the clean data (about 20% of days are Bearish, so roughly 500 trading days). Fewer days: report "not enough data", not a result. The sealed sample has roughly that many calendar days only if bearish stretches occurred in it; check the count first, and if it is below 100, do not spend the look.
- **Pass rule (all of):** net-positive at 1x and 2x cost and with a 1-bar delay on those days; Reality Check p < 0.05 for the pair (stationary bootstrap, B = 2000, block 10); DSR at the then-current K >= 0.95; a noise audit of the gated pipeline (50 worlds) that passes. Otherwise: null, stop, write it up.
- **Honest reading of power:** with +4 bp/day and a daily noise of roughly 20 bp over 100 Bearish days, the expected t-statistic is about 2, so even a real effect passes only about half the time. A null would not prove there is no effect.

## Not doing now, and why
Running this on the discovery data again would just re-report the pattern that suggested it, and burn K. The sealed look is single-use; it should be spent once, on the best-prepared candidate, after the better-data decision (the Alpaca plan) because full-market data changes costs and volume features and could move every number.
