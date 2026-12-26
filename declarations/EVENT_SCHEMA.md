# EVENT_SCHEMA v1 (M0 deliverable b; R16.1)

Every record in the append-only event log is one JSON object per line. Code: `src/aise/schema.py`. Changing a field means bumping `schema_version` and adding a migration note here; old records are never rewritten.

## Common envelope (every record)
| Field | Meaning |
|---|---|
| `schema_version` | integer, currently **1** |
| `record_type` | one of the types below |
| `record_id` | permanent ULID-style id (`<type>_<time>_<random>`) |
| `seq` | sequence number inside the log file (0, 1, 2, …) |
| `run_id` | the run this record belongs to |
| `trial_id` | the trial (rule × track × cost × delay …) or `null` |
| `code_hash` | sha256 of all `src/aise/**/*.py` at write time |
| `config_hash` | sha256 of the canonical JSON config of the run |
| `data_snapshot_hash` | sha256 manifest hash of the data snapshot the run read |
| `event_time` | simulation-clock time the record is about (ISO 8601, UTC) |
| `available_at` | when the information in the record became knowable (R2.1) |
| `committed_at` | when the record was written, from the **simulation clock in replay** and the trusted wall clock live (R8.5) |
| `prev_hash` | content hash of the previous record in the same log (hash chain) |
| `content_hash` | sha256 of the canonical JSON of the record without this field |
| `payload` | type-specific fields below |

## Record types
- **run** — `mode` (replay|live_paper|sweep|test), `track` (daily|5min|sandbox), `config` (full), `declaration_hash` (EXPERIMENT_01.md), `tag` (exploratory|confirmatory|TEST), `libraries` (versions), `seed`.
- **trial** — `family`, `rule_id`, `params`, `track`, `cost_multiplier`, `delay_bars`, `criterion`, `rationale`, `k_index` (1..K_max), `tag`, `returns_path` (Parquet of daily net returns), `summary` (metrics with units).
- **decision** — one per symbol per bar incl. HOLD: `symbol`, `permanent_id`, `bar_time`, `features` (values, R16.2), `signal` (−1/0/1), `action` (BUY|SELL|HOLD), `reason_code` (SIGNAL|NO_SIGNAL|COST_GATE|RISK_LIMIT|BREAKER|DEADLINE_MISS|SESSION_CLOSE|WATCHLIST), `context` (time_of_day_bucket, price_bucket, vol_bucket, spread_bucket, volume_bucket, event_proximity, track; R16.4), `latency_ms`, `module_versions`.
- **prediction** — `decision_id`, `expected_move_bp` (signed), `horizon_bars`, `horizon_end`, `planned_entry`, `planned_exit`, `cost_band_bp` (lo, hi), `inputs_hash`. Written **before** any outcome exists (R8.5).
- **outcome** — `prediction_id` or `decision_id`, `horizon_bars`, `gross_bp`, `net_bp`, `baseline_bp` (buy-and-hold over the same window), `realized_at`; `available_at` = horizon end (R16.3). Written for HOLDs too.
- **execution** — `decision_id`, `order_id`, `client_order_id`, `side`, `qty`, `order_type`, `limit_price`, `fill_price`, `fill_time`, `modeled_cost_bp`, `realized_spread_bp`, `realized_slippage_bp`, `status`, `tag` (TEST|SANDBOX|EVAL), `broker_raw` (paper only).
- **health** — `stage`, `latency_ms`, `deadline_missed`, `free_disk_gb`, `feed_age_s`, `log_ok`, `message`.
- **change** — `what` (code|config|threshold|watchlist), `before_hash`, `after_hash`, `motivated_by` (design-data ledger: periods, symbols, log slices examined; R16.7), `counts_as_trial` (bool), `release_version`.
- **operator** — `command` (START|PAUSE|RESUME|STOP|EMERGENCY_STOP|WATCHLIST_SET|BATCH_START|BATCH_CANCEL|BREAKER_RESET), `who`, `params`, `result`.
- **breaker** — `name`, `threshold`, `observed`, `action_taken` (halt, cancel_open_orders, flatten), `halt_latency_ms`.
- **revision** — vendor revised a bar after a decision saw it: `symbol`, `bar_time`, `old`, `new`, `seen_by_decision_ids` (R15.5).
- **data_snapshot** — `name`, `vendor`, `endpoint`, `params`, `rows`, `files` (path → sha256), `manifest_hash`, `retrieved_at`, `filters_applied`.
- **gate** — data-quality gate result: `symbol`, `check` (missing_bar|duplicate|shifted_timestamp|price_jump|date_gap|ticker_reuse), `passed`, `details`.
- **sealed_access** — the one allowed look: `who`, `candidates`, `justification`, `opened_at`; the gatekeeper refuses a second record.

## Guarantees
- Files are opened append-only; the writer fsyncs each record; the reader verifies the `prev_hash` chain and reports the first break.
- The registry (SQLite) has triggers that raise on UPDATE and DELETE of `trials` and `runs` (R5.2).
- Decision code never reads the wall clock; `tests/test_m0_schema.py` scans for it (R15.6).

## Tiering (R16.6)
Tier 1 (every trial): `run`, `trial`, daily return series. Tier 2 (finalists, replay, live): all types. Tier 3: raw snapshots. Sweeps log HOLD decisions only for finalist re-runs; the sampling rule is "none during sweeps, all during replay/live", logged in the run record.
