"""M5: the event-clock replay matches the vectorized engine on real data, both tracks (R15.7)."""
from datetime import datetime, timezone

import numpy as np
import pandas as pd
import pytest

from aise.clock import SimClock
from aise.costs.schedule import CostSchedule
from aise.data import bars as B
from aise.data.calendar import TradingCalendar
from aise.data.loader import ResearchLoader
from aise.data.store import snapshot_dir
from aise.engine import rules as R
from aise.engine.event_engine import EventEngine, ReplayFeed
from aise.engine.vectorized import simulate_portfolio
from aise.eventlog import EventLog, verify_chain

HAVE = (snapshot_dir("calendar") / "calendar.parquet").exists()
pytestmark = pytest.mark.skipif(not HAVE, reason="run scripts/ingest_m1.py daily first")
SCHED = CostSchedule.flat(3.0)
RULES = [R.ma_cross(5, 20), R.channel_breakout(10), R.momentum(20, 5), R.reversal(1, 1.0)]
TOL = 1e-9


def _panel(track, symbols, start, end):
    ld = ResearchLoader(TradingCalendar())
    panel = {}
    for s in symbols:
        df = ld.bars(s, track, start=start, end=end, split_adjusted=(track == "daily"))
        if len(df):
            panel[s] = df
    return panel


@pytest.mark.parametrize("delay", [0, 1, 2])
def test_parity_daily(delay):
    panel = _panel("daily", ["AAPL", "MSFT", "JPM"], "2023-06-01", "2023-08-31")
    assert len(panel) == 3
    for rule in RULES:
        vec = simulate_portfolio(panel, rule, track="daily", schedule=SCHED, delay=delay, n_slots=3, keep_symbols=True)
        eng = EventEngine(rule, track="daily", schedule=SCHED, clock=SimClock(datetime(2023, 1, 1, tzinfo=timezone.utc)), delay=delay)
        eng.run_replay(ReplayFeed(panel))
        ev = eng.daily_net(3).reindex(vec.daily_net.index).fillna(0.0)
        assert np.allclose(ev.values, vec.daily_net.values, atol=TOL), f"{rule.rule_id} delay {delay}: daily net differs"
        _compare_trades(vec.trades, pd.DataFrame(eng.trades), rule.rule_id)


@pytest.mark.parametrize("delay", [0, 1])
def test_parity_5min(delay):
    have = [s for s in ("AAPL", "MSFT", "AMZN", "GOOGL", "NVDA", "JPM") if s in B.available_symbols("5min")][:3]
    if len(have) < 3:
        pytest.skip("need three symbols of 5-minute bars (ingest running)")
    panel = _panel("5min", have, "2023-06-01", "2023-08-31")
    for rule in RULES:
        vec = simulate_portfolio(panel, rule, track="5min", schedule=SCHED, delay=delay, n_slots=3, keep_symbols=True)
        eng = EventEngine(rule, track="5min", schedule=SCHED, clock=SimClock(datetime(2023, 1, 1, tzinfo=timezone.utc)), delay=delay)
        eng.run_replay(ReplayFeed(panel))
        ev = eng.daily_net(3).reindex(vec.daily_net.index).fillna(0.0)
        assert np.allclose(ev.values, vec.daily_net.values, atol=TOL), f"{rule.rule_id} delay {delay}: daily net differs"
        _compare_trades(vec.trades, pd.DataFrame(eng.trades), rule.rule_id)


def _compare_trades(vt: pd.DataFrame, et: pd.DataFrame, rid: str):
    vt = vt[~vt["open_at_end"]] if len(vt) else vt
    assert len(vt) == len(et), f"{rid}: {len(vt)} vectorized vs {len(et)} event trades"
    if len(vt) == 0:
        return
    key = ["symbol", "entry_time"]
    a = vt.sort_values(key).reset_index(drop=True)
    b = et.sort_values(key).reset_index(drop=True)
    assert (a["symbol"].values == b["symbol"].values).all()
    assert (pd.to_datetime(a["entry_time"]).values == pd.to_datetime(b["entry_time"]).values).all()
    assert (pd.to_datetime(a["exit_time"]).values == pd.to_datetime(b["exit_time"]).values).all()
    assert np.allclose(a["gross_bp"], b["gross_bp"], atol=1e-6) and np.allclose(a["cost_bp"], b["cost_bp"], atol=1e-9)


def test_replay_writes_decisions_predictions_and_executions(tmp_path):
    panel = _panel("daily", ["AAPL"], "2023-06-01", "2023-07-31")
    clock = SimClock(datetime(2023, 1, 1, tzinfo=timezone.utc))
    log = EventLog("replay_test", clock, root=tmp_path, code_hash_value="x", fsync=False)
    eng = EventEngine(R.ma_cross(5, 20), track="daily", schedule=SCHED, clock=clock, log=log)
    eng.run_replay(ReplayFeed(panel))
    log.close()
    n = verify_chain(log.path)
    from aise.eventlog import read_log
    recs = list(read_log(log.path))
    types = pd.Series([r["record_type"] for r in recs]).value_counts()
    assert types["decision"] == len(panel["AAPL"])          # one decision per bar incl. HOLD
    assert types["prediction"] == types["decision"]          # commit before outcome
    for r in recs:
        assert r["available_at"] <= r["committed_at"]
        if r["record_type"] == "decision":
            assert "sma_20" in r["payload"]["features"]
    assert n == len(recs)


# ---- EXPERIMENT_02 (ML rules): parity on a synthetic panel; real-data models do not exist before the declaration ----
@pytest.fixture(scope="module")
def ml_setup(tmp_path_factory):
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).parent))
    from ml_synth import SCHED as MLS, make_panel, train_into
    from aise.ml.rules_ml import ml_family

    d = tmp_path_factory.mktemp("ml_parity")
    panel = make_panel(True)
    train_into(d, panel, names=("gbt", "rf"))
    return panel, ml_family(d, MLS), MLS


@pytest.mark.parametrize("delay", [0, 1])
def test_parity_ml_rule(ml_setup, delay):
    panel, rules, MLS = ml_setup
    sub = {s: df[(df["date"] >= "2020-12-21") & (df["date"] <= "2021-01-15")].reset_index(drop=True) for s, df in list(panel.items())[:2]}
    for rule in [r for r in rules if r.rule_id in ("ml_gbt_q05", "ml_gbt_q10")]:
        vec = simulate_portfolio(sub, rule, track="5min", schedule=MLS, delay=delay, n_slots=2, keep_symbols=True)
        eng = EventEngine(rule, track="5min", schedule=MLS, clock=SimClock(datetime(2020, 1, 1, tzinfo=timezone.utc)), delay=delay)
        eng.run_replay(ReplayFeed(sub))
        ev = eng.daily_net(2).reindex(vec.daily_net.index).fillna(0.0)
        assert len(vec.trades) > 0
        assert np.allclose(ev.values, vec.daily_net.values, atol=TOL), f"{rule.rule_id} delay {delay}: daily net differs"
        _compare_trades(vec.trades, pd.DataFrame(eng.trades), rule.rule_id)


def test_ml_signal_from_last_400_bars_equals_full(ml_setup):
    panel, rules, _ = ml_setup
    df = panel["S1"]
    df = df[(df["date"] >= "2020-11-01") & (df["date"] <= "2021-03-31")].reset_index(drop=True)
    args = [df[k].values for k in "ohlcv"]
    for rule in rules:
        full = rule.signal(*args, df["t"])
        got = 0
        for t in range(1500, len(df), 7):
            a = slice(max(0, t - 399), t + 1)
            cut = rule.signal(*(x[a] for x in args), df["t"].iloc[a])
            assert cut[-1] == full[t], (rule.rule_id, t)
            got += int(full[t])
        if rule.rule_id.endswith("q10") and "gbt" in rule.rule_id:
            assert got > 0
