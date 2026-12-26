"""Vectorized engine: signal -> delayed next-open fill -> per-bar mark-to-market -> costs -> daily net returns.

Contract shared with the event-clock engine (R1.1, R15.7):
- A signal s[t] in {0,1} is decided at the close of bar t (its available_at).
- It is executed at the OPEN of bar t + 1 + delay (R3.1, R3.5).
- A slot holding during bar t earns c[t]/o[t]-1 on its entry bar, c[t]/c[t-1]-1 while held,
  and o[t]/c[t-1]-1 on its exit bar (fill at the open), all as simple returns.
- Each fill pays half_spread_bp(price bucket, time of day) x cost_multiplier, in bp of notional.
- Track 2 (5-minute): flat overnight; no entry fill at or after the 15:50 bar's open; any
  position still open is exited at the 15:55 bar's open (so nothing is held in the 15:55 bar).
- Capital: N equal notional slots; portfolio daily return = mean of slot daily returns
  over N (cash slots earn 0). Evaluation capital is notional (percent / bp).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

import numpy as np
import pandas as pd

from ..costs.schedule import CostSchedule
from .rules import Rule

ET = "America/New_York"
# Relative to the session close (16:00 normally, 13:00 on early-close days):
ENTRY_CUTOFF_BEFORE_CLOSE = pd.Timedelta(minutes=10)   # no entry fill at a bar opening < 10 min before the close (15:50+)
FORCED_EXIT_BEFORE_CLOSE = pd.Timedelta(minutes=5)     # forced exit at the bar opening 5 min before the close (15:55)
LAST_ENTRY_OPEN_MIN = 15 * 60 + 50   # kept for reference / tests on regular days
FORCED_EXIT_OPEN_MIN = 15 * 60 + 55


def default_session_close(times_utc) -> pd.DatetimeIndex:
    """16:00 ET on each bar's day; the loader supplies the calendar's real close (early closes) instead."""
    et = pd.DatetimeIndex(times_utc).tz_convert(ET)
    return (et.normalize() + pd.Timedelta(hours=16)).tz_convert("UTC")


@dataclass
class SymbolResult:
    symbol: str
    daily_gross: pd.Series
    daily_net: pd.Series
    trades: pd.DataFrame
    bars_long: int
    bars_total: int
    exec_pos: np.ndarray = field(repr=False)


def _session_masks(times_utc: pd.Series, track: str, session_close=None):
    """Arrays: session-day index per bar, entry allowed at this bar's open, forced exit at this open."""
    n = len(times_utc)
    if track == "daily":
        return np.arange(n), np.ones(n, bool), np.zeros(n, bool)
    t = pd.DatetimeIndex(times_utc)
    et = t.tz_convert(ET)
    day = et.normalize()
    day_idx = np.zeros(n, dtype=np.int64)
    if n > 1:
        day_idx[1:] = np.cumsum(day[1:] != day[:-1])
    close = pd.DatetimeIndex(session_close).tz_convert("UTC") if session_close is not None else default_session_close(t)
    entry_ok = np.asarray(t < close - ENTRY_CUTOFF_BEFORE_CLOSE)
    forced_exit = np.asarray(t >= close - FORCED_EXIT_BEFORE_CLOSE)
    return day_idx, entry_ok, forced_exit


def execute_positions(signal: np.ndarray, times_utc: pd.Series, track: str, delay: int, session_close=None) -> np.ndarray:
    """Turn a decided signal into the position actually held during each bar (fills at opens).

    5-minute track: an entry fills at bar t only if the deciding bar t-1-delay is on the same
    session day (no overnight carry of a signal) and bar t opens before 15:50; a forced exit
    happens at the 15:55 open; nothing is carried into the next day.
    """
    n = len(signal)
    desired = np.zeros(n, dtype=np.int8)
    shift = 1 + delay
    if n > shift:
        desired[shift:] = signal[:-shift]
    if track == "daily":
        return desired
    day_idx, entry_ok, forced_exit = _session_masks(times_utc, track, session_close)
    # Vectorized form of the per-bar state machine (identical to the loop it replaced, see tests):
    # a decision fills only if it was made on the same session day; forced exits zero the position;
    # within a day, entry_ok is true then false, so a run of desired==1 is held only if it STARTS at
    # a bar where entries are allowed (once blocked, the run stays flat until the day ends).
    same_day = np.zeros(n, dtype=bool)
    if n > shift:
        same_day[shift:] = day_idx[shift:] == day_idx[:-shift]
    d = (desired == 1) & same_day & ~forced_exit
    starts = d & ~np.r_[False, d[:-1]]
    run_id = np.cumsum(starts)                      # 0 before the first run, k inside run k
    allowed = np.r_[False, entry_ok[starts]]        # allowed[k] for run k; index 0 unused
    pos = (d & allowed[run_id]).astype(np.int8)
    return pos


def simulate_symbol(symbol: str, bars: pd.DataFrame, rule: Rule, *, track: str, schedule: CostSchedule,
                    cost_multiplier: float = 1.0, delay: int = 0, in_universe: Optional[np.ndarray] = None,
                    signal: Optional[np.ndarray] = None) -> SymbolResult:
    """bars: columns t, o, h, l, c, date (sorted). in_universe: bool per bar (slot active)."""
    o, h, l, c = (bars[k].values.astype(float) for k in ("o", "h", "l", "c"))
    n = len(c)
    sig = signal if signal is not None else rule.signal(o, h, l, c, bars["v"].values if "v" in bars.columns else None, bars["t"])
    if in_universe is not None:
        sig = sig & in_universe.astype(np.int8)
    pos = execute_positions(sig, bars["t"], track, delay, bars["session_close"] if "session_close" in bars.columns else None)
    prev_pos = np.zeros(n, dtype=np.int8)
    prev_pos[1:] = pos[:-1]
    entry = (pos == 1) & (prev_pos == 0)
    exit_ = (pos == 0) & (prev_pos == 1)
    hold = (pos == 1) & (prev_pos == 1)
    prev_c = np.empty(n)
    prev_c[0] = np.nan
    prev_c[1:] = c[:-1]
    gross = np.zeros(n)
    gross[entry] = c[entry] / o[entry] - 1.0
    gross[hold] = c[hold] / prev_c[hold] - 1.0
    gross[exit_] = o[exit_] / prev_c[exit_] - 1.0
    # costs: per side, bp of notional at the fill price
    cost_bp = schedule.per_bar_bp(o, bars["t"], track) * cost_multiplier
    cost = np.zeros(n)
    cost[entry] += cost_bp[entry] / 1e4
    cost[exit_] += cost_bp[exit_] / 1e4
    # a position open at the very last bar is closed at that bar's close (end of data), no extra cost
    net = gross - cost
    dates = bars["date"].values
    g = pd.Series(gross, index=dates)
    nt = pd.Series(net, index=dates)
    if track == "daily":
        daily_gross, daily_net = g, nt
    else:  # compound within the day: prod(1+x)-1 == expm1(sum(log1p(x))), vectorized
        daily_gross = np.expm1(pd.Series(np.log1p(gross), index=dates).groupby(level=0).sum())
        daily_net = np.expm1(pd.Series(np.log1p(net), index=dates).groupby(level=0).sum())
    # trade list
    e_idx = np.flatnonzero(entry)
    x_idx = np.flatnonzero(exit_)
    if len(e_idx):
        if len(x_idx):
            k = np.searchsorted(x_idx, e_idx + 1)
            has_x = k < len(x_idx)
            xi = np.where(has_x, x_idx[np.minimum(k, len(x_idx) - 1)], n - 1)
        else:  # no exits at all (always-long style runs): every entry stays open to the end of data
            has_x = np.zeros(len(e_idx), dtype=bool)
            xi = np.full(len(e_idx), n - 1)
        exit_px = np.where(has_x, o[xi], c[-1])
        times = pd.DatetimeIndex(bars["t"])
        gross_bp = (exit_px / o[e_idx] - 1) * 1e4
        c_bp = cost_bp[e_idx] + np.where(has_x, cost_bp[xi], 0.0)
        trades = pd.DataFrame({"symbol": symbol, "entry_time": times[e_idx], "exit_time": times[xi], "entry_px": o[e_idx], "exit_px": exit_px,
                               "bars_held": np.where(has_x, xi - e_idx, n - e_idx), "gross_bp": gross_bp, "cost_bp": c_bp, "net_bp": gross_bp - c_bp,
                               "open_at_end": ~has_x})
    else:
        trades = pd.DataFrame(columns=["symbol", "entry_time", "exit_time", "entry_px", "exit_px", "bars_held", "gross_bp", "cost_bp", "net_bp", "open_at_end"])
    return SymbolResult(symbol, daily_gross, daily_net, trades, int(pos.sum()), int(n), pos)


@dataclass
class PortfolioResult:
    rule_id: str
    track: str
    cost_multiplier: float
    delay: int
    daily_gross: pd.Series
    daily_net: pd.Series
    trades: pd.DataFrame
    n_slots: int
    bars_long: int
    bars_total: int
    per_symbol: dict[str, SymbolResult] = field(default_factory=dict, repr=False)

    @property
    def trade_share(self) -> float:
        return self.bars_long / self.bars_total if self.bars_total else float("nan")

    def summary(self) -> dict:
        r = self.daily_net
        g = self.daily_gross
        return {
            "n_days": int(len(r)), "mean_net_daily": float(r.mean()), "mean_gross_daily": float(g.mean()),
            "std_net_daily": float(r.std(ddof=1)) if len(r) > 1 else float("nan"),
            "sharpe_daily": float(r.mean() / r.std(ddof=1)) if len(r) > 1 and r.std(ddof=1) > 0 else float("nan"),
            "total_net": float(np.prod(1 + r.values) - 1), "total_gross": float(np.prod(1 + g.values) - 1),
            "n_trades": int(len(self.trades)), "trade_share": float(self.trade_share),
            "mean_net_bp_per_trade": float(self.trades["net_bp"].mean()) if len(self.trades) else float("nan"),
            "mean_gross_bp_per_trade": float(self.trades["gross_bp"].mean()) if len(self.trades) else float("nan"),
            "mean_cost_bp_per_trade": float(self.trades["cost_bp"].mean()) if len(self.trades) else float("nan"),
            "max_drawdown": float(_max_drawdown(r)), "units": "simple returns per day; bp = 1e-4 of notional",
        }


def _max_drawdown(r: pd.Series) -> float:
    eq = np.cumprod(1 + r.values)
    peak = np.maximum.accumulate(eq)
    return float(np.min(eq / peak - 1)) if len(eq) else 0.0


def simulate_portfolio(panel: dict[str, pd.DataFrame], rule: Rule, *, track: str, schedule: CostSchedule,
                       cost_multiplier: float = 1.0, delay: int = 0, n_slots: int = 150,
                       universe: Optional[dict[str, np.ndarray]] = None, days: Optional[pd.DatetimeIndex] = None,
                       keep_symbols: bool = False, signals: Optional[dict[str, np.ndarray]] = None) -> PortfolioResult:
    """panel: symbol -> bars frame. universe: symbol -> bool array aligned with that frame (slot active)."""
    results = {}
    for sym, bars in panel.items():
        if len(bars) == 0:
            continue
        results[sym] = simulate_symbol(sym, bars, rule, track=track, schedule=schedule, cost_multiplier=cost_multiplier, delay=delay,
                                       in_universe=None if universe is None else universe.get(sym),
                                       signal=None if signals is None else signals.get(sym))
    if days is None:
        days = pd.DatetimeIndex(sorted({d for r in results.values() for d in r.daily_net.index}))
    gross = pd.DataFrame({s: r.daily_gross for s, r in results.items()}).reindex(days).fillna(0.0)
    net = pd.DataFrame({s: r.daily_net for s, r in results.items()}).reindex(days).fillna(0.0)
    port_gross = gross.sum(axis=1) / n_slots
    port_net = net.sum(axis=1) / n_slots
    with_trades = [r.trades for r in results.values() if len(r.trades)]
    trades = pd.concat(with_trades, ignore_index=True) if with_trades else pd.DataFrame(
        columns=["symbol", "entry_time", "exit_time", "entry_px", "exit_px", "bars_held", "gross_bp", "cost_bp", "net_bp", "open_at_end"])
    return PortfolioResult(rule.rule_id, track, cost_multiplier, delay, port_gross, port_net, trades, n_slots,
                           sum(r.bars_long for r in results.values()), sum(r.bars_total for r in results.values()),
                           results if keep_symbols else {})
