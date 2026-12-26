import numpy as np
import pandas as pd
import pytest

from aise.engine.vectorized import simulate_portfolio
from aise.ml import train as T
from aise.ml.rules_ml import ml_family
from aise.stats.sharpe import moments, psr

from ml_synth import FOLD, SCHED, SYMS, build_sample, make_panel, train_into

TEST_DAYS = pd.bdate_range("2021-01-01", "2021-06-30")


def _run(tmp_path, planted, shuffle=None):
    panel = make_panel(planted)
    train_into(tmp_path, panel, shuffle=shuffle)
    out = {}
    for rule in ml_family(tmp_path, SCHED):
        res = simulate_portfolio(panel, rule, track="5min", schedule=SCHED, n_slots=len(SYMS), days=TEST_DAYS)
        m = moments(res.daily_net.values)
        out[rule.rule_id] = {"net": float(res.daily_net.mean()), "psr": psr(m["sr"], m["T"], m["skew"], m["kurt"], m["rho"]),
                             "trades": len(res.trades), "share": res.trade_share}
    return out


@pytest.fixture(scope="module")
def planted(tmp_path_factory):
    return _run(tmp_path_factory.mktemp("planted"), True)


@pytest.fixture(scope="module")
def noise(tmp_path_factory):
    return _run(tmp_path_factory.mktemp("noise"), False)


@pytest.fixture(scope="module")
def shuffled(tmp_path_factory):
    return _run(tmp_path_factory.mktemp("shuffled"), True, shuffle=3)


def test_planted_edge_is_found(planted):
    for m in ("gbt", "rf"):
        r = planted[f"ml_{m}_q05"]
        assert r["trades"] > 100, r
        assert r["net"] > 0 and r["psr"] > 0.95, (m, r)


def test_noise_is_not_found(noise):
    for k, r in noise.items():
        assert not (r["net"] > 0 and r["psr"] > 0.95), (k, r)


def test_shuffled_labels_destroy_the_edge(shuffled):
    for m in ("gbt", "rf"):
        r = shuffled[f"ml_{m}_q05"]
        assert not (r["net"] > 0 and r["psr"] > 0.95), (m, r)


def test_trade_share_follows_the_quantile(planted):
    # tighter threshold -> fewer bars in position (roughly 10% > 5% > 2% of eligible bars, times the hold)
    for m in ("gbt", "rf"):
        s = [planted[f"ml_{m}_{q}"]["share"] for q in ("q10", "q05", "q02")]
        assert s[0] >= s[1] >= s[2]


def test_fold_hygiene_real_fold_table():
    folds = T.fold_table()
    assert len(folds) == 8 and folds[-1]["live"]
    assert folds[0]["test_start"] == "2018-04-01" and folds[6]["test_end"] == "2024-10-31"
    for f in folds:
        T.check_fold_hygiene(f)
        assert pd.Timestamp(f["thr_end"]) < pd.Timestamp("2024-11-01")
        assert pd.Timestamp(f["fit_end"]) < pd.Timestamp(f["thr_start"]) and pd.Timestamp(f["thr_end"]) < pd.Timestamp(f["test_start"])
    # contiguous test periods
    for a, b in zip(folds[:-1], folds[1:]):
        assert pd.Timestamp(b["test_start"]) - pd.Timestamp(a["test_end"]) == pd.Timedelta(days=1)


def test_fold_hygiene_in_the_sample_used(tmp_path):
    panel = make_panel(True)
    sample = train_into(tmp_path, panel, names=("gbt",))
    tr = T._select(sample, FOLD["fit_start"], FOLD["fit_end"])
    th = T._select(sample, FOLD["thr_start"], FOLD["thr_end"])
    assert tr["date"].max() < pd.Timestamp(FOLD["thr_start"]) <= th["date"].min()
    assert th["date"].max() < pd.Timestamp(FOLD["test_start"])
    assert sample["date"].max() < pd.Timestamp("2024-11-01")


def test_sealed_dates_refused():
    df = make_panel(True, start="2024-10-25", end="2024-11-05")["S0"]
    with pytest.raises(AssertionError):
        T.rows_for_symbol("S0", df, SCHED, np.ones(len(df), bool))


def test_sample_is_a_fixed_hash_subset():
    df = make_panel(True, start="2020-01-02", end="2020-02-28")["S0"]
    a = T.rows_for_symbol("S0", df, SCHED, np.ones(len(df), bool))
    b = T.rows_for_symbol("S0", df, SCHED, np.ones(len(df), bool))
    assert a.equals(b) and 0.04 < len(a) / len(df) < 0.10


def test_repeatable_fits(tmp_path):
    panel = make_panel(True)
    sample = build_sample(panel)
    th = T._select(sample, FOLD["thr_start"], FOLD["thr_end"])
    X = th[T.FEATURE_NAMES].values
    m1, _ = T.fit_fold(sample, FOLD, "gbt")
    m2, _ = T.fit_fold(sample, FOLD, "gbt")
    assert np.array_equal(m1.predict_proba(X), m2.predict_proba(X))
    r1, _ = T.fit_fold(sample, FOLD, "rf")
    r2, _ = T.fit_fold(sample, FOLD, "rf")
    assert np.allclose(r1.predict_proba(X), r2.predict_proba(X), atol=1e-12, rtol=0)


def test_manifest_has_hashes_and_thresholds(tmp_path):
    import json

    train_into(tmp_path, make_panel(True), names=("gbt",))
    m = json.loads((tmp_path / "manifest.json").read_text())
    e = m["models"]["gbt"][0]
    assert len(e["sha256"]) == 64 and set(e["thresholds"]) == {"q10", "q05", "q02"}
    assert e["thresholds"]["q10"] <= e["thresholds"]["q05"] <= e["thresholds"]["q02"]
    assert m["feature_names"][-1] == "cost_bp" and len(m["feature_names"]) == 18 and m["libraries"]["scikit-learn"]
