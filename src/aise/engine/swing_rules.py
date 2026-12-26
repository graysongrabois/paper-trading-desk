"""Swing-track entry rules (EXPERIMENT_11, MASTER_PLAN §4a, revised 2026-11-08): "label first, then hold for days".

Why this rule (description, not evidence): in the 2026-11-07/08 rehearsals (895 trades, three weeks) the one split that held was the
20-session trend label over SEVERAL DAYS: with no ML at all, names bought at the open made +140 bp over five sessions when labelled bullish
and -170 when bearish, and bullish beat bearish in each of the three weeks; within one day the label barely mattered on new names. Names
opening more than 1% below the previous close lost every way. Tight fixed stops (-1.5%) were hit by ordinary noise. This module turns that
into a deterministic daily rule; the 2016-2024 discovery sample (never used to choose it) decides whether it is anything.

Signal at the CLOSE of session t (everything below uses rows 0..t only; tests prove prefix == full):
- trend: close_t / close_{t-20} - 1 > +2%  (the project's one label, regime.py ret20_pm2pct_v1, on completed sessions);
- above the 50-session average: close_t > mean(close_{t-49..t});
- optional unusual volume: volume_t / mean(volume_{t-20..t-1}) >= relvol_min;
- a valid ATR(14) (simple mean of the true range over the last 14 sessions).
Bracket from that day's ATR: stop = stop_atr x ATR / close, target = target_atr x ATR / close (as fractions of the fill).
Entry at the next OPEN unless it opens more than 1% below the signal close (the order is not sent; engine/swing.py counts it).
Exit: target, stop or `max_sessions` held, whichever first (engine/swing.py contract). Long only, one position per symbol.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

import numpy as np
import pandas as pd

from .swing import SwingPlan


def _trailing_mean(x: np.ndarray, w: int) -> np.ndarray:
    s = pd.Series(x, dtype=float).rolling(w, min_periods=w).mean()
    return s.to_numpy()


def true_range(df: pd.DataFrame) -> np.ndarray:
    h, l, c = (df[k].to_numpy(float) for k in ("h", "l", "c"))
    pc = np.r_[np.nan, c[:-1]]
    tr = np.nanmax(np.c_[h - l, np.abs(h - pc), np.abs(l - pc)], axis=1)
    tr[0] = h[0] - l[0]
    return tr


@dataclass(frozen=True)
class SwingRule:
    rule_id: str
    max_sessions: int
    trend_window: int = 20
    trend_min: float = 0.02
    sma_long: int = 50
    atr_window: int = 14
    target_atr: float = 2.0
    stop_atr: float = 1.0
    relvol_min: Optional[float] = None
    vol_window: int = 20
    max_gap_down: Optional[float] = -0.01

    def plan(self) -> SwingPlan:
        # nominal target/stop: every entry carries its own ATR bracket (levels()); the plan fixes the time limit
        return SwingPlan(target_pct=self.target_atr * 0.01, stop_pct=self.stop_atr * 0.01, max_sessions=self.max_sessions, plan_id=self.rule_id)

    def levels(self, df: pd.DataFrame) -> tuple[np.ndarray, np.ndarray]:
        """(target_pct, stop_pct) per row from that row's ATR; NaN where ATR is not yet defined."""
        c = df["c"].to_numpy(float)
        atr = _trailing_mean(true_range(df), self.atr_window)
        frac = atr / c
        frac[~(frac > 0)] = np.nan
        return self.target_atr * frac, self.stop_atr * frac

    def entries(self, df: pd.DataFrame) -> np.ndarray:
        c = df["c"].to_numpy(float)
        n = len(c)
        w = self.trend_window
        ret = np.full(n, np.nan)
        if n > w:
            ret[w:] = c[w:] / c[:-w] - 1.0
        sma = _trailing_mean(c, self.sma_long)
        ok = (ret > self.trend_min) & (c > sma)
        if self.relvol_min is not None:
            v = df["v"].to_numpy(float)
            prev_avg = np.r_[np.nan, _trailing_mean(v, self.vol_window)[:-1]]
            with np.errstate(divide="ignore", invalid="ignore"):
                rv = v / prev_avg
            ok &= rv >= self.relvol_min
        tp, sp = self.levels(df)
        ok &= np.isfinite(sp)
        return np.nan_to_num(ok, nan=0.0).astype(bool)

    def params(self) -> dict:
        return {"max_sessions": self.max_sessions, "trend_window": self.trend_window, "trend_min": self.trend_min, "sma_long": self.sma_long,
                "atr_window": self.atr_window, "target_atr": self.target_atr, "stop_atr": self.stop_atr, "relvol_min": self.relvol_min,
                "vol_window": self.vol_window, "max_gap_down": self.max_gap_down}


def declared_swing_family() -> list[SwingRule]:
    """EXPERIMENT_11's four trials (K_swing 4 of 30). Changing this list after the declaration is frozen is a new declaration."""
    return [SwingRule("sw_label_t2", 2), SwingRule("sw_label_t5", 5), SwingRule("sw_label_t10", 10),
            SwingRule("sw_label_t5_vol15", 5, relvol_min=1.5)]
