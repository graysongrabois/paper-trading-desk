"""Overnight carry through the runner's real main loop in PAPER mode against a fake broker that keeps positions and orders across "days".
Pins the broker side: the protective stop rests at the broker before the close, the guard accepts exactly that resting order, the close spares
the carried name, the next launch adopts it only when the broker and the ledger agree, the rule's exit cancels the stop before selling, a stop
that filled overnight is noticed, and an unknown position still refuses the start."""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS

import pandas as pd
import pytest

from aise.live import broker as BK
from aise.live import carry as CY
from aise.live import console as C
from aise.live import runner as R
from test_overnight_carry_loop import DOWN, UP, World, Stop, console, day1_plan, setup

LAG = 5


class FakeBroker:
    """Positions and orders that persist between runner processes (one object for the whole test)."""

    def __init__(self):
        self.pos: dict[str, float] = {}
        self.orders: dict[str, dict] = {}
        self.px = 100.0
        self.a = NS(cancel_order=self._cancel, get_order=lambda i: self.orders[i])
        self.log: list = []

    def _fill(self, symbol, side, qty, px):
        oid = uuid.uuid4().hex
        o = {"id": oid, "client_order_id": f"SANDBOX-x-{symbol}", "symbol": symbol, "side": side, "type": "limit", "qty": str(qty), "filled_qty": str(qty),
             "filled_avg_price": str(px), "status": "filled", "submitted_at": datetime.now(tz=timezone.utc).isoformat()}
        self.orders[oid] = o
        self.pos[symbol] = self.pos.get(symbol, 0.0) + (qty if side == "buy" else -qty)
        if abs(self.pos[symbol]) < 1e-9:
            self.pos.pop(symbol)
        self.log.append((side, symbol))
        return BK.Fill(oid, o["client_order_id"], symbol, side, qty, px * qty, px, px, "filled", o["submitted_at"], o["submitted_at"], px - 0.01, px + 0.01, 1.0, 0.0, o)

    def _cancel(self, oid):
        o = self.orders.get(oid)
        if o and o["status"] in ("new", "accepted"):
            o["status"] = "canceled"

    # PaperBroker surface used by the executor and the guard
    def quote_full(self, s):
        return self.px - 0.01, self.px + 0.01, datetime.now(tz=timezone.utc)

    def marketable_limit(self, symbol, side, qty, wait=True):
        return self._fill(symbol, side, float(qty), self.px)

    def market_exit(self, symbol):
        return self._fill(symbol, "sell", self.pos.get(symbol, 0.0), self.px)

    def positions(self):
        return [{"symbol": s, "qty": str(q)} for s, q in self.pos.items()]

    def open_orders(self):
        return [o for o in self.orders.values() if o["status"] in ("new", "accepted")]

    def cancel_all(self):
        n = len(self.open_orders())
        for o in self.open_orders():
            o["status"] = "canceled"
        return n

    def flatten(self):
        out = [self._fill(s, "sell", q, self.px) for s, q in list(self.pos.items())]
        return out

    def protective_stop(self, symbol, qty, stop_px, wait_s=10.0):
        oid = uuid.uuid4().hex
        self.orders[oid] = {"id": oid, "client_order_id": f"SANDBOX-x-{symbol}-STOP", "symbol": symbol, "side": "sell", "type": "stop", "qty": str(qty),
                            "stop_price": str(stop_px), "status": "accepted", "filled_qty": "0"}
        return {"ok": True, "id": oid, "price": stop_px, "status": "accepted"}

    def cancel_stop(self, oid, wait_s=10.0):
        self._cancel(oid)
        st = self.orders[oid]["status"]
        return {"gone": st in ("canceled", "filled"), "filled": st == "filled", "fill_price": float(self.orders[oid].get("filled_avg_price") or 0) or None, "status": st}

    def close_except(self, keep):
        return [self._fill(s, "sell", q, self.px) for s, q in list(self.pos.items()) if s not in keep]

    def fill_stop_overnight(self, symbol, px):
        o = next(o for o in self.open_orders() if o["symbol"] == symbol and o["type"] == "stop")
        o.update(status="filled", filled_avg_price=str(px), filled_qty=o["qty"])
        self.pos.pop(symbol, None)


def go_live(tmp_path, monkeypatch, plan, fb, *, path=UP, cycles=40):
    w = World(tmp_path, plan, cycles, path)
    now = lambda: datetime.now(tz=timezone.utc)      # noqa: E731
    fake_a = NS(creds=None, clock=w.clock, bars=w.bars, latest_quotes=lambda syms, **k: {s: {"t": now().isoformat()} for s in syms})
    orig_sleep = w.sleep

    def sleep(s):
        orig_sleep(s)
        fb.px = w.px
    w.sleep = sleep
    monkeypatch.setattr(R, "Alpaca", lambda: fake_a)
    monkeypatch.setattr(R, "assert_paper", lambda c: None)
    monkeypatch.setattr(R, "Registry", lambda: NS(add_run=lambda *a, **k: None, declaration_hash=lambda n: "d"))
    monkeypatch.setattr(R, "PaperBroker", lambda *a, **k: fb)
    monkeypatch.setattr(R, "in_regular_hours", lambda t: True)
    monkeypatch.setattr(R, "is_late", lambda *a, **k: False)
    monkeypatch.setattr(R, "auto_audit", lambda *a, **k: None)
    monkeypatch.setattr(R.time, "sleep", w.sleep)
    import aise.regime as RG

    monkeypatch.setattr(RG, "LiveRegime", lambda a: NS(ensure=lambda syms: False, context=lambda s, t: {}, last_error=None))
    before = {p.name for p in tmp_path.iterdir()}
    try:
        R.main(["--rule", "ma_5_20", "--poll", "0.01", "--finalize-lag", str(LAG), "--allow-carry"])
        w.ended = "returned"
    except Stop:
        w.ended = "cycles"
    w.run = next(tmp_path / n for n in sorted({p.name for p in tmp_path.iterdir()} - before) if n.startswith("sandbox_"))
    return w


def stages(w, stage):
    return [json.loads(x)["payload"] for x in (w.run / "events.jsonl").read_text().splitlines()
            if json.loads(x)["record_type"] == "health" and json.loads(x)["payload"].get("stage") == stage]


def recs(w, kind):
    return [json.loads(x)["payload"] for x in (w.run / "events.jsonl").read_text().splitlines() if json.loads(x)["record_type"] == kind]


def day1(tmp_path, monkeypatch, fb):
    w = go_live(tmp_path, monkeypatch, day1_plan(), fb)
    w.run.rename(w.run.with_name(w.run.name + "_day1"))
    w.run = w.run.with_name(w.run.name + "_day1")
    return w


def test_paper_day_one_keeps_the_stock_with_a_resting_stop_and_every_reconcile_is_clean(tmp_path, monkeypatch):
    setup(tmp_path, monkeypatch)
    fb = FakeBroker()
    w = day1(tmp_path, monkeypatch, fb)
    assert w.ended == "returned" and fb.pos == {"AAA": 1.0}
    rest = fb.open_orders()
    assert len(rest) == 1 and rest[0]["type"] == "stop" and rest[0]["symbol"] == "AAA"
    led = json.loads((tmp_path / "console" / "carry.json").read_text())
    assert led["AAA"]["stop_id"] == rest[0]["id"]
    rc = recs(w, "reconcile")
    assert rc and all(r["status"] == "OK" for r in rc), [r for r in rc if r["status"] != "OK"]
    assert not stages(w, "halted") and not stages(w, "flatten_all")


def test_paper_day_two_adopts_from_the_broker_and_sells_by_the_rule_after_cancelling_the_stop(tmp_path, monkeypatch):
    setup(tmp_path, monkeypatch)
    fb = FakeBroker()
    day1(tmp_path, monkeypatch, fb)

    def plan(w):
        if w.k == 0:
            console("WATCHLIST_SET", {"symbols": ["BBB"], "checks": {}})
            console("START")
    w2 = go_live(tmp_path, monkeypatch, plan, fb, path=DOWN, cycles=45)
    assert stages(w2, "carry_adopted")[0]["slots"]["AAA"]["sessions_carried"] == 1
    assert stages(w2, "carry_stop_released") and "AAA" not in fb.pos and not fb.open_orders()
    sells = [e for e in recs(w2, "execution") if e["side"] == "SELL" and e["symbol"] == "AAA"]
    assert len(sells) == 1 and sells[0]["reason"] == "EXIT_RULE"
    assert all(r["status"] == "OK" for r in recs(w2, "reconcile")) and not stages(w2, "halted")


def test_a_stop_that_filled_overnight_is_noticed_and_the_day_starts_flat(tmp_path, monkeypatch):
    setup(tmp_path, monkeypatch)
    fb = FakeBroker()
    day1(tmp_path, monkeypatch, fb)
    fb.fill_stop_overnight("AAA", 95.0)

    def plan(w):
        if w.k == 0:
            console("WATCHLIST_SET", {"symbols": ["BBB"], "checks": {}})
            console("START")
    w2 = go_live(tmp_path, monkeypatch, plan, fb, path=DOWN, cycles=10)
    ad = stages(w2, "carry_adopted")[0]
    assert ad["slots"] == {} and ad["closed"] == ["AAA"] and not stages(w2, "refused_not_flat")


def test_a_position_the_ledger_does_not_know_refuses_the_start_and_touches_nothing(tmp_path, monkeypatch):
    setup(tmp_path, monkeypatch)
    fb = FakeBroker()
    day1(tmp_path, monkeypatch, fb)
    fb.pos["ZZZ"] = 1.0                                             # someone bought ZZZ by hand overnight

    def plan(w):
        if w.k == 0:
            console("WATCHLIST_SET", {"symbols": ["BBB"], "checks": {}})
            console("START")
    w2 = go_live(tmp_path, monkeypatch, plan, fb, path=DOWN, cycles=10)
    assert w2.ended == "returned" and stages(w2, "refused_not_flat") and "ZZZ" in stages(w2, "refused_not_flat")[0]["why"]
    assert fb.pos == {"AAA": 1.0, "ZZZ": 1.0} and len(fb.open_orders()) == 1        # nothing sold, the stop still rests


def test_a_safety_stop_that_fills_during_the_day_is_booked_and_nothing_halts(tmp_path, monkeypatch):
    setup(tmp_path, monkeypatch)
    fb = FakeBroker()
    box = {}

    def plan(w):
        if w.k == 0:
            console("WATCHLIST_SET", {"symbols": ["AAA"], "checks": {}})
            console("START")
        if fb.open_orders() and "filled" not in box:            # the safety stop is resting: the price falls through it
            box["filled"] = w.k
            fb.fill_stop_overnight("AAA", 98.0)
    w = go_live(tmp_path, monkeypatch, plan, fb, cycles=30)
    assert box and stages(w, "carry_stop_filled") and stages(w, "safety_stop_sold")
    assert not stages(w, "halted") and all(r["status"] == "OK" for r in recs(w, "reconcile")) and "AAA" not in fb.pos
