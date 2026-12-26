"""Scoring the analyst's plans: the engine's fill convention checked by hand on small constructed days. No network."""
from __future__ import annotations

import json

import numpy as np
import pandas as pd

from aise.costs.schedule import CostSchedule
from aise.desk.desklog import DeskLog
from aise.desk.score import ML_HOLD_BARS, build_scoreboard, score_pending, scoreboard_markdown, simulate_plan

DAY_OPEN = pd.Timestamp("2024-04-03 13:30", tz="UTC")           # 09:30 ET
CLOSE = pd.Timestamp("2024-04-03 20:00", tz="UTC")              # 16:00 ET
FLAT2 = CostSchedule.flat(2.0, name="flat2")                    # 2 bp per side
ZERO = CostSchedule.zero()


def day(opens=None, closes=None, n=78) -> pd.DataFrame:
    t = pd.DatetimeIndex([DAY_OPEN + pd.Timedelta(minutes=5 * k) for k in range(n)])
    o = np.full(n, 100.0) if opens is None else np.asarray(opens, float)
    c = o.copy() if closes is None else np.asarray(closes, float)
    return pd.DataFrame({"t": t, "o": o, "h": np.maximum(o, c) + 0.1, "l": np.minimum(o, c) - 0.1, "c": c, "v": 1000.0})


def at(k: int) -> pd.Timestamp:
    """Close time of bar k = open time of bar k+1."""
    return DAY_OPEN + pd.Timedelta(minutes=5 * (k + 1))


def test_target_hit_on_a_close_fills_at_the_next_open():
    o = np.full(78, 100.0)
    c = np.full(78, 100.0)
    c[5] = 101.5                      # bar 5 closes above the target
    o[6] = 101.4                      # the exit fills at bar 6's open
    r = simulate_plan(day(o, c), at(2), close=CLOSE, schedule=ZERO, target=101.0, stop=99.0, limit_minutes=60)
    assert r.status == "scored" and r.exit_reason == "target"
    assert r.entry_px == o[3] == 100.0 and r.exit_px == 101.4 and r.exit_t == str(DAY_OPEN + pd.Timedelta(minutes=30))
    assert abs(r.gross_bp - 140.0) < 0.01 and r.cost_bp == 0 and abs(r.net_bp - 140.0) < 0.01


def test_costs_are_charged_on_both_sides():
    c = np.full(78, 100.0)
    c[5] = 101.5
    r = simulate_plan(day(None, c), at(2), close=CLOSE, schedule=FLAT2, target=101.0, stop=99.0, limit_minutes=60)
    assert r.cost_bp == 4.0 and abs(r.net_bp - (r.gross_bp - 4.0)) < 1e-9


def test_stop_time_and_forced_exit():
    c = np.full(78, 100.0)
    c[4] = 98.0
    assert simulate_plan(day(None, c), at(2), close=CLOSE, schedule=ZERO, target=105.0, stop=99.0, limit_minutes=60).exit_reason == "stop"
    flat = simulate_plan(day(), at(2), close=CLOSE, schedule=ZERO, target=105.0, stop=95.0, limit_minutes=30)
    assert flat.exit_reason == "time" and pd.Timestamp(flat.exit_t) - pd.Timestamp(flat.entry_t) == pd.Timedelta(minutes=30)
    late = simulate_plan(day(), at(70), close=CLOSE, schedule=ZERO, target=105.0, stop=95.0, limit_minutes=240)       # decided 15:20 ET, nothing happens
    assert late.exit_reason == "forced" and pd.Timestamp(late.exit_t) == CLOSE - pd.Timedelta(minutes=5)


def test_entry_cutoff_and_limit_entry():
    assert simulate_plan(day(), at(75), close=CLOSE, schedule=ZERO, target=105.0, stop=95.0, limit_minutes=30).status == "cutoff"      # fill would open 15:50
    o = np.full(78, 100.0)
    assert simulate_plan(day(o), at(2), close=CLOSE, schedule=ZERO, target=105.0, stop=95.0, limit_minutes=30, entry_limit=99.5).status == "not_filled"
    assert simulate_plan(day(o), at(2), close=CLOSE, schedule=ZERO, target=105.0, stop=95.0, limit_minutes=30, entry_limit=100.5).status == "scored"


def test_ml_hold_is_one_hour_and_missing_bars_are_pending():
    o = np.full(78, 100.0)
    o[3 + ML_HOLD_BARS] = 100.3
    r = simulate_plan(day(o), at(2), close=CLOSE, schedule=ZERO, hold_bars=ML_HOLD_BARS)
    assert r.exit_reason == "hold" and r.exit_px == 100.3 and pd.Timestamp(r.exit_t) - pd.Timestamp(r.entry_t) == pd.Timedelta(minutes=60)
    assert simulate_plan(day(n=8), at(2), close=CLOSE, schedule=ZERO, hold_bars=ML_HOLD_BARS).status == "pending"
    assert simulate_plan(day(n=3), at(5), close=CLOSE, schedule=ZERO, hold_bars=ML_HOLD_BARS).status == "no_bars"


class Hist:
    def __init__(self, bars):
        self.bars, self.calls = bars, 0

    def bars_5min(self, symbol, asof):
        self.calls += 1
        return self.bars


class Cal:
    def is_trading_day(self, d):
        return True

    def session(self, d):
        return DAY_OPEN, CLOSE


def _session(log, asof, plan, *, ml_bought, kind="ml_buy", status="plan", symbol="AAA"):
    sid = log.open_session(symbol=symbol, asof=str(asof), mode="shadow", model="m", effort="e", prompt_sha256="x", run_id="r1")
    log.close_session(sid, status=status, seconds=1.0, tool_calls=2, usage={"input": 100, "output": 10}, plan=plan)
    log.set_ctx(sid, kind=kind, decision_id=f"d{sid}", bar_time=str(asof - pd.Timedelta(minutes=5)), ml_bought=ml_bought, ml=None, aliases={}, mask_dates=False, peers=[])
    return sid


def test_score_pending_scores_once_and_waits_for_the_day_to_end(tmp_path):
    log = DeskLog(tmp_path / "d.sqlite")
    c = np.full(78, 100.0)
    c[5] = 101.5
    o = np.full(78, 100.0)
    o[6] = 101.4
    plan = dict(symbol="AAA", action="buy", entry_price=None, target_price=101.0, stop_price=99.0, time_limit_minutes=60)
    a = _session(log, at(2), plan, ml_bought=True)                                  # ML bought and the analyst agrees
    b = _session(log, at(10), dict(symbol="AAA", action="pass"), ml_bought=True)    # ML bought, analyst vetoes
    _session(log, at(20), dict(symbol="AAA", action="pass"), ml_bought=False, kind="routine")   # nothing to score
    h = Hist(day(o, c))
    res = score_pending(log, h, schedule=FLAT2, now=CLOSE - pd.Timedelta(minutes=30), calendar=Cal())
    assert res["pending"] == 2 and res["scored"] == 0 and res["nothing_to_score"] == 1       # the day is not over yet
    res = score_pending(log, h, schedule=FLAT2, now=CLOSE + pd.Timedelta(minutes=30), calendar=Cal())
    assert res["scored"] == 2
    again = score_pending(log, h, schedule=FLAT2, now=CLOSE + pd.Timedelta(minutes=30), calendar=Cal())
    assert again["scored"] == 0                                                      # insert only: never scored twice
    rows = {r[0]: r for r in log.db.execute("SELECT session_id, plan_net_bp, ml_net_bp, mlentry_net_bp, plan_json FROM outcomes")}
    assert rows[a][1] is not None and rows[a][2] is not None and rows[a][3] is not None
    assert abs(rows[a][1] - (140.0 - 4.0)) < 0.01 and abs(rows[a][3] - rows[a][1]) < 1e-9     # no limit entry: plan entry == ML entry
    assert rows[b][1] is None and rows[b][2] is not None                              # the veto made no plan trade; the ML's own hold is recorded


def test_demo_sessions_are_not_scored_or_counted(tmp_path):
    log = DeskLog(tmp_path / "d.sqlite")
    plan = dict(symbol="AAA", action="buy", entry_price=None, target_price=101.0, stop_price=99.0, time_limit_minutes=60)
    sid = _session(log, at(2), plan, ml_bought=False)
    log.db.execute("UPDATE sessions SET mode='demo' WHERE id=?", (sid,))
    log.db.commit()
    assert score_pending(log, Hist(day()), schedule=FLAT2, now=CLOSE + pd.Timedelta(hours=1), calendar=Cal())["scored"] == 0
    assert build_scoreboard(log.db)["sessions"] == 0


def test_scoreboard_says_not_enough_data_under_300_sessions(tmp_path):
    log = DeskLog(tmp_path / "d.sqlite")
    plan = dict(symbol="AAA", action="buy", entry_price=None, target_price=101.0, stop_price=99.0, time_limit_minutes=60)
    _session(log, at(2), plan, ml_bought=True)
    _session(log, at(10), dict(symbol="AAA", action="pass"), ml_bought=True)
    _session(log, at(30), None, ml_bought=True, status="timeout")
    score_pending(log, Hist(day()), schedule=FLAT2, now=CLOSE + pd.Timedelta(hours=1), calendar=Cal())
    sb = build_scoreboard(log.db)
    assert sb["sessions"] == 3 and sb["buys"] == 1 and sb["passes"] == 1 and sb["no_plan"] == 1 and sb["agree"] == 1 and sb["ml_judged"] == 2
    assert sb["books"]["ml_only"]["trades"] == 3 and sb["books"]["ml_plus_veto"]["trades"] == 2          # the pass is vetoed; a timeout leaves the ML decision standing
    md = scoreboard_markdown(sb, generated="t", schedule_name="flat2")
    assert "not enough data (3 of 300 sessions)" in md and "owner_calls | not built" in md and "analyst_plan" in md
    assert "shadow mode" in md.lower()
