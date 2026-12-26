"""Trend labels for the console: bullish / sideways / bearish for a few tickers, by the project's one definition (20 completed sessions,
+-2%, `regime.py`), with the 50-day position and yesterday's move in the stock's usual swings (`scout.trend_facts`).

Shown on the Start sheet and in the Stocks picker, so a falling name on the list is seen BEFORE the owner presses Start (the 2026-11-07
rehearsals lost most of their money in bearish names). Read-only: daily bars from the data host, cached per ticker per day. Never an order."""
from __future__ import annotations

import re
from typing import Any, Callable, Optional

import pandas as pd

from ..scout.scout import midterm_facts, trend_facts

ET = "America/New_York"
_SYM = re.compile(r"^[A-Z][A-Z0-9.\-]{0,9}$")
MAX_SYMBOLS = 30


def _default_source():
    from ..alpaca import Alpaca
    from ..desk.watch import DataOnly
    from ..scout.sources import AlpacaSource

    return AlpacaSource(DataOnly(Alpaca(), 60))


class TrendView:
    def __init__(self, source_factory: Callable[[], Any] = _default_source, today_fn: Callable[[], str] = lambda: pd.Timestamp.now(tz=ET).strftime("%Y-%m-%d")):
        self._factory, self._src, self._today = source_factory, None, today_fn
        self._cache: dict[tuple[str, str], dict] = {}

    def labels(self, symbols: list[str]) -> dict:
        syms = sorted({s.strip().upper() for s in symbols if s and _SYM.match(s.strip().upper())})[:MAX_SYMBOLS]
        today = self._today()
        out: dict[str, Optional[dict]] = {}
        need = [s for s in syms if (s, today) not in self._cache]
        if need:
            try:
                if self._src is None:
                    self._src = self._factory()
                start = (pd.Timestamp(today) - pd.Timedelta(days=400)).strftime("%Y-%m-%d")   # ~270 sessions: the 200-day average
                daily = self._src.daily(need, start, today) or {}
            except Exception as e:  # noqa: BLE001  (no key, no network: the sheet says so and still opens)
                return {"as_of": today, "labels": {s: self._cache.get((s, today)) for s in syms}, "error": f"{type(e).__name__}: {str(e)[:100]}"}
            for s in need:
                d = daily.get(s)
                facts = None
                if d is not None and len(d):
                    d = d[pd.to_datetime(d["date"]) < pd.Timestamp(today)]      # completed sessions only
                    if len(d) > 21:
                        dd = d.sort_values("date").reset_index(drop=True)
                        facts = {**trend_facts(dd), **midterm_facts(dd)}
                        facts["sessions"] = int(len(d))
                self._cache[(s, today)] = facts
        for s in syms:
            out[s] = self._cache.get((s, today))
        return {"as_of": today, "definition": "20 completed sessions, bullish above +2%, bearish below -2%; medium term rising = up more than 5% over 6 months to a month ago and above the 50- and 200-day averages", "labels": out}
