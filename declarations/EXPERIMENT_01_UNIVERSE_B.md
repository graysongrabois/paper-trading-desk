# EXPERIMENT_01 — Universe B: frozen blue-chip list (declared 2026-11-03, at the user's request, before any result)

**What:** the 274 tickers that were S&P 500 members at every month start from 2010-01 to 2024-10 under the same ticker (community membership file), passed the identity check, and have Alpaca history from January 2016. List: `data/raw/lists/monthly/frozen_bluechip.json` (hashed in the registry).

**Why the user wants it:** no ticker gluing, no messy delisted histories, the cheapest names to trade.

**What it is and is not:** it removes the identity and data-quality problems. It does **not** remove survivorship bias; it *is* the survivor filter (these names were chosen because they lasted). Every result on it is labeled **"frozen blue-chip list; survivorship-biased by construction; applies to long-lived mega-caps only"** and can never be read as evidence about stocks in general.

**How it runs:** same 29 rules, same engine, costs, fills, windows, criterion, gate thresholds and sealed-sample rule as Universe A (the point-in-time top-150). All 274 slots are active on every bar (no monthly screen); evaluation capital is notional over 274 equal slots. Its 29 trials per track count toward the same K_max = 300 per track, so after both universes run, K = 58 per track.

**Interpretation rule:** if a rule passes on B but not on A, that is a hypothesis about mega-caps, not a general finding; the sealed look still applies once per candidate, and the forward test is the real test either way.
