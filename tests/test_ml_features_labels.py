import numpy as np
import pandas as pd

from aise.costs.schedule import CostSchedule
from aise.ml import features as F
from aise.ml import labels as L


def synth(days=6, seed=0, start="2023-03-06"):
    rng = np.random.default_rng(seed)
    ts = []
    for d in pd.bdate_range(start, periods=days):
        t0 = pd.Timestamp(d.date()).tz_localize("America/New_York") + pd.Timedelta(hours=9, minutes=30)
        ts += [t0 + pd.Timedelta(minutes=5 * i) for i in range(78)]
    ts = pd.DatetimeIndex(ts).tz_convert("UTC")
    n = len(ts)
    c = 100 * np.exp(np.cumsum(rng.normal(0, 0.0005, n)))
    o = np.r_[c[0], c[:-1]] * np.exp(rng.normal(0, 0.0001, n))
    h = np.maximum(o, c) * (1 + np.abs(rng.normal(0, 0.0002, n)))
    l = np.minimum(o, c) * (1 - np.abs(rng.normal(0, 0.0002, n)))
    v = rng.integers(1000, 5000, n).astype(float)
    return o, h, l, c, v, ts


def test_no_lookahead_prefix_equals_full():
    o, h, l, c, v, ts = synth()
    full, names = F.compute(o, h, l, c, v, ts)
    assert full.shape[1] == 17 and len(names) == 17
    rng = np.random.default_rng(1)
    for t in rng.integers(0, len(c), 40):
        pre, _ = F.compute(o[: t + 1], h[: t + 1], l[: t + 1], c[: t + 1], v[: t + 1], ts[: t + 1])
        assert np.array_equal(pre[-1], full[t], equal_nan=True), t


def test_changing_future_bars_never_changes_row_t():
    o, h, l, c, v, ts = synth()
    full, _ = F.compute(o, h, l, c, v, ts)
    t = 250
    o2, h2, l2, c2, v2 = (x.copy() for x in (o, h, l, c, v))
    for a in (o2, h2, l2, c2, v2):
        a[t + 1:] *= 3.7
    alt, _ = F.compute(o2, h2, l2, c2, v2, ts)
    assert np.array_equal(alt[: t + 1], full[: t + 1], equal_nan=True)


def test_last_400_bars_give_same_last_row():
    o, h, l, c, v, ts = synth(days=9)
    full, _ = F.compute(o, h, l, c, v, ts)
    for t in (400, 500, 600, len(c) - 1):
        a = slice(t - 399, t + 1)
        cut, _ = F.compute(o[a], h[a], l[a], c[a], v[a], ts[a])
        assert np.array_equal(cut[-1], full[t], equal_nan=True)


def test_feature_values_hand_checked():
    o, h, l, c, v, ts = synth()
    X, names = F.compute(o, h, l, c, v, ts)
    ix = {k: i for i, k in enumerate(names)}
    t = 200  # day 3, bar 44
    assert np.isclose(X[t, ix["ret_6"]], np.log(c[t] / c[t - 6]), atol=1e-6)
    assert np.isclose(X[t, ix["close_sma20"]], c[t] / c[t - 19: t + 1].mean() - 1, atol=1e-6)
    assert X[t, ix["bars_since_open"]] == 200 % 78
    first = t - t % 78
    assert np.isclose(X[t, ix["ret_since_open"]], np.log(c[t] / o[first]), atol=1e-6)
    assert np.isclose(X[t, ix["overnight_gap"]], np.log(o[first] / c[first - 1]), atol=1e-6)
    assert np.isclose(X[t, ix["vol_ratio_bar"]], v[t] / v[t - 78: t].mean(), atol=1e-5)
    assert np.isclose(X[t, ix["vol_ratio_12v78"]], v[t - 11: t + 1].mean() / v[t - 89: t - 11].mean(), atol=1e-5)
    tp = (h + l + c) / 3
    vw = (tp[first: t + 1] * v[first: t + 1]).sum() / v[first: t + 1].sum()
    assert np.isclose(X[t, ix["close_vwap"]], c[t] / vw - 1, atol=1e-6)


def _grid(day_bars, closes, start="2023-03-06"):
    ts, close = [], []
    for k, (nb, cl) in enumerate(zip(day_bars, closes)):
        d = pd.Timestamp(start) + pd.Timedelta(days=k)
        t0 = d.tz_localize("America/New_York") + pd.Timedelta(hours=9, minutes=30)
        ts += [t0 + pd.Timedelta(minutes=5 * i) for i in range(nb)]
        close += [d.tz_localize("America/New_York") + pd.Timedelta(hours=cl)] * nb
    return pd.DatetimeIndex(ts).tz_convert("UTC"), pd.DatetimeIndex(close).tz_convert("UTC")


def test_label_timing_three_days():
    # day 1: 78 bars; day 2: 78 bars; day 3: early close 13:00 (42 bars)
    ts, close = _grid([78, 78, 42], [16, 16, 13])
    n = len(ts)
    o = np.full(n, 100.0)
    sched = CostSchedule.flat(1.0)           # 1 bp per side -> round trip 2 bp -> label needs > 4 bp
    # bar 10: entry at bar 11, exit at bar 23: +10 bp -> y=1
    o[23] = 100.10
    # bar 40: entry bar 41, exit bar 53: +3 bp -> y=0
    o[53] = 100.03
    # bar 65: entry bar 66 (15:00), exit cut short at forced-exit bar 77 (15:55): +20 bp -> y=1 (t+13=78 would be tomorrow)
    o[77] = 100.20
    # day 3 (bars 156..197): bar 190 (12:20): entry 191 (12:25) fine, forced exit bar 197 (12:55): +8 bp -> y=1
    o[197] = 100.08
    y, e = L.make(o, ts, close, sched)
    assert e[10] and y[10] == 1
    assert e[40] and y[40] == 0
    assert e[65] and y[65] == 1
    assert e[72] and e[72]                 # entry bar 73 (15:35) is allowed, exit forced at 77
    assert not e[75] and not e[76]         # entries at the 15:50 and 15:55 bars are refused
    assert not e[77]                       # next bar is tomorrow
    assert e[190] and y[190] == 1
    assert e[194]                          # early close 13:00: entry bar 195 opens 12:45, before the 12:50 cutoff
    assert not e[195] and not e[196]       # entry bars opening 12:50 and 12:55 are refused
    assert not e[n - 1]
