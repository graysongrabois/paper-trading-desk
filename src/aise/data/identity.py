"""Ticker identity checks (R2.2): date gaps and price jumps that signal a reused ticker.

Alpaca stitches different companies under one symbol (SHLD, BBBY, FB). Without a
permanent-ID table we detect the splice: a gap of many trading days followed by
a restart, or a one-day price jump far outside normal daily moves that is not
explained by a split. Flagged symbols are excluded from the pool and listed.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

GAP_DAYS = 30          # calendar days without bars inside the history -> gap
JUMP_LOG_RET = 1.0     # |log(close_t / close_{t-1})| > 1.0 (~ x2.7 or /2.7) -> jump unless a split explains it
SPLIT_TOL = 0.08


@dataclass
class IdentityReport:
    symbol: str
    gaps: list[tuple[str, str, int]] = field(default_factory=list)       # (last date before gap, first after, days)
    jumps: list[tuple[str, float, float]] = field(default_factory=list)  # (date, prev close, close)
    flagged: bool = False
    reason: str = ""


def check_symbol(daily: pd.DataFrame, splits: dict[str, float] | None = None) -> IdentityReport:
    """daily: columns t (UTC ts), c (raw close). splits: {ex_date 'YYYY-MM-DD': ratio new/old}."""
    rep = IdentityReport(symbol=str(daily["symbol"].iloc[0]) if len(daily) else "?")
    if len(daily) < 2:
        return rep
    d = daily.copy()
    d["t"] = pd.to_datetime(d["t"], utc=True)
    d = d.sort_values("t")
    dates = d["t"].dt.tz_convert("America/New_York").dt.normalize().dt.tz_localize(None)
    diffs = dates.diff().dt.days.values
    closes = d["c"].values.astype(float)
    splits = splits or {}
    for i in range(1, len(d)):
        if diffs[i] > GAP_DAYS:
            rep.gaps.append((str(dates.iloc[i - 1].date()), str(dates.iloc[i].date()), int(diffs[i])))
        if closes[i - 1] > 0 and closes[i] > 0:
            lr = abs(np.log(closes[i] / closes[i - 1]))
            if lr > JUMP_LOG_RET:
                ex = str(dates.iloc[i].date())
                ratio = splits.get(ex)
                if ratio and abs(np.log(closes[i] * ratio / closes[i - 1])) < SPLIT_TOL:
                    continue
                rep.jumps.append((ex, float(closes[i - 1]), float(closes[i])))
    if rep.gaps:
        rep.flagged, rep.reason = True, f"date gap(s): {rep.gaps[:2]}"
    elif rep.jumps:
        rep.flagged, rep.reason = True, f"unexplained price jump(s): {rep.jumps[:2]}"
    return rep
