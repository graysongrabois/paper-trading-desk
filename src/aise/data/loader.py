"""Research-role data loader: regular-session bars with `available_at`, never sealed dates.

Returns per-symbol frames with columns: t (bar start, UTC), o,h,l,c,v, available_at,
date (ET session date). Daily bars: t is the vendor stamp (midnight ET), available_at
= session close + 15 min. 5-minute: available_at = t + 5 min + 30 s.
"""
from __future__ import annotations

from datetime import timedelta
from typing import Optional

import pandas as pd

from .bars import FINALIZE_LAG_5MIN, FINALIZE_LAG_DAILY, SEALED_START, load_bars, track_dir
from .calendar import TradingCalendar
from .sealed import SealedAccessError

ET = "America/New_York"


class ResearchLoader:
    def __init__(self, cal: TradingCalendar, sealed_start: str = SEALED_START):
        self.cal = cal
        self.sealed_start = pd.Timestamp(sealed_start)
        self._cache: dict[tuple[str, str], pd.DataFrame] = {}

    def _check_window(self, start, end) -> None:
        if end is not None and pd.Timestamp(end) >= self.sealed_start:
            raise SealedAccessError(f"research role cannot read dates >= {self.sealed_start.date()} (sealed sample, R4.3)")

    def bars(self, symbol: str, track: str, start: Optional[str] = None, end: Optional[str] = None,
             regular_only: bool = True, split_adjusted: bool = False) -> pd.DataFrame:
        self._check_window(start, end)
        key = (symbol, track if not split_adjusted else track + "_split")
        if key not in self._cache:
            df = load_bars(symbol, track if not split_adjusted else f"{track}_split")
            if df.empty:
                self._cache[key] = df
            else:
                df = df.copy()
                et = df["t"].dt.tz_convert(ET)
                df["date"] = et.dt.normalize().dt.tz_localize(None)
                if track == "5min":
                    keep = []
                    for d, grp in df.groupby("date"):
                        if not self.cal.is_trading_day(d):
                            continue
                        o, c = self.cal.session(d)
                        g = grp[(grp["t"] >= o) & (grp["t"] < c)] if regular_only else grp
                        g = g.assign(session_close=c)
                        keep.append(g)
                    df = pd.concat(keep, ignore_index=True) if keep else df.iloc[0:0].assign(session_close=pd.NaT)
                    df["session_close"] = pd.to_datetime(df["session_close"], utc=True)
                    df["available_at"] = df["t"] + timedelta(minutes=5) + FINALIZE_LAG_5MIN
                else:
                    closes = []
                    for d in df["date"]:
                        try:
                            closes.append(self.cal.session(d)[1])
                        except KeyError:
                            closes.append(pd.NaT)
                    df["available_at"] = pd.to_datetime(pd.Series(closes, index=df.index), utc=True) + FINALIZE_LAG_DAILY
                    df = df[df["available_at"].notna()]
                # hard guarantee: nothing sealed ever leaves this loader
                df = df[df["date"] < self.sealed_start].reset_index(drop=True)
                self._cache[key] = df
        df = self._cache[key]
        if start is not None:
            df = df[df["date"] >= pd.Timestamp(start)]
        if end is not None:
            df = df[df["date"] <= pd.Timestamp(end)]
        return df.reset_index(drop=True)

    def symbols(self, track: str) -> list[str]:
        d = track_dir(track)
        return sorted(p.stem for p in d.glob("*.parquet")) if d.exists() else []
