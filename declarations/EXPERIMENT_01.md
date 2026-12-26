# EXPERIMENT_01 — the first experiment, declared before any result exists (M0 deliverable c)

**Status: DECLARED 2026-11-03 by the build session under the user's go-ahead, transcribed from FIRST_BUILD_SPEC.md §2 (DRAFT) without changes of substance. The sha256 of this file is written to the registry as `declaration_hash` before any trial runs. Any later edit is a `change` record and counts toward K_max.** Tags: [I] inference, [U] unverified.

## Question
Do simple, pre-declared technical rules on liquid, higher-priced US stocks, long-only, on daily bars (Track 1) and 5-minute bars (Track 2) through one horizon-agnostic engine, earn a positive return after realistic costs, out of sample, after multiple-testing correction, and pass the promotion gate (R12.3)? A null is a valid, expected outcome (R12.1).

## Data windows
- Discovery: **2016-01-04 → 2024-10-31**.
- Sealed: **2024-11-01 → 2026-10-30**, carved and locked at ingestion, opened at most once through the gatekeeper.
- Forward: after 2026-10-30.
- Source: Alpaca SIP bars (end ≥ 15 min old), vendor start-of-bar stamps.

## Universe
At the first trading day of each month: candidates = point-in-time S&P 500 members from a free community membership history [U, unaudited] → common stock, as-traded prior close ≥ $20 → top 150 by trailing 60-trading-day median dollar volume (daily close × volume). Names stay until delisted. Tickers failing the gap/jump/reuse check are excluded and listed. Label: **"pool: unaudited community membership list; Alpaca bars by ticker"**.

## Portfolio construction
150 equal notional slots; a slot holds its name while its rule is long, cash (0 return) otherwise; no leverage, no shorting. One daily net-return series per rule per track. Evaluation capital is notional (results in percent and bp). Breakers and the $2,000 budget apply only to live-paper runs.

## Session and fills
Regular session only (09:30–16:00 ET), extended-hours bars filtered. Track 1: decide at day d's finalized close (close + 15 min), fill at day d+1's daily-bar open (declared; the ~5 bp open-definition gap from DATA_SOURCES §2d is recorded as a known limitation). Track 2: decide at the close of 5-minute bar t (finalized at close + 30 s), fill at the open of bar t+1; no new entries after the 15:45 bar's close; anything still open after the 15:50 bar closes exits at the 15:55 bar's open (flat overnight). Indicators may use prior days' bars. Delay sweep {0, 1, 2} bars; cost sweep ×{0.5, 1, 2, 3}. Cost = measured half-spread by price bucket × time of day (M2) per side; fees zero with a stated sensitivity; regulatory fees [U].

## Rule family (K = 29 per track), all long-only, lookbacks in bars
1. **MA cross (11):** long while SMA(fast) > SMA(slow); (fast, slow) ∈ {(5,20) (5,50) (5,100) (5,200) (10,20) (10,50) (10,100) (10,200) (20,50) (20,100) (20,200)}. Rationale: slow-moving institutional flows and under-reaction; the other side is late adjusters.
2. **Channel breakout (4):** enter when close > highest high of the previous N bars; exit when close < lowest low of the previous N/2 bars; N ∈ {10, 20, 50, 100}. Rationale: stop-loss and forced-rebalancing flows after a range break.
3. **Momentum (8):** enter when close > close L bars ago; hold H bars then re-evaluate; L ∈ {5, 20, 60, 120} × H ∈ {5, 20}. Rationale: under-reaction and slow diffusion of information.
4. **Reversal (6):** enter when the L-bar return < −k × σ₁ × √L, σ₁ = standard deviation of one-bar returns over the previous 60 bars; hold 5 bars; L ∈ {1, 5, 20} × k ∈ {1, 2}. Rationale: liquidity providers paid for absorbing temporary order-flow pressure; the other side is impatient sellers.

Inherited choices (R5.10): the parameter values are conventional (Sullivan's MA and channel grids inspired them); none was chosen from our data.

## Primary criterion (R5.12)
**Net Sharpe ratio of daily returns**, judged by DSR (2026 form; 2014 form also logged) at K = 29 and at the effective-K bounds. Reported, non-binding: mean net daily return, alpha vs market (Ken French daily factors), trade share and lift, effective sample size, MinTRL, PBO (coarse, 29 columns). The verdict uses the primary criterion only.

## Baselines (R7)
Equal-weight buy-and-hold of the same slots (capital-normalized), last-sign, always-long, 1,000 random same-trade-count strategies (distribution), recursive follow-the-best-so-far (R7.7).

## Promotion gate thresholds (DECISIONS_LOG placeholders, frozen here)
Net-positive at 1× cost, still positive at 2× cost and with 1-bar delay · gross edge ≥ 2× round-trip cost · DSR(2026) ≥ 0.95 at K and ≥ 0.90 at the effective-K upper bound · PBO ≤ 0.10 · MinTRL ≤ available T · alpha 95% interval above zero · sealed sample net-positive · holds in most sub-periods or says it cannot tell · rationale present · null-world audit passed · then a forward window. Prior for power: P[H1] = 0.05, SR₁ = 0.5 annualized. K_max = 300 per track.

## Evaluation order
Known-answer tests green → null-world audit green → 29 rules × 2 tracks on discovery → result cards → gate → one sealed look for rules passing everything else.

## Expected outcome and limits
Most likely a documented null on both tracks; Track 1 likelier to survive the 2× headroom rule. Cannot speak to stocks outside the pool, pre-2016, survivorship-free results, shorts or live-feed behavior.
