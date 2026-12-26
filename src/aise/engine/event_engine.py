"""Event-clock engine: one bar at a time, same rule / cost / accounting contract as the vectorized engine.

Used for replay of selected trades (M5), the parity test (R15.7) and live paper trading (M5b).
It reads time only from the injected Clock (R15.6). Every decision point, including HOLD,
is written to the event log with its feature values and reason code (R16.2, R16.3), and a
prediction record is committed before any outcome exists (R8.5).

Order inside one bar t for a symbol: (1) the fill at t's OPEN of the decision made at the close
of bar t-1-delay, with that bar's mark-to-market; (2) the decision at t's CLOSE, logged with
available_at = the bar's finalization time.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Iterator, Optional

import numpy as np
import pandas as pd

from ..clock import Clock, SimClock
from ..costs.schedule import CostSchedule
from ..eventlog import EventLog
from .rules import Rule
from .vectorized import ENTRY_CUTOFF_BEFORE_CLOSE, FORCED_EXIT_BEFORE_CLOSE, default_session_close

ET = "America/New_York"


@dataclass
class SlotState:
    symbol: str
    position: int = 0
    queue: list = field(default_factory=list)   # (decide_index, desired) waiting for their fill bar
    entry_px: float = float("nan")
    entry_time: Optional[pd.Timestamp] = None
    entry_cost_bp: float = 0.0
    entry_decision_id: Optional[str] = None
    last_close: float = float("nan")
    bars_seen: int = 0
    day_idx: int = -1
    last_decision_id: Optional[str] = None
    last_reason: str = ""
    prev_sig: int = 0          # the signal logged at the previous bar (also tracked through warm-up): live entries need a 0 -> 1 flip
    hist: dict = field(default_factory=lambda: {"o": [], "h": [], "l": [], "c": [], "t": [], "v": []})


class ReplayFeed:
    """Serves historical bars grouped by (available_at, bar time), in order of availability."""

    def __init__(self, panel: dict[str, pd.DataFrame]):
        rows = []
        self.session_close: dict = {}
        for s, df in panel.items():
            has_close = "session_close" in df.columns
            has_v = "v" in df.columns
            for r in df.itertuples(index=False):
                t = pd.Timestamp(r.t)
                rows.append((pd.Timestamp(r.available_at), t, s, float(r.o), float(r.h), float(r.l), float(r.c), float(r.v) if has_v else None))
                if has_close:
                    self.session_close[t.tz_convert(ET).normalize()] = pd.Timestamp(r.session_close)
        rows.sort(key=lambda x: (x[0], x[1], x[2]))
        self.rows = rows

    def close_of(self, t: pd.Timestamp) -> pd.Timestamp:
        day = t.tz_convert(ET).normalize()
        return self.session_close.get(day, default_session_close(pd.DatetimeIndex([t]))[0])

    def next_bars(self) -> Iterator[tuple[pd.Timestamp, pd.Timestamp, dict[str, tuple]]]:
        i, n = 0, len(self.rows)
        while i < n:
            avail, t = self.rows[i][0], self.rows[i][1]
            group = {}
            while i < n and self.rows[i][0] == avail and self.rows[i][1] == t:
                _, _, s, o, h, l, c, v = self.rows[i]
                group[s] = (o, h, l, c) if v is None else (o, h, l, c, v)
                i += 1
            yield avail, t, group


class EventEngine:
    def __init__(self, rule: Rule, *, track: str, schedule: CostSchedule, clock: Clock, log: Optional[EventLog] = None,
                 cost_multiplier: float = 1.0, delay: int = 0, universe: Optional[Callable[[str, pd.Timestamp], bool]] = None,
                 on_decision: Optional[Callable[[dict], None]] = None, breakers=None, executor=None,
                 session_close_of: Optional[Callable[[pd.Timestamp], pd.Timestamp]] = None, live: bool = False):
        self.live = live              # live: act right after each finalized bar (orders now), not one bar later
        self.orders_enabled = True    # live: set False for late (stale) bars: decide and log, send nothing (R15.3)
        self.rule, self.track, self.schedule, self.clock, self.log = rule, track, schedule, clock, log
        self.cm, self.delay, self.universe, self.on_decision = cost_multiplier, delay, universe, on_decision
        self.session_close_of = session_close_of or (lambda t: default_session_close(pd.DatetimeIndex([t]))[0])
        self.breakers = breakers      # live: checked before every order (R17.4)
        self.context_fn: Optional[Callable[[str, pd.Timestamp], dict]] = None   # optional: extra facts stored with each decision (e.g. market mood); never changes what is traded
        self.executor = executor      # live: places paper orders; None = modeled fills
        self.slots: dict[str, SlotState] = {}
        self.bar_returns: list[dict] = []
        self.trades: list[dict] = []
        self.decisions = 0

    def _slot(self, s: str) -> SlotState:
        if s not in self.slots:
            self.slots[s] = SlotState(s)
        return self.slots[s]

    def _session(self, t: pd.Timestamp) -> tuple[int, bool, bool]:
        et = t.tz_convert(ET)
        if self.track == "daily":
            return et.normalize().toordinal(), True, False
        close = self.session_close_of(t)
        return et.normalize().toordinal(), bool(t < close - ENTRY_CUTOFF_BEFORE_CLOSE), bool(t >= close - FORCED_EXIT_BEFORE_CLOSE)

    def _log(self, rtype: str, payload: dict, t: pd.Timestamp, avail: pd.Timestamp) -> Optional[str]:
        if self.log is None:
            return None
        return self.log.write(rtype, payload, event_time=t.to_pydatetime(), available_at=avail.to_pydatetime())["record_id"]

    # ------------------------------------------------------------------
    def process_bar(self, avail: pd.Timestamp, t: pd.Timestamp, bars: dict[str, tuple]) -> None:
        if self.clock.now() < avail.to_pydatetime():
            raise RuntimeError(f"bar {t} offered before its available_at {avail} (clock {self.clock.now()})")
        day, entry_ok, forced_exit = self._session(t)
        for s, bar in bars.items():
            o, h, l, c = bar[:4]
            v = bar[4] if len(bar) > 4 else None     # bar volume: only rules with needs_vt read it
            st = self._slot(s)
            new_day = day != st.day_idx
            if new_day and self.track != "daily" and not self.live:
                st.queue = []          # a signal never carries overnight (same-day rule)
                st.position = 0
            st.day_idx = day
            if not self.live:
                self._execute_open(st, s, t, avail, o, c, entry_ok, forced_exit, new_day)
            self._decide_close(st, s, t, avail, o, h, l, c, v)
            st.bars_seen += 1

    def _execute_open(self, st: SlotState, s: str, t, avail, o: float, c: float, entry_ok: bool, forced_exit: bool, new_day: bool) -> None:
        j = st.bars_seen
        fill_idx = j - 1 - self.delay
        desired = st.position
        due = [d for (i, d) in st.queue if i == fill_idx]
        if due:
            desired = due[-1]
        st.queue = [(i, d) for (i, d) in st.queue if i > fill_idx]
        if self.track != "daily" and (forced_exit or new_day):
            desired = 0
        prev = st.position
        if desired == 1 and prev == 0 and self.track != "daily" and not entry_ok:
            desired = 0
        cost_bp = float(self.schedule.per_bar_bp(np.array([o]), pd.DatetimeIndex([t]), self.track)[0]) * self.cm
        gross, cost = 0.0, 0.0
        if desired == 1 and prev == 0:
            if self.breakers is not None and not self.breakers.allow_order(s, o, self.clock.now()):
                desired = 0
            else:
                fill_px = o
                if self.executor is not None:
                    fill_px = self.executor.buy(s, o, t) or o
                gross = c / fill_px - 1.0
                cost = cost_bp / 1e4
                st.entry_px, st.entry_time, st.entry_cost_bp, st.entry_decision_id = fill_px, t, cost_bp, st.last_decision_id
                self._log("execution", {"decision_id": st.last_decision_id, "side": "BUY", "qty": 1, "order_type": "modeled_next_open",
                                        "status": "filled", "tag": "EVAL", "symbol": s, "fill_price": fill_px, "fill_time": str(t),
                                        "modeled_cost_bp": cost_bp}, t, avail)
        elif desired == 1 and prev == 1:
            gross = c / st.last_close - 1.0
        elif desired == 0 and prev == 1:
            fill_px = o
            if self.executor is not None:
                fill_px = self.executor.sell(s, o, t) or o
            gross = fill_px / st.last_close - 1.0
            cost = cost_bp / 1e4
            self.trades.append({"symbol": s, "entry_time": st.entry_time, "exit_time": t, "entry_px": st.entry_px, "exit_px": fill_px,
                                "gross_bp": (fill_px / st.entry_px - 1) * 1e4, "cost_bp": st.entry_cost_bp + cost_bp,
                                "entry_decision_id": st.entry_decision_id, "exit_decision_id": st.last_decision_id})
            self._log("execution", {"decision_id": st.last_decision_id, "side": "SELL", "qty": 1, "order_type": "modeled_next_open",
                                    "status": "filled", "tag": "EVAL", "symbol": s, "fill_price": fill_px, "fill_time": str(t),
                                    "modeled_cost_bp": cost_bp}, t, avail)
        st.position = desired
        self.bar_returns.append({"symbol": s, "t": t, "date": t.tz_convert(ET).normalize().tz_localize(None), "gross": gross, "net": gross - cost,
                                 "position": desired})

    def _extra_context(self, s: str, t: pd.Timestamp) -> dict:
        try:
            return self.context_fn(s, t)
        except Exception as e:  # noqa: BLE001   # a descriptive extra must never be able to stop a decision
            return {"error": str(e)[:100]}

    def _decide_close(self, st: SlotState, s: str, t, avail, o, h, l, c, vol=None) -> None:
        for k, x in zip("ohlctv", (o, h, l, c, t, vol)):
            st.hist[k].append(x)
        st.last_close = c
        keep = self.rule.max_history   # ML rules see only their last N bars, like the live loop
        sl = slice(-keep, None) if keep else slice(None)
        O, H, L, C = (np.array(st.hist[k][sl]) for k in "ohlc")
        if self.rule.needs_vt:
            V = np.array([x for x in st.hist["v"][sl]], dtype=float) if st.hist["v"][-1] is not None else None
            T = pd.DatetimeIndex(st.hist["t"][sl])
        else:
            V = T = None
        sig = int(self.rule.signal(O, H, L, C, V, T)[-1])
        in_uni = True if self.universe is None else bool(self.universe(s, t))
        action, reason = "HOLD", "NO_SIGNAL"
        if not in_uni:
            sig, reason = 0, "WATCHLIST"
        elif sig == 1 and st.position == 0:
            action, reason = "BUY", "SIGNAL"
        elif sig == 0 and st.position == 1:
            action, reason = "SELL", "EXIT_RULE"
        elif sig == 1 and st.position == 1:
            reason = "SIGNAL"
        if self.live:
            # Issue A (FABLE_REVIEW_2026-11-07 §1): a live entry happens only on the bar where the signal turns 0 -> 1. A rule that was
            # already long during warm-up, or whose entry order did not fill or was blocked, gives no entry until the next fresh flip.
            # This keeps the live book comparable to the research convention (decide at the trigger bar, fill at the next open).
            # Exits are not gated: a failed exit is retried every bar. Replay mode (live=False) is untouched.
            if action == "BUY" and st.prev_sig == 1:
                action, reason = "HOLD", "MID_HOLD_NO_ENTRY"
            # the order goes out now, so the session rules look at the NEXT bar's open (same cutoffs as the simulation)
            close = self.session_close_of(t)
            next_open = t + pd.Timedelta(minutes=5)
            entry_ok = bool(next_open < close - ENTRY_CUTOFF_BEFORE_CLOSE)
            forced = bool(next_open >= close - FORCED_EXIT_BEFORE_CLOSE)
            if forced:
                sig = 0
                if st.position == 1:
                    action, reason = "SELL", "SESSION_CLOSE"
                elif action == "BUY":
                    action, reason = "HOLD", "SESSION_CLOSE"
            elif action == "BUY" and not entry_ok:
                action, reason = "HOLD", "SESSION_CLOSE"
        else:
            st.queue.append((st.bars_seen, sig))
        cost_bp = float(self.schedule.per_bar_bp(np.array([c]), pd.DatetimeIndex([t]), self.track)[0]) * self.cm
        dec_id = self._log("decision", {"symbol": s, "bar_time": str(t), "signal": sig, "action": action, "reason_code": reason,
                                        "features": self.rule.features(O, H, L, C, V, T), "track": self.track, "rule_id": self.rule.rule_id,
                                        "position_before": st.position,
                                        "context": {"time_of_day": t.tz_convert(ET).strftime("%H:%M"), "price": float(c), "track": self.track,
                                                    # the bar this decision was made on, for the cockpit's candles (description only; close is "price")
                                                    "bar": {"o": float(o), "h": float(h), "l": float(l), "v": None if vol is None else float(vol)},
                                                    **({"regime": self._extra_context(s, t)} if self.context_fn is not None else {})},
                                        "module_versions": {"rule": self.rule.rule_id, "params": self.rule.params}}, t, avail)
        st.last_decision_id = dec_id
        st.last_reason = reason
        st.prev_sig = sig        # the logged signal (after the session rules), so the auditor can re-derive the same 0 -> 1 test from the log
        if dec_id is not None:
            self._log("prediction", {"decision_id": dec_id, "expected_move_bp": None, "horizon_bars": 1 + self.delay,
                                     "horizon_end": "fill at next open (+delay); outcome logged at exit",
                                     "planned_entry": "next open" if action == "BUY" else None, "planned_exit": "next open" if action == "SELL" else None,
                                     "cost_band_bp": [cost_bp, 2 * cost_bp], "symbol": s}, t, avail)
        if self.live:
            self._live_execute(st, s, t, avail, c, action, cost_bp)
        self.decisions += 1
        if self.on_decision is not None:
            self.on_decision({"symbol": s, "t": t, "signal": sig, "action": action, "reason": reason, "decision_id": dec_id, "close": c})

    def _live_execute(self, st: SlotState, s: str, t, avail, c: float, action: str, cost_bp: float) -> None:
        """Place the order for this decision right now (live/paper). Breakers are checked before every order (R17.4).
        An order that does not fill leaves the position unchanged; a failed exit is logged and retried at the next bar."""
        if self.executor is None or action not in ("BUY", "SELL"):
            return
        if not self.orders_enabled:
            self._log("health", {"stage": "deadline_miss_no_order", "symbol": s, "action": action, "reason_code": "DEADLINE_MISS",
                                 "message": "bar arrived too late to act on; no order sent"}, t, avail)
            return
        now = self.clock.now()
        fill_t = t + pd.Timedelta(minutes=5)
        side = "BUY" if action == "BUY" else "SELL"
        qty = float(getattr(self.executor, "qty", 1.0))
        if hasattr(self.executor, "set_context"):
            self.executor.set_context(decision_id=st.last_decision_id, bar_time=str(t), rule_id=self.rule.rule_id,
                                      reason="SESSION_CLOSE" if (side == "SELL" and st.last_reason == "SESSION_CLOSE") else ("SIGNAL" if side == "BUY" else "EXIT_RULE"))
        if self.breakers is not None and not self.breakers.allow_order(s, c, now, qty=qty, side=side):
            self._log("health", {"stage": "order_blocked_by_breaker", "symbol": s, "side": side, "message": "no order sent"}, t, avail)
            return
        fill_px = self.executor.buy(s, c, t) if side == "BUY" else self.executor.sell(s, c, t)
        if not fill_px:
            self._log("health", {"stage": "order_not_filled", "symbol": s, "side": side, "message": "position unchanged" + ("; exit will be retried" if side == "SELL" else "")}, t, avail)
            return
        if side == "BUY":
            st.position = 1
            st.entry_px, st.entry_time, st.entry_cost_bp, st.entry_decision_id = fill_px, fill_t, cost_bp, st.last_decision_id
        else:
            st.position = 0
            self.trades.append({"symbol": s, "entry_time": st.entry_time, "exit_time": fill_t, "entry_px": st.entry_px, "exit_px": fill_px,
                                "gross_bp": (fill_px / st.entry_px - 1) * 1e4, "cost_bp": st.entry_cost_bp + cost_bp,
                                "entry_decision_id": st.entry_decision_id, "exit_decision_id": st.last_decision_id})

    # ------------------------------------------------------------------
    def run_replay(self, feed: ReplayFeed) -> None:
        if feed.session_close:
            self.session_close_of = feed.close_of
        for avail, t, group in feed.next_bars():
            if isinstance(self.clock, SimClock):
                self.clock.advance_to(avail.to_pydatetime())
            self.process_bar(avail, t, group)

    def _daily(self, col: str, n_slots: int) -> pd.Series:
        df = pd.DataFrame(self.bar_returns)
        if df.empty:
            return pd.Series(dtype=float)
        if self.track == "daily":
            per = df.pivot_table(index="date", columns="symbol", values=col, aggfunc="sum").fillna(0.0)
        else:
            per = df.groupby(["date", "symbol"])[col].apply(lambda x: np.prod(1 + x.values) - 1).unstack().fillna(0.0)
        return per.sum(axis=1) / n_slots

    def daily_net(self, n_slots: int) -> pd.Series:
        return self._daily("net", n_slots)

    def daily_gross(self, n_slots: int) -> pd.Series:
        return self._daily("gross", n_slots)
