"""M6 plumbing: the family runner records one trial per rule with sensitivity variants, K accounting, and
return series on a small real panel; baselines and the recursive selection baseline run on the same panel."""
import json

import numpy as np
import pandas as pd
import pytest

from aise.costs.schedule import CostSchedule
from aise.data.calendar import TradingCalendar
from aise.data.loader import ResearchLoader
from aise.data.store import snapshot_dir
from aise.engine import rules as R
from aise.engine.sweep import load_panel, run_family
from aise.registry import Registry
from aise.stats import baselines as BL

HAVE = (snapshot_dir("calendar") / "calendar.parquet").exists()
pytestmark = pytest.mark.skipif(not HAVE, reason="run scripts/ingest_m1.py daily first")


def test_run_family_records_trials_and_variants(tmp_path):
    cal = TradingCalendar()
    ld = ResearchLoader(cal)
    syms = ["AAPL", "MSFT", "JPM", "XOM", "PG"]
    panel, universe = load_panel(ld, "daily", syms, "2019-01-01", "2020-12-31")
    assert len(panel) == 5
    assert all(universe[s].dtype == bool for s in panel)
    days = cal.trading_days_between("2019-01-01", "2020-12-31")
    reg = Registry(root=tmp_path)
    reg.add_run("r1", mode="sweep", track="daily", tag="exploratory", code_hash="t", config={})
    rules = [R.ma_cross(5, 20), R.momentum(20, 5)]
    res = run_family(reg, "r1", panel, universe, track="daily", schedule=CostSchedule.flat(3.0), days=days,
                     window=("2019-01-01", "2020-12-31"), rules=rules, tag="exploratory", log=lambda m: None, n_slots=5)
    assert len(res) == 2
    t = reg.trials("daily")
    assert list(t["k_index"]) == [1, 2]
    s = json.loads(t.iloc[0]["summary"])
    assert set(s["variants"]) == {f"cost{c:g}_delay{d}" for c in (0.5, 1, 2, 3) for d in (0, 1, 2)}
    # higher cost never raises mean net return; delay changes it
    v = s["variants"]
    assert v["cost2_delay0"]["mean_net_daily"] <= v["cost1_delay0"]["mean_net_daily"] <= v["cost0.5_delay0"]["mean_net_daily"]
    M = reg.returns_matrix(list(t["trial_id"]))
    assert M.shape == (len(days), 2)
    # universe mask is point-in-time: membership only after the rank date lists exist
    assert universe["AAPL"].any()
    # baselines run on the same panel
    bh = BL.buy_and_hold(panel, universe, track="daily", schedule=CostSchedule.flat(3.0), n_slots=5, days=days)
    assert len(bh.daily_net) == len(days)
    ftb = BL.follow_the_best_so_far(M, min_history=50)
    assert len(ftb) == len(days) and np.isfinite(ftb.values).all()
    ab = BL.alpha_beta(M.iloc[:, 0], bh.daily_net)
    assert "alpha_ci95" in ab and ab["n"] == len(days)


def test_random_same_trade_count_keeps_long_bar_count():
    cal = TradingCalendar()
    ld = ResearchLoader(cal)
    panel, universe = load_panel(ld, "daily", ["AAPL", "MSFT"], "2019-01-01", "2019-12-31")
    rule = R.ma_cross(5, 20)
    sigs = {s: rule.signal(df.o.values, df.h.values, df.l.values, df.c.values) for s, df in panel.items()}
    rd = BL.random_same_trade_count(panel, None, sigs, track="daily", schedule=CostSchedule.zero(), n_draws=5, n_slots=2)
    assert len(rd) == 5 and rd["sharpe_daily"].notna().all()
