# EXPERIMENT_01, Track 1 (daily bars): result write-up

**Date:** 2026-11-03. **Status:** discovery sample only; sealed sample NOT opened. **Verdict: NULL on all three universes** (A point-in-time, B frozen blue-chips, P hand-picked). Sealed sample untouched. K used on Track 1: 58 confirmatory (A, B) + 29 exploratory (P) of 300.

## What was tested
29 pre-declared long-only rules (MA cross, channel breakout, momentum, reversal; EXPERIMENT_01.md) on daily bars, April 2016 to October 2024 (2,162 trading days), fills at the next day's open, measured time-of-day × price-bucket half-spread costs (M2), delay sweep {0,1,2} and cost sweep ×{0.5,1,2,3}. Universe A: point-in-time S&P 500 pool → price ≥ $20 → top 150 by 60-day median dollar volume, monthly (321 names over the window, 150 equal notional slots). Primary criterion: net daily Sharpe judged by the 2026 deflated Sharpe ratio at K = 29 and at the effective-K bounds. Label: pool from an unaudited community membership list; Alpaca bars by ticker; survivors only where identity is unresolved.

## Universe A (point-in-time top-150): what happened
| Item | Result |
|---|---|
| Rules net-positive at 1× cost | 29 of 29 |
| Still positive at 2× cost and with a 1-bar delay (gate a) | 28 of 29 |
| Gross edge ≥ 2× round-trip cost (gate b) | 28 of 29 (daily holds dwarf a 2–3 bp round trip) |
| Best rule by net daily Sharpe | mom_5_20: 4.1 bp/day net, Sharpe 0.043/day; PSR (nominal, one trial) 0.986 |
| DSR 2026 at K = 29 / at effective-K upper bound (3) | 0.60 / 0.96 (needs 0.95 and 0.90) |
| PBO (CSCV, 29 columns, coarse) | 0.61 (needs ≤ 0.10); IS→OOS degradation slope −1.05 |
| Effective number of independent trials | clusters 2, Marchenko–Pastur 3, effective rank 2.6 |
| Buy-and-hold of the same slots, Sharpe | **0.0443/day — higher than every rule** |
| Rules beating buy-and-hold | 0 of 29 |
| Alpha vs Ken French market factor, 95% interval above zero | 0 of 29 |
| Random same-trade-count strategies (200 draws, 60 names) | mean Sharpe 0.053, 95th percentile 0.056 — the real rules sit inside the noise |
| Follow-the-best-rule-so-far (R7.7) | Sharpe 0.029/day |
| Trials used | K = 29 of 300 for Track 1 |

**Reading.** Every rule made money after costs because the market went up from 2016 to 2024 and long-only rules are a diluted market bet. Nothing beats holding the same stocks, nothing has alpha, and the best rule's advantage over the other 28 is what you would expect from picking the best of about three independent ideas. This is the result the papers predicted (Sullivan out of sample; Gaona's thin edges), and it is a *successful primary outcome* for the instrument: the gate rejected 29 "profitable" backtests for the right reasons, and the null-world audit shows it does so at the nominal rate.

**What this does not say.** Nothing about pre-2016 data, stocks outside the pool, shorts, intraday behavior, or rules not in the family. The sealed sample was not opened, so it remains clean for a future candidate. Survivorship: unresolved identities were excluded conservatively.

## Universe B (frozen blue-chip list, 274 names; survivorship-biased by construction)
| Item | Result |
|---|---|
| Rules net-positive at 1× / passing gate a | 27 of 29 / 27 |
| Best rule | mom_5_20, Sharpe 0.0476/day; DSR at K = 29: 0.70 |
| Buy-and-hold of the same 274 names, Sharpe | 0.0447/day; **1 rule beats it (by a hair), 0 have alpha above zero** |
| PBO | 0.45 |
| Random same-trade-count, 95th percentile Sharpe | 0.0488 (the best rule is inside the noise band) |
**Reading:** same picture as A on cleaner data; the survivor tilt shows up as slightly higher numbers everywhere, including for buy-and-hold, which is exactly the bias at work.

## Universe P (hand-picked, 11 names; exploratory only, never enters the gate)
| Item | Result |
|---|---|
| Rules net-positive / gate a | 29 / 29 |
| Best rule | mom_20_20, Sharpe 0.086/day; nominal DSR 1.00 (meaningless: 11 names, hand-picked winners) |
| Buy-and-hold Sharpe | 0.082/day; 3 rules beat it; **20 rules show "alpha above zero"** |
| PBO | 0.52 |
| Random same-trade-count, 95th percentile | 0.087 (above the best rule) |
**Reading:** this is what hindsight looks like. Picking Tesla, Nvidia, Lilly and friends in 2026 and testing from 2016 makes almost anything "work", including random rules. The alpha item fires because these names beat the market by construction, not because the rules did anything. P is logged as exploratory and never enters the gate; it is a useful demonstration of why the universe must be chosen without hindsight.

## Next (governed, R16.8)
Any new hypothesis family is proposed through `scripts/release.py propose` with an economic rationale, counts toward K, and is validated on data not used to motivate it. Candidates for the next family: volume- or volatility-conditioned rules, event filters (earnings/FOMC), cross-sectional ranking. The forward test and the sealed look remain unused.
