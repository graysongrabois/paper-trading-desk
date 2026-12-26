"""The 17 trailing price/volume/time features for one stock's bar array (ML_EXPERIMENT_SPEC, "Fixed design").

Every value at bar t uses only bars 0..t (nothing from t+1 or later). Windows are measured in bars,
not minutes (the same convention as the 29 rules). The 18th model input, the round-trip cost in bp,
needs the cost schedule and is added by `train.py` / `rules_ml.py`, not here.
Judgment calls: today's VWAP uses the typical price (h+l+c)/3 weighted by bar volume (compute() is
not given the bar VWAP); "last 12 bars vs the previous 78" compares the mean of bars t-11..t with the
mean of the 78 bars before those (t-89..t-12). Zero denominators give NaN (the row is skipped).
"""
from __future__ import annotations

import numpy as np
import pandas as pd

ET = "America/New_York"
OPEN_MIN = 9 * 60 + 30
NAMES = ["ret_1", "ret_3", "ret_6", "ret_12", "ret_39", "ret_78", "ret_since_open", "overnight_gap",
         "std_12", "std_78", "range_pos_78", "close_sma20", "close_sma100", "vol_ratio_bar", "vol_ratio_12v78",
         "close_vwap", "bars_since_open"]


def _win(x: np.ndarray, w: int, fn) -> np.ndarray:
    """fn applied over the w values ending at t (inclusive); NaN until w values exist."""
    out = np.full(len(x), np.nan)
    if len(x) >= w:
        out[w - 1:] = fn(np.lib.stride_tricks.sliding_window_view(x, w), axis=1)
    return out


def _shift(x: np.ndarray, k: int) -> np.ndarray:
    out = np.full(len(x), np.nan)
    if len(x) > k:
        out[k:] = x[:-k]
    return out


def day_structure(ts):
    """(day index per bar, index of the first bar of each bar's day, ET minute of day)."""
    idx = pd.DatetimeIndex(ts)
    if idx.tz is None:
        idx = idx.tz_localize("UTC")
    et = idx.tz_convert(ET)
    day = et.normalize()
    n = len(idx)
    new = np.zeros(n, dtype=bool)
    if n:
        new[0] = True
        new[1:] = day[1:] != day[:-1]
    day_idx = np.cumsum(new) - 1
    first = np.maximum.accumulate(np.where(new, np.arange(n), 0))
    return day_idx, first, np.asarray(et.hour * 60 + et.minute)


def compute(o, h, l, c, v, ts):
    """-> (n x 17 float32 array, names)."""
    o, h, l, c, v = (np.asarray(x, float) for x in (o, h, l, c, v))
    n = len(c)
    day_idx, first, mins = day_structure(ts)
    with np.errstate(all="ignore"):
        lc = np.log(c)
        cols = []
        for L in (1, 3, 6, 12, 39, 78):
            cols.append(lc - _shift(lc, L))
        r1 = cols[0]
        cols.append(lc - np.log(o[first]))                                  # since today's open
        pc = np.full(n, np.nan)
        has_prev = first > 0
        pc[has_prev] = c[first[has_prev] - 1]
        cols.append(np.log(o[first]) - np.log(pc))                          # overnight gap
        cols.append(_win(r1, 12, np.std))
        cols.append(_win(r1, 78, np.std))
        hi, lo = _win(h, 78, np.max), _win(l, 78, np.min)
        rng = hi - lo
        cols.append(np.where(rng > 0, (c - lo) / rng, 0.5))
        cols.append(c / _win(c, 20, np.mean) - 1)
        cols.append(c / _win(c, 100, np.mean) - 1)
        prev78 = _shift(_win(v, 78, np.mean), 1)                            # mean of t-78..t-1
        cols.append(v / np.where(prev78 > 0, prev78, np.nan))
        base = _shift(_win(v, 78, np.mean), 12)                             # mean of t-89..t-12
        cols.append(_win(v, 12, np.mean) / np.where(base > 0, base, np.nan))
        # today's VWAP, cumulated inside each day so the value does not depend on where the array starts
        pv = (h + l + c) / 3 * v
        cv = np.empty(n)
        vv = np.empty(n)
        starts = np.flatnonzero(first == np.arange(n))
        ends = np.r_[starts[1:], n]
        for a, b in zip(starts, ends):
            cv[a:b] = np.cumsum(pv[a:b])
            vv[a:b] = np.cumsum(v[a:b])
        cols.append(c / np.where(vv > 0, cv / np.where(vv > 0, vv, 1), np.nan) - 1)
        cols.append(np.clip((mins - OPEN_MIN) // 5, 0, 77).astype(float))
    X = np.column_stack(cols).astype(np.float32) if n else np.empty((0, len(NAMES)), np.float32)
    X[~np.isfinite(X)] = np.nan
    return X, list(NAMES)
