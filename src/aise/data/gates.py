"""Data-quality gates run on every symbol before use (DECISION_INTEGRITY D10, M1 planted-bad-data test).

Checks: duplicate timestamps, missing bars inside the session, timestamps off the
bar grid (shifted), non-positive prices, high < low, close outside [low, high].
"""
from __future__ import annotations

from dataclasses import dataclass, field

import pandas as pd

from .calendar import TradingCalendar


@dataclass
class GateResult:
    symbol: str
    passed: bool
    failures: list[dict] = field(default_factory=list)


def _fail(res: GateResult, check: str, **details) -> None:
    res.passed = False
    res.failures.append({"check": check, **details})


def gate_bars(df: pd.DataFrame, track: str, cal: TradingCalendar, *, max_missing_frac: float = 0.02,
              regular_only: bool = True) -> GateResult:
    sym = str(df["symbol"].iloc[0]) if len(df) else "?"
    res = GateResult(symbol=sym, passed=True)
    if df.empty:
        _fail(res, "empty")
        return res
    d = df.sort_values("t")
    t = d["t"]
    # duplicates
    dup = t[t.duplicated()]
    if len(dup):
        _fail(res, "duplicate", n=int(len(dup)), first=str(dup.iloc[0]))
    # sanity
    bad = d[(d["o"] <= 0) | (d["h"] <= 0) | (d["l"] <= 0) | (d["c"] <= 0)]
    if len(bad):
        _fail(res, "nonpositive_price", n=int(len(bad)), first=str(bad["t"].iloc[0]))
    hl = d[d["h"] < d["l"]]
    if len(hl):
        _fail(res, "high_below_low", n=int(len(hl)), first=str(hl["t"].iloc[0]))
    out = d[(d["c"] > d["h"] + 1e-9) | (d["c"] < d["l"] - 1e-9)]
    if len(out):
        _fail(res, "close_outside_range", n=int(len(out)), first=str(out["t"].iloc[0]))
    if track == "5min":
        # grid: minute % 5 == 0 and second == 0
        off = t[(t.dt.minute % 5 != 0) | (t.dt.second != 0)]
        if len(off):
            _fail(res, "shifted_timestamp", n=int(len(off)), first=str(off.iloc[0]))
        # missing bars inside regular sessions, per day
        et = t.dt.tz_convert("America/New_York")
        day = et.dt.date
        missing_total, expected_total = 0, 0
        for dd, grp in et.groupby(day):
            if not cal.is_trading_day(pd.Timestamp(dd)):
                _fail(res, "bar_on_non_trading_day", date=str(dd))
                continue
            o, c = cal.session(dd)
            o_et, c_et = o.tz_convert("America/New_York"), c.tz_convert("America/New_York")
            expected = int((c_et - o_et).total_seconds() // 300)
            have = int(((grp >= o_et) & (grp < c_et)).sum())
            expected_total += expected
            missing_total += max(0, expected - have)
        if expected_total and missing_total / expected_total > max_missing_frac:
            _fail(res, "missing_bars", missing=missing_total, expected=expected_total)
    else:  # daily
        et = t.dt.tz_convert("America/New_York").dt.normalize().dt.tz_localize(None)
        days = cal.trading_days_between(et.min(), et.max())
        have = set(et)
        missing = [x for x in days if x not in have]
        if days.size and len(missing) / days.size > max_missing_frac:
            _fail(res, "missing_bars", missing=len(missing), expected=int(days.size), first=str(missing[0].date()))
        shifted = t[(t.dt.hour != 5) & (t.dt.hour != 4)]  # Alpaca daily bars are stamped 04:00/05:00 UTC (00:00 ET)
        if len(shifted):
            _fail(res, "shifted_timestamp", n=int(len(shifted)), first=str(shifted.iloc[0]))
    return res
