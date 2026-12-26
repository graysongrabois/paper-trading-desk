"""Swing-track simulator (engine/swing.py): known answers by hand for every exit path, the overnight gap, costs both sides, no overlap,
prefix == full, and mark-to-market that compounds to the trade. The 5-minute and daily tracks are not touched (their own tests prove parity)."""
from __future__ import annotations

import hashlib
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from aise.costs.schedule import CostSchedule
from aise.engine.swing import K_BUDGET_SWING, SwingPlan, simulate_swing, summary

FLAT2 = CostSchedule.flat(2.0)           # 2 bp a side -> 4 bp a round trip
PLAN = SwingPlan(target_pct=0.03, stop_pct=0.02, max_sessions=3, plan_id="t3_s2_h3")


def bars(rows):
    """rows: (o, h, l, c) per session, dates counting up from 2024-01-02 (weekdays)."""
    d = pd.bdate_range("2024-01-02", periods=len(rows))
    return pd.DataFrame({"date": d, **{k: [r[i] for r in rows] for i, k in enumerate("ohlc")}})


def entries(n, *at):
    e = np.zeros(n, bool)
    for i in at:
        e[i] = True
    return e


def test_target_hit_inside_the_next_session_fills_at_the_target():
    b = bars([(100, 101, 99, 100), (100, 100.5, 99.5, 100), (100, 103.5, 99.8, 102), (102, 104, 101, 103)])
    r = simulate_swing(b, entries(4, 0), PLAN, schedule=FLAT2)
    t = r["trades"].iloc[0]
    assert t["exit_reason"] == "target" and t["entry_px"] == 100.0 and t["exit_px"] == pytest.approx(103.0)
    assert t["gross_bp"] == pytest.approx(300.0) and t["cost_bp"] == pytest.approx(4.0) and t["net_bp"] == pytest.approx(296.0)
    assert t["sessions_held"] == 2 and not t["gap_through_stop"] and str(t["entry_date"].date()) == "2024-01-03"
    assert list(r["pos"]) == [0, 1, 0, 0]                                                # held through the first session's close only


def test_gap_through_the_stop_fills_at_the_open_not_the_stop():
    b = bars([(100, 101, 99, 100), (100, 100.5, 99.5, 100), (95, 96, 94, 95.5), (95, 96, 94, 95)])
    t = simulate_swing(b, entries(4, 0), PLAN, schedule=FLAT2)["trades"].iloc[0]
    assert t["exit_reason"] == "stop_gap" and t["exit_px"] == 95.0 and t["gap_through_stop"] is np.True_ or t["gap_through_stop"] == True  # noqa: E712
    assert t["gross_bp"] == pytest.approx(-500.0) and t["net_bp"] == pytest.approx(-504.0)         # worse than the -2% stop: the gap risk
    s = summary(simulate_swing(b, entries(4, 0), PLAN, schedule=FLAT2)["trades"])
    assert s["gap_through_stop_trades"] == 1 and s["worst_gap_loss_bp"] == pytest.approx(-504.0) and s["k_budget_swing"] == K_BUDGET_SWING


def test_stop_and_target_touched_in_one_session_takes_the_stop():
    b = bars([(100, 101, 99, 100), (100, 104, 97, 101), (101, 102, 100, 101)])
    t = simulate_swing(b, entries(3, 0), PLAN, schedule=FLAT2)["trades"].iloc[0]
    assert t["exit_reason"] == "stop" and t["exit_px"] == pytest.approx(98.0) and t["gross_bp"] == pytest.approx(-200.0)


def test_time_exit_sells_at_the_next_open_after_max_sessions():
    flat = [(100, 100.5, 99.5, 100)] * 8
    flat[5] = (100.7, 101, 100, 100.6)
    b = bars(flat)
    t = simulate_swing(b, entries(8, 1), PLAN, schedule=FLAT2)["trades"].iloc[0]
    # fill at the open of session 2; held through sessions 2, 3, 4 (three sessions); sold at the open of session 5
    assert t["exit_reason"] == "time" and str(t["entry_date"].date()) == "2024-01-04" and str(t["exit_date"].date()) == "2024-01-09"
    assert t["sessions_held"] == 3 and t["exit_px"] == pytest.approx(100.7) and t["net_bp"] == pytest.approx(70.0 - 4.0)


def test_no_entries_means_zero_and_an_open_position_at_the_end_is_marked_not_closed():
    b = bars([(100, 101, 99, 100)] * 5)
    r = simulate_swing(b, entries(5), PLAN, schedule=FLAT2)
    assert len(r["trades"]) == 0 and float(r["daily_net"].abs().sum()) == 0.0 and r["pos"].sum() == 0
    r2 = simulate_swing(b, entries(5, 3), PLAN, schedule=FLAT2)
    t = r2["trades"].iloc[0]
    assert t["open_at_end"] and t["exit_reason"] == "open_at_end" and t["cost_bp"] == pytest.approx(2.0)      # entry cost only
    assert summary(r2["trades"])["n_trades"] == 0 and summary(r2["trades"])["open_at_end"] == 1


def test_no_second_entry_while_held_and_the_next_entry_can_be_decided_at_the_exit_close():
    rows = [(100, 101, 99, 100)] * 10
    rows[3] = (100, 103.5, 99, 101)                                                  # target hit in session 3
    b = bars(rows)
    r = simulate_swing(b, np.ones(10, bool), PLAN, schedule=FLAT2)
    tr = r["trades"]
    assert str(tr.iloc[0]["entry_date"].date()) == "2024-01-03" and tr.iloc[0]["exit_reason"] == "target"
    assert str(tr.iloc[1]["entry_date"].date()) == "2024-01-08"                        # decided at the close of the exit session, filled next open
    for a, bb in zip(tr["exit_date"], tr["entry_date"].iloc[1:]):
        assert bb > a                                                                 # never two positions at once


def test_mark_to_market_compounds_to_the_trade_and_costs_land_on_the_fill_days():
    rows = [(100, 101, 99, 100), (100, 101, 99, 100.5), (100.4, 101.2, 100, 101), (101, 101.8, 100.5, 101.5), (101.6, 102, 100.9, 101.2), (101.3, 101.9, 101, 101.4)]
    b = bars(rows)
    r = simulate_swing(b, entries(6, 0), PLAN, schedule=FLAT2)
    t = r["trades"].iloc[0]
    assert t["exit_reason"] == "time"
    e, x = 1, 4
    assert np.prod(1 + r["daily_gross"].iloc[e:x + 1].to_numpy()) - 1 == pytest.approx(t["exit_px"] / t["entry_px"] - 1)
    cost = (r["daily_gross"] - r["daily_net"]).to_numpy()
    assert cost[e] == pytest.approx(2e-4) and cost[x] == pytest.approx(2e-4) and cost[[0, 2, 3, 5]].sum() == 0.0


def test_prefix_equals_full():
    rng = np.random.default_rng(7)
    n = 120
    c = 100 * np.exp(np.cumsum(rng.normal(0, 0.01, n)))
    o = np.r_[100.0, c[:-1]] * np.exp(rng.normal(0, 0.004, n))
    h = np.maximum(o, c) * (1 + np.abs(rng.normal(0, 0.005, n)))
    l = np.minimum(o, c) * (1 - np.abs(rng.normal(0, 0.005, n)))
    b = bars(list(zip(o, h, l, c)))
    e = rng.random(n) < 0.2
    full = simulate_swing(b, e, PLAN, schedule=FLAT2)["trades"]
    k = 70
    part = simulate_swing(b.iloc[:k].reset_index(drop=True), e[:k], PLAN, schedule=FLAT2)["trades"]
    closed_part = part[~part["open_at_end"]].reset_index(drop=True)
    closed_full = full[full["exit_date"] < b["date"].iloc[k]].reset_index(drop=True)
    pd.testing.assert_frame_equal(closed_part, closed_full.iloc[: len(closed_part)])
    assert len(closed_part) == len(closed_full)


def test_bad_plans_are_refused_and_the_other_tracks_are_untouched():
    with pytest.raises(ValueError):
        SwingPlan(target_pct=0.0, stop_pct=0.01, max_sessions=1)
    with pytest.raises(ValueError):
        SwingPlan(target_pct=0.01, stop_pct=0.01, max_sessions=0)
    src = Path(__file__).resolve().parents[1] / "src" / "aise" / "engine"
    for f in ("vectorized.py", "event_engine.py"):
        assert "swing" not in (src / f).read_text().lower(), f"{f} must not depend on the swing module"
    assert hashlib.sha256((src / "swing.py").read_bytes()).hexdigest()           # the module exists and is readable
