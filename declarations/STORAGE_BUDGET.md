# STORAGE_BUDGET (M0 deliverable b; R16.6)

Measured 2026-11-03: 228 GiB disk, **6.9 GiB free** before the build. Budget for this project: **3.5 GB total**, enforced in code.

| Item | Cap | Where |
|---|---|---|
| Python venv | 0.7 GB | `.venv/` (616 MB installed) |
| Raw bar snapshots (daily for the whole pool; 5-minute for the monthly top-150 incl. extended hours) | 1.5 GB | `data/raw/` zstd Parquet |
| Quote samples for the cost check (per-window statistics only, not raw quotes) | 0.1 GB | `data/raw/quotes/` |
| Sealed partition (newest 2 years, both tracks) | inside the 1.5 GB above | `sealed/` |
| Registry + daily return series (Tier 1) | 0.3 GB | `registry/` |
| Event logs (Tier 2: replay, live, tests) | 0.4 GB | `logs/` |
| Derived features / caches | 0.3 GB, deletable | `data/derived/` |

Rules: ingest refuses to write below **1.5 GB free**; the live engine halts below **1 GB free** (R17.4); if the 5-minute pull extrapolates past 1.2 GB, extended-hours rows are dropped at ingest and the filter is recorded in the snapshot manifest (the stored raw is then "vendor bars, regular session", declared). No external drive is in use.
