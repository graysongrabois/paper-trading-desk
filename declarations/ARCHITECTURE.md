# ARCHITECTURE — the build plan (M0 deliverable a)

**Written 2026-11-03 by the build session.** Plain English first, details after. Tags: [S] source-stated · [I] my inference · [U] unverified.

## 1. What is being built, in one paragraph
A Python research instrument with **one engine and two feeds**. The engine turns bars into decisions, decisions into simulated (or paper) fills, and fills into an equity curve, writing every step to an append-only log. In **replay** the feed is a frozen, hashed snapshot of historical bars served "as of" a simulation clock. In **live paper** the feed is Alpaca's stream/polling, stamped on arrival. The decision, cost, accounting and breaker code is the same object in both cases (R1.1). A **vectorized** engine runs the 29-rule sweeps fast; an **event-clock** engine replays selected trades and runs live; a parity test proves they agree (R15.7). Statistics (PSR, DSR, MinTRL, PBO, effective K) sit on top of the trial registry, and a read-only Streamlit viewer plus a separate operator console sit on top of the logs.

## 2. Options considered and the choice
| Area | Options | Choice | Why |
|---|---|---|---|
| Language/runtime | Python 3.12 (Homebrew) · Python 3.9 (system) · Rust/Nautilus | **Python 3.12 venv** | TOOLS_AND_STACK §6; Nautilus is unevaluated and its wheels mis-tag this macOS |
| Storage | Parquet + DuckDB · SQLite · Postgres | **Parquet (zstd) for bars/quotes/returns; SQLite for the registry; JSONL for the event log** | Small, file-based, append-only is easy to enforce (SQLite triggers), fits 6.9 GB |
| Engine | Event-driven everywhere · vectorized + event replay of survivors · own loop | **Vectorized sweeps + a minimal event-clock engine sharing the rule, cost, accounting and breaker code** | Decision 7 and R15.9; sweeps are seconds, not days |
| Bar timestamps | Vendor stamp · close-stamp | **Vendor start-of-bar stamp + derived `available_at`** (5-min: close + 30 s; daily: close + 15 min) | Decision 2 |
| Fills | Same-bar close · next-bar open · next-bar open + delay sweep | **Next-bar open, delay {0,1,2} swept, cost ×{0.5,1,2,3}** | R3.1, R3.5 |
| Universe | Frozen list · rolling screen over all stocks · S&P pool + screen | **Point-in-time S&P 500 pool (community CSV, unaudited) → price ≥ $20 → top 150 by 60-day median dollar volume, monthly** | FIRST_BUILD_SPEC §2; Alpaca has no point-in-time ticker list |
| Calendar | pandas_market_calendars · hand list · Alpaca `/v2/calendar` | **Alpaca calendar endpoint, downloaded, hashed, versioned** | Vendor-stated opens/closes incl. early closes; no extra dependency |
| UI | React · Dash · Streamlit | **Streamlit, read-only DuckDB/Parquet reads; a separate console process writes operator events** | UI_REQUIREMENTS §9; React deferred |
| Live orders | Market · marketable limit with cap · bracket | **Marketable limit capped in bp; bracket where tested** | R17.9; bracket/fractional verified by TEST orders in M5b |
| Secrets | env vars · file | **Read `ApacaKeys/.env` at runtime; values never logged** | CLAUDE.md |

## 3. Package layout
```
src/aise/
  paths.py, hashing.py, clock.py, schema.py, eventlog.py, registry.py, secrets.py, alpaca.py
  data/     calendar.py, universe.py, bars.py, identity.py, gates.py, sealed.py, recorder.py
  costs/    sample_quotes.py, schedule.py
  engine/   rules.py, vectorized.py, event_engine.py, accounting.py, risk.py, breakers.py
  stats/    sharpe.py (PSR/DSR/MinTRL), pbo.py, effective_k.py, baselines.py, nullworld.py
  live/     broker.py, console.py
  viewer/   app.py
tests/      one file per milestone; known-answer and seeded-bug suites
declarations/  this file, EVENT_SCHEMA.md, STORAGE_BUDGET.md, EXPERIMENT_01.md (frozen, hashed into the registry)
data/ logs/ registry/ sealed/   local only, git-ignored
```

## 4. Risks and how each is handled
1. **Look-ahead through an index shift** → every rule is computed from strictly trailing windows, signals are shifted by one bar before fills, and a one-bar-shift test plus seeded bugs (M3) must catch it.
2. **Ticker reuse (SHLD/BBBY/FB)** → gap and price-jump detector blocks a ticker's history across the splice; flagged symbols are excluded until an identity table exists (R2.2).
3. **Disk (6.9 GB free)** → STORAGE_BUDGET.md; the ingest refuses to write when free disk < 1.5 GB; the live engine halts under 1 GB (R17.4).
4. **The sealed sample leaking** → carved at ingest into `sealed/` with permissions 000 for the research role; only `gatekeeper.open_once()` reads it and logs the look (R4.3).
5. **Two engines disagreeing** → parity test on 3 stocks × 3 months × 2 tracks before any sweep result is trusted (R15.7).
6. **The pipeline "discovering" edges in noise** → null-world audit on ≥ 100 synthetic worlds before M6 (R4.8).
7. **Paper trading by accident** → engine starts stopped; paper-only guard on host and key prefix; breakers checked before every order; Start is a logged operator event the user issues (R17.1, R17.11).
8. **Me tuning after looking** → every evaluation is a registry row; thresholds are frozen in EXPERIMENT_01.md with a hash before any result exists (R5.7, R16.7).
9. **Statistics misapplied intraday** → inference on daily net P&L at native frequency; intraday series are diagnostics only (Decision 6, R6.4).
10. **Alpaca history is survivors-only by ticker** → results are labeled "pool: unaudited community membership list; Alpaca bars by ticker" (FIRST_BUILD_SPEC §2).

## 5. What is deliberately not built now
Shorting, LLM roles, ML above rung 1, React chart, UI skins, cloud host, real-time SIP, forward test of a strategy (FABLE_BRIEF §7).
