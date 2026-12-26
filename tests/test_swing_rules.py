"""EXPERIMENT_11 swing rules (engine/swing_rules.py) and the portfolio layer / new simulator options (engine/swing.py):
the label + 50-day + ATR rule by hand, prefix == full, the gap-down skip, per-entry ATR brackets, universe mask, delay, aggregation."""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from aise.costs.schedule import CostSchedule
from aise.engine.swing import SwingPlan, simulate_swing, simulate_swing_portfolio
from aise.engine.swing_rules import SwingRule, declared_swing_family, true_range

FLAT2 = CostSchedule.flat(2.0)


def frame(closes, opens=None, spread=0.01, vol=None):
    c = np.asarray(closes, float)
    o = c.copy() if opens is None else np.asarray(opens, float)
    d = pd.bdate_range("2020-01-02", periods=len(c))
    return pd.DataFrame({"date": d, "o": o, "h": np.maximum(o, c) * (1 + spread), "l": np.minimum(o, c) * (1 - spread), "c": c,
                         "v": np.full(len(c), 1000.0) if vol is None else np.asarray(vol, float)})


def test_rule_needs_the_label_and_the_50_day_average_by_hand():
    up = frame(100 * 1.002 ** np.arange(80))                  # +4% over 20 sessions, above its 50-day average from row 49
    down = frame(100 * 0.998 ** np.arange(80))
    r = SwingRule("t", 5)
    e = r.entries(up)
    assert not e[:49].any() and e[49:].all()
    assert not r.entries(down).any()
    flat_then_jump = frame(np.r_[np.full(70, 100.0), [101.0, 103.0]])   # +3% vs 20 sessions back and above the average only on the last row
    assert list(np.flatnonzero(r.entries(flat_then_jump))) == [71]


def test_levels_are_atr_over_close_and_true_range_uses_the_previous_close():
    df = frame([100, 102, 99, 101], spread=0.0)
    df.loc[2, "o"] = 103.0; df.loc[2, "h"] = 103.0                       # a gap: h - prev close is not the range
    tr = true_range(df)
    assert tr[0] == pytest.approx(0.0) and tr[1] == pytest.approx(2.0) and tr[2] == pytest.approx(4.0)   # max(103-99, |103-102|, |99-102|)
    r = SwingRule("t", 5, atr_window=2)
    tp, sp = r.levels(df)
    assert np.isnan(sp[0]) and sp[2] == pytest.approx(((2 + 4) / 2) / 99) and tp[2] == pytest.approx(2 * sp[2])


def test_prefix_equals_full():
    rng = np.random.default_rng(3)
    c = 100 * np.exp(np.cumsum(rng.normal(0.001, 0.015, 300)))
    v = rng.uniform(500, 3000, 300)
    full = frame(c, vol=v)
    for rule in declared_swing_family():
        e_full = rule.entries(full)
        tp_full, sp_full = rule.levels(full)
        for cut in (60, 150, 299):
            pre = full.iloc[:cut].reset_index(drop=True)
            assert (rule.entries(pre) == e_full[:cut]).all()
            tp, sp = rule.levels(pre)
            assert np.allclose(sp, sp_full[:cut], equal_nan=True) and np.allclose(tp, tp_full[:cut], equal_nan=True)


def test_unusual_volume_variant_needs_volume_above_its_own_previous_average():
    c = 100 * 1.002 ** np.arange(80)
    v = np.full(80, 1000.0); v[70] = 1600.0; v[75] = 1400.0
    e = SwingRule("t", 5, relvol_min=1.5).entries(frame(c, vol=v))
    assert list(np.flatnonzero(e)) == [70]


def test_gap_down_open_cancels_the_entry_and_is_counted():
    b = frame([100, 100, 98.5, 99, 100], opens=[100, 100, 98.5, 99, 100], spread=0.0)
    ent = np.array([True, False, False, False, False])
    plan = SwingPlan(0.05, 0.05, 2)
    r = simulate_swing(b, ent, plan, schedule=FLAT2)                     # without the skip: bought at 100
    assert len(r["trades"]) == 1 and r["skipped"] == 0
    b2 = b.copy(); b2.loc[1, "o"] = 98.9                                  # opens 1.1% below the signal close
    r2 = simulate_swing(b2, ent, plan, schedule=FLAT2, skip_gap_down_pct=-0.01)
    assert len(r2["trades"]) == 0 and r2["skipped"] == 1 and (r2["daily_net"] == 0).all()
    b3 = b.copy(); b3.loc[1, "o"] = 99.1                                  # 0.9% below: still bought
    assert len(simulate_swing(b3, ent, plan, schedule=FLAT2, skip_gap_down_pct=-0.01)["trades"]) == 1


def test_each_entry_uses_its_own_bracket():
    b = frame([100, 100, 100, 100, 100, 100], spread=0.0)
    b.loc[2, "h"] = 101.5                                                 # +1.5% inside session 2
    ent = np.array([True, False, False, False, False, False])
    plan = SwingPlan(0.05, 0.05, 3)
    wide = simulate_swing(b, ent, plan, schedule=FLAT2)
    assert wide["trades"].iloc[0]["exit_reason"] == "time"
    tight = simulate_swing(b, ent, plan, schedule=FLAT2, target_pcts=np.full(6, 0.01), stop_pcts=np.full(6, 0.05))
    t = tight["trades"].iloc[0]
    assert t["exit_reason"] == "target" and t["exit_px"] == pytest.approx(101.0)
    nan = simulate_swing(b, ent, plan, schedule=FLAT2, target_pcts=np.full(6, np.nan), stop_pcts=np.full(6, 0.05))
    assert len(nan["trades"]) == 0                                       # no valid bracket: no entry


class Fixed:
    """A stand-in rule: fixed entries and brackets (tests the portfolio layer alone)."""
    rule_id, max_gap_down = "fixed", None

    def __init__(self, at, tp=0.5, sp=0.5, hold=2):
        self.at, self.tp, self.sp, self.hold = at, tp, sp, hold

    def plan(self):
        return SwingPlan(self.tp, self.sp, self.hold)

    def entries(self, df):
        e = np.zeros(len(df), bool); e[self.at] = True
        return e

    def levels(self, df):
        return np.full(len(df), self.tp), np.full(len(df), self.sp)


def test_portfolio_sums_over_slots_respects_the_universe_and_the_delay():
    a = frame([100, 100, 110, 110, 110, 110], spread=0.0)
    b = frame([50, 50, 50, 55, 55, 55], spread=0.0)
    days = pd.DatetimeIndex(a["date"])
    res = simulate_swing_portfolio({"A": a, "B": b}, Fixed(0, hold=3), schedule=CostSchedule.flat(0.0), n_slots=4, days=days)
    assert res.daily_net.iloc[2] == pytest.approx(0.10 / 4) and res.daily_net.iloc[3] == pytest.approx(0.10 / 4)
    assert len(res.trades) == 2 and res.summary()["n_trades"] == 2
    off = simulate_swing_portfolio({"A": a, "B": b}, Fixed(0, hold=3), schedule=CostSchedule.flat(0.0), n_slots=4, days=days,
                                   universe={"A": np.zeros(6, bool), "B": np.ones(6, bool)})
    assert list(off.trades["symbol"]) == ["B"]
    late = simulate_swing_portfolio({"A": a}, Fixed(0, hold=1), schedule=CostSchedule.flat(0.0), n_slots=1, days=days, delay=1)
    assert str(late.trades.iloc[0]["entry_date"].date()) == str(a["date"].iloc[2].date())     # decided a session later, filled the open after
    rnd = simulate_swing_portfolio({"A": a}, Fixed(0, hold=1), schedule=CostSchedule.flat(0.0), n_slots=1, days=days,
                                   entries_override={"A": np.array([False, False, True, False, False, False])})
    assert str(rnd.trades.iloc[0]["entry_date"].date()) == str(a["date"].iloc[3].date())


def test_the_declared_family_is_four_trials_and_the_5_minute_engines_do_not_import_it():
    fam = declared_swing_family()
    assert [r.rule_id for r in fam] == ["sw_label_t2", "sw_label_t5", "sw_label_t10", "sw_label_t5_vol15"]
    from pathlib import Path
    import aise.engine as E
    root = Path(E.__file__).parent
    for f in ("vectorized.py", "event_engine.py"):
        assert "swing" not in (root / f).read_text()
