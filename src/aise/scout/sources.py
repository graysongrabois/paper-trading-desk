"""Where the Scout's bars come from. Two sources, one interface (`scout.ScoutSource`); both are read-only.

- `AlpacaSource`: the data host (bars only; wrap the client in `desk.watch.DataOnly` for the rate limit). Pre-open bars come from
  the same `/v2/stocks/bars` call because Alpaca serves all hours; the Scout cuts at the as-of clock. One request per session window
  for the whole symbol list (cached), one for the daily bars. Used on the server and by `rehearse_many.py --scout`.
- `ResearchSource`: the stored research bars through `ResearchLoader` (which never returns the sealed sample), all hours, for Scout
  runs on discovery-window days. SPY and the sector funds are not in the stored bars, so the sector fact is missing there and the
  result says so (`inputs_missing`).
"""
from __future__ import annotations

from typing import Any, Optional

import pandas as pd

ET = "America/New_York"


def _frame(rows: list[dict]) -> pd.DataFrame:
    if not rows:
        return pd.DataFrame(columns=["t", "o", "h", "l", "c", "v"])
    df = pd.DataFrame(rows)
    df["t"] = pd.to_datetime(df["t"], utc=True)
    for k in ("o", "h", "l", "c", "v"):
        df[k] = df[k].astype(float)
    return df[["t", "o", "h", "l", "c", "v"]].sort_values("t").reset_index(drop=True)


class AlpacaSource:
    name = "alpaca"

    def __init__(self, data: Any, feed: Optional[str] = None):
        from ..datafeed import feed as live_feed

        self.data, self.feed = data, feed or live_feed()
        self._daily: dict[tuple, dict[str, pd.DataFrame]] = {}
        self._intra: dict[tuple, dict[str, pd.DataFrame]] = {}
        self.requests = 0

    def daily(self, symbols, start_day, end_day):
        key = (tuple(symbols), start_day, end_day)
        if key not in self._daily:
            raw = self.data.bars(list(symbols), "1Day", f"{start_day}T00:00:00Z", f"{end_day}T23:59:59Z", feed=self.feed, adjustment="split")
            self.requests += 1
            out = {}
            for s, rows in raw.items():
                df = _frame(rows)
                if len(df):
                    df["date"] = df["t"].dt.tz_convert(ET).dt.normalize().dt.tz_localize(None)
                    out[s] = df[["date", "o", "h", "l", "c", "v"]]
            self._daily[key] = out
        return self._daily[key]

    def intraday(self, symbols, start_utc, end_utc):
        key = (tuple(symbols), str(start_utc), str(end_utc))
        if key not in self._intra:
            fmt = "%Y-%m-%dT%H:%M:%SZ"
            raw = self.data.bars(list(symbols), "5Min", pd.Timestamp(start_utc).strftime(fmt), (pd.Timestamp(end_utc) - pd.Timedelta(seconds=1)).strftime(fmt),
                                 feed=self.feed, adjustment="split")
            self.requests += 1
            self._intra[key] = {s: _frame(rows) for s, rows in raw.items()}
        return self._intra[key]


class ResearchSource:
    name = "research"

    def __init__(self, loader=None):
        if loader is None:
            from ..data.calendar import TradingCalendar
            from ..data.loader import ResearchLoader

            loader = ResearchLoader(TradingCalendar())      # a loader of its own: its cache is keyed by symbol and track only, and the Scout wants all hours
        self.loader = loader

    def daily(self, symbols, start_day, end_day):
        out = {}
        for s in symbols:
            try:
                df = self.loader.bars(s, "daily", start=start_day, end=end_day, split_adjusted=True)
            except (FileNotFoundError, KeyError):      # no stored bars for this name (the loader returns an empty frame with no date column)
                continue
            if len(df):
                out[s] = df[["date", "o", "h", "l", "c", "v"]].reset_index(drop=True)
        return out

    def intraday(self, symbols, start_utc, end_utc):
        day = pd.Timestamp(start_utc).tz_convert(ET).strftime("%Y-%m-%d")
        out = {}
        for s in symbols:
            try:
                df = self.loader.bars(s, "5min", start=day, end=day, regular_only=False)
            except (FileNotFoundError, KeyError):      # no stored bars for this name (the loader returns an empty frame with no date column)
                continue
            if len(df):
                out[s] = df[["t", "o", "h", "l", "c", "v"]].reset_index(drop=True)
        return out
