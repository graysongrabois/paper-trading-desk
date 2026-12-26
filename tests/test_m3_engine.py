"""M3: known-answer tests, sign invariants, session rules, streaming-vs-batch parity, seeded-bug suite."""
from datetime import timedelta

import numpy as np
import pandas as pd
import pytest

from aise.costs.schedule import CostSchedule
from aise.engine import rules as R
from aise.engine import vectorized as V
from aise.engine.rules import Rule, declared_family


# go through the module so the seeded-bug suite's monkeypatches take effect
def simulate_symbol(*a, **k):
    return V.simulate_symbol(*a, **k)


def simulate_portfolio(*a, **k):
    return V.simulate_portfolio(*a, **k)


def execute_positions(*a, **k):
    return V.execute_positions(*a, **k)


ZERO = CostSchedule.zero()
FLAT5 = CostSchedule.flat(5.0)


def make_daily(n=400, seed=1, start_px=100.0):
    rng = np.random.default_rng(seed)
    r = rng.normal(0, 0.01, n)
    c = start_px * np.exp(np.cumsum(r))
    o = c * np.exp(rng.normal(0, 0.003, n))
    h = np.maximum(o, c) * (1 + np.abs(rng.normal(0, 0.003, n)))
    l = np.minimum(o, c) * (1 - np.abs(rng.normal(0, 0.003, n)))
    t = pd.date_range("2020-01-01 05:00", periods=n, freq="B", tz="UTC")
    date = t.tz_convert("America/New_York").normalize().tz_localize(None)
    return pd.DataFrame({"symbol": "SYN", "t": t, "o": o, "h": h, "l": l, "c": c, "date": date})


def make_5min(n_days=5, seed=2):
    rng = np.random.default_rng(seed)
    rows = []
    px = 100.0
    day = pd.Timestamp("2024-01-16")
    for _ in range(n_days):
        t = pd.Timestamp(f"{day.date()} 09:30", tz="America/New_York")
        for _ in range(78):
            o = px
            c = o * np.exp(rng.normal(0, 0.001))
            rows.append({"symbol": "SYN", "t": t.tz_convert("UTC"), "o": o, "h": max(o, c) * 1.0005, "l": min(o, c) * 0.9995, "c": c, "date": day})
            px = c
            t += timedelta(minutes=5)
        day += pd.offsets.BDay(1)
    return pd.DataFrame(rows)


def planted(name, fn, warmup=0):
    return Rule(name, "planted", {}, "test", fn, warmup)


def perfect_isolated(o, direction=+1):
    """Decided at close t (even t only): long iff next-open to next-next-open move has `direction`."""
    n = len(o)
    s = np.zeros(n, dtype=np.int8)
    for t in range(0, n - 2, 2):
        if direction * (o[t + 2] - o[t + 1]) > 0:
            s[t] = 1
    return s


# ---------- known-answer tests ----------

def test_perfect_foresight_earns_exact_pnl_and_mirror_loses_in_logs():
    bars = make_daily()
    o = bars["o"].values
    s_up = perfect_isolated(o, +1)
    s_dn = perfect_isolated(o, -1)
    res_up = simulate_symbol("SYN", bars, planted("up", lambda o, h, l, c: s_up), track="daily", schedule=ZERO)
    res_dn = simulate_symbol("SYN", bars, planted("dn", lambda o, h, l, c: s_dn), track="daily", schedule=ZERO)
    exp_up = np.prod([o[t + 2] / o[t + 1] for t in range(0, len(o) - 2, 2) if o[t + 2] > o[t + 1]]) - 1
    exp_dn = np.prod([o[t + 2] / o[t + 1] for t in range(0, len(o) - 2, 2) if o[t + 2] < o[t + 1]]) - 1
    assert abs(np.prod(1 + res_up.daily_net.values) - 1 - exp_up) < 1e-10
    assert abs(np.prod(1 + res_dn.daily_net.values) - 1 - exp_dn) < 1e-10
    assert exp_up > 0 > exp_dn
    # mirror: on inverted prices (p -> 1/p) the "up" strategy's log P&L is exactly minus the "dn" strategy's
    inv = bars.copy()
    for k in ("o", "c"):
        inv[k] = 1.0 / bars[k]
    inv["h"], inv["l"] = 1.0 / bars["l"], 1.0 / bars["h"]
    s_up_inv = perfect_isolated(inv["o"].values, +1)
    assert np.array_equal(s_up_inv, s_dn)
    res_mirror = simulate_symbol("SYN", inv, planted("m", lambda o, h, l, c: s_up_inv), track="daily", schedule=ZERO)
    assert abs(np.sum(np.log1p(res_mirror.daily_net.values)) + np.sum(np.log1p(res_dn.daily_net.values))) < 1e-10


def test_zero_signal_is_exactly_zero_at_any_cost():
    bars = make_daily()
    for sched in (ZERO, FLAT5, CostSchedule.flat(50)):
        res = simulate_symbol("SYN", bars, planted("z", lambda o, h, l, c: np.zeros(len(c), np.int8)), track="daily", schedule=sched)
        assert np.all(res.daily_net.values == 0) and len(res.trades) == 0


def test_no_edge_prices_earn_exactly_minus_costs():
    bars = make_daily()
    for k in ("o", "h", "l", "c"):
        bars[k] = 100.0
    s = np.zeros(len(bars), np.int8)
    s[10:20] = 1
    s[50:51] = 1
    res = simulate_symbol("SYN", bars, planted("p", lambda o, h, l, c: s), track="daily", schedule=FLAT5)
    assert len(res.trades) == 2
    assert abs(np.sum(res.daily_gross.values)) == 0
    assert abs(np.sum(res.daily_net.values) + 4 * 5.0 / 1e4) < 1e-12  # 2 trades x 2 sides x 5 bp


def test_always_long_equals_buy_and_hold_minus_costs():
    bars = make_daily()
    for delay in (0, 1, 2):
        res = simulate_symbol("SYN", bars, planted("al", lambda o, h, l, c: np.ones(len(c), np.int8)), track="daily", schedule=FLAT5, delay=delay)
        first = 1 + delay
        bh = bars["c"].values[-1] / bars["o"].values[first] - 1
        tot_gross = np.prod(1 + res.daily_gross.values) - 1
        assert abs(tot_gross - bh) < 1e-10
        # one entry fill only, 5 bp on entry: net = (1+gross)*(1-5bp)... exact in per-bar form
        net_expected = np.prod(1 + res.daily_gross.values - np.where(np.arange(len(bars)) == first, 5e-4, 0.0)) - 1
        assert abs(np.prod(1 + res.daily_net.values) - 1 - net_expected) < 1e-10
        assert len(res.trades) == 1 and bool(res.trades["open_at_end"].iloc[0])


def test_scale_invariance_in_bp():
    bars = make_daily()
    rule = R.ma_cross(5, 20)
    a = simulate_symbol("SYN", bars, rule, track="daily", schedule=FLAT5)
    b2 = bars.copy()
    for k in ("o", "h", "l", "c"):
        b2[k] = bars[k] * 2
    b = simulate_symbol("SYN", b2, rule, track="daily", schedule=FLAT5)
    assert np.allclose(a.daily_net.values, b.daily_net.values, atol=1e-14)
    assert np.allclose(a.trades["net_bp"].values, b.trades["net_bp"].values)


def test_delaying_signal_equals_delay_parameter():
    bars = make_daily()
    rule = R.ma_cross(5, 20)
    sig = rule.signal(bars.o.values, bars.h.values, bars.l.values, bars.c.values)
    shifted = np.zeros_like(sig)
    shifted[1:] = sig[:-1]
    a = simulate_symbol("SYN", bars, rule, track="daily", schedule=FLAT5, delay=1)
    b = simulate_symbol("SYN", bars, planted("s", lambda o, h, l, c: shifted), track="daily", schedule=FLAT5, delay=0)
    assert np.allclose(a.daily_net.values, b.daily_net.values)
    # and delay changes the result on a real rule (the delay sweep is not a no-op)
    c = simulate_symbol("SYN", bars, rule, track="daily", schedule=FLAT5, delay=0)
    assert not np.allclose(a.daily_net.values, c.daily_net.values)


def test_sign_invariants_on_every_trade():
    bars = make_daily(n=800, seed=7)
    for rule in declared_family():
        for cm in (0.0, 1.0, 2.0):
            res = simulate_symbol("SYN", bars, rule, track="daily", schedule=FLAT5, cost_multiplier=cm)
            tr = res.trades
            if len(tr) == 0:
                continue
            assert np.allclose(tr["net_bp"], tr["gross_bp"] - tr["cost_bp"])
            assert (tr["cost_bp"] >= 0).all()
            assert np.all(np.sign(tr["gross_bp"]) == np.sign(tr["exit_px"] - tr["entry_px"]))
            if cm == 0.0:
                assert np.allclose(tr["net_bp"], tr["gross_bp"])
            assert (tr["bars_held"] >= 1).all()
        n0 = simulate_symbol("SYN", bars, rule, track="daily", schedule=FLAT5, cost_multiplier=1.0).daily_net.sum()
        n2 = simulate_symbol("SYN", bars, rule, track="daily", schedule=FLAT5, cost_multiplier=2.0).daily_net.sum()
        assert n2 <= n0 + 1e-12


def test_5min_session_rules():
    bars = make_5min()
    sig = np.ones(len(bars), np.int8)
    for delay in (0, 1, 2):
        pos = execute_positions(sig, bars["t"], "5min", delay)
        et = pd.DatetimeIndex(bars["t"]).tz_convert("America/New_York")
        mins = et.hour * 60 + et.minute
        first = np.r_[True, (bars["date"].values[1:] != bars["date"].values[:-1])]
        assert not pos[first].any(), "flat overnight: no position in the first bar"
        assert not pos[mins >= 15 * 60 + 55].any(), "nothing held in the 15:55 bar"
        prev = np.r_[0, pos[:-1]]
        entries = (pos == 1) & (prev == 0)
        assert not (entries & (mins >= 15 * 60 + 50)).any(), "no entry at or after the 15:50 open"
    # a signal that only fires late in the day must never produce a fill
    et = pd.DatetimeIndex(bars["t"]).tz_convert("America/New_York")
    mins = (et.hour * 60 + et.minute).values
    late = (mins >= 15 * 60 + 45).astype(np.int8)  # decided at the 15:45 close or later
    for delay in (0, 1, 2):
        assert execute_positions(late, bars["t"], "5min", delay).sum() == 0, "late signals must not fill"
    # daily series compounds within the day and has one row per day
    res = simulate_symbol("SYN", bars, planted("al", lambda o, h, l, c: sig), track="5min", schedule=ZERO)
    assert len(res.daily_net) == 5
    for d, grp in bars.groupby("date"):
        inside = grp.iloc[1:-1]  # held bars 09:35 .. 15:50
        exp = inside["c"].values[-1] / inside["o"].values[0]  # entry at 09:35 open, exit at 15:55 open == 15:50 close
        exp = grp["o"].values[-1] / inside["o"].values[0] - 1
        assert abs(res.daily_gross.loc[d] - exp) < 1e-12


def test_rules_known_behaviour_on_monotone_series():
    """Trend rules must be long on a steadily rising series after warm-up; the reversal rule must enter after a crash."""
    n = 300
    up = 100 * np.exp(np.linspace(0, 0.6, n))
    o = h = l = c = up
    for rule in declared_family():
        s = rule.signal(o, h, l, c)
        if rule.family in ("ma_cross", "momentum"):
            assert s[rule.warmup + 5:].all(), f"{rule.rule_id} should be long on a rising series"
        if rule.family == "channel_breakout":
            assert s[rule.warmup + 5:].all(), f"{rule.rule_id} should break out and stay long on a rising series"
    # reversal: a gentle sine (one-bar returns never beyond ~1.4 sigma) then a 10% one-bar drop at bar 200
    # -> the 2-sigma one-bar reversal rule enters exactly at 200 and holds 5 bars, never before
    c2 = 100 + 0.5 * np.sin(np.arange(n) / 3.0)
    c2[200:] *= 0.9
    for rule in declared_family():
        if rule.family == "reversal" and rule.params["lookback"] == 1 and rule.params["k"] == 2.0:
            s = rule.signal(c2, c2, c2, c2)
            assert not s[:200].any(), rule.rule_id
            assert s[200:205].all() and not s[205:215].any(), rule.rule_id


def test_streaming_vs_batch_parity_all_rules():
    """R15.7: each rule's signal at t computed on the prefix [0..t] equals the full-array value at t."""
    bars = make_daily(n=300, seed=3)
    o, h, l, c = (bars[k].values for k in ("o", "h", "l", "c"))
    for rule in declared_family():
        full = rule.signal(o, h, l, c)
        for t in range(0, 300, 7):
            pre = rule.signal(o[: t + 1], h[: t + 1], l[: t + 1], c[: t + 1])
            assert pre[-1] == full[t], f"{rule.rule_id} differs at t={t}: prefix {pre[-1]} vs full {full[t]}"


def test_one_bar_shift_changes_results():
    """Leakage sanity: moving the data one bar relative to the signal must change the P&L."""
    bars = make_daily()
    rule = R.momentum(20, 5)
    a = simulate_symbol("SYN", bars, rule, track="daily", schedule=ZERO)
    shifted = bars.copy()
    for k in ("o", "h", "l", "c"):
        shifted[k] = np.r_[bars[k].values[1:], bars[k].values[-1]]
    b = simulate_symbol("SYN", shifted, rule, track="daily", schedule=ZERO)
    assert not np.allclose(a.daily_net.values, b.daily_net.values)


def test_portfolio_is_mean_over_slots_with_cash_slots():
    bars = make_daily()
    panel = {"A": bars, "B": bars.assign(o=bars.o * 2, h=bars.h * 2, l=bars.l * 2, c=bars.c * 2)}
    rule = R.ma_cross(5, 20)
    p = simulate_portfolio(panel, rule, track="daily", schedule=FLAT5, n_slots=4)
    a = simulate_symbol("A", bars, rule, track="daily", schedule=FLAT5)
    assert np.allclose(p.daily_net.values, 2 * a.daily_net.values / 4)
    # universe mask: symbol B inactive -> only A contributes
    uni = {"A": np.ones(len(bars), bool), "B": np.zeros(len(bars), bool)}
    p2 = simulate_portfolio(panel, rule, track="daily", schedule=FLAT5, n_slots=4, universe=uni)
    assert np.allclose(p2.daily_net.values, a.daily_net.values / 4)


# ---------- seeded-bug suite (DECISION_INTEGRITY D1-D3, D7-D11) ----------

def _battery():
    """The subset of known-answer tests used to catch seeded bugs; each raises on failure."""
    test_perfect_foresight_earns_exact_pnl_and_mirror_loses_in_logs()
    test_no_edge_prices_earn_exactly_minus_costs()
    test_always_long_equals_buy_and_hold_minus_costs()
    test_delaying_signal_equals_delay_parameter()
    test_sign_invariants_on_every_trade()
    test_5min_session_rules()
    test_streaming_vs_batch_parity_all_rules()
    test_scale_invariance_in_bp()
    test_rules_known_behaviour_on_monotone_series()


def bug_same_bar_fill(mp):
    orig = V.execute_positions

    def bad(signal, times, track, delay, session_close=None):
        return orig(signal, times, track, delay - 1, session_close) if delay > 0 else signal.astype(np.int8)
    mp.setattr(V, "execute_positions", bad)


def bug_centered_sma(mp):
    def centered(x, n):
        out = np.full(len(x), np.nan)
        half = n // 2
        for i in range(half, len(x) - half):
            out[i] = x[i - half: i - half + n].mean()
        return out
    mp.setattr(R, "_sma", centered)


def bug_cost_sign_flipped(mp):
    orig = CostSchedule.per_bar_bp
    mp.setattr(CostSchedule, "per_bar_bp", lambda self, p, t, tr: -orig(self, p, t, tr))


def bug_no_exit_cost(mp):
    orig = V.simulate_symbol

    def wrapped(*a, **k):
        res = orig(*a, **k)
        if len(res.trades):
            res.trades["cost_bp"] = res.trades["cost_bp"] / 2
        return res
    mp.setattr(V, "simulate_symbol", wrapped)


def bug_rolling_max_includes_current(mp):
    def rm(x, n):
        out = np.full(len(x), np.nan)
        if len(x) >= n:
            w = np.lib.stride_tricks.sliding_window_view(x, n)
            out[n - 1:] = w.max(axis=1)
        return out
    mp.setattr(R, "_rolling_max", rm)


_ORIG_MASKS = V._session_masks


def bug_overnight_carry(mp):
    def one_day(times, track, session_close=None):
        day_idx, entry_ok, forced = _ORIG_MASKS(times, track, session_close)
        return np.zeros(len(times), dtype=np.int64), entry_ok, forced  # every bar "same day" -> positions carry overnight
    mp.setattr(V, "_session_masks", one_day)


def bug_late_entry_allowed(mp):
    mp.setattr(V, "ENTRY_CUTOFF_BEFORE_CLOSE", pd.Timedelta(minutes=0))


def bug_entry_bar_close_to_close(mp):
    orig = V.simulate_symbol

    def wrapped(symbol, bars, rule, **k):
        b = bars.copy()
        b["o"] = np.r_[b["c"].values[0], b["c"].values[:-1]]  # pretend the fill is at the previous close
        return orig(symbol, b, rule, **k)
    mp.setattr(V, "simulate_symbol", wrapped)


def bug_future_close_in_signal(mp):
    orig = Rule.signal

    def leaky(self, o, h, l, c, v=None, ts=None):
        c2 = np.r_[np.asarray(c)[1:], np.asarray(c)[-1]]
        return orig(self, o, h, l, c2, v, ts)
    mp.setattr(Rule, "signal", leaky)


def bug_delay_off_by_one(mp):
    orig = V.execute_positions
    mp.setattr(V, "execute_positions", lambda s, t, tr, d, sc=None: orig(s, t, tr, d + 1, sc))


SEEDED_BUGS = [bug_same_bar_fill, bug_centered_sma, bug_cost_sign_flipped, bug_no_exit_cost, bug_rolling_max_includes_current,
               bug_overnight_carry, bug_late_entry_allowed, bug_entry_bar_close_to_close, bug_future_close_in_signal, bug_delay_off_by_one]


@pytest.mark.parametrize("bug", SEEDED_BUGS, ids=[b.__name__ for b in SEEDED_BUGS])
def test_seeded_bug_is_caught(bug, monkeypatch):
    bug(monkeypatch)
    with pytest.raises(AssertionError):
        _battery()
