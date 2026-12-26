"""EXPERIMENT_03 (both models must agree, low toll only, 1 h and 2 h holds): planted known answers on synthetic data."""
from datetime import datetime, timezone

import numpy as np
import pandas as pd
import pytest

from aise.clock import SimClock
from aise.costs.schedule import CostSchedule
from aise.engine.event_engine import EventEngine, ReplayFeed
from aise.engine.vectorized import simulate_portfolio
from aise.ml import rules_ens, train as T
from aise.ml.rules_ens import MAX_COST_BP, agreement, ens_family
from aise.ml.rules_ml import ModelBank
from aise.stats.sharpe import moments, psr

from ml_synth import FOLD, SCHED, SYMS, make_panel

TEST_DAYS = pd.bdate_range("2021-01-01", "2021-06-30")


def _train_both(d, panel, shuffle=None):
    for hold in (12, 24):
        parts = [T.rows_for_symbol(s, df, SCHED, np.ones(len(df), bool), frac=0.3, horizon=hold) for s, df in panel.items()]
        T.fit_all(pd.concat(parts, ignore_index=True), d / f"h{hold}", folds=[FOLD], shuffle_labels_seed=shuffle, log=lambda *_: None)


def _run(d, planted, shuffle=None):
    panel = make_panel(planted)
    _train_both(d, panel, shuffle)
    out = {}
    for rule in ens_family(d, SCHED):
        res = simulate_portfolio(panel, rule, track="5min", schedule=SCHED, n_slots=len(SYMS), days=TEST_DAYS)
        m = moments(res.daily_net.values)
        out[rule.rule_id] = {"net": float(res.daily_net.mean()), "psr": psr(m["sr"], m["T"], m["skew"], m["kurt"], m["rho"]) if m["sr"] == m["sr"] else 0.0,
                             "trades": len(res.trades), "share": res.trade_share}
    return panel, out


@pytest.fixture(scope="module")
def planted(tmp_path_factory):
    d = tmp_path_factory.mktemp("ens_planted")
    panel, out = _run(d, True)
    return d, panel, out


@pytest.fixture(scope="module")
def noise(tmp_path_factory):
    return _run(tmp_path_factory.mktemp("ens_noise"), False)[1]


def test_four_rules_with_the_declared_ids(planted):
    d, _, out = planted
    assert sorted(out) == ["ens_h12_q02", "ens_h12_q05", "ens_h24_q02", "ens_h24_q05"]
    r = {x.rule_id: x for x in ens_family(d, SCHED)}["ens_h24_q05"]
    assert r.params["hold"] == 24 and r.params["max_cost_bp"] == MAX_COST_BP and r.needs_vt


def test_planted_edge_is_found_by_the_combined_brain(planted):
    _, _, out = planted
    for rid in ("ens_h12_q05", "ens_h24_q05"):
        assert out[rid]["trades"] > 50, (rid, out[rid])
        assert out[rid]["net"] > 0 and out[rid]["psr"] > 0.95, (rid, out[rid])


def test_noise_is_not_found(noise):
    for rid, r in noise.items():
        assert not (r["net"] > 0 and r["psr"] > 0.95), (rid, r)


def test_shuffled_labels_destroy_the_edge(tmp_path_factory):
    out = _run(tmp_path_factory.mktemp("ens_shuffled"), True, shuffle=3)[1]
    for rid in ("ens_h12_q05", "ens_h24_q05"):
        assert not (out[rid]["net"] > 0 and out[rid]["psr"] > 0.95), (rid, out[rid])


def test_entry_needs_both_models_and_never_trades_more_than_either_alone(planted):
    d, panel, _ = planted
    bank = ModelBank(d / "h12", SCHED)
    df = panel["S1"]
    df = df[df["date"] >= "2021-01-01"].reset_index(drop=True)
    args = [df[k].values for k in "ohlcv"] + [df["t"]]
    entry, det = agreement(bank, "q05", *args)
    singles = {}
    for name, (p, thr, _) in det["models"].items():
        with np.errstate(invalid="ignore"):
            singles[name] = p >= thr
    assert entry.sum() > 0
    assert not (entry & ~singles["gbt"]).any() and not (entry & ~singles["rf"]).any()      # agreement is a subset of each model
    assert entry.sum() <= min(singles["gbt"].sum(), singles["rf"].sum())
    only_one = singles["gbt"] ^ singles["rf"]
    assert only_one.any() and not (entry & only_one).any()                                   # one model alone never causes an entry


def test_no_entry_when_the_toll_is_above_the_cap(planted):
    d, panel, _ = planted
    dear = CostSchedule.flat(2.0)                    # 4 bp round trip > 3 bp cap
    df = panel["S1"]
    df = df[df["date"] >= "2021-01-01"].reset_index(drop=True)
    args = [df[k].values for k in "ohlcv"] + [df["t"]]
    entry, det = agreement(ModelBank(d / "h12", dear), "q05", *args)
    assert not det["cheap"].any() and not entry.any()
    rules_ens._BANKS.pop(str(d / "h12"), None)
    for rule in ens_family(d, dear, holds=(12,)):
        assert rule.signal(*args[:5], args[5]).sum() == 0
    rules_ens._BANKS.clear()


def test_hold_lengths_are_one_and_two_hours_and_never_cross_a_day(planted):
    d, panel, _ = planted
    df = panel["S2"]
    df = df[df["date"] >= "2021-01-01"].reset_index(drop=True)
    args = [df[k].values for k in "ohlcv"] + [df["t"]]
    day = pd.DatetimeIndex(df["date"]).values
    for rule in ens_family(d, SCHED):
        pos = rule.signal(*args[:5], args[5]).astype(int)
        hold = rule.params["hold"]
        edges = np.flatnonzero(np.diff(np.r_[0, pos, 0]))
        starts, ends = edges[::2], edges[1::2]
        assert len(starts) > 0
        for a, b in zip(starts, ends):
            assert day[a] == day[b - 1], "a hold crossed the overnight"
            run = b - a
            at_day_end = b == len(pos) or day[b] != day[a]
            assert run % hold == 0 or at_day_end, (rule.rule_id, run)     # back-to-back holds chain in whole multiples; day end cuts short


def test_event_engine_equals_vectorized_and_short_history_equals_full(planted):
    d, panel, _ = planted
    rule = {x.rule_id: x for x in ens_family(d, SCHED)}["ens_h24_q05"]
    sub = {s: df[(df["date"] >= "2021-01-04") & (df["date"] <= "2021-01-29")].reset_index(drop=True) for s, df in list(panel.items())[:2]}
    vec = simulate_portfolio(sub, rule, track="5min", schedule=SCHED, delay=0, n_slots=2, keep_symbols=True)
    eng = EventEngine(rule, track="5min", schedule=SCHED, clock=SimClock(datetime(2020, 1, 1, tzinfo=timezone.utc)), delay=0)
    eng.run_replay(ReplayFeed(sub))
    ev = eng.daily_net(2).reindex(vec.daily_net.index).fillna(0.0)
    assert len(vec.trades) > 0 and np.allclose(ev.values, vec.daily_net.values, atol=1e-9)
    df = panel["S1"]
    df = df[(df["date"] >= "2020-11-01") & (df["date"] <= "2021-03-31")].reset_index(drop=True)
    args = [df[k].values for k in "ohlcv"]
    full = rule.signal(*args, df["t"])
    for t in range(1500, len(df), 11):
        a = slice(max(0, t - 399), t + 1)
        assert rule.signal(*(x[a] for x in args), df["t"].iloc[a])[-1] == full[t], t


# ------------------------------------------------------------------ live-system pieces: narration and the auditor's checks
def _feat(pg=0.62, tg=0.58, pr=0.55, tr=0.53, cost=2.1, hold=12, sha_g="aa", sha_r="bb"):
    return {"close": 100.0, "ens_quantile": "q05", "ens_hold_bars": hold, "ens_max_cost_bp": 3.0, "ens_cost_bp": cost, "ens_cost_ok": cost <= 3.0,
            "ens_entry_now": bool(pg >= tg and pr >= tr and cost <= 3.0),
            "ens_gbt": {"probability": pg, "threshold": tg, "agrees": pg >= tg, "model_file": "gbt/live.joblib", "model_sha256": sha_g},
            "ens_rf": {"probability": pr, "threshold": tr, "agrees": pr >= tr, "model_file": "rf/live.joblib", "model_sha256": sha_r}}


def test_plain_english_for_combined_brain_decisions():
    from aise.viewer.narrate import decision_text

    base = {"symbol": "AAPL", "module_versions": {"rule": "ens_h12_q05", "params": {"hold": 12, "quantile": "q05"}}}
    yes, _ = decision_text({**base, "action": "BUY", "reason_code": "SIGNAL", "features": _feat()})
    assert "both models agree and the toll is low" in yes and "trees 62% (yes, needs 58%)" in yes and "forest 55% (yes, needs 53%)" in yes
    no, _ = decision_text({**base, "action": "HOLD", "reason_code": "NO_SIGNAL", "features": _feat(pr=0.40)})
    assert "no new entry" in no and "forest 40% (no, needs 53%)" in no
    dear, _ = decision_text({**base, "action": "HOLD", "reason_code": "NO_SIGNAL", "features": _feat(cost=5.4)})
    assert "too high" in dear
    cold, _ = decision_text({**base, "action": "HOLD", "reason_code": "NO_SIGNAL", "features": {"close": 100.0}})
    assert "no opinion yet" in cold


def test_auditor_flags_a_combined_brain_buy_without_both_models_or_with_a_wrong_model_file(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from aise import auditor as A
    from aise.hashing import sha256_file
    from aise.ml import rules_ens

    (tmp_path / "gbt").mkdir()
    (tmp_path / "rf").mkdir()
    (tmp_path / "gbt" / "live.joblib").write_bytes(b"trees")
    (tmp_path / "rf" / "live.joblib").write_bytes(b"forest")
    monkeypatch.setitem(rules_ens.DEFAULT_DIRS, 12, tmp_path)
    good_g, good_r = sha256_file(tmp_path / "gbt" / "live.joblib"), sha256_file(tmp_path / "rf" / "live.joblib")

    def run(feat, action="BUY", earlier=()):
        seen = []
        me = SimpleNamespace(rep=SimpleNamespace(test=lambda name, ok, sev, msg, **ref: seen.append((name, bool(ok), sev))))
        d = SimpleNamespace(p={"action": action, "bar_time": "2026-11-05T15:00:00+00:00", "features": feat})
        A.Audit._check_ens_decision(me, d, [d, *earlier], "critical", True, {})
        return {n: ok for n, ok, _ in seen if not ok}, seen

    bad, seen = run(_feat(sha_g=good_g, sha_r=good_r))
    assert not bad and len(seen) == 3                                                     # two hash checks + the BUY check, all fine
    assert "ens_buy_has_both_models_and_low_toll" in run(_feat(pr=0.40, sha_g=good_g, sha_r=good_r))[0]      # only one model said yes
    assert "ens_buy_has_both_models_and_low_toll" in run(_feat(cost=5.0, sha_g=good_g, sha_r=good_r))[0]     # toll over the cap
    assert "ml_model_hash_matches_file" in run(_feat(sha_g="tampered", sha_r=good_r))[0]                      # a different model file decided
    earlier = SimpleNamespace(p={"action": "HOLD", "bar_time": "2026-11-05T14:50:00+00:00", "features": _feat(sha_g=good_g, sha_r=good_r)})
    # Issue A (review 2026-11-07): a BUY is always judged on its own bar; an earlier yes no longer excuses it (there are no mid-hold entries now)
    assert "ens_buy_has_both_models_and_low_toll" in run(_feat(pr=0.40, sha_g=good_g, sha_r=good_r), earlier=[earlier])[0]
    # a mid-hold HOLD bar (not a fresh trigger) with one model under its threshold is by design and is not tested
    seen_hold: list = []
    me2 = SimpleNamespace(rep=SimpleNamespace(test=lambda name, ok, sev, msg, **ref: seen_hold.append(name)))
    A.Audit._check_ens_decision(me2, SimpleNamespace(p={"action": "HOLD", "bar_time": "x", "features": _feat(pr=0.40, sha_g=good_g, sha_r=good_r)}), [], "high", False, {}, False)
    assert "ens_buy_has_both_models_and_low_toll" not in seen_hold and "ml_model_hash_matches_file" in seen_hold
    assert not run(_feat(pr=0.40, sha_g=good_g, sha_r=good_r), action="HOLD")[0]         # a HOLD needs no yes
