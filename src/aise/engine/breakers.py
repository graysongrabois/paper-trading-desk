"""Hard safety breakers (R17.4, R17.5, R14.2, R14.3, R14.5). Deterministic, strategy-independent,
checked before every order; a trip halts new orders immediately, asks the executor to cancel
open orders (and flatten on emergency), records why, and requires a manual restart.

Time comes from the injected clock only. Dollar limits apply to live-paper runs; in simulation
the same limits apply as fractions of the run's capital via `budget`.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Callable, Optional


@dataclass
class BreakerLimits:
    max_gross_exposure: float = 2000.0       # $, budget
    max_symbol_exposure: float = 800.0       # $, 40% of budget
    max_orders_per_symbol_per_min: int = 5
    max_orders_per_min: int = 20
    max_orders_per_day: int = 200
    max_bought_per_day: float = 20000.0      # $ notional
    daily_loss_limit: float = -100.0         # $
    cumulative_loss_stop: float = -200.0     # $
    max_quote_age_s: float = 30.0
    min_free_disk_gb: float = 1.0
    halt_within_s: float = 2.0               # declared reaction time (R17.5)


@dataclass
class BreakerState:
    halted: bool = False
    halt_reason: str = ""
    halted_at: Optional[datetime] = None
    orders: list = field(default_factory=list)          # (time, symbol, notional)
    bought_today: float = 0.0
    orders_today: int = 0
    day: Optional[str] = None
    realized_pnl_today: float = 0.0
    realized_pnl_total: float = 0.0
    exposure: dict = field(default_factory=dict)        # symbol -> $ notional held
    last_quote_at: dict = field(default_factory=dict)   # symbol -> datetime


class Breakers:
    def __init__(self, limits: BreakerLimits, clock, *, on_trip: Optional[Callable[[str, dict], None]] = None,
                 free_disk_gb: Callable[[], float] = lambda: 999.0, log_ok: Callable[[], bool] = lambda: True):
        self.limits = limits
        self.clock = clock
        self.state = BreakerState()
        self.on_trip = on_trip
        self.free_disk_gb = free_disk_gb
        self.log_ok = log_ok
        self.trips: list[dict] = []

    # ----- bookkeeping fed by the engine / executor -----
    def _roll_day(self, now: datetime) -> None:
        d = now.date().isoformat()
        if self.state.day != d:
            self.state.day = d
            self.state.bought_today = 0.0
            self.state.orders_today = 0
            self.state.realized_pnl_today = 0.0

    def note_quote(self, symbol: str, at: datetime) -> None:
        self.state.last_quote_at[symbol] = at

    def note_fill(self, symbol: str, side: str, notional: float, realized_pnl: float = 0.0) -> None:
        now = self.clock.now()
        self._roll_day(now)
        ex = self.state.exposure.get(symbol, 0.0)
        self.state.exposure[symbol] = ex + notional if side == "BUY" else max(0.0, ex - notional)
        if side == "BUY":
            self.state.bought_today += notional
        self.state.realized_pnl_today += realized_pnl
        self.state.realized_pnl_total += realized_pnl
        self.check_pnl()

    # ----- checks -----
    def trip(self, name: str, threshold, observed, action: str = "halt+cancel_open_orders") -> None:
        if self.state.halted:
            return
        now = self.clock.now()
        self.state.halted, self.state.halt_reason, self.state.halted_at = True, name, now
        rec = {"name": name, "threshold": threshold, "observed": observed, "action_taken": action, "at": now.isoformat()}
        self.trips.append(rec)
        if self.on_trip:
            self.on_trip(name, rec)

    def check_pnl(self) -> None:
        if self.state.realized_pnl_today <= self.limits.daily_loss_limit:
            self.trip("daily_loss_limit", self.limits.daily_loss_limit, self.state.realized_pnl_today)
        if self.state.realized_pnl_total <= self.limits.cumulative_loss_stop:
            self.trip("cumulative_loss_stop", self.limits.cumulative_loss_stop, self.state.realized_pnl_total)

    def check_system(self) -> None:
        if not self.log_ok():
            self.trip("no_log_no_trade", "log write ok", False)
        fd = self.free_disk_gb()
        if fd < self.limits.min_free_disk_gb:
            self.trip("min_free_disk", self.limits.min_free_disk_gb, fd)

    def check_feed(self, symbol: str) -> None:
        now = self.clock.now()
        last = self.state.last_quote_at.get(symbol)
        if last is None or (now - last).total_seconds() > self.limits.max_quote_age_s:
            self.trip("stale_feed", self.limits.max_quote_age_s, None if last is None else (now - last).total_seconds(),
                      action="pause_new_orders+flatten_per_policy")

    def allow_order(self, symbol: str, price: float, now: Optional[datetime] = None, qty: float = 1.0, side: str = "BUY") -> bool:
        """Called before EVERY order. Returns False (and trips) if any limit would be breached."""
        now = now or self.clock.now()
        self._roll_day(now)
        if self.state.halted:
            return False
        self.check_system()
        if self.state.halted:
            return False
        notional = float(price) * float(qty)
        L, S = self.limits, self.state
        if side == "BUY":
            gross = sum(S.exposure.values()) + notional
            if gross > L.max_gross_exposure:
                self.trip("max_gross_exposure", L.max_gross_exposure, gross)
                return False
            if S.exposure.get(symbol, 0.0) + notional > L.max_symbol_exposure:
                self.trip("max_symbol_exposure", L.max_symbol_exposure, S.exposure.get(symbol, 0.0) + notional)
                return False
            if S.bought_today + notional > L.max_bought_per_day:
                self.trip("max_bought_per_day", L.max_bought_per_day, S.bought_today + notional)
                return False
        window = now - timedelta(seconds=60)
        recent = [o for o in S.orders if o[0] > window]
        if len(recent) + 1 > L.max_orders_per_min:
            self.trip("max_orders_per_min", L.max_orders_per_min, len(recent) + 1)
            return False
        if sum(1 for o in recent if o[1] == symbol) + 1 > L.max_orders_per_symbol_per_min:
            self.trip("max_orders_per_symbol_per_min", L.max_orders_per_symbol_per_min, sum(1 for o in recent if o[1] == symbol) + 1)
            return False
        if S.orders_today + 1 > L.max_orders_per_day:
            self.trip("max_orders_per_day", L.max_orders_per_day, S.orders_today + 1)
            return False
        S.orders.append((now, symbol, notional))
        S.orders = [o for o in S.orders if o[0] > window]
        S.orders_today += 1
        return True

    def reset(self, who: str) -> dict:
        """Manual restart (operator event). Clears the halt, keeps P&L counters."""
        was = self.state.halt_reason
        self.state.halted, self.state.halt_reason, self.state.halted_at = False, "", None
        return {"reset_by": who, "cleared": was}
