"""Training label and eligible-row mask (ML_EXPERIMENT_SPEC, "Label").

Row t is eligible when the engine would accept an entry at the open of bar t+1 (same session day, bar
opens before the entry cutoff) and the exit bar exists on that day. The exit is the open of bar t+13
(12 bars = 1 hour), cut short at the forced-exit bar if that comes first. y = 1 when the gross return
over that stretch exceeds 2 x the round-trip cost (entry-bar cost + exit-bar cost, in bp).
A bar whose exit would fall on another day (a missing late bar) is not eligible. Session constants are
the engine's own (`engine.vectorized`).
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from ..engine.vectorized import _session_masks

HORIZON = 12
COST_MULT = 2.0


def make(o, ts, session_close, schedule, *, track: str = "5min", horizon: int = HORIZON, mult: float = COST_MULT):
    """-> (y int8, eligible bool), both length n. y is 0 where not eligible."""
    o = np.asarray(o, float)
    n = len(o)
    t = pd.Series(pd.DatetimeIndex(ts))
    if session_close is not None:
        session_close = pd.DatetimeIndex(session_close)
        if session_close.tz is None:
            session_close = session_close.tz_localize("UTC")
    day_idx, entry_ok, forced = _session_masks(t, track, session_close)
    cost = schedule.per_bar_bp(o, pd.DatetimeIndex(ts), track)
    elig = np.zeros(n, dtype=bool)
    y = np.zeros(n, dtype=np.int8)
    if n < 3:
        return y, elig
    tt = np.arange(n)
    j = tt + 1
    ok = j < n
    jc = np.minimum(j, n - 1)
    ok &= (day_idx[jc] == day_idx) & entry_ok[jc]
    fidx = np.flatnonzero(forced)
    k = np.searchsorted(fidx, tt + 2)
    f = np.where(k < len(fidx), fidx[np.minimum(k, max(len(fidx) - 1, 0))], -1) if len(fidx) else np.full(n, -1)
    cand = tt + 1 + horizon
    x = np.where((f >= 0) & (f <= cand), f, cand)
    xc = np.minimum(x, n - 1)
    ok &= (x < n) & (day_idx[xc] == day_idx) & (x > j)
    ret_bp = (o[xc] / o[jc] - 1.0) * 1e4
    rt = cost[jc] + cost[xc]
    elig = ok
    y = (ok & (ret_bp > mult * rt)).astype(np.int8)
    return y, elig
