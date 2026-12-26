"""The chunked (symbol-outer, accumulate) runner must equal simulate_portfolio exactly, on both tracks."""
import numpy as np
import pandas as pd
import pytest

from aise.costs.schedule import CostSchedule
from aise.data.calendar import TradingCalendar
from aise.data.loader import ResearchLoader
from aise.data.store import snapshot_dir
from aise.engine import rules as R
from aise.engine.chunked import AccResult, PRIMARY, merge, run_chunk, vkey
from aise.engine.sweep import load_panel
from aise.engine.vectorized import simulate_portfolio
from aise.paths import RAW

HAVE = (snapshot_dir("calendar") / "calendar.parquet").exists() and (RAW / "quotes" / "schedule_measured.json").exists()
pytestmark = pytest.mark.skipif(not HAVE, reason="needs ingested data and the measured schedule")
SCHED = RAW / "quotes" / "schedule_measured.json"


@pytest.mark.parametrize("track,start,end", [("daily", "2022-01-03", "2022-12-30"), ("5min", "2023-06-01", "2023-07-31")])
def test_chunked_equals_portfolio(track, start, end):
    cal = TradingCalendar()
    days = cal.trading_days_between(start, end)
    syms = ["AAPL", "MSFT", "JPM", "XOM"]
    ids = ["ma_5_20", "chan_10", "mom_20_5", "rev_1_1"]
    parts = [run_chunk((syms[:2], track, "B", start, end, str(SCHED), [str(d.date()) for d in days], ids)),
             run_chunk((syms[2:], track, "B", start, end, str(SCHED), [str(d.date()) for d in days], ids))]
    acc = merge(parts, len(days))
    assert acc["_n_symbols"] == 4
    panel, _ = load_panel(ResearchLoader(cal), track, syms, start, end)
    sched = CostSchedule.load(SCHED)
    universe = {s: np.ones(len(df), bool) for s, df in panel.items()}
    for rid in ids:
        rule = R.by_id(rid)
        for cm, d in ((1.0, 0), (2.0, 1)):
            ref = simulate_portfolio(panel, rule, track=track, schedule=sched, cost_multiplier=cm, delay=d, n_slots=4, universe=universe, days=days)
            got = AccResult.build(rid, acc[(rid, vkey(cm, d))], days, 4)
            assert np.allclose(got.daily_net.values, ref.daily_net.values, atol=1e-12), (rid, cm, d)
            assert np.allclose(got.daily_gross.values, ref.daily_gross.values, atol=1e-12)
            a, b = got.summary(), ref.summary()
            for k in ("n_trades", "trade_share", "mean_net_bp_per_trade", "mean_gross_bp_per_trade", "mean_cost_bp_per_trade", "sharpe_daily", "total_net", "max_drawdown"):
                assert np.isclose(a[k], b[k], rtol=1e-9, atol=1e-12, equal_nan=True), (rid, k, a[k], b[k])
    # baselines: always-long equals the portfolio of ones
    ones = {s: np.ones(len(df), np.int8) for s, df in panel.items()}
    ref = simulate_portfolio(panel, R.ma_cross(5, 20), track=track, schedule=sched, n_slots=4, universe=universe, days=days, signals=ones)
    got = AccResult.build("always_long", acc[("always_long", PRIMARY)], days, 4)
    assert np.allclose(got.daily_net.values, ref.daily_net.values, atol=1e-12)
