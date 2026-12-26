# REGIME DEFINITION (market mood), declared 2026-11-05

**What it is:** a plain-English tag stored with every decision and every closed trade: Bullish, Bearish or Sideways, for the stock itself and for the market (SPY).
**Definition (frozen, id `ret20_pm2pct_v1`):** ret20 = close(d) / close(d - 20 trading days) - 1. Bullish if ret20 > +2%, Bearish if ret20 < -2%, Sideways otherwise.
A decision on day D uses the label as of the previous trading day's close. Source: daily bars from the Alpaca data host (IEX feed today; the feed is one setting to change when the paid plan arrives).
**Origin:** inherited from the Markov-regime idea (Roan's framework); the 20-day window and 2% threshold were NOT tuned on our data.
**Status:** DESCRIPTIVE. It does not change what is bought or sold. Anything learned from slicing results by mood is a hypothesis on the discovery period (it is design data, R16.7, and goes in the ledger); acting on it requires a new declared experiment, counted toward K, with the mood rule fixed before testing.
**Known caveat:** the 20-day windows overlap, so moods look persistent even in pure noise (tested in `tests/test_regime.py`). Persistence is built in; it is not predictive evidence.
**Changing the window or threshold:** new definition id; old records stay valid under their own id.
