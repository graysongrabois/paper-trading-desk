"""M5b: fault injection for the hard breakers (R17.5) and the paper-only guard, no network."""
from datetime import datetime, timedelta, timezone

import pytest

from aise.clock import SimClock
from aise.engine.breakers import BreakerLimits, Breakers
from aise.secrets import Credentials, PaperGuardError, assert_paper

T0 = datetime(2026, 11, 3, 15, 0, tzinfo=timezone.utc)


class FakeExecutor:
    def __init__(self):
        self.cancelled = 0
        self.flattened = 0
        self.open_orders = 3

    def on_trip(self, name, rec):
        self.cancelled += self.open_orders
        self.open_orders = 0
        if "flatten" in rec["action_taken"]:
            self.flattened += 1


def make(limits=None):
    clock = SimClock(T0)
    ex = FakeExecutor()
    b = Breakers(limits or BreakerLimits(), clock, on_trip=ex.on_trip)
    return b, clock, ex


def test_runaway_order_loop_halts_and_cancels():
    b, clock, ex = make()
    allowed = 0
    for i in range(1000):
        clock.advance_to(T0 + timedelta(milliseconds=50 * i))
        if b.allow_order(f"S{i % 7}", 10.0):
            allowed += 1
        else:
            break
    assert b.state.halted and b.state.halt_reason in ("max_orders_per_min", "max_orders_per_symbol_per_min")
    assert allowed <= 20
    assert ex.cancelled == 3
    assert (b.state.halted_at - T0).total_seconds() <= 1.0  # well inside the 2 s declared reaction time


def test_oversize_order_is_refused():
    b, clock, ex = make()
    assert not b.allow_order("AAPL", 20000.0)  # 10x the exposure cap
    assert b.state.halt_reason == "max_gross_exposure" and ex.cancelled == 3


def test_symbol_concentration():
    b, clock, ex = make()
    assert b.allow_order("AAPL", 500.0)
    b.note_fill("AAPL", "BUY", 500.0)
    clock.advance_to(T0 + timedelta(seconds=20))
    assert not b.allow_order("AAPL", 500.0)  # 1000 > 800 per symbol
    assert b.state.halt_reason == "max_symbol_exposure"


def test_loss_sequence_trips_daily_then_cumulative():
    b, clock, ex = make()
    for i in range(4):
        clock.advance_to(T0 + timedelta(seconds=15 * i))
        assert b.allow_order("X", 100.0)
        b.note_fill("X", "BUY", 100.0)
        b.note_fill("X", "SELL", 100.0, realized_pnl=-40.0)
        if b.state.halted:
            break
    assert b.state.halted and b.state.halt_reason == "daily_loss_limit"
    assert b.state.realized_pnl_today <= -100
    # manual reset, next day, keep bleeding -> cumulative stop
    b.reset("test")
    clock.advance_to(T0 + timedelta(days=1))
    b.note_fill("X", "SELL", 0.0, realized_pnl=-90.0)
    assert b.state.halted and b.state.halt_reason == "cumulative_loss_stop"


def test_stalled_feed_pauses_and_flattens():
    b, clock, ex = make()
    b.note_quote("AAPL", T0)
    clock.advance_to(T0 + timedelta(seconds=31))
    b.check_feed("AAPL")
    assert b.state.halted and b.state.halt_reason == "stale_feed" and ex.flattened == 1


def test_killed_logger_and_low_disk_halt():
    clock = SimClock(T0)
    ex = FakeExecutor()
    b = Breakers(BreakerLimits(), clock, on_trip=ex.on_trip, log_ok=lambda: False)
    assert not b.allow_order("AAPL", 10.0)
    assert b.state.halt_reason == "no_log_no_trade"
    b2 = Breakers(BreakerLimits(), clock, on_trip=ex.on_trip, free_disk_gb=lambda: 0.5)
    assert not b2.allow_order("AAPL", 10.0)
    assert b2.state.halt_reason == "min_free_disk"


def test_tripped_breaker_never_silently_resumes():
    b, clock, ex = make()
    assert not b.allow_order("AAPL", 20000.0)
    clock.advance_to(T0 + timedelta(hours=5))
    assert not b.allow_order("AAPL", 10.0)
    b.reset("operator")
    assert b.allow_order("AAPL", 10.0)


def test_paper_guard_with_fake_hosts():
    for host in ("https://api.alpaca.markets", "https://paper-api.alpaca.markets.evil.com", "http://paper-api.alpaca.markets"):
        with pytest.raises(PaperGuardError):
            assert_paper(Credentials(endpoint=host, key="PKX", secret="s"))
