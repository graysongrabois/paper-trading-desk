"""Synthetic 5-minute panels for the ML tests: planted edge (volume spike -> +15 bp over the next hour) or pure noise."""
import numpy as np
import pandas as pd

from aise.costs.schedule import CostSchedule
from aise.ml import train as T

SCHED = CostSchedule.flat(1.0)
SYMS = [f"S{i}" for i in range(6)]
FOLD = {"fit_start": "2020-01-01", "fit_end": "2020-09-30", "thr_start": "2020-10-01", "thr_end": "2020-12-31",
        "test_start": "2021-01-01", "test_end": "2021-12-31", "live": False}


def make_symbol(seed: int, planted: bool, start="2020-01-01", end="2021-06-30", edge_bp=15.0, vol_bp=3.0) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    ts, close = [], []
    for d in pd.bdate_range(start, end):
        t0 = pd.Timestamp(d.date()).tz_localize("America/New_York") + pd.Timedelta(hours=9, minutes=30)
        ts += [t0 + pd.Timedelta(minutes=5 * i) for i in range(78)]
        close += [pd.Timestamp(d.date()).tz_localize("America/New_York") + pd.Timedelta(hours=16)] * 78
    ts = pd.DatetimeIndex(ts).tz_convert("UTC")
    n = len(ts)
    r = rng.normal(0, vol_bp * 1e-4, n)
    v = rng.lognormal(7, 0.3, n)
    # exactly two spikes per day (one in each half), so the day-level label rate is the same on every day and a
    # within-day label shuffle leaves no day-level shortcut for the model to learn
    spike = np.zeros(n, dtype=bool)
    for d0 in range(0, n, 78):
        spike[d0 + rng.integers(5, 30)] = True
        spike[d0 + rng.integers(35, 60)] = True
    v[spike] *= 5
    if planted:
        for i in np.flatnonzero(spike):
            r[i + 1: i + 13] += edge_bp * 1e-4 / 12
        r -= 2 * edge_bp * 1e-4 / 78          # take the planted drift back out of the unconditional mean: always-long earns nothing
    c = 50 * np.exp(np.cumsum(r))
    o = np.r_[c[0], c[:-1]]
    h = np.maximum(o, c) * 1.0001
    l = np.minimum(o, c) * 0.9999
    et = ts.tz_convert("America/New_York").normalize().tz_localize(None)
    return pd.DataFrame({"t": ts, "o": o, "h": h, "l": l, "c": c, "v": v, "date": et, "session_close": pd.DatetimeIndex(close).tz_convert("UTC"),
                         "available_at": ts + pd.Timedelta(minutes=5, seconds=30)})


def make_panel(planted: bool, seed0: int = 100, **kw) -> dict:
    return {s: make_symbol(seed0 + i, planted, **kw) for i, s in enumerate(SYMS)}


def build_sample(panel: dict, frac: float = 0.3) -> pd.DataFrame:
    parts = [T.rows_for_symbol(s, df, SCHED, np.ones(len(df), bool), frac=frac) for s, df in panel.items()]
    return pd.concat(parts, ignore_index=True)


def train_into(tmp_path, panel, *, names=("gbt", "rf"), shuffle=None, fold=FOLD):
    sample = build_sample(panel)
    T.fit_all(sample, tmp_path, folds=[fold], names=names, cap=T.ROW_CAP, shuffle_labels_seed=shuffle, log=lambda *_: None)
    return sample
