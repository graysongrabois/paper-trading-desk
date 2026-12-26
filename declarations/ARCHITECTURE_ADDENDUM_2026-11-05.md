# ARCHITECTURE — ADDENDUM 2026-11-05 (rules may read volume and bar times; ML family)

Written as a separate file so the frozen text of `ARCHITECTURE.md` (and its registry hash) stays untouched; this file is declared under its own name.

## What changes
1. **Rule interface (backwards compatible).** `Rule.signal` and `Rule.features` take optional `v=None, ts=None` (bar volume and bar open times, UTC).
   The 29 declared rules ignore them and produce identical output (their tests and parity runs are unchanged). A rule marked `needs_vt` refuses to run
   without them. A rule may also carry `max_history` (the event engine then hands it only its last N bars, which is all the live loop will hold) and an
   `extra_features` hook (the ML rules log their 18 model inputs, the probability, the threshold and the model-file hash with every decision, R16.2).
2. **Call sites** in `engine/vectorized.py`, `engine/sweep.py`, `engine/chunked.py` and `engine/event_engine.py` now pass volume and times when the bar data has them.
   The event engine keeps volume beside O/H/L/C; `ReplayFeed` serves 5-tuples (o, h, l, c, v) when the panel has a `v` column; 4-tuples still work.
3. **Null worlds** (`stats/nullworld.py`): real volume is kept unchanged in the random-walk world and moved with the same blocks in the block-permuted world.
4. **Lookup:** `engine.rules.by_id("ml_...")` resolves the six EXPERIMENT_02 rules (imported lazily; `declared_family()` is still the 29).
5. **New package** `src/aise/ml/` (features, labels, train, rules_ml); new `src/aise/stats/reality_check.py`. New dependencies: scikit-learn, joblib.

## What does not change
Fills at the next open, delay and cost sweeps, session rules (15:50 entry cutoff, 15:55 forced exit), the cost schedule, the gate, K accounting, the sealed-sample gatekeeper.
Frozen models are never retrained during trading hours (R15.2).
