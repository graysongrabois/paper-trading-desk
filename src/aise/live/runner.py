"""Live paper runner for the sandbox track (R17.8, R17.10, R17.12).

Polls IEX 5-minute bars for the watchlist, feeds the SAME event engine used in replay (live mode: orders go out
right after each finalized bar), places marketable-limit paper orders through the breakers and the order integrity
guard, and obeys the operator console. It starts STOPPED and trades only after the operator's START (R17.11).
Everything is tagged SANDBOX; no edge claim is made.

Safety design:
  * paper-only guard at every start (R17.1); hard breakers before every order (R17.4)
  * order integrity guard: pre-trade checks, post-trade checks and a three-way reconcile (engine / book / broker);
    every check is a log record; a critical failure halts, cancels and flattens (live/guard.py)
  * EVERY halt flattens: an intraday sandbox must never be left holding positions with no engine watching them
  * starts only from a flat account; crash recovery = flatten, then START again
  * history warm-up (no orders during warm-up); late bars (older than DEADLINE_S) are decided and logged but never traded
  * unfilled orders are cancelled; partial fills have their remainder cancelled; exits fall back to market
  * end-of-day flatten a few minutes before the close goes through the books, then a broker-side backstop
  * --dry-run: decisions, guard checks, breaker accounting and logs, but NO orders are sent

Run:  ./scripts/start_sandbox.sh [--dry-run] [--rule ma_5_20]
"""
from __future__ import annotations

import argparse
import os
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Optional

import pandas as pd

from ..alpaca import Alpaca
from ..clock import WallClock
from ..costs.schedule import CostSchedule
from ..datafeed import feed as data_feed
from ..engine.breakers import BreakerLimits, Breakers
from ..engine.event_engine import EventEngine
from ..engine.rules import by_id
from ..eventlog import EventLog
from ..paths import LOGS, RAW, free_disk_gb
from ..registry import Registry
from ..secrets import assert_paper
from .broker import PaperBroker
from .console import Console, read_state, write_heartbeat
from .owner import OwnerGate, owner_state, run_buy_now, run_sell_now
from .guard import GuardLimits, Intent, OrderGuard

ET = "America/New_York"
FINALIZE_LAG_S = 30                     # research convention (bars.FINALIZE_LAG_5MIN): used for warm-up and as the function default
LIVE_FINALIZE_LAG_S = 5.0               # live loop: seconds after a bar closes before it is used (--finalize-lag); see next_sleep()
FAST_POLL_S = 1.5                       # poll spacing while a just-closed bar is still missing for a watched stock
CATCH_WINDOW_S = 20.0                   # how long after a bar becomes usable the fast polling lasts
DEADLINE_S = 150.0                     # a bar older than this when we get to it is decided and logged, never traded (R15.3)
EOD_FLATTEN_BEFORE_CLOSE = timedelta(minutes=3)
SANDBOX_LIMITS = dict(max_quote_age_s=90.0)   # IEX quotes on quiet names can be >30 s old; 90 s avoids noisy halts (declared, logged)


RETRYABLE = frozenset({"quote_present", "spread_under_cap", "quote_fresh"})   # a bad quote, not a bad order
RETRY_TRIES = 3            # extra looks at the quote after the first one fails on quote quality only
RETRY_WAIT_S = 3.0
PATIENT_WAIT_S = 20.0      # how long a patient entry order rests near the middle price before we give up on it
TERMINAL = ("filled", "canceled", "cancelled", "expired", "rejected", "done_for_day")


class _ExecutorBase:
    """Shared: per-order context from the engine, our own book of what is held, and the guard hooks."""

    def __init__(self, breakers: Breakers, log: EventLog, qty: float = 1.0):
        self.br, self.log, self.qty = breakers, log, qty
        self.retry_tries, self.retry_wait_s = RETRY_TRIES, RETRY_WAIT_S
        self.entry_mode, self.patient_wait_s = "cross", PATIENT_WAIT_S     # "cross" = pay the spread at once; "patient" = try the middle first
        self.entry_px: dict[str, float] = {}
        self.held_qty: dict[str, float] = {}
        self.guard: Optional[OrderGuard] = None
        self._ctx: dict = {}
        self.carry_stops: dict[str, dict] = {}     # overnight carry (live/carry.py): symbol -> {"id", "price"} of its protective stop at the broker
        self.last_stop_fill: dict[str, float] = {}

    def adopt_carried(self, slots: dict) -> None:
        """The next morning: the book learns the carried positions the broker and the ledger agree on (live/carry.adopt)."""
        for s, v in slots.items():
            self.held_qty[s] = float(v.get("qty") or self.qty)
            self.entry_px[s] = float(v.get("entry_px") or 0.0)
            if v.get("stop_id"):
                self.carry_stops[s] = {"id": v["stop_id"], "price": v.get("stop_price")}
            self.br.state.exposure[s] = self.entry_px[s] * self.held_qty[s]

    def _book_stop_fill(self, symbol: str, px: float, order_id) -> None:
        qty = self.held_qty.get(symbol, self.qty)
        pnl = (px - self.entry_px.pop(symbol, px)) * qty
        self.held_qty.pop(symbol, None)
        self.carry_stops.pop(symbol, None)
        self.last_stop_fill[symbol] = px
        self.br.note_fill(symbol, "SELL", px * qty, realized_pnl=pnl)
        self.log.write("health", {"stage": "carry_stop_filled", "symbol": symbol, "fill_price": px, "order_id": order_id, "qty": qty,
                                  "message": f"{symbol}: the overnight protective stop filled at {px}"})

    def set_context(self, **ctx) -> None:
        self._ctx = ctx

    def _intent(self, side: str, symbol: str, ref_px: float, qty: float) -> Intent:
        ctx, self._ctx = self._ctx, {}
        return Intent(symbol=symbol, side=side, qty=qty, ref_price=float(ref_px), decision_id=ctx.get("decision_id"),
                      bar_time=ctx.get("bar_time") or self.br.clock.now().isoformat(), rule_id=ctx.get("rule_id", ""),
                      reason=ctx.get("reason", "SIGNAL" if side == "BUY" else "EXIT_RULE"))

    def _health(self, stage: str, symbol: str, message: str) -> None:
        self.log.write("health", {"stage": stage, "symbol": symbol, "message": message[:300]})

    def book(self) -> dict:
        return dict(self.held_qty)

    def _checked_quote(self, intent: Intent):
        """Quote + every pre-trade check. When the ONLY failures are quote-quality checks (no quote, spread too wide, quote too old),
        look at a fresh quote a few seconds later instead of giving up until the next bar. Any other failure stops at once.
        -> (ok, bid, ask). Every look is its own `check` record (attempt 0, 1, ...)."""
        bid = ask = None
        for k in range(self.retry_tries + 1):
            bid, ask, qt = self._quote(intent.symbol)
            if self.guard is None:
                return True, bid, ask
            if self.guard.pre_trade(intent, bid, ask, qt, attempt=k):
                if k:
                    self._health("quote_retry_passed", intent.symbol, f"{intent.side} went ahead on look {k + 1}: the quote recovered")
                return True, bid, ask
            failed = set(self.guard.last_failed)
            if k == self.retry_tries or not failed or not failed <= RETRYABLE or self.br.state.halted:
                if k:
                    self._health("quote_retry_gave_up", intent.symbol, f"{intent.side} skipped after {k + 1} looks: {sorted(failed)}")
                return False, bid, ask
            time.sleep(self.retry_wait_s)
        return False, bid, ask


class LiveExecutor(_ExecutorBase):
    """Places paper orders. Returns the realized fill price, or None if nothing filled (position unchanged)."""

    def __init__(self, broker: PaperBroker, breakers: Breakers, log: EventLog, qty: float = 1.0):
        super().__init__(breakers, log, qty)
        self.b = broker

    def place_carry_stop(self, symbol: str, stop_px: float) -> dict:
        r = self.b.protective_stop(symbol, self.held_qty.get(symbol, self.qty), stop_px)
        if r.get("ok"):
            self.carry_stops[symbol] = {"id": r["id"], "price": stop_px}
        self.log.write("health", {"stage": "carry_stop_placed" if r.get("ok") else "carry_stop_failed", "symbol": symbol, **{k: v for k, v in r.items() if k != "order"}})
        return r

    def stop_status(self, order_id: str) -> Optional[dict]:
        try:
            return self.b.a.get_order(order_id)
        except Exception as e:  # noqa: BLE001   (cannot read it: try again next cycle; the reconcile would catch a real mismatch)
            self._health("stop_status_failed", "", str(e))
            return None

    def release_carry_stop(self, symbol: str) -> str:
        """Before any sale of a carried name: cancel its stop and confirm. -> "none" | "released" | "filled" (the stop sold it) | "stuck"."""
        st = self.carry_stops.get(symbol)
        if not st:
            return "none"
        r = self.b.cancel_stop(st["id"])
        if r.get("filled"):
            self._book_stop_fill(symbol, float(r.get("fill_price") or st.get("price") or 0.0), st["id"])
            return "filled"
        if r.get("gone"):
            self.carry_stops.pop(symbol, None)
            self.log.write("health", {"stage": "carry_stop_released", "symbol": symbol, "order_id": st["id"], "status": r.get("status")})
            return "released"
        self.log.write("health", {"stage": "carry_stop_stuck", "symbol": symbol, "order_id": st["id"], "status": r.get("status"),
                                  "message": "the stop could not be cancelled; the sale waits for the next bar"})
        return "stuck"

    def flatten_except(self, keep: set, why: str) -> dict:
        """The close on a day with carries: cancel every open order except the carried names' stops, close every other position."""
        keep_ids = {v["id"] for s, v in self.carry_stops.items() if s in keep}
        n = 0
        for o in self.b.open_orders():
            if o.get("id") not in keep_ids:
                try:
                    self.b.a.cancel_order(o["id"])
                    n += 1
                except Exception as e:  # noqa: BLE001
                    self._health("cancel_failed", o.get("symbol", ""), str(e))
        closed = self.b.close_except(set(keep))
        lost = sorted(s for s in self.held_qty if s not in keep)
        for s in lost:
            self.held_qty.pop(s, None)
            self.entry_px.pop(s, None)
            self.br.state.exposure.pop(s, None)
        for s in [x for x in self.carry_stops if x not in keep]:
            self.carry_stops.pop(s, None)
        out = {"why": why, "cancelled_open_orders": n, "flattened": len(closed), "book_cleared": lost, "kept": sorted(keep)}
        self.log.write("health", {"stage": "flatten_except", **out})
        return out

    def _quote(self, symbol: str):
        try:
            return self.b.quote_full(symbol)
        except Exception as e:  # noqa: BLE001
            self._health("quote_failed", symbol, str(e))
            return None, None, None

    def _settle(self, f) -> Optional[float]:
        """Cancel an unfilled order, then re-read it: it may have filled in the meantime."""
        try:
            self.b.a.cancel_order(f.order_id)
        except Exception:  # noqa: BLE001  (already filled or already gone)
            pass
        time.sleep(0.5)
        try:
            o = self.b.a.get_order(f.order_id)
        except Exception:  # noqa: BLE001
            return None
        if o.get("filled_avg_price") and float(o.get("filled_qty") or 0) > 0:
            f.fill_price = float(o["filled_avg_price"])
            f.qty = float(o["filled_qty"])
            f.status = o.get("status", f.status)
            return f.fill_price
        return None

    def _cancel_remainder(self, f) -> None:
        if f.status == "partially_filled":
            try:
                self.b.a.cancel_order(f.order_id)
            except Exception:  # noqa: BLE001
                pass
            self._health("partial_fill_remainder_cancelled", f.symbol, f"filled {f.qty}")

    def _resolve(self, f) -> str:
        """Cancel an order and find out what really happened to it. -> "filled" (f updated with what filled), "gone" (confirmed
        closed with nothing filled) or "unknown" (the broker did not confirm: treat as possibly still open)."""
        try:
            self.b.a.cancel_order(f.order_id)
        except Exception:  # noqa: BLE001  (already filled or already gone)
            pass
        for _ in range(4):
            time.sleep(0.5)
            try:
                o = self.b.a.get_order(f.order_id)
            except Exception:  # noqa: BLE001
                continue
            if o.get("status") in TERMINAL:
                if o.get("filled_avg_price") and float(o.get("filled_qty") or 0) > 0:
                    f.fill_price, f.qty, f.status = float(o["filled_avg_price"]), float(o["filled_qty"]), o.get("status", f.status)
                    return "filled"
                f.status = o.get("status", f.status)
                return "gone"
        return "unknown"

    def _patient_buy(self, symbol: str, modeled_px: float, intent: Intent):
        """Try to buy near the middle of the bid and ask and wait a little, instead of paying the whole spread at once.
        -> (fill or None, may_cross). may_cross is True only when the patient order is CONFIRMED closed with nothing filled;
        otherwise nothing else may be sent for this stock on this bar (two live buy orders must never exist)."""
        try:
            f = self.b.patient_limit(symbol, "buy", self.qty, wait_s=self.patient_wait_s)
        except Exception as e:  # noqa: BLE001  (the order may or may not exist: do not send another; the reconcile will see anything left)
            self._health("patient_buy_failed", symbol, str(e))
            return None, False
        if f.fill_price and float(f.qty or 0) >= self.qty and f.status == "filled":
            return f, False
        outcome = self._resolve(f)
        if outcome == "filled":
            return f, False
        self._log(f, "BUY", modeled_px, intent, status="cancelled_unfilled", order_type="patient_limit")
        if outcome == "unknown":
            self._health("patient_cancel_unconfirmed", symbol, "the patient order could not be confirmed cancelled; nothing else sent on this bar")
            return None, False
        return None, True

    def _ok_to_cross(self, intent: Intent) -> bool:
        """After a patient order came back empty: is paying the spread still acceptable? Fresh quote, same price limits as the guard."""
        bid, ask, _ = self._quote(intent.symbol)
        L = self.guard.limits if self.guard is not None else None
        ok, why = True, {}
        if not (bid and ask and ask > bid > 0):
            ok, why = False, {"quote": "missing"}
        elif L is not None:
            mid = (bid + ask) / 2
            hs, dev = (ask - bid) / 2 / mid * 1e4, abs(mid / intent.ref_price - 1) * 1e4
            why = {"half_spread_bp": hs, "dev_bp": dev}
            ok = hs <= L.max_half_spread_bp and dev <= L.max_price_dev_bp
        if ok and self.guard is not None and self.guard.console_status() != "RUNNING":
            ok, why = False, {**why, "console": self.guard.console_status()}
        if ok and self.br.state.halted:
            ok, why = False, {**why, "halted": True}
        self.log.write("health", {"stage": "patient_cross_check", "symbol": intent.symbol, "ok": ok, **why,
                                  "message": "patient order did not fill; " + ("paying the spread now" if ok else "not chasing: entry skipped")})
        return ok

    def buy(self, symbol: str, modeled_px: float, t) -> Optional[float]:
        intent = self._intent("BUY", symbol, modeled_px, self.qty)
        ok, bid, ask = self._checked_quote(intent)
        if not ok:
            return None
        f, how = None, "marketable_limit"
        if self.entry_mode == "patient":
            f, may_cross = self._patient_buy(symbol, modeled_px, intent)
            how = "patient_limit"
            if f is None and not (may_cross and self._ok_to_cross(intent)):
                return None
        if f is None:
            how = "marketable_limit"
            try:
                f = self.b.marketable_limit(symbol, "buy", self.qty)
            except Exception as e:  # noqa: BLE001
                self._health("buy_failed", symbol, str(e))
                return None
            if not f.fill_price and self._settle(f) is None:
                self._log(f, "BUY", modeled_px, intent, status="cancelled_unfilled")
                return None
        self._cancel_remainder(f)
        self._log(f, "BUY", modeled_px, intent, order_type=how)
        self.held_qty[symbol] = f.qty
        self.entry_px[symbol] = f.fill_price
        self.br.note_fill(symbol, "BUY", f.fill_price * f.qty)
        if self.guard is not None:
            self.guard.post_trade(intent, f)
        return f.fill_price

    def sell(self, symbol: str, modeled_px: float, t) -> Optional[float]:
        if symbol in self.carry_stops:                       # a carried name: its resting stop goes first (the guard refuses a second order)
            rel = self.release_carry_stop(symbol)
            if rel == "filled":
                self._ctx = {}
                return self.last_stop_fill.get(symbol)
            if rel == "stuck":
                self._ctx = {}
                return None
        qty = self.held_qty.get(symbol, self.qty)
        intent = self._intent("SELL", symbol, modeled_px, qty)
        ok, bid, ask = self._checked_quote(intent)
        if not ok:
            return None
        f = None
        try:
            f = self.b.marketable_limit(symbol, "sell", qty)
            if not f.fill_price and self._settle(f) is None:
                self._log(f, "SELL", modeled_px, intent, status="cancelled_unfilled")
                f = None
            elif f.status == "partially_filled" or float(f.qty) < qty:
                self._cancel_remainder(f)
                self._log(f, "SELL", modeled_px, intent, status="partial_then_market")
                f = None  # finish the exit at market below
        except Exception as e:  # noqa: BLE001
            self._health("sell_limit_failed", symbol, str(e))
            f = None
        if f is None:  # exits prioritize certainty: close whatever is left at market
            try:
                f = self.b.market_exit(symbol)
            except Exception as e:  # noqa: BLE001
                self._health("sell_failed", symbol, str(e))
                return None
            if not f.fill_price:
                self._health("sell_failed", symbol, "market exit returned no fill")
                return None
        self._log(f, "SELL", modeled_px, intent)
        pnl = (f.fill_price - self.entry_px.pop(symbol, f.fill_price)) * qty
        self.held_qty.pop(symbol, None)
        self.br.note_fill(symbol, "SELL", f.fill_price * qty, realized_pnl=pnl)
        if self.guard is not None:
            f.qty = min(float(f.qty or qty), qty)
            self.guard.post_trade(intent, f)
        return f.fill_price

    def _log(self, f, side, modeled_px, intent: Intent, status=None, order_type=None):
        self.log.write("execution", {"decision_id": intent.decision_id, "side": side, "qty": f.qty, "intended_qty": intent.qty,
                                     "order_type": order_type or ("marketable_limit" if f.limit_price else "market"), "status": status or f.status,
                                     "tag": "SANDBOX", "symbol": f.symbol, "intended_symbol": intent.symbol, "reason": intent.reason,
                                     "bar_time": intent.bar_time, "order_id": f.order_id, "client_order_id": f.client_order_id,
                                     "limit_price": f.limit_price, "fill_price": f.fill_price, "fill_time": f.filled_at, "modeled_px": modeled_px,
                                     "quote_bid": f.quote_bid, "quote_ask": f.quote_ask, "realized_half_spread_bp": f.realized_half_spread_bp,
                                     "slippage_vs_mid_bp": f.slippage_vs_mid_bp, "broker_raw": f.raw})

    def flatten_all(self, why: str) -> dict:
        """Cancel everything and close everything at the broker; clear our book. Used by every halt."""
        n = self.b.cancel_all()                               # carry stops included: a halt sells carried names too
        flat = self.b.flatten()
        lost = sorted(self.held_qty)
        self.held_qty.clear()
        self.entry_px.clear()
        self.carry_stops.clear()
        self.br.state.exposure.clear()
        out = {"why": why, "cancelled_open_orders": n, "flattened": len(flat) if isinstance(flat, list) else str(flat),
               "book_cleared": lost, "note": "P&L of positions closed here is not in the breaker counters"}
        self.log.write("health", {"stage": "flatten_all", **out})
        return out

    def on_trip(self, name, rec):
        out = self.flatten_all(f"breaker:{name}")
        self.log.write("breaker", {**rec, "action_taken": "halt+cancel_open_orders+flatten", **{k: out[k] for k in ("cancelled_open_orders", "flattened")}})


class DryExecutor(_ExecutorBase):
    """Same interface, no orders: 'fills' at the reference price, logs a not-sent record, keeps the book and breakers honest."""

    def __init__(self, breakers: Breakers, log: EventLog, qty: float = 1.0, quote_fn=None):
        super().__init__(breakers, log, qty)
        self.quote_fn = quote_fn   # read-only quotes so the price checks run in a dry run too

    def _quote(self, s: str):
        if self.quote_fn is None:
            return None, None, None
        try:
            return self.quote_fn(s)
        except Exception as e:  # noqa: BLE001
            self._health("quote_failed", s, str(e))
            return None, None, None

    def _rec(self, side: str, s: str, px: float, intent: Intent, **more) -> None:
        self.log.write("execution", {"decision_id": intent.decision_id, "side": side, "qty": intent.qty, "order_type": "dry_run_no_order",
                                     "status": "not_sent", "tag": "SANDBOX_DRY", "symbol": s, "intended_symbol": s, "reason": intent.reason,
                                     "bar_time": intent.bar_time, "fill_price": px, "modeled_px": px, **more})

    def _patient_probe(self, s: str, bid, ask) -> Optional[dict]:
        """Read-only measurement for a dry run: had we rested a buy at the middle price, did the market come to us within the wait?
        "Would fill" is counted only when the ask falls to our price (a conservative reading; real fills inside the spread are invisible)."""
        if not (bid and ask and ask > bid > 0):
            return None
        from .broker import patient_price

        limit, mid, t0 = patient_price(bid, ask, "buy"), (bid + ask) / 2, time.time()
        out = {"limit": limit, "ask_start": ask, "bid_start": bid, "half_spread_bp_start": (ask - bid) / 2 / mid * 1e4, "would_fill": False,
               "waited_s": 0.0, "ask_end": ask, "saving_bp_if_filled": (ask - limit) / mid * 1e4}
        while time.time() - t0 < self.patient_wait_s:
            time.sleep(2.0)
            b2, a2, _ = self._quote(s)
            out["waited_s"] = round(time.time() - t0, 1)
            if a2:
                out["ask_end"] = a2
                if a2 <= limit + 1e-9:
                    out["would_fill"] = True
                    break
        out["chase_cost_bp_if_not"] = (out["ask_end"] - ask) / mid * 1e4
        return out

    def buy(self, s, ref, t):
        intent = self._intent("BUY", s, ref, self.qty)
        ok, bid, ask = self._checked_quote(intent)
        if not ok:
            return None
        more = {}
        if bid and ask:
            more = {"quote_bid": bid, "quote_ask": ask}
        if self.entry_mode == "patient":
            more["patient_probe"] = self._patient_probe(s, bid, ask)
        self._rec("BUY", s, ref, intent, **more)
        self.entry_px[s], self.held_qty[s] = ref, self.qty
        self.br.note_fill(s, "BUY", ref * self.qty)
        return ref

    def sell(self, s, ref, t):
        if s in self.carry_stops:
            self.release_carry_stop(s)
        qty = self.held_qty.get(s, self.qty)
        intent = self._intent("SELL", s, ref, qty)
        ok, bid, ask = self._checked_quote(intent)
        if not ok:
            return None
        self._rec("SELL", s, ref, intent, **({"quote_bid": bid, "quote_ask": ask} if bid and ask else {}))
        self.held_qty.pop(s, None)
        self.br.note_fill(s, "SELL", ref * qty, realized_pnl=(ref - self.entry_px.pop(s, ref)) * qty)
        return ref

    # overnight carry in a dry run: the stop is only written down (nothing rests at a broker; an overnight stop fill is NOT simulated, stated)
    def place_carry_stop(self, symbol: str, stop_px: float) -> dict:
        r = {"ok": True, "id": f"DRY-STOP-{symbol}-{uuid.uuid4().hex[:6]}", "price": stop_px, "status": "dry run: not sent"}
        self.carry_stops[symbol] = {"id": r["id"], "price": stop_px}
        self.log.write("health", {"stage": "carry_stop_placed", "symbol": symbol, **r})
        return r

    def release_carry_stop(self, symbol: str) -> str:
        st = self.carry_stops.pop(symbol, None)
        if not st:
            return "none"
        self.log.write("health", {"stage": "carry_stop_released", "symbol": symbol, "order_id": st["id"], "status": "dry run"})
        return "released"

    def flatten_except(self, keep: set, why: str) -> dict:
        lost = sorted(s for s in self.held_qty if s not in keep)
        for s in lost:
            self.held_qty.pop(s, None)
            self.entry_px.pop(s, None)
            self.br.state.exposure.pop(s, None)
        out = {"why": why, "cancelled_open_orders": 0, "flattened": "dry run: nothing at the broker", "book_cleared": lost, "kept": sorted(keep)}
        self.log.write("health", {"stage": "flatten_except", **out})
        return out

    def flatten_all(self, why: str) -> dict:
        lost = sorted(self.held_qty)
        self.held_qty.clear()
        self.entry_px.clear()
        self.carry_stops.clear()
        self.br.state.exposure.clear()
        out = {"why": why, "cancelled_open_orders": 0, "flattened": "dry run: nothing at the broker", "book_cleared": lost}
        self.log.write("health", {"stage": "flatten_all", **out})
        return out

    def on_trip(self, name, rec):
        self.flatten_all(f"breaker:{name}")
        self.log.write("breaker", {**rec, "action_taken": "halt (dry run)", "cancelled_open_orders": 0, "flattened": "dry run"})


class _NoEntries:
    """Paused: no new entries, exits still allowed (R17.2)."""

    def __init__(self, inner):
        self.inner, self.state = inner, inner.state

    def allow_order(self, symbol, price, now=None, qty=1.0, side="BUY"):
        return self.inner.allow_order(symbol, price, now, qty, side) if side == "SELL" else False


def should_eod_flatten(now: pd.Timestamp, next_close: pd.Timestamp) -> bool:
    return (next_close - now) <= pd.Timedelta(EOD_FLATTEN_BEFORE_CLOSE)


def is_flat(positions: list, orders: list) -> bool:
    return not positions and not orders


def is_late(now: datetime, avail: pd.Timestamp, deadline_s: float = DEADLINE_S) -> bool:
    return (now - avail.to_pydatetime()).total_seconds() > deadline_s


def engine_positions(engine: EventEngine) -> dict:
    return {s: 1 for s, st in engine.slots.items() if st.position == 1}


def eod_flatten(engine: EventEngine, executor, guard: Optional[OrderGuard], day: str) -> dict:
    """Exit every held name through the books (so P&L and exposure stay right), then the broker-side backstop."""
    sold = []
    for s in sorted(executor.held_qty):
        st = engine.slots.get(s)
        ref = st.last_close if st is not None else executor.entry_px.get(s, 0.0)
        executor.set_context(decision_id=None, bar_time=f"EOD-{day}", rule_id=engine.rule.rule_id, reason="EOD_FLATTEN")
        if executor.sell(s, ref, None):
            sold.append(s)
    backstop = executor.flatten_all("end_of_day_backstop")
    for st in engine.slots.values():
        st.position = 0
    if guard is not None:
        guard.reconcile(engine_positions(engine), context="end_of_day")
    return {"sold_through_books": sold, **backstop}


def reset_console_on_launch(log: EventLog) -> dict:
    """A Start pressed in an earlier session must not carry over (R17.11): every launch puts the console back to STOPPED.
    Goes through the console's own command (so it is in the console log too), keeps the watchlist, and records what it found."""
    st0 = read_state()
    before = st0.get("status", "STOPPED")
    stale_owner = bool(st0.get("owner"))
    if before != "STOPPED" or stale_owner:
        c = Console(who="runner_launch")
        if before != "STOPPED":
            c.command("BREAKER_RESET", {"reason": f"runner launch: console was {before} from an earlier session; the operator must press Start again"})
        else:
            c.command("OWNER_CALL", {"call": "CLEAR_ALL", "reason": "runner launch: owner calls from an earlier session do not carry over"})
        c.log.close()    # one writer at a time on the console's hash chain
    out = {"stage": "console_reset_on_launch", "found": before, "reset": before != "STOPPED", **({"owner_calls_cleared": True} if stale_owner else {})}
    log.write("health", out)
    return out


def auto_audit(run_id: str, dry_run: bool) -> None:
    """When a run ends, the independent auditor looks at it by itself. Never raises: a failed audit must not mask the real outcome."""
    try:
        from ..auditor import audit_run

        res = audit_run(run_id)
        sc = res["severity_counts"]
        print(f"AUDIT {res['verdict']}: critical {sc['critical']}, high {sc['high']} -> logs/{run_id}/audit.md", flush=True)
    except Exception as e:  # noqa: BLE001
        print(f"audit could not run: {str(e)[:150]}. Run it by hand: scripts/audit_run.py {run_id}", flush=True)
    try:   # keep a permanent, comparable record of every run so each code change can be judged against the last
        from ..runexport import export_run

        print(f"RUN HISTORY saved: {export_run(run_id)} (compare runs in run_history/index.jsonl)", flush=True)
    except Exception as e:  # noqa: BLE001
        print(f"run history could not be saved: {str(e)[:150]}. By hand: scripts/export_run.py {run_id}", flush=True)


def in_regular_hours(t: pd.Timestamp) -> bool:
    """IEX serves pre- and after-market bars too; the rules and every test assume regular hours (09:30-16:00 ET) only."""
    et = t.tz_convert(ET)
    return 9 * 60 + 30 <= et.hour * 60 + et.minute < 16 * 60


def bar_tuple(r: dict) -> tuple:
    """(o, h, l, c) and, when the feed gives it, the bar volume (the ML rules read it; the 29 rules ignore it)."""
    t = (float(r["o"]), float(r["h"]), float(r["l"]), float(r["c"]))
    return t + (float(r["v"]),) if r.get("v") is not None else t


ML_MIN_WARMUP_BARS = 400        # the ML rules' history window (Rule.max_history); warm-up must supply at least this many bars with volume
ML_MIN_WARMUP_DAYS = 10         # calendar days to fetch for that (about 5 trading days = 390 bars is not enough, so go further back)


def finalized_groups(bars: dict, now: datetime, seen: dict, lag_s: float = FINALIZE_LAG_S) -> dict[pd.Timestamp, dict]:
    """New finalized regular-hours bars from a poll, grouped by bar time. A bar counts only after close + lag_s."""
    groups: dict[pd.Timestamp, dict] = {}
    for s, rows in bars.items():
        for r in rows:
            t = pd.Timestamp(r["t"])
            if not in_regular_hours(t) or (t + timedelta(minutes=5, seconds=lag_s)).to_pydatetime() > now or (s in seen and t <= seen[s]):
                continue
            groups.setdefault(t, {})[s] = bar_tuple(r)
    return groups


def next_sleep(now: datetime, poll: float, lag_s: float, waiting: bool) -> float:
    """Seconds to sleep before the next feed poll.

    Wake exactly when the next bar becomes usable (its close + lag_s) instead of on a fixed 20 s grid. While the bar that
    just closed is still missing for a watched stock, poll every FAST_POLL_S for CATCH_WINDOW_S. Never sleep longer than
    `poll`, so the heartbeat and the console (Stop, Pause) are still read at least that often."""
    ts = pd.Timestamp(now)
    usable = ts.floor("5min") + pd.Timedelta(seconds=lag_s)        # when the bar that just closed became usable
    since = (ts - usable).total_seconds()
    if waiting and 0 <= since < CATCH_WINDOW_S:
        return FAST_POLL_S
    nxt = usable if since < 0 else usable + pd.Timedelta(minutes=5)
    return float(min(poll, max(0.2, (nxt - ts).total_seconds() + 0.05)))


def still_waiting(now: datetime, watch: list[str], seen: dict) -> bool:
    """True while the most recent closed regular-hours bar has not been processed for every watched stock."""
    latest = pd.Timestamp(now).floor("5min") - pd.Timedelta(minutes=5)
    return bool(in_regular_hours(latest) and any(s not in seen or seen[s] < latest for s in watch))


def warm_up(engine: EventEngine, a, symbols: list[str], days: int = 5) -> dict[str, pd.Timestamp]:
    """Feed recent finalized IEX bars through the engine to build rule history. No orders, no logs, no breakers.
    The engine's `prev_sig` per slot is updated on the way, so a rule that is already long at the end of warm-up gives no late entry
    on the first live bar (FABLE_REVIEW_2026-11-07 §1: entries only on a fresh 0 -> 1 signal)."""
    now = datetime.now(tz=timezone.utc)
    bars = a.bars(symbols, "5Min", (now - timedelta(days=days)).isoformat().replace("+00:00", "Z"), now.isoformat().replace("+00:00", "Z"), feed=data_feed())
    groups: dict[pd.Timestamp, dict] = {}
    last: dict[str, pd.Timestamp] = {}
    for s, rows in bars.items():
        for r in rows:
            t = pd.Timestamp(r["t"])
            if not in_regular_hours(t):
                continue
            if (t + timedelta(minutes=5, seconds=FINALIZE_LAG_S)).to_pydatetime() > now:
                continue
            groups.setdefault(t, {})[s] = bar_tuple(r)
            last[s] = max(last.get(s, t), t)
    saved = (engine.log, engine.executor, engine.breakers, engine.on_decision)
    engine.log = engine.executor = engine.breakers = engine.on_decision = None
    try:
        for t in sorted(groups):
            engine.process_bar(t + timedelta(minutes=5, seconds=FINALIZE_LAG_S), t, groups[t])
    finally:
        engine.log, engine.executor, engine.breakers, engine.on_decision = saved
    return last


def build(args, a, clock, log, run_id: str):
    """Wire engine, breakers, executor and guard together (also used by tests with fakes)."""
    sched_p = RAW / "quotes" / "schedule_measured.json"
    schedule = CostSchedule.load(sched_p) if sched_p.exists() else CostSchedule.flat(3.0)
    limits = BreakerLimits(**SANDBOX_LIMITS)
    breakers = Breakers(limits, clock, free_disk_gb=free_disk_gb, log_ok=lambda: not log.failed)
    quoter = PaperBroker(a, run_id=run_id, tag="SANDBOX")      # in a dry run it is used for read-only quotes only
    broker = None if args.dry_run else quoter
    executor = DryExecutor(breakers, log, args.qty, quote_fn=quoter.quote_full) if args.dry_run else LiveExecutor(broker, breakers, log, args.qty)
    executor.entry_mode = getattr(args, "entry", "cross")
    executor.patient_wait_s = float(getattr(args, "patient_wait", PATIENT_WAIT_S))
    breakers.on_trip = executor.on_trip
    guard = OrderGuard(log, clock, GuardLimits(), declared_qty=args.qty, watchlist=lambda: read_state().get("watchlist", []),
                       console_status=lambda: read_state().get("status", "STOPPED"), book=executor.book, broker=broker,
                       on_violation=lambda name, d: breakers.trip(name, "every critical check passes", d))
    executor.guard = guard
    engine = EventEngine(by_id(args.rule), track="5min", schedule=schedule, clock=clock, log=log, breakers=breakers, executor=executor, live=True)
    return engine, breakers, executor, guard, broker, schedule, limits


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--rule", default="ma_5_20")
    ap.add_argument("--poll", type=float, default=20.0, help="seconds between feed polls")
    ap.add_argument("--qty", type=float, default=1.0)
    ap.add_argument("--warmup-days", type=int, default=5)
    ap.add_argument("--dry-run", action="store_true", help="decide, check and log, but send no orders")
    ap.add_argument("--finalize-lag", type=float, default=LIVE_FINALIZE_LAG_S, help="seconds after a bar closes before the live loop uses it")
    ap.add_argument("--entry", choices=("cross", "patient"), default="cross",
                    help="cross = pay the spread at once (default); patient = rest a buy near the middle price first, then cross only if still acceptable")
    ap.add_argument("--patient-wait", type=float, default=PATIENT_WAIT_S, help="seconds a patient entry order may rest")
    ap.add_argument("--allow-carry", action="store_true", help="overnight carry is possible (live/carry.py); it still needs the console's carry mode set (default OFF)")
    args = ap.parse_args(argv)

    a = Alpaca()
    assert_paper(a.creds)  # R17.1, repeated at every start
    clock = WallClock()
    run_id = f"sandbox_{'dry_' if args.dry_run else ''}{datetime.now(tz=timezone.utc).strftime('%Y%m%dT%H%M%SZ')}"
    reg = Registry()
    log = EventLog(run_id, clock, root=LOGS)
    engine, breakers, executor, guard, broker, schedule, limits = build(args, a, clock, log, run_id)
    from ..regime import LiveRegime
    regime = LiveRegime(a)                 # market mood stored with each decision (description only; see declarations/REGIME_DEFINITION_2026-11-05.md)
    engine.context_fn = regime.context
    carry = None
    if args.allow_carry:
        from .carry import CarryDesk
        carry = CarryDesk(log=log, executor=executor, engine=engine, dry=args.dry_run)
        guard.allowed_resting = carry.allowed_resting
    reg.add_run(run_id, mode="live_paper", track="sandbox", tag="SANDBOX", code_hash=log.code_hash,
                config={"rule": args.rule, "poll": args.poll, "qty": args.qty, "dry_run": args.dry_run, "schedule": schedule.name,
                        "limits": limits.__dict__, "guard": GuardLimits().__dict__, "deadline_s": DEADLINE_S, "finalize_lag_s": args.finalize_lag, "feed": data_feed(),
                        "entry": args.entry, "patient_wait_s": args.patient_wait, "quote_retry": {"tries": RETRY_TRIES, "wait_s": RETRY_WAIT_S},
                        "allow_carry": bool(args.allow_carry)},
                declaration_hash=reg.declaration_hash("EXPERIMENT_01.md"), note="exploratory sandbox; no edge claim (R17.8)")
    log.write("run", {"mode": "live_paper", "track": "sandbox",   # limits are in the log itself so the independent auditor can check against them
                      "config": {"rule": args.rule, "qty": args.qty, "dry_run": args.dry_run, "poll": args.poll, "warmup_days": args.warmup_days,
                                 "deadline_s": DEADLINE_S, "finalize_lag_s": args.finalize_lag, "feed": data_feed(), "entry": args.entry, "patient_wait_s": args.patient_wait,
                                 "quote_retry": {"tries": RETRY_TRIES, "wait_s": RETRY_WAIT_S}, "limits": limits.__dict__, "guard": GuardLimits().__dict__,
                                 "allow_carry": bool(args.allow_carry)},
                      "declaration_hash": reg.declaration_hash("EXPERIMENT_01.md"), "tag": "SANDBOX"})
    reset = reset_console_on_launch(log)
    log.write("health", {"stage": "runner_started", "status": "STOPPED", "console_was": reset["found"], "dry_run": args.dry_run, "message": "waiting for operator START (R17.11)"})
    print(f"[{run_id}] started in STOPPED state{' (DRY RUN: no orders)' if args.dry_run else ''}; press Start in the console. log: {log.path}", flush=True)

    def halt(reason: str) -> None:
        if executor.held_qty or not args.dry_run:
            executor.flatten_all(f"halt:{reason}")
        for st in engine.slots.values():
            st.position = 0
        if carry is not None:
            carry.clear()                    # a halt sold everything, carried names included
        log.write("health", {"stage": "halted", "reason": reason, "guard_stats": guard.stats})
        print(f"HALTED: {reason}. Everything cancelled and flattened; manual restart required.", flush=True)
        log.close()
        auto_audit(run_id, args.dry_run)

    seen: dict[str, pd.Timestamp] = {}
    warmed: set[str] = set()
    last_status = None
    flat_checked = False
    carry_launched = False
    eod_done_for: Optional[str] = None
    owner_done: set = set()          # Sell-now call ids already handled (once only)
    owner_tries: dict = {}
    while True:
        state = read_state()
        status = state.get("status", "STOPPED")
        write_heartbeat(run_id, args.dry_run, status, os.getpid(), held=list(executor.held_qty))
        if status != last_status:
            log.write("health", {"stage": "operator_state", "status": status, "watchlist": state.get("watchlist", [])})
            print(f"[{datetime.now(tz=timezone.utc):%H:%M:%S}] operator state: {status}", flush=True)
            last_status = status
        if status == "STOPPING" and carry is not None and carry.keep_on_stop(bool(a.clock().get("is_open"))):
            log.write("operator", {"command": status, "who": "runner", "result": "stopped; carried names kept with their stops resting at the broker"})
            log.write("health", {"stage": "stopped_keeping_carry", "carried": sorted(carry.carried), "stops": executor.carry_stops,
                                 "message": "Stop after the close: the carried names stay held overnight, protected by their stops"})
            print(f"stopped; carrying {sorted(carry.carried)} overnight with stops at the broker", flush=True)
            log.close()
            auto_audit(run_id, args.dry_run)
            return
        if status in ("EMERGENCY_STOP", "STOPPING"):
            log.write("operator", {"command": status, "who": "runner", "result": "flattening"})
            halt(f"operator:{status}")
            return
        if status not in ("RUNNING", "PAUSED"):
            time.sleep(args.poll)
            continue
        watch = state.get("watchlist", [])
        clk = a.clock()
        if not watch or not clk.get("is_open"):
            time.sleep(max(args.poll, 60) if watch else args.poll)
            continue
        if regime.ensure(watch):
            log.write("health", {"stage": "regime_loaded", "symbols": sorted(watch), "definition": "ret20_pm2pct_v1", "error": regime.last_error})
        now_ts = pd.Timestamp.now(tz="UTC")
        next_close = pd.Timestamp(clk["next_close"]).tz_convert("UTC")
        engine.session_close_of = lambda t, nc=next_close: nc  # honors early-close days
        if carry is not None and not carry_launched:
            pos, orders = (broker.positions(), broker.open_orders()) if not args.dry_run else ([], [])
            res = carry.at_launch(pos, orders)
            if not res["ok"]:
                log.write("health", {"stage": "refused_not_flat", "positions": len(pos), "open_orders": len(orders), "why": res["why"],
                                     "message": "start only from a flat account or from the carry ledger: flatten (console emergency stop), then START again"})
                print(f"refusing to trade: {res['why']}. Flatten, then START again.", flush=True)
                return
            carry_launched, flat_checked = True, True
            extra = [x for x in carry.symbols_to_watch() if x not in watch]
            if extra:   # the carried names must be followed (the engine sells them by its rule); a logged console command, who=runner_carry
                Console(who="runner_carry").command("WATCHLIST_SET", {"symbols": list(watch) + extra, "checks": {x: {"ok": True, "why": "carried overnight"} for x in extra}})
                watch = list(watch) + extra
        if not flat_checked and not args.dry_run:
            pos, orders = broker.positions(), broker.open_orders()
            if not is_flat(pos, orders):
                log.write("health", {"stage": "refused_not_flat", "positions": len(pos), "open_orders": len(orders),
                                     "message": "start only from a flat account: flatten (console emergency stop), then START again"})
                print(f"refusing to trade: account has {len(pos)} position(s) and {len(orders)} open order(s). Flatten, then START again.", flush=True)
                return
            flat_checked = True
        new = [s for s in watch if s not in warmed]
        if new:
            ml = bool(engine.rule.needs_vt)
            last = warm_up(engine, a, new, max(args.warmup_days, ML_MIN_WARMUP_DAYS) if ml else args.warmup_days)
            seen.update(last)
            warmed.update(new)
            seen_bars = {s: engine.slots[s].bars_seen for s in new if s in engine.slots}
            log.write("health", {"stage": "warmup_done", "symbols": new, "bars_seen": seen_bars})
            short = [s for s in new if ml and seen_bars.get(s, 0) < ML_MIN_WARMUP_BARS]
            if short:   # the model sees too little history: these names stay flat until enough bars arrive (features are NaN, so no signal)
                log.write("health", {"stage": "warmup_short", "symbols": short, "need_bars": ML_MIN_WARMUP_BARS,
                                     "message": "ML rule: fewer than 400 warm-up bars with volume; no trades on these names until the history is long enough"})
            inherited = [s for s in new if s in engine.slots and engine.slots[s].prev_sig == 1]
            if inherited:   # Issue A: the rule was already long at the end of warm-up; the engine holds nothing and will NOT buy late
                log.write("health", {"stage": "warmup_hold_inherited", "symbols": inherited,
                                     "message": "hold inherited from warm-up: no entry until the next fresh signal (the engine waits for the rule to say no, then yes again)"})
        if carry is not None and carry.pending:
            carry.apply_adoption(guard)
        today = now_ts.tz_convert(ET).date().isoformat()
        if carry is not None and not breakers.state.halted:
            for s_ in carry.poll_stops():           # a safety or carry stop that filled: the book and the engine learn it before any reconcile
                log.write("health", {"stage": "safety_stop_sold", "symbol": s_, "message": f"{s_} was sold by its stop at the broker"})
                guard.reconcile(engine_positions(engine), context="stop_filled")
            carry.step(state, now_ts=now_ts, next_close=next_close, next_open=pd.Timestamp(clk["next_open"]).tz_convert("UTC"), today=today,
                       halted=bool(breakers.state.halted))
        if should_eod_flatten(now_ts, next_close) and eod_done_for != today:
            out = (carry.at_close(engine, executor, guard, today) if carry is not None else None) or eod_flatten(engine, executor, guard, today)
            eod_done_for = today
            log.write("health", {"stage": "eod_flatten", **out, "orders_today": breakers.state.orders_today, "bought_today": breakers.state.bought_today,
                                 "realized_pnl_today": breakers.state.realized_pnl_today, "guard_stats": guard.stats})
            print(f"end-of-day flatten done ({today})", flush=True)
            auto_audit(run_id, args.dry_run)   # every record is already flushed to disk; the log stays open for the engine
        # the owner's Sell-now calls (live/owner.py): before the bars, through the same executor and guard as every other exit
        if not breakers.state.halted:
            for r in run_sell_now(owner_state(state).sell_now, engine, executor, guard, done_ids=owner_done, market_open=bool(clk.get("is_open")), day=today, tries=owner_tries):
                log.write("health", {"stage": "owner_sell_now", **r, "message": f"USER OVERRIDE: you sold {r['symbol']} ({r['result']})"})
                print(f"owner sell-now {r['symbol']}: {r['result']}{' (' + r['why'] + ')' if r.get('why') else ''}", flush=True)
            os_ = owner_state(state)
            for r in run_buy_now(os_.buy_now, engine, executor, guard, done_ids=owner_done, market_open=bool(clk.get("is_open")),
                                 minutes_to_close=(next_close - now_ts).total_seconds() / 60.0, watchlist=watch, held_hold=os_.hold,
                                 never_buy=os_.never_buy, paused=(status == "PAUSED"), breakers=breakers):
                log.write("health", {"stage": "owner_buy_now", **r, "message": f"USER OVERRIDE: you bought {r['symbol']} ({r['result']})"})
                print(f"owner buy-now {r['symbol']}: {r['result']}{' (' + r['why'] + ')' if r.get('why') else ''}", flush=True)
                if r["result"] == "bought" and r.get("auto_hold"):     # held against the rule's exits until the owner lifts it (scope §4c)
                    Console(who="owner_buy_auto_hold").command("OWNER_CALL", {"call": "HOLD", "symbol": r["symbol"]})
        # finalized 5-minute bars from IEX (free, real-time); a bar is used only after close + --finalize-lag seconds
        now = datetime.now(tz=timezone.utc)
        bars = a.bars(watch, "5Min", (now - timedelta(minutes=30)).isoformat().replace("+00:00", "Z"), now.isoformat().replace("+00:00", "Z"), feed=data_feed())
        groups = finalized_groups(bars, now, seen, args.finalize_lag)   # regular hours only: the 30-minute look-back at 09:30 reaches into the pre-market
        for t in sorted(groups):
            avail = t + timedelta(minutes=5, seconds=args.finalize_lag)
            late = is_late(datetime.now(tz=timezone.utc), avail) or eod_done_for == today
            t0 = time.perf_counter()
            engine.breakers = OwnerGate(breakers, engine, lambda: owner_state(read_state()), no_new_buys=(status == "PAUSED"), log=log)   # Pause = no new buys; plus the owner's Hold / Never buy
            if carry is not None:
                engine.breakers = carry.gate(engine.breakers)          # refuses only the forced close sale of an approved carried name
            engine.orders_enabled = not late
            engine.process_bar(avail, t, groups[t])
            engine.orders_enabled = True
            for s in groups[t]:
                seen[s] = t
            lat = (time.perf_counter() - t0) * 1000
            log.write("health", {"stage": "bar_processed", "bar_time": str(t), "symbols": len(groups[t]), "latency_ms": lat,
                                 "deadline_missed": bool(late), "free_disk_gb": free_disk_gb(), "halted": breakers.state.halted})
        if carry is not None and groups and not breakers.state.halted and eod_done_for != today:
            carry.protect(state, today)             # every new position gets its safety stop at the broker, and the ledger is written
        if groups and not breakers.state.halted:
            guard.reconcile(engine_positions(engine), context="after_bars")
        held = sorted(executor.held_qty)
        if held and not args.dry_run and not breakers.state.halted:  # stale-quote check feeds the stale-feed breaker
            try:
                q = a.latest_quotes(held, feed=data_feed())
                for s in held:
                    if s in q and q[s].get("t"):
                        breakers.note_quote(s, pd.Timestamp(q[s]["t"]).to_pydatetime())
                    breakers.check_feed(s)
            except Exception as e:  # noqa: BLE001
                log.write("health", {"stage": "quote_check_failed", "message": str(e)[:200]})
        if breakers.state.halted:
            halt(f"breaker:{breakers.state.halt_reason}")
            return
        after = datetime.now(tz=timezone.utc)
        time.sleep(next_sleep(after, args.poll, args.finalize_lag, still_waiting(after, watch, seen)))


if __name__ == "__main__":
    main()
