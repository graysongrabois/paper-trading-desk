"""Live mode: orders go out right after each finalized bar and, when fills happen at the next open, the trades
equal the vectorized simulation's. Also: forced exit before the close, no late entries, breaker blocks, failed exits retried."""
from datetime import datetime, timezone

import numpy as np
import pandas as pd
import pytest

from aise.clock import SimClock
from aise.costs.schedule import CostSchedule
from aise.data.calendar import TradingCalendar
from aise.data.loader import ResearchLoader
from aise.data.store import snapshot_dir
from aise.engine import rules as R
from aise.engine.breakers import BreakerLimits, Breakers
from aise.engine.event_engine import EventEngine, ReplayFeed
from aise.engine.vectorized import simulate_symbol

HAVE = (snapshot_dir("calendar") / "calendar.parquet").exists() and (snapshot_dir("calendar").parent / "bars" / "5min" / "AAPL.parquet").exists()
pytestmark = pytest.mark.skipif(not HAVE, reason="needs 5-minute bars")
SCHED = CostSchedule.flat(3.0)


class NextOpenExecutor:
    """Fills at the next bar's open (what the simulation assumes) and records when each order was sent."""

    def __init__(self, opens, clock):
        self.opens, self.clock, self.calls = opens, clock, []

    def _fill(self, side, s, ref, t):
        self.calls.append((side, s, pd.Timestamp(t), self.clock.now()))
        return self.opens.get((s, pd.Timestamp(t) + pd.Timedelta(minutes=5)))

    def buy(self, s, ref, t):
        return self._fill("BUY", s, ref, t)

    def sell(self, s, ref, t):
        return self._fill("SELL", s, ref, t)


def _panel(syms, start="2023-06-01", end="2023-07-31"):
    ld = ResearchLoader(TradingCalendar())
    return {s: ld.bars(s, "5min", start=start, end=end) for s in syms}


@pytest.mark.parametrize("rule", [R.ma_cross(5, 20), R.channel_breakout(10), R.momentum(20, 5), R.reversal(1, 1.0)], ids=lambda r: r.rule_id)
def test_live_mode_trades_equal_simulation(rule):
    syms = ["AAPL", "MSFT"]
    panel = _panel(syms)
    opens = {(s, pd.Timestamp(t)): float(o) for s, df in panel.items() for t, o in zip(df["t"], df["o"])}
    clock = SimClock(datetime(2023, 1, 1, tzinfo=timezone.utc))
    ex = NextOpenExecutor(opens, clock)
    eng = EventEngine(rule, track="5min", schedule=SCHED, clock=clock, executor=ex, live=True)
    eng.run_replay(ReplayFeed(panel))
    for s in syms:
        vec = simulate_symbol(s, panel[s], rule, track="5min", schedule=SCHED, delay=0).trades
        vec = vec[~vec["open_at_end"]].reset_index(drop=True)
        got = pd.DataFrame([t for t in eng.trades if t["symbol"] == s]).sort_values("entry_time").reset_index(drop=True)
        assert len(vec) == len(got), (rule.rule_id, s, len(vec), len(got))
        if len(vec):
            assert (pd.to_datetime(vec["entry_time"]).values == pd.to_datetime(got["entry_time"]).values).all()
            assert (pd.to_datetime(vec["exit_time"]).values == pd.to_datetime(got["exit_time"]).values).all()
            assert np.allclose(vec["entry_px"], got["entry_px"]) and np.allclose(vec["exit_px"], got["exit_px"])


def test_live_orders_sent_when_bar_finalizes_never_after_the_close_or_late_in_the_day():
    panel = _panel(["AAPL"])
    opens = {("AAPL", pd.Timestamp(t)): float(o) for t, o in zip(panel["AAPL"]["t"], panel["AAPL"]["o"])}
    clock = SimClock(datetime(2023, 1, 1, tzinfo=timezone.utc))
    ex = NextOpenExecutor(opens, clock)
    eng = EventEngine(R.ma_cross(5, 20), track="5min", schedule=SCHED, clock=clock, executor=ex, live=True)
    eng.run_replay(ReplayFeed(panel))
    assert ex.calls
    cal = TradingCalendar()
    for side, s, t, sent_at in ex.calls:
        # sent exactly when the decision bar finalized (close + 30 s), i.e. about when the next bar opens
        assert sent_at == t + pd.Timedelta(minutes=5, seconds=30)
        day = t.tz_convert("America/New_York").normalize().tz_localize(None)
        close = cal.session(day)[1]
        assert sent_at < close, "no order may be sent after the close"
        if side == "BUY":
            assert t + pd.Timedelta(minutes=5) < close - pd.Timedelta(minutes=10), "no late entries"
    # flat at the end of every day: every entry has an exit the same day
    tr = pd.DataFrame(eng.trades)
    assert (tr["entry_time"].dt.tz_convert("America/New_York").dt.date == tr["exit_time"].dt.tz_convert("America/New_York").dt.date).all()
    assert all(st.position == 0 for st in eng.slots.values())


def test_breaker_blocks_orders_and_failed_exit_is_retried():
    panel = _panel(["AAPL"], "2023-06-01", "2023-06-09")
    opens = {("AAPL", pd.Timestamp(t)): float(o) for t, o in zip(panel["AAPL"]["t"], panel["AAPL"]["o"])}
    clock = SimClock(datetime(2023, 1, 1, tzinfo=timezone.utc))

    class Halted(Breakers):
        pass

    br = Breakers(BreakerLimits(max_orders_per_day=0), clock)
    ex = NextOpenExecutor(opens, clock)
    eng = EventEngine(R.ma_cross(5, 20), track="5min", schedule=SCHED, clock=clock, executor=ex, breakers=br, live=True)
    eng.run_replay(ReplayFeed(panel))
    assert ex.calls == [] and br.state.halted, "a tripped breaker must stop every order"

    class FailingExit(NextOpenExecutor):
        def sell(self, s, ref, t):
            self.calls.append(("SELL", s, pd.Timestamp(t), self.clock.now()))
            return None

    clock2 = SimClock(datetime(2023, 1, 1, tzinfo=timezone.utc))
    ex2 = FailingExit(opens, clock2)
    eng2 = EventEngine(R.ma_cross(5, 20), track="5min", schedule=SCHED, clock=clock2, executor=ex2, live=True)
    eng2.run_replay(ReplayFeed(panel))
    sells = [c for c in ex2.calls if c[0] == "SELL"]
    assert len(sells) > 1 and all(st.position == 1 for st in eng2.slots.values()), "an unfilled exit leaves the position open and is retried every bar"
