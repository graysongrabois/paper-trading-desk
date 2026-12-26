"""Sandbox runner building blocks, tested with fakes (no network, no orders)."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pandas as pd
import pytest

from aise.clock import SimClock
from aise.costs.schedule import CostSchedule
from aise.engine import rules as R
from aise.engine.breakers import BreakerLimits, Breakers
from aise.engine.event_engine import EventEngine
from aise.eventlog import EventLog, read_log
from aise.live.console import eligibility
from aise.live.runner import DryExecutor, LiveExecutor, _NoEntries, is_flat, should_eod_flatten, warm_up

T0 = datetime(2026, 11, 5, 15, 0, tzinfo=timezone.utc)


def fill(symbol="AAPL", status="filled", px=100.0, qty=1.0):
    return SimpleNamespace(order_id="o1", client_order_id="c1", symbol=symbol, side="buy", qty=qty, notional=px * qty, limit_price=px, fill_price=px if status == "filled" else None,
                           status=status, submitted_at=None, filled_at=None, quote_bid=99.9, quote_ask=100.1, realized_half_spread_bp=1.0, slippage_vs_mid_bp=0.5, raw={})


class FakeAlpacaOrders:
    def __init__(self, late_fill=False):
        self.cancelled, self.late_fill = [], late_fill

    def cancel_order(self, oid):
        self.cancelled.append(oid)

    def get_order(self, oid):
        return {"status": "filled", "filled_avg_price": "100.05", "filled_qty": "1"} if self.late_fill else {"status": "canceled"}


class FakeBroker:
    def __init__(self, buy_status="filled", sell_status="filled", late_fill=False, market_ok=True):
        self.a, self.buy_status, self.sell_status, self.market_ok = FakeAlpacaOrders(late_fill), buy_status, sell_status, market_ok
        self.calls = []

    def marketable_limit(self, s, side, qty):
        self.calls.append(("limit", side))
        return fill(s, self.buy_status if side == "buy" else self.sell_status, qty=qty)

    def market_exit(self, s):
        self.calls.append(("market_exit", "sell"))
        if not self.market_ok:
            raise RuntimeError("no position")
        return fill(s, "filled", px=99.8)

    def cancel_all(self):
        return 0

    def flatten(self):
        return []


def make(tmp_path, **kw):
    clock = SimClock(T0)
    log = EventLog("t", clock, root=tmp_path, code_hash_value="x", fsync=False)
    br = Breakers(BreakerLimits(), clock)
    return LiveExecutor(FakeBroker(**kw), br, log), br, log


def test_unfilled_buy_is_cancelled_and_reports_no_position(tmp_path, monkeypatch):
    monkeypatch.setattr("aise.live.runner.time.sleep", lambda s: None)
    ex, br, log = make(tmp_path, buy_status="new")
    assert ex.buy("AAPL", 100.0, None) is None
    assert ex.b.a.cancelled == ["o1"] and br.state.exposure == {}


def test_buy_that_fills_during_cancel_is_adopted(tmp_path, monkeypatch):
    monkeypatch.setattr("aise.live.runner.time.sleep", lambda s: None)
    ex, br, log = make(tmp_path, buy_status="new", late_fill=True)
    assert ex.buy("AAPL", 100.0, None) == 100.05 and br.state.exposure["AAPL"] > 0


def test_unfilled_exit_falls_back_to_market(tmp_path, monkeypatch):
    monkeypatch.setattr("aise.live.runner.time.sleep", lambda s: None)
    ex, br, log = make(tmp_path, sell_status="new")
    ex.buy("AAPL", 100.0, None)
    px = ex.sell("AAPL", 100.0, None)
    assert px == 99.8 and ("market_exit", "sell") in ex.b.calls and br.state.realized_pnl_today < 0


def test_failed_exit_returns_none_so_the_engine_retries(tmp_path, monkeypatch):
    monkeypatch.setattr("aise.live.runner.time.sleep", lambda s: None)
    ex, br, log = make(tmp_path, sell_status="new", market_ok=False)
    ex.buy("AAPL", 100.0, None)
    assert ex.sell("AAPL", 100.0, None) is None
    stages = [r["payload"].get("stage") for r in read_log(log.path) if r["record_type"] == "health"]
    assert "sell_failed" in stages


def test_dry_executor_sends_nothing_but_keeps_breaker_accounting(tmp_path):
    clock = SimClock(T0)
    log = EventLog("d", clock, root=tmp_path, code_hash_value="x", fsync=False)
    br = Breakers(BreakerLimits(max_gross_exposure=150.0), clock)
    ex = DryExecutor(br, log)
    assert ex.buy("AAPL", 100.0, None) == 100.0
    assert not br.allow_order("MSFT", 100.0)  # 100 held + 100 > 150 cap: breaker works in a dry run too
    recs = [r for r in read_log(log.path) if r["record_type"] == "execution"]
    assert recs and all(r["payload"]["tag"] == "SANDBOX_DRY" and r["payload"]["status"] == "not_sent" for r in recs)


def test_pause_blocks_entries_but_not_exits():
    clock = SimClock(T0)
    br = Breakers(BreakerLimits(), clock)
    ne = _NoEntries(br)
    assert ne.allow_order("AAPL", 100.0) is False
    assert ne.allow_order("AAPL", 100.0, side="SELL") is True


def test_eod_flatten_timing_and_flat_check():
    close = pd.Timestamp("2026-11-05 21:00", tz="UTC")
    assert not should_eod_flatten(close - pd.Timedelta(minutes=10), close)
    assert should_eod_flatten(close - pd.Timedelta(minutes=3), close)
    assert is_flat([], []) and not is_flat([{"symbol": "X"}], []) and not is_flat([], [{"id": 1}])


def test_eligibility_blocks_one_share_over_the_symbol_cap_and_cheap_stocks():
    r = eligibility(["F", "AAPL", "BKNG"], {"F": 12.0, "AAPL": 300.0, "BKNG": 4000.0}, {"F": 4.0, "AAPL": 1.0, "BKNG": 2.0}, set())
    assert not r["F"]["ok"] and r["AAPL"]["ok"] and not r["BKNG"]["ok"]


def test_warm_up_builds_history_without_orders_or_logs(tmp_path, monkeypatch):
    # synthetic IEX bars for the last two sessions, regular hours only plus one extended-hours bar that must be dropped
    now = datetime.now(tz=timezone.utc)
    rows = []
    day = (now - timedelta(days=3)).replace(hour=0, minute=0, second=0, microsecond=0)
    et_open = pd.Timestamp(day).tz_convert("America/New_York").replace(hour=9, minute=30)
    for i in range(78):
        t = (et_open + pd.Timedelta(minutes=5 * i)).tz_convert("UTC")
        px = 100 + i * 0.01
        rows.append({"t": t.isoformat().replace("+00:00", "Z"), "o": px, "h": px + 0.1, "l": px - 0.1, "c": px + 0.02})
    rows.append({"t": (et_open - pd.Timedelta(hours=3)).tz_convert("UTC").isoformat().replace("+00:00", "Z"), "o": 1, "h": 1, "l": 1, "c": 1})
    a = SimpleNamespace(bars=lambda syms, tf, s, e, feed="iex": {"AAPL": rows})
    clock = SimClock(now)
    log = EventLog("w", clock, root=tmp_path, code_hash_value="x", fsync=False)
    orders = []
    ex = SimpleNamespace(buy=lambda *a: orders.append("buy"), sell=lambda *a: orders.append("sell"))
    eng = EventEngine(R.ma_cross(5, 20), track="5min", schedule=CostSchedule.flat(3.0), clock=clock, log=log, executor=ex, live=True)
    last = warm_up(eng, a, ["AAPL"], days=5)
    assert eng.slots["AAPL"].bars_seen == 78 and "AAPL" in last
    assert orders == [] and eng.slots["AAPL"].position == 0
    assert not list(read_log(log.path)), "warm-up writes no log records"
    assert eng.log is log and eng.executor is ex, "engine wiring restored after warm-up"


def test_live_poll_ignores_premarket_and_afterhours_bars_and_bars_already_seen():
    """IEX returns extended-hours bars; at 09:30 the 30-minute look-back reaches into the pre-market. Only regular-hours,
    finalized, not-yet-seen bars may reach the engine (found by the independent auditor's session check)."""
    from aise.live.runner import finalized_groups, in_regular_hours

    def row(et_hhmm, day="2026-11-05"):
        t = pd.Timestamp(f"{day} {et_hhmm}", tz="America/New_York").tz_convert("UTC")
        return {"t": t.isoformat().replace("+00:00", "Z"), "o": 100.0, "h": 100.1, "l": 99.9, "c": 100.0}

    rows = [row("09:20"), row("09:25"), row("09:30"), row("09:35"), row("15:55"), row("16:00"), row("16:05")]
    now = pd.Timestamp("2026-11-05 16:10", tz="America/New_York").tz_convert("UTC").to_pydatetime()
    got = finalized_groups({"AAPL": rows}, now, {})
    assert sorted(t.tz_convert("America/New_York").strftime("%H:%M") for t in got) == ["09:30", "09:35", "15:55"]
    seen = {"AAPL": pd.Timestamp("2026-11-05 09:30", tz="America/New_York").tz_convert("UTC")}
    assert sorted(t.tz_convert("America/New_York").strftime("%H:%M") for t in finalized_groups({"AAPL": rows}, now, seen)) == ["09:35", "15:55"]
    early = pd.Timestamp("2026-11-05 09:40:10", tz="America/New_York").tz_convert("UTC").to_pydatetime()   # 09:35 bar is final at 09:40:30
    assert [t.tz_convert("America/New_York").strftime("%H:%M") for t in finalized_groups({"AAPL": rows}, early, {}, lag_s=30)] == ["09:30"]
    assert [t.tz_convert("America/New_York").strftime("%H:%M") for t in finalized_groups({"AAPL": rows}, early, {}, lag_s=5)] == ["09:30", "09:35"]   # shorter live lag
    assert in_regular_hours(pd.Timestamp("2026-11-05 14:30", tz="UTC")) and not in_regular_hours(pd.Timestamp("2026-11-05 14:25", tz="UTC"))


def test_launch_resets_a_leftover_start_to_stopped_and_keeps_the_watchlist(tmp_path, monkeypatch):
    """A crash can leave the console at RUNNING; a restarted runner must not trade on that old Start."""
    import json

    from aise.live import console as C
    from aise.live.runner import reset_console_on_launch

    monkeypatch.setattr(C, "CONSOLE_DIR", tmp_path / "console")
    monkeypatch.setattr(C, "STATE_FILE", tmp_path / "console" / "state.json")
    monkeypatch.setattr(C, "LOGS", tmp_path)
    C.CONSOLE_DIR.mkdir()
    C.STATE_FILE.write_text(json.dumps({"status": "RUNNING", "watchlist": ["AAPL"], "updated_at": None, "last_command": None, "halt_reason": ""}))
    clock = SimClock(T0)
    log = EventLog("r", clock, root=tmp_path, code_hash_value="x", fsync=False)
    out = reset_console_on_launch(log)
    st = C.read_state()
    assert out == {"stage": "console_reset_on_launch", "found": "RUNNING", "reset": True}
    assert st["status"] == "STOPPED" and st["watchlist"] == ["AAPL"]
    ops = [r["payload"] for r in read_log(tmp_path / "console" / "events.jsonl") if r["record_type"] == "operator"]
    assert ops and ops[-1]["command"] == "BREAKER_RESET" and ops[-1]["who"] == "runner_launch"
    assert any(r["payload"].get("stage") == "console_reset_on_launch" for r in read_log(log.path))
    again = reset_console_on_launch(log)       # already STOPPED: nothing written to the console log
    assert again["reset"] is False and len([r for r in read_log(tmp_path / "console" / "events.jsonl")]) == len(ops)


def test_poll_timing_wakes_when_the_bar_is_usable_and_polls_fast_only_while_a_bar_is_missing():
    """The live loop must reach a finished bar within a couple of seconds of close + lag (it used to sit on a 20 s grid
    behind a 30 s wait), must not hammer the feed all day, and must keep reading the console at least every `poll` s."""
    from aise.live.runner import CATCH_WINDOW_S, FAST_POLL_S, next_sleep, still_waiting

    def at(hms):
        return pd.Timestamp(f"2026-11-05 {hms}", tz="America/New_York").tz_convert("UTC").to_pydatetime()

    lag = 5.0
    assert next_sleep(at("11:44:50"), 20.0, lag, False) == pytest.approx(15.05)        # lands on 11:45:05, the moment the bar is usable
    assert next_sleep(at("11:45:02"), 20.0, lag, True) == pytest.approx(3.05)          # inside the lag: wait it out, even if waiting
    assert next_sleep(at("11:45:06"), 20.0, lag, True) == FAST_POLL_S                  # bar not here yet: poll fast
    assert next_sleep(at("11:45:06"), 20.0, lag, False) == 20.0                        # everything processed: back to the slow grid
    late = at("11:45:05") + timedelta(seconds=CATCH_WINDOW_S + 1)
    assert next_sleep(late, 20.0, lag, True) == 20.0                                   # a stock with no bar does not cause fast polling forever
    assert all(0.2 <= next_sleep(at("11:40:00") + timedelta(seconds=k), 20.0, lag, k % 2 == 0) <= 20.0 for k in range(0, 600, 7))

    bar = pd.Timestamp("2026-11-05 11:40", tz="America/New_York").tz_convert("UTC")
    now = at("11:45:06")
    assert still_waiting(now, ["AAPL", "MSFT"], {"AAPL": bar, "MSFT": bar - pd.Timedelta(minutes=5)})      # MSFT's 11:40 bar is missing
    assert not still_waiting(now, ["AAPL", "MSFT"], {"AAPL": bar, "MSFT": bar})
    assert still_waiting(now, ["AAPL"], {})
    assert not still_waiting(at("09:31:00"), ["AAPL"], {})                                                # last closed bar is pre-market
