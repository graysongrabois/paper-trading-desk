"""The Scout: ranks by hand-checked facts, sees nothing past the as-of time (prefix == full), filters, picks 5-8 with a sentence each,
draws a deterministic control sample, logs everything, and its scoreboard says "not enough data" until it has enough paired days.
No network, no model. The scout package may not reach the runner, the console or the broker."""
from __future__ import annotations

import ast
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from aise.costs.schedule import PRICE_LABELS, TOD_LABELS, CostSchedule
from aise.scout import scout as S
from aise.scout.score import MIN_PAIRED_DAYS, build_scout_scoreboard, scout_scoreboard_markdown
from aise.scout.scout import MAX_PICKS, MIN_PICKS, Scout, ScoutResult, load_sectors, read_pairs, read_watchlist, write_pair
from aise.scout.sources import AlpacaSource

ET = "America/New_York"
TODAY = pd.Timestamp("2024-04-03")
ASOF = pd.Timestamp("2024-04-03 09:25", tz=ET).tz_convert("UTC")
SECTORS = {"market_fund": "SPY", "sector_fund": {"Information Technology": "XLK", "Utilities": "XLU"},
           "symbols": {"TECH1": "Information Technology", "TECH2": "Information Technology", "UTIL1": "Utilities", "NOSEC": None}, "_sha256": "test"}
PRE_BARS = 17          # 08:00 .. 09:20 ET: the bars that have finished by 09:25


class FakeSource:
    """Bars for a few names over `days` sessions. The source is deliberately sloppy: `daily` includes the as-of day's own bar and `intraday`
    returns the whole session whatever window is asked, so the Scout has to do the cutting. `cut` makes a clean source for the prefix test."""
    name = "fake"

    def __init__(self, specs: dict, days: int = 25, cut: pd.Timestamp | None = None):
        self.m, self.d = {}, {}
        bdays = pd.bdate_range(end=TODAY, periods=days)
        for sym, sp in specs.items():
            price, rows, prev_close = float(sp.get("price", 100.0)), [], float(sp.get("price", 100.0))
            for i, day in enumerate(bdays):
                is_today, is_yday = i == len(bdays) - 1, i == len(bdays) - 2
                gap = sp.get("gap", 0.0) if is_today else 0.0
                rv = sp.get("relvol", 1.0) if is_today else 1.0
                pre_px = prev_close * (1 + gap)
                for k in range(PRE_BARS + 1):                                     # 08:00 .. 09:25 (the 09:25 bar is still forming at as-of)
                    t = pd.Timestamp(day.date(), tz=ET) + pd.Timedelta(hours=8, minutes=5 * k)
                    rows.append((t.tz_convert("UTC"), pre_px, pre_px, pre_px, pre_px, sp.get("premkt_vol", 100.0) * rv))
                day_ret = sp.get("prev_ret", 0.0) if is_yday else (0.001 if i % 2 else -0.001)
                close = prev_close * (1 + day_ret)
                for k in range(78):
                    t = pd.Timestamp(day.date(), tz=ET) + pd.Timedelta(hours=9, minutes=30 + 5 * k)
                    px = prev_close + (close - prev_close) * (k + 1) / 78
                    rows.append((t.tz_convert("UTC"), px, px * 1.001, px * 0.999, px, 1000.0))
                prev_close = close
            m = pd.DataFrame(rows, columns=["t", "o", "h", "l", "c", "v"])
            reg = m[m["t"].dt.tz_convert(ET).dt.hour >= 9]
            reg = reg[~((reg["t"].dt.tz_convert(ET).dt.hour == 9) & (reg["t"].dt.tz_convert(ET).dt.minute < 30))]
            g = reg.assign(date=reg["t"].dt.tz_convert(ET).dt.normalize().dt.tz_localize(None)).groupby("date")
            d = g.agg(o=("o", "first"), h=("h", "max"), l=("l", "min"), c=("c", "last"), v=("v", "sum")).reset_index()
            if cut is not None:
                m = m[m["t"] + pd.Timedelta(minutes=5) <= cut]
                d = d[d["date"] < cut.tz_convert(ET).normalize().tz_localize(None)]
            self.m[sym], self.d[sym] = m.reset_index(drop=True), d.reset_index(drop=True)

    def daily(self, symbols, start_day, end_day):
        return {s: self.d[s] for s in symbols if s in self.d}

    def intraday(self, symbols, start_utc, end_utc):
        day = pd.Timestamp(start_utc).tz_convert(ET).normalize()
        out = {}
        for s in symbols:
            if s in self.m:
                m = self.m[s]
                out[s] = m[m["t"].dt.tz_convert(ET).dt.normalize() == day]
        return out


def specs(**extra):
    base = {"SPY": {"price": 500.0, "gap": 0.0}, "XLK": {"price": 200.0, "gap": 0.01}, "XLU": {"price": 70.0, "gap": -0.01},
            "TECH1": {"price": 100.0, "gap": 0.03, "relvol": 4.0}, "TECH2": {"price": 100.0, "gap": 0.005, "relvol": 1.5},
            "UTIL1": {"price": 100.0, "gap": 0.0, "relvol": 1.0}, "NOSEC": {"price": 100.0, "gap": -0.01, "relvol": 2.0}}
    base.update(extra)
    return base


def scout(src, **kw):
    """The older tests use 25 sessions of history (too short for the v4 medium-term label): they test the other facts with v4's filter off and
    v2's weights; the v4 tests below turn it on."""
    kw.setdefault("require_midterm", False)
    kw.setdefault("weights", dict(S.WEIGHTS_V2))
    return Scout(src, CostSchedule.flat(2.0), sectors=kw.pop("sectors", SECTORS), **kw)


def by_sym(res: ScoutResult) -> dict:
    return {r["symbol"]: r for r in res.inputs}


def test_facts_are_computed_as_stated():
    res = scout(FakeSource(specs())).run(ASOF, ["TECH1", "TECH2", "UTIL1", "NOSEC"])
    r = by_sym(res)
    assert r["TECH1"]["gap_pct"] == pytest.approx(3.0, abs=1e-6) and r["TECH1"]["relvol"] == pytest.approx(4.0)
    assert r["TECH1"]["pre_open_bars"] == PRE_BARS                                   # the 09:25 bar was still forming
    assert r["TECH1"]["sector_vs_spy_pct"] == pytest.approx(1.0, abs=1e-6) and r["TECH1"]["sector_basis"] == "pre-open"
    assert r["UTIL1"]["sector_vs_spy_pct"] == pytest.approx(-1.0, abs=1e-6)
    assert r["NOSEC"]["sector_vs_spy_pct"] is None and r["NOSEC"]["inputs_missing"] == ["sector"]
    assert r["TECH1"]["half_spread_bp"] == 2.0 and r["TECH1"]["price_bucket"] == "100-200"
    assert res.meta["sessions_used"] == [d.strftime("%Y-%m-%d") for d in pd.bdate_range(end=TODAY, periods=25)[-21:-1]]
    assert res.day == "2024-04-03" and res.meta["window_et"] == "08:00-09:25"


def test_ranking_order_and_sentences():
    res = scout(FakeSource(specs())).run(ASOF, ["TECH1", "TECH2", "UTIL1", "NOSEC"])
    assert [r["symbol"] for r in res.inputs][0] == "TECH1" and res.inputs[-1]["symbol"] == "UTIL1"     # best and worst on every fact
    assert [r["rank"] for r in res.inputs] == [1, 2, 3, 4]
    s = res.inputs[0]["sentence"]
    assert s.startswith("TECH1:") and "gapping up 3.0%" in s and "4.0x its usual early volume" in s and "tech ahead of the market by 1.0% today" in s
    assert "flat before the open" in by_sym(res)["UTIL1"]["sentence"] and "sector unknown" in by_sym(res)["NOSEC"]["sentence"]


def test_spread_bucket_ranks_cheaper_names_higher():
    arr = np.tile(np.array([[5.0], [4.0], [3.0], [2.0], [1.0]]), (1, len(TOD_LABELS)))          # the cheaper the price bucket, the lower the cost
    sched = CostSchedule(arr, name="steps")
    sp = {"SPY": {"price": 500.0}, "XLK": {"price": 200.0}, "XLU": {"price": 70.0}, "CHEAP": {"price": 300.0}, "DEAR": {"price": 30.0}}
    sec = {**SECTORS, "symbols": {"CHEAP": None, "DEAR": None}}
    res = Scout(FakeSource(sp), sched, sectors=sec, require_midterm=False).run(ASOF, ["CHEAP", "DEAR"])
    r = by_sym(res)
    assert r["CHEAP"]["half_spread_bp"] == 2.0 and r["DEAR"]["half_spread_bp"] == 5.0 and res.inputs[0]["symbol"] == "CHEAP"
    assert r["CHEAP"]["price_bucket"] == PRICE_LABELS[3]


def test_prefix_equals_full():
    """A source that hands over the whole day (and the day's own daily bar) gives the same result as one cut at the as-of time."""
    full = scout(FakeSource(specs())).run(ASOF, ["TECH1", "TECH2", "UTIL1", "NOSEC"]).to_dict()
    cut = scout(FakeSource(specs(), cut=ASOF)).run(ASOF, ["TECH1", "TECH2", "UTIL1", "NOSEC"]).to_dict()
    for d in (full, cut):
        d["meta"].pop("stamp"), d["meta"].pop("seconds")
    assert full == cut
    later = pd.Timestamp("2024-04-03 10:00", tz=ET).tz_convert("UTC")                 # moving the as-of time changes the inputs (the window grew)
    assert scout(FakeSource(specs())).run(later, ["TECH1"]).inputs[0]["pre_open_bars"] > PRE_BARS


def test_sector_falls_back_to_the_previous_session_when_the_funds_have_no_pre_open_price():
    sp = specs()
    for f in ("SPY", "XLK", "XLU"):
        sp[f] = {**sp[f], "prev_ret": {"SPY": 0.0, "XLK": 0.02, "XLU": -0.02}[f]}
    src = FakeSource(sp)
    for f in ("SPY", "XLK", "XLU"):                                                  # funds without pre-open bars today
        m = src.m[f]
        today = m["t"].dt.tz_convert(ET).dt.normalize() == pd.Timestamp(TODAY.date(), tz=ET)
        src.m[f] = m[~today].reset_index(drop=True)
    r = by_sym(scout(src).run(ASOF, ["TECH1", "UTIL1"]))
    assert r["TECH1"]["sector_basis"] == "previous session" and r["TECH1"]["sector_vs_spy_pct"] == pytest.approx(2.0, abs=1e-6)
    assert "yesterday" in r["TECH1"]["sentence"]


def test_filters_and_exclusions_are_explained():
    sp = specs(LOWPX={"price": 10.0}, HIGHPX={"price": 900.0}, YOUNG={"price": 50.0})
    src = FakeSource(sp)
    src.d["YOUNG"] = src.d["YOUNG"].iloc[-5:].reset_index(drop=True)                 # only a few sessions of history
    sec = {**SECTORS, "symbols": {**SECTORS["symbols"], "LOWPX": None, "HIGHPX": None, "YOUNG": None}}
    res = scout(src, sectors=sec).run(ASOF, ["TECH1", "LOWPX", "HIGHPX", "YOUNG", "GHOST"])
    why = {e["symbol"]: e["why"] for e in res.excluded}
    assert "outside $20-$800" in why["LOWPX"] and "outside $20-$800" in why["HIGHPX"] and "completed sessions" in why["YOUNG"] and why["GHOST"] == "no completed daily bars"
    assert [r["symbol"] for r in res.inputs] == ["TECH1"] and any("fewer than the 5" in n for n in res.notes)


def many_specs(n=14):
    sp = {"SPY": {"price": 500.0}, "XLK": {"price": 200.0}, "XLU": {"price": 70.0}}
    rng = np.random.default_rng(3)
    for i in range(n):
        sp[f"S{i:02d}"] = {"price": 50.0 + 10 * i, "gap": float(rng.normal(0, 0.01)), "relvol": float(rng.uniform(0.5, 3))}
    return sp


def test_picks_are_five_to_eight_and_the_control_is_disjoint_and_deterministic():
    sp = many_specs()
    sec = {**SECTORS, "symbols": {s: ("Information Technology" if i % 2 else "Utilities") for i, s in enumerate(k for k in sp if k.startswith("S"))}}
    uni = [k for k in sp if k.startswith("S")]
    res = scout(FakeSource(sp), sectors=sec, n_picks=6).run(ASOF, uni)
    assert len(res.picks) == 6 and len(res.control) == 6 and not set(res.symbols()) & set(res.control_symbols())
    assert res.symbols() == [r["symbol"] for r in res.inputs[:6]]
    again = scout(FakeSource(sp), sectors=sec, n_picks=6).run(ASOF, uni)
    assert again.control_symbols() == res.control_symbols() and again.symbols() == res.symbols()
    assert len(scout(FakeSource(sp), sectors=sec, n_picks=2).run(ASOF, uni).picks) == MIN_PICKS
    assert len(scout(FakeSource(sp), sectors=sec, n_picks=20).run(ASOF, uni).picks) == MAX_PICKS
    assert len(scout(FakeSource(sp), sectors=sec, n_picks=6, control_size=3).run(ASOF, uni).control) == 3


def test_write_and_read_back(tmp_path):
    res = scout(FakeSource(specs())).run(ASOF, ["TECH1", "TECH2", "UTIL1", "NOSEC"])
    wl = res.write(tmp_path)
    assert wl["symbols"] == res.symbols() and read_watchlist("2024-04-03", tmp_path)["symbols"] == res.symbols()
    assert read_watchlist("2024-04-04", tmp_path) is None
    rec = json.loads((tmp_path / "scout.jsonl").read_text().splitlines()[0])
    assert rec["kind"] == "scout" and len(rec["inputs"]) == 4 and rec["meta"]["weights"] == S.WEIGHTS_V2 and rec["meta"]["source"] == "fake"
    assert rec["meta"]["label"].startswith("description")
    write_pair("2024-04-03", batch="b1", rule="ml_gbt_q10", scout_stamp=rec["meta"]["stamp"], picked_run="rehearsal_a", control_run="rehearsal_b",
               picked=res.symbols(), control=res.control_symbols(), out_dir=tmp_path)
    assert read_pairs(tmp_path)[0]["picked_run"] == "rehearsal_a"


def test_scoreboard_pairs_by_day_and_waits_for_enough_days():
    results = {}

    def mk(day_i, picked_net, control_net):
        a, b = f"rehearsal_p{day_i}", f"rehearsal_c{day_i}"
        results[a] = {"trades": 2, "net_bp_sum": picked_net, "cost_bp_sum": 4.0, "symbols": ["A", "B"]}
        results[b] = {"trades": 1, "net_bp_sum": control_net, "cost_bp_sum": 2.0, "symbols": ["C", "D"]}
        return {"kind": "scout_pair", "day": f"2024-04-{day_i + 1:02d}", "batch": "b", "rule": "r", "picked_run": a, "control_run": b,
                "picked": ["A", "B"], "control": ["C", "D"], "written_utc": f"2024-04-{day_i + 1:02d}T20:00:00Z"}

    few = [mk(i, 10.0, -10.0) for i in range(3)] + [{"kind": "scout_pair", "day": "2024-04-09", "picked_run": "rehearsal_x", "control_run": None, "picked": ["A"], "control": ["B"]}]
    sb = build_scout_scoreboard(few, lambda r: results.get(r))
    assert sb["paired_days"] == 3 and sb["enough"] is False and sb["mean_diff_bp_per_name"] is None and sb["pairs_without_control"] == 1
    md = scout_scoreboard_markdown(sb, generated="now")
    assert "Not enough data" in md and "+10.0" not in md
    many = [mk(i, 10.0, -10.0) for i in range(MIN_PAIRED_DAYS)]
    dup = mk(0, 100.0, 0.0)                                                             # the same day re-run later replaces the earlier pair
    dup["written_utc"] = "2024-05-01T00:00:00Z"
    sb = build_scout_scoreboard(many + [dup], lambda r: results.get(r))
    assert sb["paired_days"] == MIN_PAIRED_DAYS and sb["enough"] is True
    assert sb["days"][0]["diff_bp_per_name"] == 50.0 and sb["mean_diff_bp_per_name"] == pytest.approx((50.0 + 10.0 * (MIN_PAIRED_DAYS - 1)) / MIN_PAIRED_DAYS)
    assert sb["days_picked_better"] == MIN_PAIRED_DAYS and "Mean difference" in scout_scoreboard_markdown(sb, generated="now")


def test_alpaca_source_converts_and_caches():
    calls = []

    class FakeData:
        def bars(self, symbols, timeframe, start, end, feed="iex", adjustment="raw"):
            calls.append((timeframe, start, end))
            t = "2024-04-02T12:00:00Z" if timeframe == "5Min" else "2024-04-02T04:00:00Z"
            return {s: [{"t": t, "o": 1, "h": 2, "l": 0.5, "c": 1.5, "v": 10}] for s in symbols}

    src = AlpacaSource(FakeData(), feed="iex")
    d = src.daily(["A", "B"], "2024-03-01", "2024-04-03")
    assert list(d["A"].columns) == ["date", "o", "h", "l", "c", "v"] and str(d["A"]["date"].iloc[0].date()) == "2024-04-02"
    src.daily(["A", "B"], "2024-03-01", "2024-04-03")
    m = src.intraday(["A"], pd.Timestamp("2024-04-02 12:00", tz="UTC"), pd.Timestamp("2024-04-02 13:25", tz="UTC"))
    assert list(m["A"].columns) == ["t", "o", "h", "l", "c", "v"] and calls[-1][2] == "2024-04-02T13:24:59Z"      # the end is exclusive
    assert len(calls) == 2 and src.requests == 2


def test_sector_file_loads_and_maps_every_sector_to_a_fund():
    sec = load_sectors()
    assert set(sec["symbols"].values()) <= set(sec["sector_fund"]) and sec["market_fund"] == "SPY" and len(sec["_sha256"]) == 64
    assert sec["symbols"]["AAPL"] == "Information Technology" and sec["symbols"]["JPM"] == "Financials" and sec["symbols"]["NEE"] == "Utilities"
    assert "Wikipedia" in sec["_provenance"]["source"] and "ENPH" in sec["_provenance"]["supplement_hand_written"]


def test_default_universe_is_sorted_and_unique():
    u = S.default_universe()
    assert u == sorted(set(u)) and len(u) >= 8


def test_the_scout_package_cannot_reach_the_runner_the_console_or_the_broker():
    banned = ("aise.live", "live.", "event_engine", "broker", "console", "runner")
    for f in Path(S.__file__).parent.glob("*.py"):
        tree = ast.parse(f.read_text())
        for node in ast.walk(tree):
            mods = []
            if isinstance(node, ast.Import):
                mods = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                mods = [("." * node.level) + (node.module or "")] + [a.name for a in node.names]
            for m in mods:
                assert not any(b in m for b in banned), f"{f.name} imports {m}"
    src = (Path(S.__file__).parent / "scout.py").read_text() + (Path(S.__file__).parent / "sources.py").read_text()
    for name in ("submit_order", "cancel_order", "close_position", "close_all_positions", "positions(", "account("):
        assert name not in src, name


def test_v2_trend_label_filters_bearish_names_and_ranks_the_trend():
    """A name down more than 2% over 20 sessions is labelled bearish and left off the list (shown under excluded with the label); the trend
    fact and the unusual-move z-score are computed from completed sessions only; allow_bearish puts it back."""
    class Trending(FakeSource):
        def __init__(self, specs, drift):
            super().__init__(specs)
            for s, dr in drift.items():
                d = self.d[s].copy()
                n = len(d)
                d["c"] = [100.0 * (1 + dr) ** (i - n + 1) * (1 + 0.002 * (-1) ** i) for i in range(n)]       # a drift ending near 100, with a small daily wobble
                d.loc[d.index[-2], "c"] = d["c"].iloc[-3] * (1 + (0.08 if s == "TECH2" else dr))   # TECH2: an 8% jump yesterday (the source also holds today's bar; the Scout cuts it)
                self.d[s] = d
    src = Trending(specs(), {"TECH1": 0.004, "UTIL1": -0.004, "TECH2": 0.0})
    res = scout(src, allow_gap_down=True).run(ASOF, ["TECH1", "TECH2", "UTIL1", "NOSEC"])   # TECH2's fake 8% jump makes today's price a gap down; v3 would drop it
    r = by_sym(res)
    assert r["TECH1"]["trend"] == "bullish" and r["TECH1"]["ret20_pct"] > 2 and r["TECH1"]["above_sma50"] is None   # 25 sessions: no 50-day average
    assert "BULLISH" in r["TECH1"]["sentence"] and "trend" in r["TECH1"]["rank_parts"]
    assert "UTIL1" not in r and [e for e in res.excluded if e["symbol"] == "UTIL1"][0]["trend"] == "bearish"
    assert r["TECH2"]["prev_move_z"] > 2 and "unusual" in r["TECH2"]["sentence"]
    assert res.meta["allow_bearish"] is False and res.meta["version"].startswith("scout_v4")
    back = scout(src, allow_bearish=True, allow_gap_down=True).run(ASOF, ["TECH1", "TECH2", "UTIL1", "NOSEC"])
    assert by_sym(back)["UTIL1"]["trend"] == "bearish" and by_sym(back)["UTIL1"]["rank"] == 4


def test_scoreboard_adds_the_held_all_day_comparison():
    results, holds = {}, {}
    pairs = []
    for i in range(MIN_PAIRED_DAYS):
        a, b = f"rehearsal_p{i}", f"rehearsal_c{i}"
        results[a] = {"trades": 1, "net_bp_sum": 0.0, "cost_bp_sum": 2.0, "symbols": ["A", "B"]}
        results[b] = {"trades": 1, "net_bp_sum": 0.0, "cost_bp_sum": 2.0, "symbols": ["C", "D"]}
        holds[a] = {"names": 2, "hold_bp_sum": 40.0, "per_name": {"A": 30.0, "B": 10.0}}       # picks held all day: +20 a name
        holds[b] = {"names": 2, "hold_bp_sum": -20.0, "per_name": {"C": -10.0, "D": -10.0}}    # control held all day: -10 a name
        pairs.append({"kind": "scout_pair", "day": f"2024-04-{i + 1:02d}", "rule": "r", "picked_run": a, "control_run": b, "picked": ["A", "B"], "control": ["C", "D"]})
    sb = build_scout_scoreboard(pairs, lambda r: results.get(r), lambda r: holds.get(r))
    assert sb["days"][0]["picked_hold_bp_per_name"] == 20.0 and sb["days"][0]["diff_hold_bp_per_name"] == 30.0
    assert sb["mean_diff_hold_bp_per_name"] == 30.0 and sb["days_picked_better_hold"] == MIN_PAIRED_DAYS
    md = scout_scoreboard_markdown(sb, generated="now")
    assert "Held all day instead" in md and "+30.00 bp per name-day" in md
    sb2 = build_scout_scoreboard(pairs, lambda r: results.get(r), lambda r: None)                 # no results.json: the column says n/a, nothing breaks
    assert sb2["mean_diff_hold_bp_per_name"] is None and "n/a" in scout_scoreboard_markdown(sb2, generated="now")


def test_bearish_sample_is_seeded_and_comes_only_from_the_banned_names():
    class Trending(FakeSource):
        def __init__(self, specs, drift):
            super().__init__(specs)
            for s, dr in drift.items():
                d = self.d[s].copy()
                n = len(d)
                d["c"] = [100.0 * (1 + dr) ** (i - n + 1) * (1 + 0.002 * (-1) ** i) for i in range(n)]
                self.d[s] = d
    src = Trending(specs(), {"TECH1": 0.004, "UTIL1": -0.004, "NOSEC": -0.006})
    res = scout(src).run(ASOF, ["TECH1", "TECH2", "UTIL1", "NOSEC"])
    assert set(res.bearish_sample()) == {"UTIL1", "NOSEC"} and res.bearish_sample(1) == res.bearish_sample(1)
    assert not set(res.bearish_sample()) & set(res.symbols()) and not set(res.bearish_sample()) & set(res.control_symbols())


def test_scoreboard_reports_the_bearish_set_when_present(tmp_path):
    results, holds, pairs = {}, {}, []
    for i in range(MIN_PAIRED_DAYS):
        a, b, c = f"rehearsal_p{i}", f"rehearsal_c{i}", f"rehearsal_b{i}"
        for r, net, hold in ((a, 10.0, 40.0), (b, 0.0, 0.0), (c, -60.0, -120.0)):
            results[r] = {"trades": 1, "net_bp_sum": net, "cost_bp_sum": 2.0, "symbols": []}
            holds[r] = {"names": 2, "hold_bp_sum": hold, "per_name": {}}
        pairs.append(write_pair(f"2024-04-{i + 1:02d}", batch="b", rule="r", scout_stamp="s", picked_run=a, control_run=b, picked=["A", "B"], control=["C", "D"],
                                bearish_run=c, bearish=["E", "F"], engine_start_et="09:40", out_dir=tmp_path))
    assert read_pairs(tmp_path)[0]["bearish"] == ["E", "F"] and read_pairs(tmp_path)[0]["engine_start_et"] == "09:40"
    sb = build_scout_scoreboard(pairs, lambda r: results.get(r), lambda r: holds.get(r))
    assert sb["bearish_days"] == MIN_PAIRED_DAYS and sb["mean_bearish_bp_per_name"] == -30.0 and sb["mean_bearish_hold_bp_per_name"] == -60.0
    md = scout_scoreboard_markdown(sb, generated="now")
    assert "The bearish ban, tested" in md and "-60.00" in md


def test_the_scoreboard_does_not_leave_every_run_it_read_in_the_viewers_caches(tmp_path, monkeypatch):
    """The viewer's three caches keep each run's full records and view; the scoreboard reads ~100 runs, so it must give those back (server OOM 2026-11-08)."""
    from aise.scout import score
    from aise.viewer import cockpit, smallville

    monkeypatch.setattr(score, "_RUN_CACHE", {})
    seen = {}

    def fake_build(run_id, root):
        path = str(tmp_path / run_id / "events.jsonl")
        for c, k in ((cockpit._cache, ("recs", path)), (cockpit._cache, ("build", path)), (smallville._cache, path)):
            c[k] = ("k", "big")
        seen[run_id] = path
        return {"trades": [], "order": ["AAA"]}

    (tmp_path / "r_new").mkdir()
    (tmp_path / "r_new" / "events.jsonl").write_text("")
    (tmp_path / "r_hot").mkdir()
    (tmp_path / "r_hot" / "events.jsonl").write_text("")
    hot = str(tmp_path / "r_hot" / "events.jsonl")
    cockpit._cache[("build", hot)] = ("k", "already held by the cockpit")        # someone is looking at this run right now
    monkeypatch.setattr(cockpit, "build", fake_build)
    score._run_result("r_new", tmp_path)
    score._run_result("r_hot", tmp_path)
    new = seen["r_new"]
    assert ("build", new) not in cockpit._cache and ("recs", new) not in cockpit._cache and new not in smallville._cache      # dropped again
    assert ("build", hot) in cockpit._cache                                                                                   # a run already held stays held
    cockpit._cache.pop(("build", hot), None)


def test_v3_gap_counts_by_direction_and_gap_downs_and_morning_bearish_names_are_not_followed():
    """v2 ranked the absolute gap, so a stock gapping down 19% ranked top (FIS, 2026-11-04). v3: up ranks higher; a gap down of more than 1% is
    excluded ("gap": "down"); a name whose price this morning is more than 2% below the close 20 sessions back is bearish now, even if its
    completed-session label is not. Each flag puts its names back."""
    sp = specs(DROP={"price": 100.0, "gap": -0.015, "relvol": 3.0}, SINK={"price": 100.0, "gap": -0.03, "relvol": 3.0})
    syms = ["TECH1", "TECH2", "UTIL1", "NOSEC", "DROP", "SINK"]
    res = scout(FakeSource(sp)).run(ASOF, syms)
    r, ex = by_sym(res), {e["symbol"]: e for e in res.excluded}
    assert r["NOSEC"]["gap_pct"] == pytest.approx(-1.0, abs=1e-6)                       # exactly -1%: still followed (the cut is "more than 1%")
    assert r["NOSEC"]["rank_parts"]["gap"] < r["UTIL1"]["rank_parts"]["gap"] < r["TECH2"]["rank_parts"]["gap"] < r["TECH1"]["rank_parts"]["gap"]
    assert "DROP" not in r and ex["DROP"]["gap"] == "down" and "gapping down 1.5%" in ex["DROP"]["why"]
    assert r["TECH1"]["trend"] == "sideways" and r["TECH1"]["trend_now"] == "bullish"     # flat history, +3% this morning
    assert "SINK" not in r and ex["SINK"]["trend"] == "bearish" and ex["SINK"]["trend_basis"] == "as-of price"   # flat history, -3% this morning
    assert "bullish at today's price" in r["TECH1"]["sentence"]
    assert res.meta["allow_gap_down"] is False and res.meta["max_gap_down_pct"] == -1.0
    loose = by_sym(scout(FakeSource(sp), allow_gap_down=True).run(ASOF, syms))
    assert "DROP" in loose and "SINK" not in loose                                       # SINK is out for its trend, not its gap
    both = by_sym(scout(FakeSource(sp), allow_gap_down=True, allow_bearish=True).run(ASOF, syms))
    assert {"DROP", "SINK"} <= set(both)
    assert res.bearish_sample() and "DROP" not in res.bearish_sample()                  # the bearish set holds only names banned for their trend


def test_v3_trend_now_needs_a_price():
    d = pd.DataFrame({"c": [100.0] * 25})
    assert S.trend_now(d, None) == {"trend_now": None, "ret20_now_pct": None}
    assert S.trend_now(d, 97.0)["trend_now"] == "bearish" and S.trend_now(d, 101.0)["trend_now"] == "sideways"



def test_v4_only_names_rising_on_the_medium_term_are_followed():
    """A name up 12% over six months (to a month ago) and above its 50- and 200-day averages is followed; one that fell or went sideways is listed
    under excluded with its medium-term label; with the filter off it comes back. The medium-term rise is a ranked fact."""
    class Long(FakeSource):
        def __init__(self, specs, drift):
            super().__init__(specs, days=260)
            for s_, dr in drift.items():
                d = self.d[s_].copy()
                n = len(d)
                d["c"] = [100.0 * (1 + dr) ** (i - n + 1) * (1 + 0.001 * (-1) ** i) for i in range(n)]
                self.d[s_] = d
    src = Long(specs(), {"TECH1": 0.0012, "TECH2": 0.0008, "UTIL1": -0.0010, "NOSEC": 0.0})
    res = Scout(src, CostSchedule.flat(2.0), sectors=SECTORS).run(ASOF, ["TECH1", "TECH2", "UTIL1", "NOSEC"])
    r, ex = by_sym(res), {e["symbol"]: e for e in res.excluded}
    assert r["TECH1"]["midterm"] == "rising" and r["TECH1"]["midterm_ret_pct"] > 5 and "RISING ON THE MEDIUM TERM" in r["TECH1"]["sentence"]
    assert r["TECH1"]["rank_parts"]["midterm"] > r["TECH2"]["rank_parts"]["midterm"]                # the stronger rise ranks higher
    assert ex["UTIL1"].get("trend") == "bearish" or ex["UTIL1"].get("midterm") == "falling"
    assert ex["NOSEC"]["midterm"] == "flat" and "medium term" in ex["NOSEC"]["why"]
    assert res.meta["version"].startswith("scout_v4") and res.meta["require_midterm"] is True and "SMA200" in res.meta["midterm_definition"]
    off = by_sym(Scout(src, CostSchedule.flat(2.0), sectors=SECTORS, require_midterm=False, allow_gap_down=True).run(ASOF, ["TECH1", "TECH2", "UTIL1", "NOSEC"]))
    assert "NOSEC" in off


def test_v4_midterm_facts_by_hand_and_the_latest_month_is_skipped():
    up = pd.DataFrame({"c": 100 * 1.001 ** np.arange(300)})
    f = S.midterm_facts(up)
    assert f["midterm"] == "rising" and f["midterm_ret_pct"] == pytest.approx((1.001 ** 126 - 1) * 100, abs=1e-3)
    assert S.midterm_facts(up.iloc[:199])["midterm"] is None                                    # needs 21 + 126 + 1 and 200 sessions
    late_crash = up.copy(); late_crash.loc[len(up) - 10:, "c"] = 80.0                              # a fall inside the latest month: the 6-month
    g = S.midterm_facts(late_crash)                                                               # return ignores it, the averages do not
    assert g["midterm_ret_pct"] == f["midterm_ret_pct"] and g["midterm"] == "flat"
    down = pd.DataFrame({"c": 100 * 0.999 ** np.arange(300)})
    assert S.midterm_facts(down)["midterm"] == "falling"



def test_ai_names_are_not_followed_and_are_listed_with_the_reason(monkeypatch, tmp_path):
    f = tmp_path / "ai.json"
    f.write_text(json.dumps({"symbols": ["TECH1"]}))
    monkeypatch.setattr(S, "AI_FILE", f)
    monkeypatch.setattr(S, "load_ai_names", lambda path=f: {"TECH1"})
    res = scout(FakeSource(specs())).run(ASOF, ["TECH1", "TECH2", "UTIL1", "NOSEC"])
    assert "TECH1" not in by_sym(res) and [e for e in res.excluded if e["symbol"] == "TECH1"][0]["ai"] is True and res.meta["exclude_ai"] is True
    assert "TECH1" in by_sym(scout(FakeSource(specs()), exclude_ai=False).run(ASOF, ["TECH1", "TECH2", "UTIL1", "NOSEC"]))


def test_the_shipped_ai_list_has_the_big_ai_names():
    ai = S.load_ai_names()
    assert {"NVDA", "AMD", "AVGO", "MSFT", "META", "PLTR", "EQIX", "VST"} <= ai and "UHS" not in ai and "FSLR" not in ai
