# EXPERIMENT_01 addendum — data-availability facts found at ingest (not threshold changes)

Recorded 2026-11-03 during M1, before any strategy result exists. The frozen declaration is unchanged; these are facts about the data that narrow what it can test. Each is also a `ledger` row in the registry.

1. **Alpaca history starts 2016-01-04**, so the first rank date with a 60-trading-day lookback is **2016-04-01**. The universe is empty for January–March 2016; both tracks therefore begin on 2016-04-01. Discovery window in practice: 2016-04-01 → 2024-10-31 (about 8.6 years).
2. **Identity exclusions:** 38 tickers failed the gap/jump check on their full history (open and sealed partitions, checked at ingest for data quality only; no returns were computed), including the three known reuse fixtures SHLD, BBBY and FB. They are listed in `data/raw/lists/monthly/identity_flags.json` and excluded from every monthly list. Some are genuine corporate events (spin-offs, reverse splits not covered by the vendor's split adjustment); exclusion is conservative and stated.
3. **11 pool tickers have no bars at Alpaca** (old symbols such as BHGE, CMCSK, HSP); listed in `no_bars.json` and excluded.
4. **Monthly lists:** 103 non-empty rank dates, 150 names each; the union over the discovery window is 321 symbols. The 5-minute history is pulled for exactly these symbols over their member months plus a 5-trading-day warm-up, and for the final month's 150 names through the sealed window.
5. **Alpaca pages 5-minute bars at about 2,200 rows per request**, so the 5-minute pull is long (hours) and is run in the background with three workers under the 200-per-minute limit.
6. **Split-adjusted daily bars exclude dividends** (vendor `adjustment=split`); every rule and baseline uses the same series, so comparisons are consistent, but absolute buy-and-hold returns understate total return. Intraday (Track 2) positions are flat overnight, so dividends do not affect them.
