"""Paper broker adapter (Alpaca paper only; R17.1, R17.9, R17.11).

Marketable limit orders capped at a declared slippage in bp; bracket orders; fractional
notional orders; cancel-all and flatten for breaker trips. Every order carries a client
order id with the run id and a tag (TEST / SANDBOX) so nothing is ever confused with an
evaluation result. Realized spread and slippage are measured against the quote at submission.
"""
from __future__ import annotations

import time
import uuid
from dataclasses import dataclass
from typing import Optional

from ..alpaca import Alpaca
from ..datafeed import feed as data_feed
from ..secrets import assert_paper

SLIPPAGE_CAP_BP = 10.0


@dataclass
class Fill:
    order_id: str
    client_order_id: str
    symbol: str
    side: str
    qty: float
    notional: float
    limit_price: Optional[float]
    fill_price: Optional[float]
    status: str
    submitted_at: str
    filled_at: Optional[str]
    quote_bid: Optional[float]
    quote_ask: Optional[float]
    realized_half_spread_bp: Optional[float]
    slippage_vs_mid_bp: Optional[float]
    raw: dict


def patient_price(bid: float, ask: float, side: str) -> float:
    """Limit price for a patient order: the middle of the bid and ask, rounded to the cent toward our own side.
    A buy never bids above the middle (and at least joins the bid); a sell never offers below it (and at most joins the ask)."""
    import math

    mid = (bid + ask) / 2
    if side == "buy":
        return max(math.floor(mid * 100 + 1e-6) / 100, math.floor(bid * 100 + 1e-6) / 100)
    return min(math.ceil(mid * 100 - 1e-6) / 100, math.ceil(ask * 100 - 1e-6) / 100)


class PaperBroker:
    def __init__(self, alpaca: Optional[Alpaca] = None, run_id: str = "run", tag: str = "TEST", slippage_cap_bp: float = SLIPPAGE_CAP_BP):
        self.a = alpaca or Alpaca()
        assert_paper(self.a.creds)
        self.run_id, self.tag, self.cap_bp = run_id, tag, slippage_cap_bp
        self.orders: list[Fill] = []

    def quote(self, symbol: str) -> tuple[Optional[float], Optional[float]]:
        q = self.a.latest_quotes([symbol], feed=data_feed()).get(symbol) or {}
        bid, ask = q.get("bp"), q.get("ap")
        return (float(bid) if bid else None), (float(ask) if ask else None)

    def quote_full(self, symbol: str):
        """(bid, ask, quote time) from IEX; any of them may be None."""
        import pandas as pd

        q = self.a.latest_quotes([symbol], feed=data_feed()).get(symbol) or {}
        bid, ask, t = q.get("bp"), q.get("ap"), q.get("t")
        return (float(bid) if bid else None), (float(ask) if ask else None), (pd.Timestamp(t).to_pydatetime() if t else None)

    def _cid(self, symbol: str) -> str:
        return f"{self.tag}-{self.run_id}-{symbol}-{uuid.uuid4().hex[:8]}"[:48]

    def _wait(self, order_id: str, timeout_s: float = 20.0) -> dict:
        t0 = time.time()
        while time.time() - t0 < timeout_s:
            o = self.a.get_order(order_id)
            if o.get("status") in ("filled", "canceled", "rejected", "expired", "partially_filled"):
                return o
            time.sleep(1.0)
        return self.a.get_order(order_id)

    def _record(self, o: dict, symbol: str, side: str, bid, ask, limit) -> Fill:
        fp = float(o["filled_avg_price"]) if o.get("filled_avg_price") else None
        mid = (bid + ask) / 2 if (bid and ask) else None
        hs = (ask - bid) / 2 / mid * 1e4 if mid else None
        slip = None
        if fp and mid:
            slip = (fp - mid) / mid * 1e4 if side == "buy" else (mid - fp) / mid * 1e4
        qty = float(o.get("filled_qty") or o.get("qty") or 0)
        f = Fill(o["id"], o["client_order_id"], symbol, side, qty, (fp or 0) * qty, limit, fp, o.get("status"), o.get("submitted_at"),
                 o.get("filled_at"), bid, ask, hs, slip, o)
        self.orders.append(f)
        return f

    def marketable_limit(self, symbol: str, side: str, qty: float, wait: bool = True) -> Fill:
        """Limit at ask + cap (buy) or bid − cap (sell), day order; refused if the quote is missing."""
        bid, ask = self.quote(symbol)
        if not bid or not ask:
            raise RuntimeError(f"no quote for {symbol}; order skipped (R17.9)")
        px = ask * (1 + self.cap_bp / 1e4) if side == "buy" else bid * (1 - self.cap_bp / 1e4)
        order = {"symbol": symbol, "qty": str(qty), "side": side, "type": "limit", "time_in_force": "day",
                 "limit_price": f"{px:.2f}", "client_order_id": self._cid(symbol)}
        o = self.a.submit_order(order)
        if wait:
            o = self._wait(o["id"])
        return self._record(o, symbol, side, bid, ask, round(px, 2))

    def patient_limit(self, symbol: str, side: str, qty: float, wait_s: float = 20.0) -> Fill:
        """Limit near the middle of the bid and ask, day order; waits up to wait_s for a fill. The order may still be open when this
        returns: the caller must cancel it and confirm it is gone before sending anything else for the same stock."""
        bid, ask = self.quote(symbol)
        if not bid or not ask or ask <= bid:
            raise RuntimeError(f"no usable quote for {symbol}; patient order skipped (R17.9)")
        px = patient_price(bid, ask, side)
        order = {"symbol": symbol, "qty": str(qty), "side": side, "type": "limit", "time_in_force": "day",
                 "limit_price": f"{px:.2f}", "client_order_id": self._cid(symbol)}
        o = self.a.submit_order(order)
        o = self._wait(o["id"], timeout_s=wait_s)
        return self._record(o, symbol, side, bid, ask, round(px, 2))

    def notional_market(self, symbol: str, side: str, notional: float, wait: bool = True) -> Fill:
        """Fractional order by dollar amount (Alpaca accepts fractional only as market orders)."""
        bid, ask = self.quote(symbol)
        order = {"symbol": symbol, "notional": f"{notional:.2f}", "side": side, "type": "market", "time_in_force": "day",
                 "client_order_id": self._cid(symbol)}
        o = self.a.submit_order(order)
        if wait:
            o = self._wait(o["id"])
        return self._record(o, symbol, side, bid, ask, None)

    def bracket_buy(self, symbol: str, qty: int, take_profit_pct: float = 1.0, stop_loss_pct: float = 1.0, wait: bool = True) -> Fill:
        bid, ask = self.quote(symbol)
        if not bid or not ask:
            raise RuntimeError(f"no quote for {symbol}")
        px = ask * (1 + self.cap_bp / 1e4)
        order = {"symbol": symbol, "qty": str(qty), "side": "buy", "type": "limit", "time_in_force": "day", "limit_price": f"{px:.2f}",
                 "order_class": "bracket", "take_profit": {"limit_price": f"{ask * (1 + take_profit_pct / 100):.2f}"},
                 "stop_loss": {"stop_price": f"{bid * (1 - stop_loss_pct / 100):.2f}"}, "client_order_id": self._cid(symbol)}
        o = self.a.submit_order(order)
        if wait:
            o = self._wait(o["id"])
        return self._record(o, symbol, "buy", bid, ask, round(px, 2))

    def resting_limit_buy(self, symbol: str, qty: int, pct_below: float = 20.0) -> Fill:
        """A limit far below the market that will not fill (used to test breaker-triggered cancels)."""
        bid, ask = self.quote(symbol)
        px = bid * (1 - pct_below / 100)
        order = {"symbol": symbol, "qty": str(qty), "side": "buy", "type": "limit", "time_in_force": "day",
                 "limit_price": f"{px:.2f}", "client_order_id": self._cid(symbol)}
        o = self.a.submit_order(order)
        return self._record(o, symbol, "buy", bid, ask, round(px, 2))

    def market_exit(self, symbol: str) -> "Fill":
        """Close the whole position at market. Used when a marketable-limit exit did not fill: exits prioritize certainty."""
        bid, ask = self.quote(symbol)
        o = self.a.close_position(symbol)
        if o and o.get("id"):
            o = self._wait(o["id"])
        return self._record(o, symbol, "sell", bid, ask, None)

    # ----- overnight carry (live/carry.py): a protective stop that rests at the broker while nobody watches -----
    def protective_stop(self, symbol: str, qty: float, stop_px: float, wait_s: float = 10.0) -> dict:
        """A GTC stop-market SELL for a carried position. Returns {"ok", "id", "price", "status"}; ok only when the broker shows it resting
        (accepted / new / held). Anything else = not ok, and the caller sells at the close instead (no naked carry)."""
        cid = self._cid(symbol)[:43] + "-STOP"
        order = {"symbol": symbol, "qty": str(qty), "side": "sell", "type": "stop", "time_in_force": "gtc", "stop_price": f"{stop_px:.2f}",
                 "client_order_id": cid}
        try:
            o = self.a.submit_order(order)
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "id": None, "price": stop_px, "status": f"rejected: {str(e)[:160]}"}
        t0, st = time.time(), o.get("status")
        while st in (None, "pending_new") and time.time() - t0 < wait_s:
            time.sleep(0.5)
            o = self.a.get_order(o["id"])
            st = o.get("status")
        ok = st in ("new", "accepted", "held", "pending_new") and o.get("type") == "stop" and o.get("side") == "sell"
        return {"ok": bool(ok), "id": o.get("id"), "price": stop_px, "status": st, "client_order_id": o.get("client_order_id")}

    def cancel_stop(self, order_id: str, wait_s: float = 10.0) -> dict:
        """Cancel a carry stop and confirm it is gone. -> {"gone": bool, "filled": bool, "fill_price"}: a stop that filled before the cancel is
        reported as filled (the position is already closed at the broker)."""
        try:
            self.a.cancel_order(order_id)
        except Exception:  # noqa: BLE001   (an order that already filled or was cancelled refuses the cancel; read its state below)
            pass
        t0 = time.time()
        o = self.a.get_order(order_id)
        while o.get("status") not in ("canceled", "cancelled", "filled", "expired", "rejected") and time.time() - t0 < wait_s:
            time.sleep(0.5)
            o = self.a.get_order(order_id)
        st = o.get("status")
        return {"gone": st in ("canceled", "cancelled", "filled", "expired", "rejected"), "filled": st == "filled",
                "fill_price": float(o["filled_avg_price"]) if o.get("filled_avg_price") else None, "status": st, "order": o}

    def close_except(self, keep: set) -> list:
        """Close every position except `keep` (the carried names), one by one. Used by the close on a day with carries."""
        out = []
        for p in self.a.positions():
            if p.get("symbol") not in keep:
                out.append(self.a.close_position(p["symbol"]))
        return out

    def cancel_all(self) -> int:
        before = len(self.a.orders("open"))
        self.a.cancel_all_orders()
        time.sleep(1.0)
        return before - len(self.a.orders("open"))

    def flatten(self) -> list:
        return self.a.close_all_positions() or []

    def open_orders(self) -> list:
        return self.a.orders("open")

    def positions(self) -> list:
        return self.a.positions()
