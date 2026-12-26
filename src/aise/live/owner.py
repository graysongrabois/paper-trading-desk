"""Owner controls on the live path (MASTER_PLAN §10d; scope: OWNER_CONTROLS_SCOPE.md; spec: tests/test_owner_controls_spec.py).

What the owner can do to ONE stock while the runner is going, and how each is enforced:
    HOLD        the rule's exit is refused until the owner lifts it (the 15:55 close, the end-of-day flatten and every breaker still sell)
    NEVER_BUY   new buys of that stock are refused until the owner lifts it
    SELL_NOW    the runner sells it at its next cycle through the same executor and the same guard
    BUY_NOW     (2026-11-08, OVERNIGHT_CARRY_SCOPE.md §4c) the runner buys ONE share at its next cycle through the same executor, guard and
                breakers: on the watchlist, not held, not under Never buy, not Paused, market open, not in the last 10 minutes; then an
                automatic Hold (the owner bought it for their own reason), lifted with one click
Every refusal and every sale carries the call's id, so the log, the cockpit and the auditor can say "user override".

Design rules (they are the reason this file is small):
  * The gate can only ADD refusals to the breakers; the breakers keep the last word (`inner.allow_order`).
  * An unreadable owner record fails closed for BUYS and open for EXITS: an exit nobody can read about must still go.
  * Only `Console.command` writes the console state file. The runner only reads it (this module never writes it).
  * The only BUY here is the owner's own BUY_NOW (one share, every guard), and it is once only by call id.
"""
from __future__ import annotations

from typing import Callable, Optional

MAX_TRIES = 3
AUTO_HOLD_AFTER_BUY = True        # scope §4c, question 3 answered with the conservative default; the owner lifts the Hold with one click
ENTRY_CUTOFF_MIN = 10.0           # the machine's own entry cutoff (no new entry in the last 10 minutes)


class OwnerState:
    """What the console state file says the owner has asked for. `corrupt` = the record was there but could not be read."""

    def __init__(self, hold=(), never_buy=(), sell_now=(), corrupt: bool = False, ids: Optional[dict] = None, buy_now=()):
        self.hold, self.never_buy, self.sell_now, self.corrupt, self.ids = set(hold), set(never_buy), list(sell_now), corrupt, ids or {}
        self.buy_now = list(buy_now)


def owner_state(state: dict) -> OwnerState:
    """Read `state["owner"]`. Missing = empty. Damaged = flagged, never raises."""
    o = state.get("owner") if isinstance(state, dict) else None
    if o is None:
        return OwnerState()
    try:
        if not isinstance(o, dict):
            raise ValueError("owner is not an object")
        hold, never, sn, bn = o.get("hold", {}), o.get("never_buy", {}), o.get("sell_now", []), o.get("buy_now", [])
        if not (isinstance(hold, dict) and isinstance(never, dict) and isinstance(sn, list) and isinstance(bn, list)):
            raise ValueError("owner parts have the wrong type")
        if not all(isinstance(v, dict) for v in list(hold.values()) + list(never.values()) + sn + bn):
            raise ValueError("an owner call is not an object")
        ids = {("hold", k): v.get("id") for k, v in hold.items()} | {("never", k): v.get("id") for k, v in never.items()}
        return OwnerState(hold, never, sn, False, ids, bn)
    except Exception:  # noqa: BLE001
        return OwnerState(corrupt=True)


class OwnerGate:
    """Sits on `engine.breakers` (where Pause's `_NoEntries` used to sit). `no_new_buys` is Pause."""

    def __init__(self, inner, engine, state_fn: Callable[[], OwnerState], *, no_new_buys: bool = False, log=None):
        self.inner, self.engine, self.state_fn, self.no_new_buys, self.log = inner, engine, state_fn, no_new_buys, log
        self.state = getattr(inner, "state", None)      # the runner and the engine read breakers.state

    def _block(self, call_id, symbol, side, price, message: str) -> bool:
        if self.log is not None:
            self.log.write("health", {"stage": "owner_block", "call_id": call_id, "symbol": symbol, "side": side, "price": price, "message": message})
        return False

    def allow_order(self, symbol, price, now=None, qty=1.0, side="BUY"):
        try:
            s = self.state_fn()
        except Exception:  # noqa: BLE001   (cannot read the owner record at all: same as a damaged one)
            s = OwnerState(corrupt=True)
        if side == "BUY":
            if s.corrupt:
                return self._block("owner_state_unreadable", symbol, side, price, "user override record unreadable: no new buys until it is fixed")
            if self.no_new_buys:
                return self._block("no_new_buys", symbol, side, price, "No new buys (Pause)")
            if symbol in s.never_buy:
                return self._block(s.ids.get(("never", symbol)), symbol, side, price, f"USER OVERRIDE: you said never buy {symbol}")
        else:
            slot = self.engine.slots.get(symbol)
            if symbol in s.hold and slot is not None and slot.last_reason == "EXIT_RULE":
                return self._block(s.ids.get(("hold", symbol)), symbol, side, price, f"USER OVERRIDE: you said hold {symbol}; the rule wanted to sell")
        return self.inner.allow_order(symbol, price, now, qty, side)


def run_sell_now(requests: list, engine, executor, guard, *, done_ids: set, market_open: bool, day: str, tries: Optional[dict] = None) -> list[dict]:
    """Sell each requested stock once (by call id). Modelled on `eod_flatten`: through the executor so P&L and exposure stay right, the engine's slot
    set flat in the same step, then a reconcile. Returns one result per request handled this cycle; a request already done returns nothing."""
    from .runner import engine_positions

    tries = {} if tries is None else tries
    out = []
    for r in requests:
        i, sym = r["id"], r["symbol"]
        if i in done_ids:
            continue
        if not market_open:
            done_ids.add(i)
            out.append({"id": i, "symbol": sym, "result": "refused", "why": "the market is closed"})
            continue
        if sym not in executor.held_qty:
            done_ids.add(i)
            out.append({"id": i, "symbol": sym, "result": "refused", "why": "not held"})
            continue
        st = engine.slots.get(sym)
        ref = st.last_close if st is not None else executor.entry_px.get(sym, 0.0)
        executor.set_context(decision_id=None, bar_time=f"OWNER-{i}", rule_id=engine.rule.rule_id, reason="OWNER_SELL_NOW")
        fill = executor.sell(sym, ref, None)
        if fill:
            if st is not None:
                st.position = 0
            done_ids.add(i)
            guard.reconcile(engine_positions(engine), context="owner_sell_now")
            out.append({"id": i, "symbol": sym, "result": "sold", "fill_price": fill})
            continue
        tries[i] = tries.get(i, 0) + 1
        if tries[i] >= MAX_TRIES:
            done_ids.add(i)
            out.append({"id": i, "symbol": sym, "result": "refused", "why": f"could not sell after {MAX_TRIES} tries"})
        else:
            out.append({"id": i, "symbol": sym, "result": "not_filled", "why": f"try {tries[i]} of {MAX_TRIES}"})
    return out


def auto_hold_after_buy() -> bool:
    return AUTO_HOLD_AFTER_BUY


def run_buy_now(requests: list, engine, executor, guard, *, done_ids: set, market_open: bool, minutes_to_close: float, watchlist,
                held_hold=(), never_buy=(), paused: bool = False, breakers=None) -> list[dict]:
    """Buy one share of each requested stock once (by call id), through the executor (and so the guard), after the breakers say yes.
    Refusals say why and send nothing. A fill makes the engine's slot held (entry price and time) and is reconciled at once."""
    import pandas as pd

    from .runner import engine_positions

    out = []
    for r in requests:
        i, sym = r["id"], r["symbol"]
        if i in done_ids:
            continue
        why = None
        st = engine.slots.get(sym)
        if paused:
            why = "the session is paused (Pause means no new buys)"
        elif not market_open:
            why = "the market is closed"
        elif minutes_to_close is not None and minutes_to_close <= ENTRY_CUTOFF_MIN:
            why = "inside the last 10 minutes of the session (no new entries then)"
        elif sym not in set(watchlist or []):
            why = f"{sym} is not on the watchlist"
        elif sym in set(never_buy or ()):
            why = f"you said never buy {sym}; lift that first"
        elif sym in getattr(executor, "held_qty", {}) or (st is not None and st.position == 1):
            why = f"{sym} is already held"
        elif st is None or not getattr(st, "last_close", None):
            why = f"no price for {sym} yet (its first bar has not arrived)"
        if why:
            done_ids.add(i)
            out.append({"id": i, "symbol": sym, "result": "refused", "why": why})
            continue
        ref = float(st.last_close)
        if breakers is not None and not breakers.allow_order(sym, ref, None, qty=float(getattr(executor, "qty", 1.0)), side="BUY"):
            done_ids.add(i)
            out.append({"id": i, "symbol": sym, "result": "refused", "why": "the safety limits refused it (exposure or order caps)"})
            continue
        executor.set_context(decision_id=None, bar_time=f"OWNER-{i}", rule_id=engine.rule.rule_id, reason="OWNER_BUY_NOW")
        fill = executor.buy(sym, ref, None)
        done_ids.add(i)
        if not fill:
            out.append({"id": i, "symbol": sym, "result": "not_filled", "why": "no fill (the quote check or the order failed); nothing is held"})
            continue
        st.position = 1
        st.entry_px, st.entry_time, st.entry_cost_bp, st.entry_decision_id = float(fill), pd.Timestamp.now(tz="UTC"), 0.0, None
        guard.reconcile(engine_positions(engine), context="owner_buy_now")
        out.append({"id": i, "symbol": sym, "result": "bought", "fill_price": float(fill), "auto_hold": auto_hold_after_buy()})
    return out


def clear_on_launch(state: dict) -> dict:
    """R17.11: nothing the owner asked for in an earlier session carries over. The watchlist is kept."""
    s = dict(state)
    s.pop("owner", None)
    return s
