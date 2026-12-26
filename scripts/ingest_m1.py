"""M1 ingest. Usage: python scripts/ingest_m1.py [daily|lists|fivemin|lock|all]

daily   : calendar, asset lists, daily bars (raw + split) for the pool, identity checks, monthly lists
fivemin : 5-minute bars for the monthly top-150 members over their member ranges (long)
lock    : chmod 000 the sealed partition and hash all partitions
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import pandas as pd  # noqa: E402

from aise.alpaca import Alpaca  # noqa: E402
from aise.data import bars as B  # noqa: E402
from aise.data.calendar import TradingCalendar, fetch_calendar  # noqa: E402
from aise.data.identity import check_symbol  # noqa: E402
from aise.data.sealed import lock  # noqa: E402
from aise.data.store import snapshot_dir  # noqa: E402
from aise.data.universe import (LISTS, hash_lists, load_membership, load_monthly_lists, monthly_screen, pool_union,  # noqa: E402
                                snapshot_lists, write_monthly_lists)
from aise.hashing import sha256_file  # noqa: E402
from aise.paths import ensure_dirs, free_disk_gb  # noqa: E402
from aise.registry import Registry  # noqa: E402

REUSE_FIXTURES = ["SHLD", "BBBY", "FB"]  # known reused tickers (DATA_SOURCES §2d) used as detector fixtures


def log(msg: str) -> None:
    print(time.strftime("%H:%M:%S"), msg, flush=True)


def step_daily(a: Alpaca, reg: Registry) -> None:
    log("calendar")
    fetch_calendar(a, reg)
    cal = TradingCalendar()
    log(f"  trading days 2016→2026-10-30: {len(cal.trading_days_between('2016-01-01', '2026-10-30'))}, early closes: {len(cal.early_closes())}")

    log("ticker lists")
    snapshot_lists(a, reg)
    mem = load_membership()
    pool = pool_union(mem, B.WARMUP_START, B.SEALED_END)
    log(f"  pool union {B.WARMUP_START}→{B.SEALED_END}: {len(pool)} tickers")

    log("daily bars raw (as traded)")
    counts = B.ingest_symbols(a, pool + REUSE_FIXTURES, track="daily", timeframe="1Day", adjustment="raw",
                              start=B.WARMUP_START, end=B.SEALED_END, log=log)
    log("daily bars split-adjusted")
    B.ingest_symbols(a, pool, track="daily_split", timeframe="1Day", adjustment="split",
                     start=B.WARMUP_START, end=B.SEALED_END, log=log)
    empty = [s for s, n in counts.items() if n == 0]
    log(f"  symbols with no bars at Alpaca: {len(empty)} e.g. {empty[:15]}")
    (LISTS / "no_bars.json").write_text(json.dumps(empty))
    step_screen(reg)


def step_screen(reg: Registry) -> None:
    cal = TradingCalendar()
    mem = load_membership()
    pool = pool_union(mem, B.WARMUP_START, B.SEALED_END)
    empty = [s for s in pool if B.load_bars(s, "daily").empty and B.load_bars(s, "daily", sealed=True).empty]
    for stale in ("no_bars.json", "identity_flags.json", "fivemin_union.json"):
        (LISTS / stale).unlink(missing_ok=True)
    log("identity checks (gaps / unexplained jumps on split-adjusted closes; full history incl. the not-yet-locked sealed partition,")
    log("  because a ticker splice in 2025 (BBBY, FB) must exclude the symbol everywhere; no strategy result is computed here)")
    flagged = {}
    for s in pool + REUSE_FIXTURES:
        tr = "daily_split" if s in pool else "daily"
        parts = [x for x in (B.load_bars(s, tr), B.load_bars(s, tr, sealed=True)) if len(x)]
        if not parts:
            continue
        df = pd.concat(parts, ignore_index=True)
        rep = check_symbol(df)
        if rep.flagged:
            flagged[s] = rep.reason
    log(f"  flagged {len(flagged)}: fixtures -> " + ", ".join(f"{s}:{'FLAGGED' if s in flagged else 'clean'}" for s in REUSE_FIXTURES))

    log("monthly top-150 lists")
    frames = []
    for s in pool:
        df = B.load_bars(s, "daily")
        if df.empty:
            continue
        frames.append(pd.DataFrame({"symbol": s, "date": df["t"].dt.tz_convert("America/New_York").dt.normalize().dt.tz_localize(None),
                                    "close": df["c"], "volume": df["v"]}))
    daily = pd.concat(frames, ignore_index=True)
    rank_dates = cal.first_trading_day_of_month(B.DISCOVERY_START, B.DISCOVERY_END)
    excluded = set(flagged) | set(empty)
    lists = monthly_screen(mem, daily, rank_dates, excluded=excluded)
    mh = write_monthly_lists(lists, sha256_file(LISTS / "sp500_history_updated.csv"), sorted(excluded), reg,
                             extra={"identity_flags": flagged, "no_bars": empty})
    hash_lists(reg)
    sizes = [len(v) for v in lists.values()]
    union = sorted({s for v in lists.values() for s in v})
    nonempty = [k for k, v in lists.items() if v]
    log(f"  {len(lists)} rank dates ({len(nonempty)} non-empty, first {nonempty[0]}), list sizes min/max {min(sizes)}/{max(sizes)}, union {len(union)} symbols, manifest {mh[:12]}")
    log(f"free disk now {free_disk_gb():.2f} GB")


def member_ranges(cal: TradingCalendar, lists: dict[str, list[str]], warmup_days: int = 5) -> dict[str, list[tuple[str, str]]]:
    """Per symbol: merged [start,end] date ranges covering every month it is listed, plus warm-up."""
    rank_dates = sorted(lists)
    per_sym: dict[str, list[tuple[pd.Timestamp, pd.Timestamp]]] = {}
    for i, rd in enumerate(rank_dates):
        start = cal.shift(pd.Timestamp(rd), -warmup_days)
        end = pd.Timestamp(rank_dates[i + 1]) - pd.Timedelta(days=1) if i + 1 < len(rank_dates) else pd.Timestamp(B.DISCOVERY_END)
        for s in lists[rd]:
            per_sym.setdefault(s, []).append((start, end))
    out = {}
    for s, rs in per_sym.items():
        rs.sort()
        merged = [list(rs[0])]
        for st, en in rs[1:]:
            if st <= merged[-1][1] + pd.Timedelta(days=10):
                merged[-1][1] = max(merged[-1][1], en)
            else:
                merged.append([st, en])
        out[s] = [(st.strftime("%Y-%m-%d"), en.strftime("%Y-%m-%d")) for st, en in merged]
    return out


def step_fivemin(a: Alpaca, reg: Registry) -> None:
    cal = TradingCalendar()
    lists = load_monthly_lists()
    ranges = member_ranges(cal, lists)
    # the sealed two years: every symbol listed in the last discovery month continues through SEALED_END
    last_rd = sorted(lists)[-1]
    for s in lists[last_rd]:
        ranges.setdefault(s, []).append((B.SEALED_START, B.SEALED_END))
    done = set(B.available_symbols("5min"))
    months_listed = {s: sum(s in v for v in lists.values()) for s in ranges}
    todo = {s: ranges[s] for s in sorted(ranges, key=lambda x: -months_listed[x]) if s not in done}
    log(f"5-minute bars: {len(ranges)} symbols, {len(todo)} to do (most-listed first), free disk {free_disk_gb():.2f} GB")
    B.ingest_5min_ranges(lambda: Alpaca(), todo, log=log, workers=3)
    log(f"done; free disk {free_disk_gb():.2f} GB")


def step_lock(reg: Registry) -> None:
    for track in ("daily", "daily_split", "5min"):
        if B.track_dir(track).exists():
            rows = sum(len(pd.read_parquet(p, columns=["t"])) for p in B.track_dir(track).glob("*.parquet"))
            h_open, h_sealed = B.finalize_bars(track, {"timeframe": track, "feed": "sip", "start": B.WARMUP_START, "end": B.SEALED_END},
                                               {"session": "all hours as delivered; regular-session filter applied by the loader"},
                                               rows, reg)
            log(f"  {track}: open {h_open[:12]} rows={rows}; sealed {h_sealed[:12] or '-'}")
    lock()
    log("sealed partition locked (chmod 000)")


if __name__ == "__main__":
    ensure_dirs()
    what = sys.argv[1] if len(sys.argv) > 1 else "all"
    reg = Registry()
    a = Alpaca()
    if what in ("daily", "all"):
        step_daily(a, reg)
    if what == "screen":
        step_screen(reg)
    if what in ("fivemin", "all"):
        step_fivemin(a, reg)
    if what in ("lock", "all"):
        step_lock(reg)
