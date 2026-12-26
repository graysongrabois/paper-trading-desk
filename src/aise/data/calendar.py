"""Trading calendar from Alpaca's /v2/calendar: holidays and early closes (R2.10).

Stored as a hashed snapshot. Times are ET as the vendor states them; we also
store the UTC open/close for each day.
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Optional
from zoneinfo import ZoneInfo

import pandas as pd

from ..registry import Registry
from .store import finalize_snapshot, snapshot_dir, write_parquet

ET = ZoneInfo("America/New_York")
CAL_START, CAL_END = "2015-01-01", "2027-12-31"


def fetch_calendar(alpaca, registry: Optional[Registry] = None, start: str = CAL_START, end: str = CAL_END) -> Path:
    rows = alpaca.calendar(start, end)
    df = pd.DataFrame(rows)[["date", "open", "close"]]
    df["session_open_utc"] = [
        datetime.fromisoformat(f"{d}T{o}:00").replace(tzinfo=ET).astimezone(ZoneInfo("UTC")) for d, o in zip(df.date, df.open)
    ]
    df["session_close_utc"] = [
        datetime.fromisoformat(f"{d}T{c}:00").replace(tzinfo=ET).astimezone(ZoneInfo("UTC")) for d, c in zip(df.date, df.close)
    ]
    df["early_close"] = df["close"] != "16:00"
    d = snapshot_dir("calendar")
    write_parquet(df, d / "calendar.parquet")
    finalize_snapshot(d, name="calendar", vendor="alpaca:/v2/calendar", params={"start": start, "end": end},
                      filters={}, rows=len(df), registry=registry)
    return d


class TradingCalendar:
    def __init__(self, path: Optional[Path] = None):
        p = (path or snapshot_dir("calendar")) / "calendar.parquet"
        self.df = pd.read_parquet(p)
        self.df["date"] = pd.to_datetime(self.df["date"]).dt.date
        self._dates = pd.DatetimeIndex(pd.to_datetime(self.df["date"]))
        self._by_date = self.df.set_index("date")

    @property
    def days(self) -> pd.DatetimeIndex:
        return self._dates

    def is_trading_day(self, d) -> bool:
        return pd.Timestamp(d).normalize() in self._dates

    def session(self, d) -> tuple[pd.Timestamp, pd.Timestamp]:
        row = self._by_date.loc[pd.Timestamp(d).date()]
        return pd.Timestamp(row["session_open_utc"]), pd.Timestamp(row["session_close_utc"])

    def early_closes(self) -> list:
        return list(self.df.loc[self.df.early_close, "date"])

    def trading_days_between(self, start, end) -> pd.DatetimeIndex:
        s, e = pd.Timestamp(start), pd.Timestamp(end)
        return self._dates[(self._dates >= s) & (self._dates <= e)]

    def first_trading_day_of_month(self, start, end) -> pd.DatetimeIndex:
        days = self.trading_days_between(start, end)
        s = pd.Series(days, index=days)
        return pd.DatetimeIndex(s.groupby([days.year, days.month]).first().values)

    def shift(self, d, n: int) -> pd.Timestamp:
        """n trading days after (n>0) or before (n<0) d; d must be a trading day."""
        i = self._dates.get_loc(pd.Timestamp(d).normalize())
        return self._dates[i + n]
