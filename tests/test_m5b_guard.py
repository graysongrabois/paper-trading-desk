"""Order integrity guard and the runner's safety behaviors, with fakes (no network, no orders).

Each test plants one specific mistake and requires the system to catch it and leave evidence in the log."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pandas as pd
import pytest

from aise.clock import SimClock
from aise.costs.schedule import CostSchedule
from aise.engine import rules as R
from aise.engine.breakers import BreakerLimits, Breakers
from aise.engine.event_engine import EventEngine
from aise.eventlog import EventLog, read_log, verify_chain
from aise.live.guard import GuardLimits, Intent, OrderGuard
from aise.live.runner import DryExecutor, LiveExecutor, engine_positions, eod_flatten, is_late

T0 = datetime(2026, 11, 5, 15, 0, tzinfo=timezone.utc)


def fill(symbol="AAPL", side="buy", status="filled", px=100.0, qty=1.0, raw_symbol=None):
    return SimpleNamespace(order_id="o1", client_order_id="SANDBOX-r-AAPL-1", symbol=symbol, side=side, qty=qty, notional=px * qty, limit_price=px,
                           fill_price=px if status in ("filled", "partially_filled") else None, status=status, submitted_at=None, filled_at=None,
                           quote_bid=99.99, quote_ask=100.01, realized_half_spread_bp=1.0, slippage_vs_mid_bp=1.0,
                           raw={"symbol": raw_symbol or symbol, "side": side})


class FakeBroker:
    """A broker whose behavior each test can bend: wrong symbol, over-fill, phantom position, resting order."""

    def __init__(self, **kw):
        self.kw = kw
        self.pos: dict[str, float] = {}
        self.open: list[dict] = []
        self.sent, self.flattened, self.cancelled = [], 0, 0
        self.a = SimpleNamespace(cancel_order=lambda oid: None, get_order=lambda oid: {"status": "canceled"})

    def quote_full(self, s):
        return self.kw.get("bid", 99.99), self.kw.get("ask", 100.01), self.kw.get("qt", T0)

    def positions(self):
        return [{"symbol": s, "qty": str(q)} for s, q in self.pos.items() if q]

    def open_orders(self):
        return list(self.open)

    def marketable_limit(self, s, side, qty):
        self.sent.append((side, s, qty))
        got = self.kw.get("wrong_symbol", s)
        fq = qty * self.kw.get("overfill", 1)
        if side == "buy":
            self.pos[got] = self.pos.get(got, 0) + fq
        else:
            self.pos[s] = max(0.0, self.pos.get(s, 0) - fq)
        return fill(s, side, qty=fq, raw_symbol=got)

    def market_exit(self, s):
        self.pos.pop(s, None)
        return fill(s, "sell")

    def cancel_all(self):
        self.cancelled += 1
        n = len(self.open)
        self.open = []
        return n

    def flatten(self):
        self.flattened += 1
        out = list(self.pos)
        self.pos = {}
        return out


def rig(tmp_path, status="RUNNING", watch=("AAPL", "MSFT"), dry=False, limits=None, **bk):
    clock = SimClock(T0)
    log = EventLog("g", clock, root=tmp_path, code_hash_value="x", fsync=False)
    br = Breakers(BreakerLimits(), clock)
    broker = FakeBroker(**bk)
    ex = DryExecutor(br, log, 1.0, quote_fn=broker.quote_full) if dry else LiveExecutor(broker, br, log, 1.0)
    br.on_trip = ex.on_trip
    state = {"status": status, "watch": list(watch)}
    guard = OrderGuard(log, clock, limits or GuardLimits(), declared_qty=1.0, watchlist=lambda: state["watch"], console_status=lambda: state["status"],
                       book=ex.book, broker=None if dry else broker, on_violation=lambda n, d: br.trip(n, "every critical check passes", d))
    ex.guard = guard
    return ex, br, broker, guard, log, state, clock


def records(log, rtype):
    return [r["payload"] for r in read_log(log.path) if r["record_type"] == rtype]


def failed(log, stage="pre_trade"):
    return [c["name"] for r in records(log, "check") if r["stage"] == stage for c in r["checks"] if not c["ok"]]


def ctx(ex, bar="2026-11-05 15:00:00+00:00", reason="SIGNAL"):
    ex.set_context(decision_id="decision_1", bar_time=bar, rule_id="ma_5_20", reason=reason)


# ---------------- the normal path leaves a complete trail ----------------

def test_clean_round_trip_passes_every_check_and_logs_them(tmp_path):
    ex, br, broker, guard, log, state, clock = rig(tmp_path)
    ctx(ex)
    assert ex.buy("AAPL", 100.0, None) == 100.0
    assert guard.reconcile({"AAPL": 1})
    ctx(ex, bar="2026-11-05 15:05:00+00:00", reason="EXIT_RULE")
    assert ex.sell("AAPL", 100.0, None) == 100.0
    assert guard.reconcile({})
    assert not br.state.halted and broker.sent == [("buy", "AAPL", 1.0), ("sell", "AAPL", 1.0)]
    checks = records(log, "check")
    assert [c["stage"] for c in checks] == ["pre_trade", "post_trade", "pre_trade", "post_trade"] and all(c["passed"] for c in checks)
    ex_recs = records(log, "execution")
    assert all(e["decision_id"] == "decision_1" and e["symbol"] == e["intended_symbol"] for e in ex_recs)
    assert [r["status"] for r in records(log, "reconcile")] == ["OK", "OK"]
    verify_chain(log.path)


# ---------------- planted mistakes: each must be caught, blocked or halted, and recorded ----------------

def test_broker_buys_the_wrong_stock_halts_and_flattens(tmp_path):
    ex, br, broker, guard, log, state, clock = rig(tmp_path, wrong_symbol="MSFT")
    ctx(ex)
    ex.buy("AAPL", 100.0, None)
    assert br.state.halted and br.state.halt_reason == "integrity_violation"
    assert "broker_symbol_is_intended" in failed(log, "post_trade")
    assert broker.flattened >= 1 and broker.pos == {} and ex.held_qty == {}
    assert records(log, "breaker")[0]["action_taken"] == "halt+cancel_open_orders+flatten"


def test_overfill_is_caught(tmp_path):
    ex, br, broker, guard, log, state, clock = rig(tmp_path, overfill=5)
    ctx(ex)
    ex.buy("AAPL", 100.0, None)
    assert br.state.halted and "filled_qty_not_above_intended" in failed(log, "post_trade") and broker.pos == {}


def test_oversize_order_is_blocked_before_it_is_sent(tmp_path):
    ex, br, broker, guard, log, state, clock = rig(tmp_path)
    ex.qty = 50.0  # a bug upstream asks for 50 shares; the declared size is 1
    ctx(ex)
    assert ex.buy("AAPL", 100.0, None) is None
    assert broker.sent == [] and br.state.halted
    assert {"qty_is_declared", "notional_under_cap"} <= set(failed(log))


def test_duplicate_order_in_the_same_bar_is_blocked(tmp_path):
    ex, br, broker, guard, log, state, clock = rig(tmp_path)
    ctx(ex)
    assert ex.buy("AAPL", 100.0, None)
    ex.held_qty.clear()  # pretend upstream forgot it already bought
    broker.pos.clear()
    ctx(ex)
    assert ex.buy("AAPL", 100.0, None) is None
    assert len(broker.sent) == 1 and "one_action_per_symbol_per_bar" in failed(log)


def test_buying_what_is_already_held_and_selling_what_is_not_are_blocked(tmp_path):
    ex, br, broker, guard, log, state, clock = rig(tmp_path)
    ctx(ex)
    ex.buy("AAPL", 100.0, None)
    ctx(ex, bar="b2")
    assert ex.buy("AAPL", 100.0, None) is None and "side_consistent_with_book" in failed(log)
    ex2, br2, broker2, guard2, log2, _, _ = rig(tmp_path / "b")
    ctx(ex2, reason="EXIT_RULE")
    assert ex2.sell("MSFT", 100.0, None) is None and broker2.sent == [] and "side_consistent_with_book" in failed(log2)


def test_stock_not_on_the_watchlist_and_stopped_console_are_blocked(tmp_path):
    ex, br, broker, guard, log, state, clock = rig(tmp_path)
    ctx(ex)
    assert ex.buy("TSLA", 100.0, None) is None and broker.sent == [] and "symbol_on_watchlist" in failed(log)
    ex2, br2, broker2, guard2, log2, _, _ = rig(tmp_path / "b", status="STOPPED")
    ctx(ex2)
    assert ex2.buy("AAPL", 100.0, None) is None and broker2.sent == [] and "console_allows" in failed(log2) and br2.state.halted


@pytest.mark.parametrize("bk,name", [({"bid": 99.0, "ask": 101.0}, "spread_under_cap"), ({"bid": 104.99, "ask": 105.01}, "price_near_decision"),
                                     ({"qt": T0 - timedelta(minutes=5)}, "quote_fresh"), ({"bid": None, "ask": None}, "quote_present")])
def test_bad_quotes_skip_the_order_without_halting(tmp_path, bk, name):
    ex, br, broker, guard, log, state, clock = rig(tmp_path, **bk)
    ctx(ex)
    assert ex.buy("AAPL", 100.0, None) is None
    assert broker.sent == [] and name in failed(log) and not br.state.halted


def test_phantom_position_or_resting_order_fails_reconcile_and_halts(tmp_path):
    ex, br, broker, guard, log, state, clock = rig(tmp_path)
    broker.pos["NVDA"] = 3.0  # the broker holds something we never bought
    assert not guard.reconcile({})
    assert br.state.halted and records(log, "reconcile")[-1]["status"] == "MISMATCH" and broker.pos == {}
    ex2, br2, broker2, guard2, log2, _, _ = rig(tmp_path / "b")
    broker2.open = [{"symbol": "AAPL", "id": "x"}]
    assert not guard2.reconcile({}) and br2.state.halted and broker2.open == []
    ex3, br3, broker3, guard3, log3, _, _ = rig(tmp_path / "c")
    assert not guard3.reconcile({"AAPL": 1}) and br3.state.halted  # the engine thinks it holds a stock the book does not


def test_forced_exit_goes_out_even_on_a_bad_quote(tmp_path):
    ex, br, broker, guard, log, state, clock = rig(tmp_path)
    ctx(ex)
    ex.buy("AAPL", 100.0, None)
    broker.kw.update(bid=None, ask=None)
    ctx(ex, bar="EOD", reason="EOD_FLATTEN")
    assert ex.sell("AAPL", 100.0, None) is not None and broker.positions() == []


def test_any_breaker_halt_flattens(tmp_path):
    ex, br, broker, guard, log, state, clock = rig(tmp_path)
    ctx(ex)
    ex.buy("AAPL", 100.0, None)
    br.trip("max_orders_per_min", 20, 21)
    assert broker.pos == {} and ex.held_qty == {} and br.state.exposure == {}


def test_eod_flatten_goes_through_the_books(tmp_path):
    ex, br, broker, guard, log, state, clock = rig(tmp_path)
    eng = EventEngine(R.ma_cross(5, 20), track="5min", schedule=CostSchedule.flat(3.0), clock=clock, log=log, executor=ex, live=True)
    ctx(ex)
    ex.buy("AAPL", 100.0, None)
    eng._slot("AAPL").position, eng._slot("AAPL").last_close = 1, 101.0
    out = eod_flatten(eng, ex, guard, "2026-11-05")
    assert out["sold_through_books"] == ["AAPL"] and broker.pos == {} and engine_positions(eng) == {}
    assert br.state.realized_pnl_today == 0.0 and br.state.exposure == {} and not br.state.halted
    assert records(log, "reconcile")[-1]["status"] == "OK"


def test_late_bar_is_decided_and_logged_but_never_traded(tmp_path):
    assert is_late(T0 + timedelta(seconds=200), pd.Timestamp(T0)) and not is_late(T0 + timedelta(seconds=40), pd.Timestamp(T0))
    ex, br, broker, guard, log, state, clock = rig(tmp_path)
    eng = EventEngine(R.ma_cross(5, 20), track="5min", schedule=CostSchedule.flat(3.0), clock=clock, log=log, executor=ex, breakers=br, live=True)
    eng.orders_enabled = False
    st = eng._slot("AAPL")
    eng._live_execute(st, "AAPL", pd.Timestamp(T0) - pd.Timedelta(minutes=6), pd.Timestamp(T0), 100.0, "BUY", 1.0)
    assert broker.sent == [] and st.position == 0
    assert any(h.get("stage") == "deadline_miss_no_order" for h in records(log, "health"))


def test_dry_run_runs_the_same_checks_and_sends_nothing(tmp_path):
    ex, br, broker, guard, log, state, clock = rig(tmp_path, dry=True)
    ctx(ex)
    assert ex.buy("AAPL", 100.0, None) == 100.0 and broker.sent == []
    assert guard.reconcile({"AAPL": 1})
    names = [c["name"] for c in records(log, "check")[0]["checks"]]
    assert "price_near_decision" in names and "broker_checks_skipped_dry_run" in names
