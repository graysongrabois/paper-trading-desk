"""Quote retry ("check again in a few seconds", not "wait five minutes") and the optional patient entry, with fakes (no network).
The invariant under test throughout: one decision can never leave two live buy orders, and nothing is bought without a passed check."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from aise.clock import SimClock
from aise.engine.breakers import BreakerLimits, Breakers
from aise.eventlog import EventLog, read_log
from aise.live.broker import patient_price
from aise.live.guard import GuardLimits, OrderGuard
from aise.live.runner import DryExecutor, LiveExecutor

T0 = datetime(2026, 11, 5, 15, 0, tzinfo=timezone.utc)
GOOD = (99.99, 100.01)          # 1 bp half-spread
WIDE = (99.50, 100.50)          # 50 bp half-spread: over the 10 bp cap
FAR = (102.99, 103.01)          # 3% away from the decision price: not a quote-quality problem


def fill(symbol="AAPL", side="buy", status="filled", px=100.01, qty=1.0, oid="o1", limit=100.02):
    return SimpleNamespace(order_id=oid, client_order_id="c-" + oid, symbol=symbol, side=side, qty=qty, notional=px * qty, limit_price=limit,
                           fill_price=px if status in ("filled", "partially_filled") else None, status=status, submitted_at=None, filled_at=None,
                           quote_bid=GOOD[0], quote_ask=GOOD[1], realized_half_spread_bp=1.0, slippage_vs_mid_bp=0.0, raw={"symbol": symbol, "side": side})


class FakeOrders:
    """Stands in for the broker's order book: what get_order says after a cancel."""

    def __init__(self, after_cancel):
        self.after_cancel, self.cancelled = after_cancel, []

    def cancel_order(self, oid):
        self.cancelled.append(oid)

    def get_order(self, oid):
        return dict(self.after_cancel)


class FakeBroker:
    def __init__(self, quotes, patient_status="new", after_cancel=None):
        self.quotes = list(quotes)           # one (bid, ask) per look; the last one repeats
        self.patient_status = patient_status
        self.a = FakeOrders(after_cancel or {"status": "canceled", "filled_qty": "0"})
        self.sent = []                       # every order that reached the "broker"
        self._pos = {}

    def quote_full(self, s):
        q = self.quotes.pop(0) if len(self.quotes) > 1 else self.quotes[0]
        return (q[0], q[1], T0) if q else (None, None, None)

    def patient_limit(self, s, side, qty, wait_s=20.0):
        self.sent.append(("patient", side))
        f = fill(s, side, self.patient_status, px=100.00, qty=qty if self.patient_status == "filled" else 0.0, oid="p1", limit=100.00)
        if self.patient_status == "filled":
            self._pos[s] = qty
        return f

    def marketable_limit(self, s, side, qty):
        self.sent.append(("cross", side))
        self._pos[s] = qty if side == "buy" else 0.0
        return fill(s, side, "filled", qty=qty, oid="m1")

    def positions(self):
        return [{"symbol": s, "qty": str(q)} for s, q in self._pos.items() if q]

    def open_orders(self):
        return []

    def cancel_all(self):
        return 0

    def flatten(self):
        return []


def make(tmp_path, broker=None, dry_quotes=None, entry="cross"):
    clock = SimClock(T0)
    log = EventLog("t", clock, root=tmp_path, code_hash_value="x", fsync=False)
    violations = []
    br = Breakers(BreakerLimits(), clock)
    if broker is not None:
        ex = LiveExecutor(broker, br, log)
    else:
        qs = list(dry_quotes)
        ex = DryExecutor(br, log, quote_fn=lambda s: ((lambda q: (q[0], q[1], T0) if q else (None, None, None))(qs.pop(0) if len(qs) > 1 else qs[0])))
    ex.guard = OrderGuard(log, clock, GuardLimits(), declared_qty=1.0, watchlist=lambda: ["AAPL"], console_status=lambda: "RUNNING", book=ex.book,
                          broker=broker, on_violation=lambda n, d: violations.append((n, d)))
    ex.entry_mode, ex.patient_wait_s = entry, 0.01
    return ex, log, violations


def recs(log, rtype):
    return [r["payload"] for r in read_log(log.path) if r["record_type"] == rtype]


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    monkeypatch.setattr("aise.live.runner.time.sleep", lambda s: None)


def ctx(ex, bar="2026-11-05T14:55:00+00:00"):
    ex.set_context(decision_id="d1", bar_time=bar, rule_id="ma_5_20", reason="SIGNAL")


# ------------------------------------------------------------------ retry, don't skip
def test_a_bad_quote_is_looked_at_again_and_the_order_goes_ahead_when_it_recovers(tmp_path):
    b = FakeBroker([WIDE, WIDE, GOOD])
    ex, log, v = make(tmp_path, b)
    ctx(ex)
    assert ex.buy("AAPL", 100.0, None) == 100.01
    checks = recs(log, "check")
    pre = [c for c in checks if c["stage"] == "pre_trade"]
    assert [c["passed"] for c in pre] == [False, False, True] and [c.get("attempt", 0) for c in pre] == [0, 1, 2]
    assert b.sent == [("cross", "buy")] and ex.held_qty == {"AAPL": 1.0} and not v
    assert any(h.get("stage") == "quote_retry_passed" for h in recs(log, "health"))


def test_a_quote_that_stays_bad_gives_up_after_the_declared_number_of_looks_and_sends_nothing(tmp_path):
    b = FakeBroker([WIDE])
    ex, log, v = make(tmp_path, b)
    ctx(ex)
    assert ex.buy("AAPL", 100.0, None) is None
    assert len([c for c in recs(log, "check") if c["stage"] == "pre_trade"]) == ex.retry_tries + 1
    assert b.sent == [] and ex.held_qty == {} and not v
    ctx(ex, bar="2026-11-05T15:00:00+00:00")           # the next bar may try again: nothing was marked as acted
    b.quotes = [GOOD]
    assert ex.buy("AAPL", 100.0, None) == 100.01


def test_a_price_that_ran_away_is_not_retried(tmp_path):
    b = FakeBroker([FAR, GOOD])
    ex, log, v = make(tmp_path, b)
    ctx(ex)
    assert ex.buy("AAPL", 100.0, None) is None
    assert len([c for c in recs(log, "check") if c["stage"] == "pre_trade"]) == 1 and b.sent == []


def test_a_critical_failure_is_never_retried(tmp_path):
    b = FakeBroker([GOOD])
    ex, log, v = make(tmp_path, b)
    ctx(ex)
    assert ex.buy("MSFT", 100.0, None) is None           # not on the watchlist
    assert len([c for c in recs(log, "check") if c["stage"] == "pre_trade"]) == 1 and b.sent == []
    assert len(v) == 1 and "symbol_on_watchlist" in v[0][1]["failed"]


def test_retry_cannot_be_used_to_act_twice_on_one_bar(tmp_path):
    b = FakeBroker([GOOD])
    ex, log, v = make(tmp_path, b)
    ctx(ex)
    assert ex.buy("AAPL", 100.0, None) == 100.01
    ex.held_qty.clear()
    b._pos.clear()                                       # pretend the book forgot: the per-bar rule must still refuse a second buy
    ctx(ex)
    assert ex.buy("AAPL", 100.0, None) is None
    assert b.sent == [("cross", "buy")] and any("one_action_per_symbol_per_bar" in x[1]["failed"] for x in v)


def test_dry_run_retries_too(tmp_path):
    ex, log, v = make(tmp_path, dry_quotes=[None, WIDE, GOOD])
    ctx(ex)
    assert ex.buy("AAPL", 100.0, None) == 100.0
    assert [c["passed"] for c in recs(log, "check")] == [False, False, True]
    e = recs(log, "execution")
    assert len(e) == 1 and e[0]["status"] == "not_sent" and e[0]["quote_ask"] == GOOD[1]


# ------------------------------------------------------------------ patient entry
def test_patient_order_that_fills_is_the_only_order(tmp_path):
    b = FakeBroker([GOOD], patient_status="filled")
    ex, log, v = make(tmp_path, b, entry="patient")
    ctx(ex)
    assert ex.buy("AAPL", 100.0, None) == 100.00
    e = recs(log, "execution")
    assert b.sent == [("patient", "buy")] and len(e) == 1 and e[0]["order_type"] == "patient_limit" and e[0]["status"] == "filled"
    assert ex.held_qty == {"AAPL": 1.0} and not v


def test_patient_order_unfilled_and_confirmed_cancelled_then_crosses_once(tmp_path):
    b = FakeBroker([GOOD], patient_status="new", after_cancel={"status": "canceled", "filled_qty": "0"})
    ex, log, v = make(tmp_path, b, entry="patient")
    ctx(ex)
    assert ex.buy("AAPL", 100.0, None) == 100.01
    e = recs(log, "execution")
    assert b.sent == [("patient", "buy"), ("cross", "buy")] and b.a.cancelled == ["p1"]
    assert [(x["order_type"], x["status"]) for x in e] == [("patient_limit", "cancelled_unfilled"), ("marketable_limit", "filled")]
    assert ex.held_qty == {"AAPL": 1.0} and not v
    assert any(h.get("stage") == "patient_cross_check" and h["ok"] for h in recs(log, "health"))


def test_patient_order_whose_cancel_is_not_confirmed_sends_nothing_else(tmp_path):
    b = FakeBroker([GOOD], patient_status="new", after_cancel={"status": "pending_cancel", "filled_qty": "0"})
    ex, log, v = make(tmp_path, b, entry="patient")
    ctx(ex)
    assert ex.buy("AAPL", 100.0, None) is None
    assert b.sent == [("patient", "buy")] and ex.held_qty == {}
    assert any(h.get("stage") == "patient_cancel_unconfirmed" for h in recs(log, "health"))


def test_patient_order_that_fills_during_the_cancel_is_adopted_not_doubled(tmp_path):
    b = FakeBroker([GOOD], patient_status="new", after_cancel={"status": "filled", "filled_qty": "1", "filled_avg_price": "100.00"})
    ex, log, v = make(tmp_path, b, entry="patient")
    ctx(ex)
    assert ex.buy("AAPL", 100.0, None) == 100.00
    assert b.sent == [("patient", "buy")] and ex.held_qty == {"AAPL": 1.0}
    assert [x["order_type"] for x in recs(log, "execution")] == ["patient_limit"]


def test_patient_order_unfilled_and_the_quote_has_gone_bad_does_not_chase(tmp_path):
    b = FakeBroker([GOOD, WIDE], patient_status="new")
    ex, log, v = make(tmp_path, b, entry="patient")
    ctx(ex)
    assert ex.buy("AAPL", 100.0, None) is None
    assert b.sent == [("patient", "buy")] and ex.held_qty == {}
    assert any(h.get("stage") == "patient_cross_check" and not h["ok"] for h in recs(log, "health"))


def test_patient_submit_error_sends_nothing_else(tmp_path):
    b = FakeBroker([GOOD])
    b.patient_limit = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("timeout"))
    ex, log, v = make(tmp_path, b, entry="patient")
    ctx(ex)
    assert ex.buy("AAPL", 100.0, None) is None and b.sent == [] and ex.held_qty == {}


def test_dry_run_patient_probe_is_recorded_and_changes_no_pretend_fill(tmp_path):
    ex, log, v = make(tmp_path, dry_quotes=[(99.98, 100.02), (99.97, 100.00)], entry="patient")
    ex.patient_wait_s = 5.0
    ctx(ex)
    assert ex.buy("AAPL", 100.0, None) == 100.0
    p = recs(log, "execution")[0]["patient_probe"]
    assert p["limit"] == 100.00 and p["would_fill"] is True and p["saving_bp_if_filled"] == pytest.approx(2.0, abs=0.01)


def test_patient_price_never_crosses_the_middle():
    assert patient_price(100.00, 100.03, "buy") == 100.01 and patient_price(100.00, 100.03, "sell") == 100.02
    assert patient_price(100.00, 100.01, "buy") == 100.00 and patient_price(100.00, 100.01, "sell") == 100.01     # one-cent spread: join our own side
    assert patient_price(100.00, 100.02, "buy") == 100.01 and patient_price(100.00, 100.02, "sell") == 100.01
    for bid, ask in [(54.21, 54.26), (301.10, 301.45), (19.99, 20.00)]:
        assert bid <= patient_price(bid, ask, "buy") <= (bid + ask) / 2 + 1e-9
        assert (bid + ask) / 2 - 1e-9 <= patient_price(bid, ask, "sell") <= ask
