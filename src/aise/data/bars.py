"""Bar ingest from Alpaca: raw vendor rows, one Parquet per symbol per track, hashed.

- Daily bars: `adjustment=raw` (as-traded, for the price floor) and `adjustment=split`
  (for returns across splits; dividends excluded, declared limitation).
- 5-minute bars: `adjustment=raw`, all hours as delivered; the session filter is
  applied downstream (R2.6) unless the storage budget forces it at ingest.
- `available_at` is derived: 5-min = bar start + 5 min + 30 s; daily = session close + 15 min.
- Dates on or after SEALED_START go to the sealed partition (R4.3).
"""
from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path
from typing import Iterable, Optional

import pandas as pd

from ..paths import RAW, SEALED
from ..registry import Registry
from .store import finalize_snapshot, write_parquet

DISCOVERY_START = "2016-01-04"
DISCOVERY_END = "2024-10-31"
SEALED_START = "2024-11-01"
SEALED_END = "2026-10-30"
WARMUP_START = "2015-09-01"  # 60-day lookback for the first rank date + indicator warm-up

FINALIZE_LAG_5MIN = timedelta(seconds=30)
FINALIZE_LAG_DAILY = timedelta(minutes=15)
COLS = ["t", "o", "h", "l", "c", "v", "n", "vw"]


def _frame(rows: list[dict], symbol: str) -> pd.DataFrame:
    if not rows:
        return pd.DataFrame({"symbol": pd.Series([], dtype="str"), "t": pd.Series([], dtype="datetime64[ns, UTC]"),
                             **{c: pd.Series([], dtype="float64") for c in ("o", "h", "l", "c", "vw")},
                             **{c: pd.Series([], dtype="int64") for c in ("v", "n")}})
    df = pd.DataFrame(rows)
    for c in COLS:
        if c not in df.columns:
            df[c] = pd.NA
    df = df[COLS].copy()
    df["t"] = pd.to_datetime(df["t"], utc=True)
    df.insert(0, "symbol", symbol)
    for c in ("o", "h", "l", "c", "vw"):
        df[c] = df[c].astype("float64")
    df["v"] = df["v"].astype("int64")
    df["n"] = df["n"].astype("int64")
    return df.sort_values("t").drop_duplicates("t").reset_index(drop=True)


def split_sealed(df: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Partition by the bar's ET date: < SEALED_START is open, >= is sealed."""
    if df.empty:
        return df, df
    et_date = df["t"].dt.tz_convert("America/New_York").dt.date.astype(str)
    sealed_mask = et_date >= SEALED_START
    return df[~sealed_mask].reset_index(drop=True), df[sealed_mask].reset_index(drop=True)


def track_dir(track: str, sealed: bool = False) -> Path:
    base = SEALED if sealed else RAW
    return base / "bars" / track


def ingest_symbols(alpaca, symbols: Iterable[str], *, track: str, timeframe: str, adjustment: str,
                   start: str, end: str, batch: int = 40, log=print) -> dict[str, int]:
    """Download and store bars for symbols. Returns rows per symbol (open partition + sealed)."""
    symbols = [s for s in symbols]
    counts: dict[str, int] = {}
    for i in range(0, len(symbols), batch):
        chunk = symbols[i:i + batch]
        data = alpaca.bars(chunk, timeframe, f"{start}T00:00:00Z", f"{end}T23:59:59Z", adjustment=adjustment)
        for sym in chunk:
            if not data.get(sym):  # the multi-symbol pager drops the odd symbol; re-pull alone
                data[sym] = alpaca.bars([sym], timeframe, f"{start}T00:00:00Z", f"{end}T23:59:59Z", adjustment=adjustment).get(sym, [])
            df = _frame(data.get(sym, []), sym)
            open_df, sealed_df = split_sealed(df)
            if len(open_df):
                write_parquet(open_df, track_dir(track) / f"{sym}.parquet")
            if len(sealed_df):
                write_parquet(sealed_df, track_dir(track, sealed=True) / f"{sym}.parquet")
            counts[sym] = len(df)
        log(f"  {track}: {min(i + batch, len(symbols))}/{len(symbols)} symbols, requests={alpaca.requests_made}")
    return counts


def _month_windows(start: str, end: str) -> list[tuple[str, str]]:
    """Calendar-month windows covering [start, end]; short windows page faster at Alpaca."""
    s, e = pd.Timestamp(start), pd.Timestamp(end)
    out = []
    cur = s
    while cur <= e:
        nxt = (cur + pd.offsets.MonthBegin(1)).normalize()
        out.append((cur.strftime("%Y-%m-%d"), min(nxt - pd.Timedelta(days=1), e).strftime("%Y-%m-%d")))
        cur = nxt
    return out


def _pull_symbol_5min(make_client, sym: str, rs: list[tuple[str, str]]) -> int:
    alpaca = make_client()
    frames = []
    for (s, e) in rs:
        for (ws, we) in _month_windows(s, e):
            data = alpaca.bars([sym], "5Min", f"{ws}T00:00:00Z", f"{we}T23:59:59Z", adjustment="raw")
            frames.append(_frame(data.get(sym, []), sym))
    frames = [f for f in frames if len(f)]
    df = pd.concat(frames, ignore_index=True).drop_duplicates("t").sort_values("t") if frames else _frame([], sym)
    open_df, sealed_df = split_sealed(df)
    if len(open_df):
        write_parquet(open_df, track_dir("5min") / f"{sym}.parquet")
    if len(sealed_df):
        write_parquet(sealed_df, track_dir("5min", sealed=True) / f"{sym}.parquet")
    return len(df)


def ingest_5min_ranges(make_client, ranges: dict[str, list[tuple[str, str]]], *, log=print, workers: int = 3) -> dict[str, int]:
    """5-minute bars for each symbol over its member date ranges, `workers` symbols at a time
    under the shared 200/min limiter. `make_client` returns a fresh Alpaca client per worker."""
    from concurrent.futures import ThreadPoolExecutor, as_completed

    counts: dict[str, int] = {}
    items = list(ranges.items())
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = {ex.submit(_pull_symbol_5min, make_client, sym, rs): sym for sym, rs in items}
        n = 0
        for f in as_completed(futs):
            sym = futs[f]
            try:
                counts[sym] = f.result()
            except Exception as e:  # noqa: BLE001
                counts[sym] = -1
                log(f"  5min: {sym} FAILED: {e}")
            n += 1
            if n % 5 == 0 or n == len(items):
                log(f"  5min: {n}/{len(items)} symbols done, last={sym}:{counts[sym]}")
    return counts


def finalize_bars(track: str, params: dict, filters: dict, rows: int, registry: Optional[Registry], note: str = "") -> tuple[str, str]:
    """Hash the open and sealed partitions separately."""
    h_open = finalize_snapshot(track_dir(track), name=f"bars_{track}", vendor="alpaca:/v2/stocks/bars sip",
                               params=params, filters=filters, rows=rows, registry=registry, note=note)
    sd = track_dir(track, sealed=True)
    h_sealed = ""
    if sd.exists():
        h_sealed = finalize_snapshot(sd, name=f"bars_{track}_SEALED", vendor="alpaca:/v2/stocks/bars sip",
                                     params=params, filters=filters, rows=-1, registry=registry, note="sealed partition")
    return h_open, h_sealed


def load_bars(symbol: str, track: str, sealed: bool = False) -> pd.DataFrame:
    p = track_dir(track, sealed) / f"{symbol}.parquet"
    if not p.exists():
        return _frame([], symbol)
    return pd.read_parquet(p)


def available_symbols(track: str) -> list[str]:
    d = track_dir(track)
    return sorted(p.stem for p in d.glob("*.parquet")) if d.exists() else []
