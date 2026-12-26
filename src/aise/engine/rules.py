"""The declared rule family (EXPERIMENT_01.md): 29 long-only rules, lookbacks in bars.

Every rule maps a bar array (o, h, l, c as float arrays through bar t) to a desired
position AFTER bar t's close: 1 = long, 0 = flat. Only trailing information is used
(index <= t). The engine shifts and fills; rules never see the fill.

Shared by the vectorized engine and the event-clock engine (R15.7): the event engine
calls the same function on the prefix [0..t] and takes the last value.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Optional

import numpy as np

Signal = Callable[[np.ndarray, np.ndarray, np.ndarray, np.ndarray], np.ndarray]


@dataclass(frozen=True)
class Rule:
    rule_id: str
    family: str
    params: dict
    rationale: str
    fn: Signal = field(repr=False, compare=False)
    warmup: int = 0
    needs_vt: bool = False          # rule also reads bar volume and bar open times (the ML family); old rules ignore them
    max_history: Optional[int] = None   # the event engine hands such a rule only its last N bars (what the live loop holds)
    extra_features: Optional[Callable] = field(default=None, repr=False, compare=False)

    def signal(self, o, h, l, c, v=None, ts=None) -> np.ndarray:
        o, h, l, c = np.asarray(o, float), np.asarray(h, float), np.asarray(l, float), np.asarray(c, float)
        if self.needs_vt:
            if v is None or ts is None:
                raise ValueError(f"rule {self.rule_id} needs bar volume and bar times (v=, ts=)")
            s = self.fn(o, h, l, c, np.asarray(v, float), ts)
        else:
            s = self.fn(o, h, l, c)
        s = np.asarray(s, dtype=np.int8)
        s[: min(self.warmup, len(s))] = 0  # nothing before warm-up
        return s

    def features(self, o, h, l, c, v=None, ts=None) -> dict:
        """Trailing feature values at the last bar, stored with every decision (R16.2). Shared by all rules."""
        c = np.asarray(c, float)
        h = np.asarray(h, float)
        l = np.asarray(l, float)
        n = len(c)
        out = {"close": float(c[-1]), "n_bars": int(n)}
        for w in (5, 10, 20, 50, 100, 200):
            out[f"sma_{w}"] = float(c[-w:].mean()) if n >= w else None
        for w in (10, 20, 50, 100):
            out[f"hh_prev_{w}"] = float(h[-w - 1:-1].max()) if n > w else None
            out[f"ll_prev_{w // 2}"] = float(l[-w // 2 - 1:-1].min()) if n > w // 2 else None
        for L in (1, 5, 20, 60, 120):
            out[f"ret_{L}"] = float(np.log(c[-1] / c[-1 - L])) if n > L else None
        if n > 61:
            r1 = np.diff(np.log(c[-62:-1]))
            out["vol1_prev60"] = float(r1.std())
        if self.extra_features is not None and v is not None and ts is not None:
            out.update(self.extra_features(o, h, l, c, np.asarray(v, float), ts))
        return out


def _sma(x: np.ndarray, n: int) -> np.ndarray:
    """Trailing simple moving average over n bars (inclusive of t); NaN before n bars exist."""
    out = np.full(len(x), np.nan)
    if len(x) >= n:
        cs = np.cumsum(np.insert(x, 0, 0.0))
        out[n - 1:] = (cs[n:] - cs[:-n]) / n
    return out


def _rolling_max(x: np.ndarray, n: int) -> np.ndarray:
    """max over the PREVIOUS n bars (t-n .. t-1), NaN when unavailable."""
    out = np.full(len(x), np.nan)
    if len(x) > n:
        w = np.lib.stride_tricks.sliding_window_view(x, n)  # w[i] covers x[i .. i+n-1]
        out[n:] = w[: len(x) - n].max(axis=1)               # bar t sees x[t-n .. t-1]
    return out


def _rolling_min(x: np.ndarray, n: int) -> np.ndarray:
    out = np.full(len(x), np.nan)
    if len(x) > n:
        w = np.lib.stride_tricks.sliding_window_view(x, n)
        out[n:] = w[: len(x) - n].min(axis=1)
    return out


def _rolling_std(x: np.ndarray, n: int) -> np.ndarray:
    """std (ddof=0) over the PREVIOUS n values (t-n .. t-1)."""
    out = np.full(len(x), np.nan)
    if len(x) > n:
        w = np.lib.stride_tricks.sliding_window_view(x, n)
        out[n:] = w[: len(x) - n].std(axis=1)
    return out


def _enter_hold(entry: np.ndarray, hold: int) -> np.ndarray:
    """Position = 1 for `hold` bars after each entry signal (decided at close t, held t+1..t+hold
    in decision terms); re-evaluate after. Entries only when flat. Vectorized by jumping between entries."""
    n = len(entry)
    pos = np.zeros(n, dtype=np.int8)
    idx = np.flatnonzero(entry)
    cursor = 0
    while True:
        j = np.searchsorted(idx, cursor)
        if j >= len(idx):
            break
        i = idx[j]
        pos[i: min(n, i + hold)] = 1       # decided long at closes i .. i+hold-1
        cursor = i + hold
    return pos


def _enter_exit(entry: np.ndarray, exit_: np.ndarray) -> np.ndarray:
    """Long from an entry signal until the first later exit signal (channel breakout)."""
    n = len(entry)
    pos = np.zeros(n, dtype=np.int8)
    ein = np.flatnonzero(entry)
    eout = np.flatnonzero(exit_)
    cursor = 0
    while True:
        j = np.searchsorted(ein, cursor)
        if j >= len(ein):
            break
        i = ein[j]
        k = np.searchsorted(eout, i + 1)
        end = eout[k] if k < len(eout) else n
        pos[i:end] = 1
        cursor = end
    return pos


def ma_cross(fast: int, slow: int) -> Rule:
    def fn(o, h, l, c):
        f, s = _sma(c, fast), _sma(c, slow)
        return np.where(np.isnan(s), 0, (f > s)).astype(np.int8)
    return Rule(f"ma_{fast}_{slow}", "ma_cross", {"fast": fast, "slow": slow},
                "slow-moving institutional flows and under-reaction; the other side is late adjusters", fn, warmup=slow)


def channel_breakout(n: int) -> Rule:
    def fn(o, h, l, c):
        hh = _rolling_max(h, n)
        ll = _rolling_min(l, max(1, n // 2))
        entry = (c > hh) & ~np.isnan(hh)
        exit_ = (c < ll) & ~np.isnan(ll)
        return _enter_exit(entry, exit_)
    return Rule(f"chan_{n}", "channel_breakout", {"n": n},
                "stop-loss and forced-rebalancing flows after a range break", fn, warmup=n + 1)


def momentum(lookback: int, hold: int) -> Rule:
    def fn(o, h, l, c):
        entry = np.zeros(len(c), dtype=bool)
        entry[lookback:] = c[lookback:] > c[:-lookback]
        return _enter_hold(entry, hold)
    return Rule(f"mom_{lookback}_{hold}", "momentum", {"lookback": lookback, "hold": hold},
                "under-reaction and slow diffusion of information", fn, warmup=lookback + 1)


def reversal(lookback: int, k: float, vol_window: int = 60, hold: int = 5) -> Rule:
    def fn(o, h, l, c):
        n = len(c)
        r1 = np.zeros(n)
        r1[1:] = np.log(c[1:] / c[:-1])
        sig1 = _rolling_std(r1, vol_window)          # vol of one-bar returns over the previous 60 bars
        rl = np.full(n, np.nan)
        rl[lookback:] = np.log(c[lookback:] / c[:-lookback])
        thr = -k * sig1 * np.sqrt(lookback)
        entry = (rl < thr) & ~np.isnan(thr) & ~np.isnan(rl)
        return _enter_hold(entry, hold)
    return Rule(f"rev_{lookback}_{k:g}", "reversal", {"lookback": lookback, "k": k, "vol_window": vol_window, "hold": hold},
                "liquidity providers paid for absorbing temporary order-flow pressure; the other side is impatient sellers",
                fn, warmup=vol_window + lookback + 1)


def declared_family() -> list[Rule]:
    rules: list[Rule] = []
    for fast in (5, 10, 20):
        for slow in (20, 50, 100, 200):
            if fast < slow:
                rules.append(ma_cross(fast, slow))
    for n in (10, 20, 50, 100):
        rules.append(channel_breakout(n))
    for L in (5, 20, 60, 120):
        for H in (5, 20):
            rules.append(momentum(L, H))
    for L in (1, 5, 20):
        for k in (1.0, 2.0):
            rules.append(reversal(L, k))
    assert len(rules) == 29, len(rules)
    return rules


def by_id(rule_id: str) -> Rule:
    if rule_id.startswith("ens_"):     # EXPERIMENT_03 family (both models must agree)
        from ..ml.rules_ens import ens_family

        for r in ens_family():
            if r.rule_id == rule_id:
                return r
        raise KeyError(rule_id)
    if rule_id.startswith("ml_"):      # EXPERIMENT_02 family; imported here so the 29-rule module stays free of sklearn
        from ..ml.rules_ml import ml_family

        for r in ml_family():
            if r.rule_id == rule_id:
                return r
        raise KeyError(rule_id)
    for r in declared_family():
        if r.rule_id == rule_id:
            return r
    raise KeyError(rule_id)
