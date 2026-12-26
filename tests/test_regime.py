import numpy as np
import pandas as pd

from aise import regime as R


def closes(vals, start="2026-01-02"):
    return pd.Series(vals, index=pd.bdate_range(start, periods=len(vals)), dtype=float)


def test_label_thresholds_exact():
    assert R.label_from_ret(0.0201) == R.BULL and R.label_from_ret(0.02) == R.SIDE
    assert R.label_from_ret(-0.0201) == R.BEAR and R.label_from_ret(-0.02) == R.SIDE and R.label_from_ret(None) is None


def test_daily_labels_use_only_trailing_closes():
    c = closes(np.linspace(100, 130, 60))
    full = R.daily_labels(c)
    cut = R.daily_labels(c.iloc[:45])
    assert full.loc[cut.index[-1], "ret20"] == cut.iloc[-1]["ret20"]          # a later close never changes an earlier label
    c2 = c.copy(); c2.iloc[50:] = 1.0
    assert R.daily_labels(c2).loc[cut.index, "ret20"].equals(cut["ret20"])


def test_decision_uses_previous_trading_days_label_not_todays():
    # flat, then a huge jump on the last day: that day's decision must still say sideways (its own close is not known yet)
    v = [100.0] * 40 + [100.0, 130.0]
    c = closes(v)
    book = R.RegimeBook({"AAA": c, "SPY": c})
    last_day = c.index[-1]
    bar = pd.Timestamp(last_day).tz_localize("America/New_York") + pd.Timedelta(hours=10)
    ctx = book.context("AAA", bar)
    assert ctx["stock"] == "sideways" and ctx["as_of"] == str(c.index[-2].date())
    nxt = pd.Timestamp(c.index[-1] + pd.offsets.BDay(1)).tz_localize("America/New_York") + pd.Timedelta(hours=10)
    assert book.context("AAA", nxt)["stock"] == "bullish"                      # the next day sees the jump


def test_context_unknowns_are_none_not_errors():
    book = R.RegimeBook({"SPY": closes(np.linspace(100, 90, 40))})
    ctx = book.context("ZZZ", pd.Timestamp("2026-03-02 15:00", tz="UTC"))
    assert ctx["stock"] is None and ctx["market"] == "bearish" and R.check_consistent(ctx)


def test_check_consistent_flags_a_wrong_label():
    ok = {"definition": R.DEFINITION_ID, "stock": "bullish", "stock_ret20": 0.05, "market": None, "market_ret20": None}
    assert R.check_consistent(ok)
    assert not R.check_consistent({**ok, "stock": "bearish"})


def test_transition_matrix_and_stationary_known_answer():
    lab = pd.Series([1, 1, 1, 0, 0, 1, 1, -1, -1, 0])
    P = R.transition_matrix(lab)
    assert np.allclose(P.sum(axis=1), 1.0)
    pi = R.stationary(P)
    assert np.isclose(pi.sum(), 1.0) and np.allclose(pi @ P, pi, atol=1e-9)


def test_overlapping_windows_make_moods_sticky_in_pure_noise():
    # the documented caveat: persistence appears even in a random walk
    rng = np.random.default_rng(0)
    c = closes(100 * np.exp(np.cumsum(rng.normal(0, 0.01, 4000))))
    lab = R.daily_labels(c)["label"]
    P = R.transition_matrix(lab)
    assert min(P[0, 0], P[1, 1], P[2, 2]) > 0.7
