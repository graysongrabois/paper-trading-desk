"""Swing-track simulator (MASTER_PLAN §4, §10 step 7): positions carried across sessions on daily bars, exits by target, stop or time,
with bracket-order semantics and the overnight gap modeled.

A separate module on purpose: `vectorized.py` and `event_engine.py` (the 5-minute and daily tracks, K = 97 of 300) are not touched,
so every result they produced stays reproducible bit for bit. The swing track gets its own K budget (30) and its own noise audit
before any trial (§4); this module is the arithmetic those will run on.

The contract (declared here; a declaration freezes it before the first trial):
- An entry is decided at the CLOSE of session t and filled at the OPEN of session t + 1 (the research convention). While a position is
  held, no second entry on the same symbol.
- The bracket rests at the broker from the fill: a limit sell at `entry x (1 + target_pct)` and a stop at `entry x (1 - stop_pct)`.
- Each later session is checked in this order. (1) The OPEN against the bracket: an open at or below the stop fills AT THE OPEN (a gap
  through the stop loses more than the stop; that is the overnight gap risk, and it is written on the trade); an open at or above the
  target fills at the open too (the resting limit fills at the opening price). (2) Inside the session: a low at or below the stop fills at
  the stop price, else a high at or above the target fills at the target price. If both are touched in one session the STOP is taken
  (conservative; the bars cannot say which came first). (3) Time: after `max_sessions` sessions held with no exit, the position is sold
  at the NEXT open (decided at the close, filled at the open, like every other decision).
- Costs: the measured half-spread for the price bucket at the 09:30 slot (the widest; `CostSchedule.per_bar_bp(..., "daily")`), both
  sides, times the cost multiplier. Fills at a stop assume the stop price itself (no slippage beyond the gap case); stated limitation.
- Dividends are not modeled (split-adjusted bars exclude them; declared limitation of the daily data). Shorts: none (long-only project).
- Mark-to-market follows the vectorized engine: entry day earns close/fill - 1 (or exit/fill - 1 if the exit is the same day), a held
  day earns close/previous close - 1, the exit day earns exit/previous close - 1. Daily series compound per symbol.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

import numpy as np
import pandas as pd

from ..costs.schedule import CostSchedule

K_BUDGET_SWING = 30          # trials the swing track may spend in all (MASTER_PLAN §4); every evaluation is a registry row
TRADE_COLUMNS = ["symbol", "entry_date", "exit_date", "entry_px", "exit_px", "sessions_held", "exit_reason", "gap_through_stop",
                 "gross_bp", "cost_bp", "net_bp", "open_at_end"]


@dataclass(frozen=True)
class SwingPlan:
    target_pct: float            # e.g. 0.03 = sell at +3% from the fill
    stop_pct: float              # e.g. 0.015 = sell at -1.5% from the fill
    max_sessions: int            # time exit after this many sessions held (1, 2, 5, 10 is the declared ladder)
    plan_id: str = ""

    def __post_init__(self):
        if not (self.target_pct > 0 and self.stop_pct > 0 and self.max_sessions >= 1):
            raise ValueError("target_pct and stop_pct must be positive and max_sessions at least 1")


def _cost_bp(schedule: CostSchedule, px: float, t, cm: float) -> float:
    return float(schedule.per_bar_bp(np.array([px]), pd.DatetimeIndex([pd.Timestamp(t)]), "daily")[0]) * cm


def simulate_swing(bars: pd.DataFrame, entries, plan: SwingPlan, *, schedule: CostSchedule, cost_multiplier: float = 1.0,
                   symbol: str = "", target_pcts=None, stop_pcts=None, skip_gap_down_pct: Optional[float] = None) -> dict:
    """bars: daily, sorted, columns date, o, h, l, c. entries: bool per row, True = a buy decided at that session's close.
    Returns {'trades': DataFrame(TRADE_COLUMNS), 'daily_gross': Series by date, 'daily_net': Series by date, 'pos': int8 array (1 = held
    through that session's close)}. Only rows 0..t-1 of `bars` affect anything decided at or before t (tests prove prefix == full).
    Optional (2026-11-08, EXPERIMENT_11): `target_pcts` / `stop_pcts` give each signal row its own bracket (e.g. from that day's ATR, known at
    the close); `skip_gap_down_pct` (e.g. -0.01) cancels an entry whose fill-day OPEN is that far below the signal day's close (the order is
    not sent after seeing the opening print; nothing later than the fill price itself is used). Cancelled entries are counted in 'skipped'."""
    o, h, l, c = (bars[k].to_numpy(float) for k in ("o", "h", "l", "c"))
    dates = pd.to_datetime(bars["date"]).to_numpy()
    e_arr = np.asarray(entries, dtype=bool)
    n = len(c)
    if len(e_arr) != n:
        raise ValueError("entries must align with bars")
    pos = np.zeros(n, dtype=np.int8)
    gross = np.zeros(n)
    cost = np.zeros(n)
    trades = []
    tp = None if target_pcts is None else np.asarray(target_pcts, float)
    sp = None if stop_pcts is None else np.asarray(stop_pcts, float)
    if (tp is not None and len(tp) != n) or (sp is not None and len(sp) != n):
        raise ValueError("target_pcts and stop_pcts must align with bars")
    skipped = 0
    i = 0
    while i < n - 1:
        if not e_arr[i]:
            i += 1
            continue
        t_pct = plan.target_pct if tp is None else float(tp[i])
        s_pct = plan.stop_pct if sp is None else float(sp[i])
        if not (t_pct > 0 and s_pct > 0 and np.isfinite(t_pct) and np.isfinite(s_pct)):
            i += 1                                                       # no valid bracket that day: no entry
            continue
        e = i + 1
        fill = o[e]
        if skip_gap_down_pct is not None and fill < c[i] * (1.0 + skip_gap_down_pct):
            skipped += 1                                                 # opened too far below the signal close: the order is not sent
            i += 1
            continue
        target, stop = fill * (1.0 + t_pct), fill * (1.0 - s_pct)
        cost[e] += _cost_bp(schedule, fill, dates[e], cost_multiplier) / 1e4
        exit_i: Optional[int] = None
        exit_px = reason = None
        gap_through = False
        held = 0
        for d in range(e, n):
            held += 1
            if d > e:
                if o[d] <= stop:
                    exit_i, exit_px, reason, gap_through = d, o[d], "stop_gap", bool(o[d] < stop)
                    break
                if o[d] >= target:
                    exit_i, exit_px, reason = d, o[d], "target_gap"
                    break
            if l[d] <= stop:
                exit_i, exit_px, reason = d, stop, "stop"
                break
            if h[d] >= target:
                exit_i, exit_px, reason = d, target, "target"
                break
            if held >= plan.max_sessions:
                if d + 1 < n:
                    exit_i, exit_px, reason = d + 1, o[d + 1], "time"
                break
        last_marked = exit_i if exit_i is not None else n - 1
        for d in range(e, last_marked + 1):
            if d == exit_i:
                gross[d] = exit_px / (fill if d == e else c[d - 1]) - 1.0
            else:
                gross[d] = c[d] / (fill if d == e else c[d - 1]) - 1.0
                pos[d] = 1
        if exit_i is None:                                             # still open at the end of the data: marked at the last close, no exit cost
            px_out, open_at_end, exit_date = c[n - 1], True, dates[n - 1]
            sessions = n - e
        else:
            px_out, open_at_end, exit_date = exit_px, False, dates[exit_i]
            sessions = exit_i - e + (0 if reason == "time" else 1)
            cost[exit_i] += _cost_bp(schedule, px_out, dates[exit_i], cost_multiplier) / 1e4
        g_bp = (px_out / fill - 1.0) * 1e4
        c_bp = cost[e] * 1e4 + (cost[exit_i] * 1e4 if exit_i is not None and exit_i != e else 0.0)   # a same-day exit already added its cost to cost[e]
        trades.append({"symbol": symbol, "entry_date": dates[e], "exit_date": exit_date, "entry_px": float(fill), "exit_px": float(px_out), "sessions_held": int(sessions),
                       "exit_reason": reason or "open_at_end", "gap_through_stop": gap_through, "gross_bp": float(g_bp), "cost_bp": float(c_bp),
                       "net_bp": float(g_bp - c_bp), "open_at_end": open_at_end})
        i = n if exit_i is None else exit_i                              # the next entry may be decided at the exit session's close
    net = gross - cost
    idx = pd.DatetimeIndex(dates)
    tr = pd.DataFrame(trades, columns=TRADE_COLUMNS)
    return {"trades": tr, "daily_gross": pd.Series(gross, index=idx), "daily_net": pd.Series(net, index=idx), "pos": pos, "skipped": skipped}


@dataclass
class SwingPortfolioResult:
    rule_id: str
    cost_multiplier: float
    delay: int
    daily_gross: pd.Series
    daily_net: pd.Series
    trades: pd.DataFrame
    n_slots: int
    held_slot_days: int
    skipped: int

    def summary(self) -> dict:
        r = self.daily_net
        sd = float(r.std(ddof=1)) if len(r) > 1 else 0.0
        out = summary(self.trades)
        out.update({"rule_id": self.rule_id, "cost_multiplier": self.cost_multiplier, "delay": self.delay, "n_days": int(len(r)),
                    "mean_net_daily": float(r.mean()) if len(r) else 0.0, "mean_gross_daily": float(self.daily_gross.mean()) if len(r) else 0.0,
                    "sharpe_daily": (float(r.mean()) / sd) if sd > 0 else 0.0, "exposure": self.held_slot_days / max(1, len(r) * self.n_slots),
                    "skipped_gap_down_entries": self.skipped, "n_slots": self.n_slots})
        return out


def simulate_swing_portfolio(panel: dict, rule, *, schedule: CostSchedule, n_slots: int, universe: Optional[dict] = None,
                             days: Optional[pd.DatetimeIndex] = None, cost_multiplier: float = 1.0, delay: int = 0,
                             entries_override: Optional[dict] = None) -> SwingPortfolioResult:
    """Equal-notional slots, the same aggregation as `vectorized.simulate_portfolio` (sum of the symbols' daily net / n_slots), so the stats
    package reads the result unchanged. `rule` (engine/swing_rules.SwingRule) gives per-row entries and brackets; an entry counts only on a
    session the symbol is in the universe. `delay` = the entry is decided `delay` sessions after the signal (sensitivity). `entries_override`
    (symbol -> bool array) replaces the rule's entries but keeps its brackets: the random-entry baseline."""
    gross, net, trades, held, skipped = {}, {}, [], 0, 0
    plan = rule.plan()
    for s, df in panel.items():
        if len(df) < 3:
            continue
        df = df.reset_index(drop=True)
        ent = np.asarray(entries_override[s] if entries_override is not None else rule.entries(df), bool)
        tp, sp = rule.levels(df)
        if universe is not None and s in universe:
            ent = ent & np.asarray(universe[s], bool)
        if delay:
            ent = np.r_[np.zeros(delay, bool), ent[:-delay]]
            tp, sp = np.r_[np.full(delay, np.nan), tp[:-delay]], np.r_[np.full(delay, np.nan), sp[:-delay]]
        r = simulate_swing(df, ent, plan, schedule=schedule, cost_multiplier=cost_multiplier, symbol=s, target_pcts=tp, stop_pcts=sp,
                           skip_gap_down_pct=rule.max_gap_down)
        gross[s], net[s] = r["daily_gross"], r["daily_net"]
        held += int(r["pos"].sum())
        skipped += r["skipped"]
        if len(r["trades"]):
            trades.append(r["trades"])
    if days is None:
        days = pd.DatetimeIndex(sorted({d for x in net.values() for d in x.index}))
    G = pd.DataFrame(gross).reindex(days).fillna(0.0)
    N = pd.DataFrame(net).reindex(days).fillna(0.0)
    tr = pd.concat(trades, ignore_index=True) if trades else pd.DataFrame(columns=TRADE_COLUMNS)
    return SwingPortfolioResult(rule.rule_id, cost_multiplier, delay, G.sum(axis=1) / n_slots, N.sum(axis=1) / n_slots, tr, n_slots, held, skipped)


def summary(trades: pd.DataFrame) -> dict:
    """Plain numbers for a result card. Nothing here is evidence of an edge; a noise audit and a declaration come first (§4)."""
    closed = trades[~trades["open_at_end"]] if len(trades) else trades
    reasons = closed["exit_reason"].value_counts().to_dict() if len(closed) else {}
    gaps = closed[closed["gap_through_stop"]] if len(closed) else closed
    return {"n_trades": int(len(closed)), "open_at_end": int(trades["open_at_end"].sum()) if len(trades) else 0,
            "mean_net_bp": float(closed["net_bp"].mean()) if len(closed) else None, "mean_gross_bp": float(closed["gross_bp"].mean()) if len(closed) else None,
            "mean_cost_bp": float(closed["cost_bp"].mean()) if len(closed) else None, "mean_sessions_held": float(closed["sessions_held"].mean()) if len(closed) else None,
            "exits": reasons, "gap_through_stop_trades": int(len(gaps)), "worst_gap_loss_bp": float(gaps["net_bp"].min()) if len(gaps) else None,
            "k_budget_swing": K_BUDGET_SWING, "units": "bp of notional per trade, after costs both sides"}
