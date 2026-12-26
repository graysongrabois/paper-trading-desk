"""Issue A (FABLE_REVIEW_2026-11-07 §1): a live entry happens only on the bar where the rule's signal turns 0 -> 1.

The five tests the review asked for, on the real event engine with a scripted rule and a fake executor (no network, no data files):
  (a) a run that starts mid-hold (the rule already long during warm-up) sends no order and logs MID_HOLD_NO_ENTRY;
  (b) a fresh trigger sends exactly one order;
  (c) an entry order that does not fill is NOT retried on the next bar;
  (d) an exit order that does not fill IS retried on the next bar;
  (e) replay mode (live=False) is untouched: it still enters from the queue (the per-day reset gives the research convention there).
Then the auditor: a mid-hold start audits clean, and two planted mistakes (a late copy of an earlier signal) are caught."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from aise import auditor
from aise.auditor import audit_run, expected_decision
from aise.clock import SimClock
from aise.costs.schedule import CostSchedule
from aise.engine import rules as R
from aise.engine.breakers import BreakerLimits, Breakers
from aise.engine.event_engine import EventEngine, ReplayFeed
from aise.engine.rules import Rule
from aise.eventlog import EventLog, read_log
from aise.live.guard import GuardLimits, OrderGuard
from aise.live.runner import DEADLINE_S, LiveExecutor, engine_positions, eod_flatten, warm_up
from test_auditor import DAY, FakeBroker, rewrite, session_fn

ET = "America/New_York"
SCHED = CostSchedule.flat(3.0)
OPEN, CLOSE = session_fn(DAY)


def scripted(script: list[int]) -> Rule:
    """A rule whose signal at bar j is script[j] (the engine passes the prefix and reads the last value)."""
    arr = np.array(script, dtype=np.int8)

    def fn(o, h, l, c):
        n = len(c)
        out = np.zeros(n, dtype=np.int8)
        out[:n] = arr[:n] if n <= len(arr) else np.concatenate([arr, np.zeros(n - len(arr), np.int8)])
        return out

    return Rule("scripted_test", "test", {}, "test only", fn)


class FakeExecutor:
    """Records every order; fills at the reference price unless told to fail that side."""

    def __init__(self, fail_buy_times: int = 0, fail_sell_times: int = 0):
        self.calls: list[tuple[str, str, pd.Timestamp]] = []
        self.fail_buy, self.fail_sell = fail_buy_times, fail_sell_times

    def buy(self, s, ref, t):
        self.calls.append(("BUY", s, pd.Timestamp(t)))
        if self.fail_buy > 0:
            self.fail_buy -= 1
            return None
        return ref

    def sell(self, s, ref, t):
        self.calls.append(("SELL", s, pd.Timestamp(t)))
        if self.fail_sell > 0:
            self.fail_sell -= 1
            return None
        return ref


def bar_time(i: int) -> pd.Timestamp:
    return OPEN + pd.Timedelta(minutes=5 * i)


def run_live(script, *, warm_bars: int, live_bars: int, executor: FakeExecutor):
    """Warm-up (executor and callbacks off, as runner.warm_up does) then live bars; returns the engine and the logged decisions."""
    clock = SimClock(OPEN.to_pydatetime())
    decisions: list[dict] = []
    eng = EventEngine(scripted(script), track="5min", schedule=SCHED, clock=clock, executor=executor, live=True,
                      on_decision=lambda d: decisions.append(d))
    saved = (eng.executor, eng.on_decision)
    eng.executor = eng.on_decision = None
    for i in range(warm_bars):
        t = bar_time(i)
        avail = t + pd.Timedelta(minutes=5, seconds=5)
        clock.advance_to(avail.to_pydatetime())
        eng.process_bar(avail, t, {"AAPL": (100.0, 100.1, 99.9, 100.0)})
    eng.executor, eng.on_decision = saved
    for i in range(warm_bars, warm_bars + live_bars):
        t = bar_time(i)
        avail = t + pd.Timedelta(minutes=5, seconds=5)
        clock.advance_to(avail.to_pydatetime())
        eng.process_bar(avail, t, {"AAPL": (100.0, 100.1, 99.9, 100.0)})
    return eng, decisions


# ------------------------------------------------------------------ the five engine tests ------------------------------------------------


def test_a_start_mid_hold_sends_no_order_and_logs_mid_hold_no_entry():
    script = [1] * 20          # the rule is long the whole time: the trigger happened before warm-up ended
    ex = FakeExecutor()
    eng, decs = run_live(script, warm_bars=10, live_bars=6, executor=ex)
    assert ex.calls == [], "no order may be sent for a hold inherited from warm-up"
    assert eng.slots["AAPL"].position == 0
    assert [d["action"] for d in decs] == ["HOLD"] * 6
    assert {d["reason"] for d in decs} == {"MID_HOLD_NO_ENTRY"}
    assert all(d["signal"] == 1 for d in decs), "the signal itself is still logged as 1 (the rule is long); only the entry is withheld"


def test_b_fresh_trigger_sends_exactly_one_order():
    script = [1] * 10 + [1, 1, 0, 0, 1, 1, 1]        # long through warm-up, drops at bar 12, fresh trigger at bar 14
    ex = FakeExecutor()
    eng, decs = run_live(script, warm_bars=10, live_bars=7, executor=ex)
    buys = [c for c in ex.calls if c[0] == "BUY"]
    assert len(buys) == 1 and buys[0][2] == bar_time(14), buys
    by_bar = {d["t"]: (d["action"], d["reason"]) for d in decs}
    assert by_bar[bar_time(10)] == ("HOLD", "MID_HOLD_NO_ENTRY") and by_bar[bar_time(11)] == ("HOLD", "MID_HOLD_NO_ENTRY")
    assert by_bar[bar_time(12)] == ("HOLD", "NO_SIGNAL")
    assert by_bar[bar_time(14)] == ("BUY", "SIGNAL")
    assert by_bar[bar_time(15)] == ("HOLD", "SIGNAL") and eng.slots["AAPL"].position == 1       # holding: a normal mid-hold bar


def test_c_unfilled_entry_is_not_retried_on_the_next_bar():
    script = [0, 0, 0, 1, 1, 1, 1, 0, 0, 1, 1]
    ex = FakeExecutor(fail_buy_times=1)
    eng, decs = run_live(script, warm_bars=0, live_bars=11, executor=ex)
    buys = [c for c in ex.calls if c[0] == "BUY"]
    assert [c[2] for c in buys] == [bar_time(3), bar_time(9)], "one try at the first trigger (unfilled), nothing until the next fresh trigger"
    by_bar = {d["t"]: (d["action"], d["reason"]) for d in decs}
    assert by_bar[bar_time(3)] == ("BUY", "SIGNAL")
    assert by_bar[bar_time(4)] == ("HOLD", "MID_HOLD_NO_ENTRY") and by_bar[bar_time(5)] == ("HOLD", "MID_HOLD_NO_ENTRY")
    assert by_bar[bar_time(9)] == ("BUY", "SIGNAL") and eng.slots["AAPL"].position == 1


def test_d_unfilled_exit_is_retried_on_the_next_bar():
    script = [0, 1, 1, 1, 0, 0, 0, 0]
    ex = FakeExecutor(fail_sell_times=2)
    eng, decs = run_live(script, warm_bars=0, live_bars=8, executor=ex)
    sells = [c for c in ex.calls if c[0] == "SELL"]
    assert [c[2] for c in sells] == [bar_time(4), bar_time(5), bar_time(6)], "exits keep retrying every bar until one fills"
    assert eng.slots["AAPL"].position == 0
    assert all(d["action"] == "SELL" and d["reason"] == "EXIT_RULE" for d in decs if d["t"] in (bar_time(4), bar_time(5), bar_time(6)))


def test_e_replay_mode_is_untouched_and_still_enters_from_the_queue():
    """live=False: the fresh-trigger gate does not apply; the simulation convention (queue, per-day reset) stands, so a rule that is
    long from its first bar goes long at the next open. (The parity suite tests/test_m5_parity.py covers the full equality.)"""
    n = 10
    t = pd.DatetimeIndex([bar_time(i) for i in range(n)])
    df = pd.DataFrame({"t": t, "available_at": t + pd.Timedelta(minutes=5, seconds=30), "o": 100.0, "h": 100.1, "l": 99.9, "c": 100.0})
    clock = SimClock(OPEN.to_pydatetime())
    eng = EventEngine(scripted([1] * n), track="5min", schedule=SCHED, clock=clock, live=False)
    eng.run_replay(ReplayFeed({"AAPL": df}))
    assert eng.slots["AAPL"].position == 1, "replay mode entered although the signal never flipped 0 -> 1 inside the window"
    assert eng.slots["AAPL"].prev_sig == 1, "prev_sig is tracked in replay too (harmless state); the gate is live-only"


def test_warm_up_leaves_prev_sig_for_the_runner_to_report(tmp_path):
    """runner.warm_up runs with executor=None; after it, slots whose rule is long carry prev_sig == 1 (the runner logs them as inherited)."""
    now = datetime.now(tz=timezone.utc)
    rows = []
    day = (now - timedelta(days=3)).replace(hour=0, minute=0, second=0, microsecond=0)
    et_open = pd.Timestamp(day).tz_convert(ET).replace(hour=9, minute=30)
    for i in range(40):     # a same-day warm-up that ends mid-session (the rule is long, no forced-exit bar resets it)
        t = (et_open + pd.Timedelta(minutes=5 * i)).tz_convert("UTC")
        rows.append({"t": t.isoformat().replace("+00:00", "Z"), "o": 100.0, "h": 100.1, "l": 99.9, "c": 100.0})
    a = SimpleNamespace(bars=lambda syms, tf, s, e, feed="iex": {"AAPL": rows})
    clock = SimClock(now)
    log = EventLog("w2", clock, root=tmp_path, code_hash_value="x", fsync=False)
    ex = FakeExecutor()
    eng = EventEngine(scripted([1] * 100), track="5min", schedule=SCHED, clock=clock, log=log, executor=ex, live=True)
    warm_up(eng, a, ["AAPL"], days=5)
    assert eng.slots["AAPL"].bars_seen == 40 and eng.slots["AAPL"].position == 0 and ex.calls == []
    assert eng.slots["AAPL"].prev_sig == 1, "the runner reports this slot as 'hold inherited from warm-up'"
    assert not list(read_log(log.path))


def test_expected_decision_mirrors_the_engine_gate():
    t = OPEN + pd.Timedelta(minutes=5 * 30)
    assert expected_decision(1, 0, t, CLOSE, prev_sig=0) == (1, "BUY", "SIGNAL")
    assert expected_decision(1, 0, t, CLOSE, prev_sig=1) == (1, "HOLD", "MID_HOLD_NO_ENTRY")
    assert expected_decision(0, 1, t, CLOSE, prev_sig=1) == (0, "SELL", "EXIT_RULE"), "exits are never gated"
    assert expected_decision(1, 1, t, CLOSE, prev_sig=1) == (1, "HOLD", "SIGNAL")


# ------------------------------------------------------------------ the auditor on a mid-hold start ------------------------------------------

START_BAR = 30          # the operator presses Start after the 30th bar of the day: warm-up = yesterday + today's bars 0..29


def px(i: int) -> float:
    """Today's price path: flat, rises into the Start (the rule is long when the run begins), falls, then a fresh rise and a drop."""
    if i < 20:
        return 100.0
    if i < 30:
        return 100.0 + (i - 19) * 1.0          # 101 .. 110: SMA5 > SMA20 from about bar 23
    if i < 45:
        return 110.0
    if i < 55:
        return 95.0                            # SMA5 < SMA20: signal 0
    if i < 65:
        return 105.0                           # fresh 0 -> 1: the real entry
    return 90.0                                # exit


def rows_for(day, today: bool):
    o, _ = session_fn(day)
    out = []
    for i in range(78):
        p = px(i) if today else 100.0
        t = o + pd.Timedelta(minutes=5 * i)
        out.append({"t": t.isoformat().replace("+00:00", "Z"), "o": p, "h": p + 0.1, "l": p - 0.1, "c": p})
    return out


def bars_fn(symbols, start, end):
    rows = rows_for(DAY - timedelta(days=1), False) + rows_for(DAY, True)
    return {s: [r for r in rows if pd.Timestamp(start) <= pd.Timestamp(r["t"]) <= pd.Timestamp(end)] for s in symbols}


def build_mid_hold_run(root):
    run_id = "sandbox_20261105T170000Z"
    clock = SimClock(datetime(2026, 11, 5, 14, 20, tzinfo=timezone.utc))
    log = EventLog(run_id, clock, root=root, code_hash_value="x", fsync=False)
    broker = FakeBroker(clock, run_id)
    br = Breakers(BreakerLimits(), clock)
    ex = LiveExecutor(broker, br, log, 1.0)
    br.on_trip = ex.on_trip
    guard = OrderGuard(log, clock, GuardLimits(), declared_qty=1.0, watchlist=lambda: ["AAPL"], console_status=lambda: "RUNNING", book=ex.book,
                       broker=broker, on_violation=lambda n, d: br.trip(n, "every critical check passes", d))
    ex.guard = guard
    eng = EventEngine(R.by_id("ma_5_20"), track="5min", schedule=SCHED, clock=clock, log=log, breakers=br, executor=ex, live=True)
    start_t = (bar_time(START_BAR) + pd.Timedelta(seconds=45)).to_pydatetime()      # after the last warm-up bar became usable
    clock.advance_to(start_t)
    cfg = {"rule": "ma_5_20", "qty": 1.0, "dry_run": False, "poll": 20.0, "warmup_days": 5, "deadline_s": DEADLINE_S, "limits": BreakerLimits().__dict__, "guard": GuardLimits().__dict__}
    log.write("run", {"mode": "live_paper", "track": "sandbox", "config": cfg, "declaration_hash": "d", "tag": "SANDBOX"})
    log.write("health", {"stage": "runner_started", "status": "STOPPED", "dry_run": False, "message": "waiting for operator START"})
    log.write("health", {"stage": "operator_state", "status": "RUNNING", "watchlist": ["AAPL"]})
    # warm-up exactly as runner.warm_up does it: yesterday's bars and today's bars up to the Start, executor and log off
    saved = (eng.log, eng.executor, eng.breakers, eng.on_decision)
    eng.log = eng.executor = eng.breakers = eng.on_decision = None
    prev_rows, today_rows = rows_for(DAY - timedelta(days=1), False), rows_for(DAY, True)
    for r in prev_rows + today_rows[:START_BAR]:
        bt = pd.Timestamp(r["t"])
        eng.process_bar(bt + pd.Timedelta(minutes=5, seconds=30), bt, {"AAPL": (r["o"], r["h"], r["l"], r["c"])})
    eng.log, eng.executor, eng.breakers, eng.on_decision = saved
    assert eng.slots["AAPL"].prev_sig == 1, "the test needs a rule that is long at the Start"
    for i in range(START_BAR, 75):
        bt = bar_time(i)
        avail = bt + pd.Timedelta(minutes=5, seconds=30)
        clock.advance_to((avail + pd.Timedelta(seconds=2)).to_pydatetime())
        broker.px["AAPL"] = px(i)
        eng.process_bar(avail, bt, {"AAPL": (px(i), px(i) + 0.1, px(i) - 0.1, px(i))})
        guard.reconcile(engine_positions(eng), context="after_bars")
        log.write("health", {"stage": "bar_processed", "bar_time": str(bt), "symbols": 1, "latency_ms": 5.0, "deadline_missed": False, "halted": False})
    clock.advance_to(datetime(2026, 11, 5, 20, 57, tzinfo=timezone.utc))
    out = eod_flatten(eng, ex, guard, DAY.isoformat())
    log.write("health", {"stage": "eod_flatten", **out, "orders_today": br.state.orders_today})
    return run_id, broker


@pytest.fixture(scope="module")
def mid_hold(tmp_path_factory):
    root = tmp_path_factory.mktemp("mid_hold")
    run_id, broker = build_mid_hold_run(root)
    return root, run_id, broker


def _audit(root, run_id, broker):
    return audit_run(run_id, root=root, bars_fn=bars_fn, broker=broker, session_fn=session_fn, registry_db=root / "none.sqlite",
                     now=CLOSE + timedelta(hours=1), write=False)


def _bad(res):
    return [f for f in res["findings"] if f["severity"] in ("critical", "high")]


def test_mid_hold_start_trades_once_and_audits_clean(mid_hold):
    root, run_id, broker = mid_hold
    recs = list(read_log(root / run_id / "events.jsonl"))
    decs = [r["payload"] for r in recs if r["record_type"] == "decision"]
    execs = [r["payload"] for r in recs if r["record_type"] == "execution"]
    assert decs[0]["action"] == "HOLD" and decs[0]["reason_code"] == "MID_HOLD_NO_ENTRY" and decs[0]["signal"] == 1, decs[0]
    assert [(e["side"], e["reason"]) for e in execs] == [("BUY", "SIGNAL"), ("SELL", "EXIT_RULE")], "one entry on the fresh trigger, one exit"
    assert pd.Timestamp(execs[0]["bar_time"]) >= bar_time(55), "the entry is the fresh trigger after the drop, not the inherited hold"
    res = _audit(root, run_id, broker)
    assert res["verdict"] == "PASS" and not _bad(res), _bad(res)
    assert res["checks"]["entry_on_fresh_trigger"]["tested"] >= 1 and res["checks"]["entry_on_fresh_trigger"]["failed"] == 0
    assert res["checks"]["decision_action_matches_recompute"]["failed"] == 0


def _plant(mid_hold, tmp_path, mutate):
    root, run_id, broker = mid_hold
    recs = [json.loads(l) for l in (root / run_id / "events.jsonl").read_text().splitlines()]
    mutate(recs)
    (tmp_path / run_id).mkdir()
    rewrite(tmp_path / run_id / "events.jsonl", recs)
    return tmp_path, run_id, broker


def test_planted_mistake_first_bar_buy_on_inherited_hold_is_caught(mid_hold, tmp_path):
    """What the old code did: the first live bar is rewritten as a BUY although the rule was already long before the Start."""
    def mutate(recs):
        d = next(r for r in recs if r["record_type"] == "decision")
        d["payload"]["action"], d["payload"]["reason_code"] = "BUY", "SIGNAL"
    root, run_id, broker = _plant(mid_hold, tmp_path, mutate)
    res = _audit(root, run_id, broker)
    found = [f for f in res["findings"] if f["check"] == "entry_on_fresh_trigger"]
    assert found and found[0]["severity"] == "high" and "warm-up" in found[0]["message"], found
    assert [f for f in res["findings"] if f["check"] == "decision_action_matches_recompute" and "MID_HOLD_NO_ENTRY" in f["message"]]


def test_planted_mistake_entry_after_a_bar_that_already_said_yes_is_caught(mid_hold, tmp_path):
    """The bar before the real entry is rewritten to signal 1: the entry becomes a late copy of an earlier signal (critical: it was acted on)."""
    def mutate(recs):
        decs = [r for r in recs if r["record_type"] == "decision"]
        k = next(i for i, r in enumerate(decs) if r["payload"]["action"] == "BUY")
        decs[k - 1]["payload"]["signal"] = 1
    root, run_id, broker = _plant(mid_hold, tmp_path, mutate)
    res = _audit(root, run_id, broker)
    found = [f for f in res["findings"] if f["check"] == "entry_on_fresh_trigger"]
    assert found and found[0]["severity"] == "critical" and res["verdict"] == "FAIL", found
