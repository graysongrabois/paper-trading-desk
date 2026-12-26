"""The analyst's terminal and loop: no look-ahead, hand-checked levels, plans may only use shown prices,
everything logged, budget and failure paths end as "no plan". No network: the model is a scripted fake.

2026-11-07 (MASTER_PLAN §5): levels are swing points tested at least twice (never the window extremes), every window answer carries a
trend block, a level is confirmed only if it holds one zoom up, a plan's stop and target must be confirmed levels, and a buy must cite
at least three independent checks backed by tools it used."""
from __future__ import annotations

import json
from types import SimpleNamespace as NS

import numpy as np
import pandas as pd
import pytest

from aise.desk.analyst import run_analyst
from aise.desk.desklog import DeskLog
from aise.desk.terminal import CHECKS, FIBS, MIN_VISITS, Terminal, ToolError, swing_points, trend_context

ET = "America/New_York"


class FakeHistory:
    """Random-walk 5-minute bars for `days` weekdays (09:30-16:00 ET) and the daily bars built from them."""

    def __init__(self, days: int = 30, seed: int = 1, cut: pd.Timestamp | None = None, closes=None):
        rng = np.random.default_rng(seed)
        ds = pd.bdate_range("2024-03-01", periods=days)
        t = pd.DatetimeIndex([pd.Timestamp(d.date(), tz=ET) + pd.Timedelta(hours=9, minutes=30 + 5 * k) for d in ds for k in range(78)]).tz_convert("UTC")
        c = 100 * np.exp(np.cumsum(rng.normal(0, 0.001, len(t)))) if closes is None else np.asarray(closes(len(t)), float)
        o = np.concatenate(([c[0]], c[:-1]))
        self.m = pd.DataFrame({"t": t, "o": o, "h": c + 0.02, "l": c - 0.02, "c": c, "v": rng.integers(100, 1000, len(t)).astype(float)})
        if cut is not None:
            self.m = self.m[self.m["t"] + pd.Timedelta(minutes=5) <= cut].reset_index(drop=True)

    def bars_5min(self, symbol, asof):
        return self.m.copy()

    def bars_daily(self, symbol, asof):
        g = self.m.assign(date=self.m["t"].dt.tz_convert(ET).dt.normalize().dt.tz_localize(None)).groupby("date")
        return g.agg(o=("o", "first"), h=("h", "max"), l=("l", "min"), c=("c", "last"), v=("v", "sum")).reset_index()


ASOF = pd.Timestamp("2024-04-03 11:45", tz=ET).tz_convert("UTC")


def term(**kw) -> Terminal:
    return Terminal(FakeHistory(), ASOF, **kw)


def triangle(n: int, lo=10.0, hi=11.0, period=12):
    """A price that bounces between lo and hi: every peak and trough is a clean swing point; the same two levels show on every view."""
    k = np.arange(n) % period
    half = period // 2
    frac = np.where(k <= half, k / half, (period - k) / half)
    return lo + (hi - lo) * frac


def bounce_term() -> Terminal:
    """The bounce pattern cut so the last close sits mid-range (10.33 or 10.67), between the two tested levels."""
    return Terminal(FakeHistory(closes=triangle), ASOF, **{})


def test_no_tool_can_see_past_asof():
    """Same answers whether or not the history source holds bars after asof (prefix == full)."""
    full, cut = term(), Terminal(FakeHistory(cut=ASOF), ASOF)
    for f in (lambda t: t.zoom("X", "2h"), lambda t: t.levels("X", "2d"), lambda t: t.box("X", "1h"), lambda t: t.zoom("X", "1m"),
              lambda t: t.indicator("X", "sma", 14, "daily"), lambda t: t.indicator("X", "vwap", 0, "5min"), lambda t: t.performance("X"),
              lambda t: t.zoom("X", "1h", 30), lambda t: t.indicator("X", "rsi", 14, "5min"), lambda t: t.indicator("X", "bollinger", 20, "5min"),
              lambda t: t.levels("X", "1h"), lambda t: t.levels("X", "1m")):
        assert f(full) == f(cut)
    assert full.zoom("X", "1h")["to"].endswith("11:45")


def test_swing_points_by_hand():
    h = np.array([5, 6, 7, 9, 7, 6, 5, 6, 8, 6, 5, 4, 3, 4, 5], float)
    l = h - 1
    sh, sl = swing_points(h, l, 2)
    assert sh == [3, 8] and sl == [6, 12], "a swing beats the k bars on each side; the first and last k bars never qualify"
    assert swing_points(h, l, 3)[0] == [3, 8] and swing_points(h, l, 3)[1] == [6]      # bar 12 has only 2 bars after it


def test_levels_are_tested_swings_not_window_extremes_and_fibs_come_from_swings():
    t = term()
    s5, _ = t._load("X")
    h, l = s5.h[-156:], s5.l[-156:]
    out = t.levels("X", "2d")
    assert out["window_high"]["price"] == round(h.max(), 2) and out["window_low"]["price"] == round(l.min(), 2)
    names = {r["level"] for r in out["levels"]}
    assert "max" not in names and "min" not in names, "window extremes are never reported as levels"
    assert all(r["level"].startswith(("swing", "fib")) and r["visits"] >= MIN_VISITS and r["tested"] for r in out["levels"])
    assert all(u["visits"] < MIN_VISITS for u in out["untested_swings"])
    fib = out["fibonacci"]
    if "lines" in fib:
        lo_s, hi_s = fib["from_swing_low"], fib["to_swing_high"]
        assert lo_s < hi_s and lo_s >= out["window_low"]["price"] and hi_s <= out["window_high"]["price"]
        got = {r["level"]: r["price"] for r in out["levels"] if r["kind"] == "fib"}
        for f in FIBS:
            assert got[f"fib {f * 100:.1f}%"] == round(lo_s + f * (hi_s - lo_s), 2)
    assert out["current_price"] == round(s5.c[-1], 2) and "trend" in out and out["trend"]["read"] in ("rising", "falling", "sideways")
    back = t.zoom("X", "1h", 12)                       # the hour before the latest hour
    assert back["close"] == round(s5.c[-13], 2) and back["bars"] == 12 and "trend" in back
    with pytest.raises(ToolError):
        t.zoom("X", "9h")


def test_falling_channel_top_is_the_trend_edge_not_a_level():
    """The owner's observation: a 'max' that was the top of a falling channel. Now: window_high with a note, no level there."""
    n = 48
    c = 100 - 0.5 * np.arange(n) + 3.0 * np.sin(np.arange(n) * np.pi / 4)      # falls 24 points in 8-bar waves (swing points inside)
    h, l = c + 0.1, c - 0.1
    tr = trend_context(h, l, c, 3)
    assert tr["read"] == "falling" and tr["slope_sign"] == "-" and tr["lower_lows"] > 0 and tr["higher_highs"] == 0
    assert tr["note"] == "window high is the trend edge, not a level"
    cu = c[::-1]
    up = trend_context(cu + 0.1, cu - 0.1, cu, 3)
    assert up["read"] == "rising" and up["slope_sign"] == "+" and up["higher_highs"] > 0 and up["lower_lows"] == 0
    assert "window low is the trend edge" in up["note"] and "window high" not in up["note"]
    flat = trend_context(np.full(n, 10.1) + 0.01 * np.sin(np.arange(n)), np.full(n, 9.9), np.full(n, 10.0), 3)
    assert flat["read"] == "sideways" and flat["slope_sign"] == "0"


def test_bounce_levels_are_confirmed_one_zoom_up_and_largest_view_cannot_confirm():
    t = bounce_term()
    out = t.levels("X", "2h")
    swings = {r["level"]: r for r in out["levels"] if r["kind"] == "swing"}
    assert set(swings) == {"swing high", "swing low"}
    assert swings["swing high"]["price"] == 11.02 and swings["swing low"]["price"] == 9.98       # h = c + 0.02, l = c - 0.02
    assert swings["swing high"]["visits"] >= 2 and swings["swing high"]["confirmed_on"] == "4h" and swings["swing low"]["confirmed_on"] == "4h"
    assert out["larger_view"] == "4h" and 11.02 in out["confirmed_levels"] and 9.98 in out["confirmed_levels"]
    assert out["fibonacci"]["from_swing_low"] == 9.98 and out["fibonacci"]["to_swing_high"] == 11.02
    assert out["trend"]["higher_highs"] == 0 and out["trend"]["lower_lows"] == 0, "equal peaks and troughs: no higher highs, no lower lows"
    top = t.levels("X", "1y")
    assert top["larger_view"] is None and all(r["confirmed_on"] is None for r in top["levels"]) and top["confirmed_levels"] == []


def test_plan_needs_confirmed_levels_and_three_checks_backed_by_tools():
    t = bounce_term()
    lv = t.levels("X", "2h")
    hi, lo = 11.02, 9.98
    last = t.last_price("X")
    assert lo < last < hi
    assert t.check_plan({"action": "pass"}) == []
    all3 = {"level_confirmed": True, "bounce_or_box": True, "trend_turning": True, "sector_strength": False, "ml_opinion": False}
    ok = {"symbol": "X", "action": "buy", "entry_price": None, "target_price": hi, "stop_price": lo, "time_limit_minutes": 60, "checks": all3,
          "trend_context": "above the 10-day average, rising"}
    errs = t.check_plan(ok)
    assert any("trend_context" in e for e in t.check_plan({**ok, "trend_context": ""}))
    assert any("box" in e and "never used" in e for e in errs), errs                  # claimed a bounce without calling box
    t.box("X", "1h")
    assert t.check_plan(ok) == []
    assert any("not a price" in e for e in t.check_plan({**ok, "target_price": round(hi + 3.21, 2)}))
    wh = lv["window_high"]["price"]
    assert any("not a confirmed level" in e for e in t.check_plan({**ok, "target_price": wh})) or wh == hi
    assert any("stop < entry < target" in e for e in t.check_plan({**ok, "stop_price": hi, "target_price": lo}))
    assert any("time_limit" in e for e in t.check_plan({**ok, "time_limit_minutes": None}))
    two = {**all3, "trend_turning": False}
    assert any("at least 3" in e for e in t.check_plan({**ok, "checks": two}))
    assert any("at least 3" in e for e in t.check_plan({**ok, "checks": None}))
    claims_sector = {**all3, "sector_strength": True}
    assert any("compare" in e for e in t.check_plan({**ok, "checks": claims_sector}))
    t.compare(["X"], "1d")
    assert t.check_plan({**ok, "checks": claims_sector}) == []
    # a box edge is a shown price but not a confirmed level: it may not anchor the stop
    b = t.box("X", "1h")
    assert b["bottom"] in t.shown_prices
    if b["bottom"] not in t.confirmed_prices:
        assert any("not a confirmed level" in e for e in t.check_plan({**ok, "stop_price": b["bottom"]}))


def test_box_counts_separate_touches():
    t = term()
    s5, _ = t._load("X")
    n = len(s5.c)
    s5.h, s5.l, s5.c = s5.h.copy(), s5.l.copy(), s5.c.copy()
    pat = np.array([10, 10.9, 10.1, 11.0, 10.0, 10.95, 10.05, 10.9, 10.1, 10.6, 10.5, 10.4])   # bounces between ~10 and ~11
    s5.h[n - 13:n - 1], s5.l[n - 13:n - 1], s5.c[n - 13:n - 1] = pat + 0.02, pat - 0.02, pat
    s5.c[n - 1] = 11.2
    b = t.box("X", "1h")
    assert b["top"] == 11.02 and b["bottom"] == 9.98 and b["bouncing"] and b["touches_of_top"] >= 3 and b["touches_of_bottom"] >= 3
    assert b["latest_close_is"].startswith("above") and "trend" in b


def _use(i, name, **inp):
    return NS(type="tool_use", id=f"tu{i}", name=name, input=inp)


class FakeClient:
    """Plays a scripted list of responses; records what it was sent."""

    def __init__(self, script):
        self.script, self.sent = list(script), []
        self.beta = NS(messages=NS(create=self._create))

    def _create(self, **kw):
        self.sent.append(kw)
        content, stop = self.script.pop(0) if self.script else ([NS(type="text", text="done")], "end_turn")
        return NS(content=content, stop_reason=stop, usage=NS(input_tokens=100, output_tokens=20, cache_read_input_tokens=0, cache_creation_input_tokens=0))


def test_loop_logs_every_step_and_rejects_invented_price_and_thin_plans(tmp_path):
    t = bounce_term()
    hi, lo = 11.02, 9.98
    checks = {"level_confirmed": True, "bounce_or_box": True, "trend_turning": True, "sector_strength": False, "ml_opinion": False}
    plan = dict(symbol="X", action="buy", entry_price=None, target_price=hi, stop_price=lo, time_limit_minutes=60, confidence="low",
                agrees_with_ml=None, checks=checks, reason="r", wrong_if="w", trend_context="above the 10-day average, rising")
    thin = {**plan, "checks": {**checks, "trend_turning": False}}
    script = [([NS(type="text", text="looking"), _use(1, "zoom", symbol="X", view="2h", scroll_back_bars=0), _use(2, "levels", symbol="X", view="2h", scroll_back_bars=0),
                _use(3, "box", symbol="X", view="1h", scroll_back_bars=0)], "tool_use"),
              ([_use(4, "submit_plan", **{**plan, "target_price": 123456.0})], "tool_use"),
              ([_use(5, "submit_plan", **thin)], "tool_use"),
              ([_use(6, "submit_plan", **plan)], "tool_use")]
    log = DeskLog(tmp_path / "desk.sqlite")
    res = run_analyst(t, "X", client=FakeClient(script), log=log)
    assert res.status == "plan" and res.plan["target_price"] == hi and res.plan["checks"] == checks and res.tool_calls == 7
    s = log.session(res.session_id)
    assert [c["name"] for c in s["calls"]] == ["card", "zoom", "levels", "box", "submit_plan", "submit_plan", "submit_plan"]   # the card is shown first, every session
    assert s["calls"][4]["is_error"] == 1 and "rejected" in s["calls"][4]["output_json"]
    assert s["calls"][5]["is_error"] == 1 and "at least 3" in s["calls"][5]["output_json"]
    draw = json.loads(s["calls"][2]["draw_json"])
    assert draw["symbol"] == "X" and draw["timeframe"] == "5min" and draw["t_from"] < draw["t_to"]
    labels = [ln["label"] for ln in draw["lines"]]
    assert "window high" in labels and "window low" in labels and any("(confirmed)" in x for x in labels) and not any(x in ("max", "min") for x in labels)
    assert s["status"] == "plan" and s["said"] == ["looking"] and s["input_tokens"] == 400
    assert json.loads(s["plan_json"])["checks"]["level_confirmed"] is True            # each check is a named field, scorable later


def test_budget_refusal_and_api_failure_end_without_a_plan(tmp_path):
    log = DeskLog(tmp_path / "desk.sqlite")
    forever = [([_use(i, "zoom", symbol="X", view="1h", scroll_back_bars=0)], "tool_use") for i in range(50)]
    res = run_analyst(term(), "X", client=FakeClient(forever), log=log, max_tool_calls=3)
    assert res.status == "no_plan" and res.plan is None and "budget" in log.session(res.session_id)["calls"][-1]["output_json"]
    assert run_analyst(term(), "X", client=FakeClient([([], "refusal")]), log=log).status == "refused"

    class Boom(FakeClient):
        def _create(self, **kw):
            raise RuntimeError("network down")

    assert run_analyst(term(), "X", client=Boom([]), log=log).status == "error"
    assert run_analyst(term(), "X", client=FakeClient([]), log=log).status == "no_plan"      # talks, never submits


def test_aliases_hide_the_real_symbol(tmp_path):
    t = term(aliases={"REAL": "STOCK_A"}, mask_dates=True)
    z = t.zoom("STOCK_A", "2h")
    assert z["symbol"] == "STOCK_A" and z["to"] == "today 11:45" and "REAL" not in json.dumps(z)
    assert t.last_draw["symbol"] == "REAL"                 # the cockpit gets the real symbol and real times
    with pytest.raises(ToolError):
        t.zoom("REAL", "2h")


def test_submit_plan_schema_names_every_check():
    from aise.desk.analyst import TOOLS

    sp = next(x for x in TOOLS if x["name"] == "submit_plan")["input_schema"]["properties"]["checks"]
    assert set(sp["properties"]) == set(CHECKS) and sp["required"] == list(CHECKS)


def test_card_shows_averages_and_a_dip_buy_needs_the_strong_checks():
    """The card flags price below the 10-day average; a buy then needs level_confirmed and sector_strength, not just a bounce."""
    t = bounce_term()
    card = t.card("X")
    assert set(card["daily_averages"]) == {"sma10", "sma20", "sma50"} and card["below_sma10"] in (True, False) and "read" in card
    assert t.last_draw["tool"] == "card" and t.last_draw["symbol"] == "X"
    full, cut = term(), Terminal(FakeHistory(cut=ASOF), ASOF)
    assert full.card("X") == cut.card("X")                                           # prefix == full
    t._card_flags["X"] = True                                                        # force the dip case
    t.levels("X", "2h"); t.box("X", "1h")
    ok = {"symbol": "X", "action": "buy", "entry_price": None, "target_price": 11.02, "stop_price": 9.98, "time_limit_minutes": 60,
          "trend_context": "below the 10-day average, falling",
          "checks": {"level_confirmed": True, "bounce_or_box": True, "trend_turning": True, "sector_strength": False, "ml_opinion": False}}
    assert any("dip buy" in e for e in t.check_plan(ok))
    t.compare(["X"], "1d") if hasattr(t, "compare") else None
    t.tools_used.add("compare")
    assert t.check_plan({**ok, "checks": {**ok["checks"], "sector_strength": True}}) == []
    t._card_flags["X"] = False
    assert t.check_plan(ok) == []


# ---------- 2026-11-07 (MASTER_PLAN §10c): candlestick patterns, MACD, Bollinger position, volume vs average; two more named checks
def _bars_term(rows: list[tuple[float, float, float, float]]) -> Terminal:
    """A terminal whose last len(rows) 5-minute bars are set by hand as (o, h, l, c); the bars before them drift down 0.1% a bar."""
    fh = FakeHistory()
    m = fh.m
    n = len(rows)
    end = int(m.index[m["t"] + pd.Timedelta(minutes=5) <= ASOF][-1]) + 1         # the hand-made bars end at the as-of time
    for k in range(60):                                                  # a clear decline before the hand-made bars
        i = end - n - 60 + k
        px = 100.0 * (1 - 0.001 * k)
        m.loc[i, ["o", "h", "l", "c"]] = (px, px + 0.01, px - 0.01, px)
    for j, (o, h, l, c) in enumerate(rows):
        m.loc[end - n + j, ["o", "h", "l", "c"]] = (o, h, l, c)
    return Terminal(fh, ASOF)


def test_candle_patterns_by_hand():
    from aise.desk.terminal import candle_patterns

    lab = [str(i) for i in range(12)]
    down = [(100 - 0.5 * k, 100.1 - 0.5 * k, 99.4 - 0.5 * k, 99.5 - 0.5 * k) for k in range(9)]    # nine falling bars
    rows = down + [(95.5, 95.6, 94.0, 95.0),       # hammer: body 0.5, lower shadow 1.0 (2x), upper shadow 0.1, after a decline
                   (95.1, 95.15, 94.95, 95.0),     # a small down bar
                   (94.9, 96.3, 94.8, 96.2)]       # bullish engulfing: up bar whose body covers the previous down bar's body
    o, h, l, c = (np.array([r[i] for r in rows]) for i in range(4))
    pats = candle_patterns(o, h, l, c, lab, lookback=3)
    names = {(p["at"], p["pattern"]) for p in pats}
    assert ("9", "hammer") in names and ("11", "bullish engulfing") in names, names
    assert all(p["direction"] == "bullish" for p in pats if p["pattern"] in ("hammer", "bullish engulfing"))
    hammer = next(p for p in pats if p["pattern"] == "hammer")
    assert hammer["lower_shadow_x_body"] == 2.0 and hammer["after"].startswith("decline of") and hammer["bars_ago"] == 2
    # a doji and a shooting star after an advance
    up = [(90 + k, 90.1 + k, 89.9 + k, 91 + k) for k in range(8)]
    rows2 = up + [(98.0, 98.5, 97.5, 98.02),       # doji: body 0.02 on a range of 1.0
                  (98.0, 99.5, 97.9, 98.3)]        # shooting star: body 0.3, upper shadow 1.2 (4x), lower shadow 0.1, after an advance
    o2, h2, l2, c2 = (np.array([r[i] for r in rows2]) for i in range(4))
    pats2 = candle_patterns(o2, h2, l2, c2, lab[:10], lookback=2)
    kinds = {p["pattern"] for p in pats2}
    assert "doji" in kinds and "shooting star" in kinds, kinds
    assert all(p["direction"] == "bearish" for p in pats2 if p["pattern"] == "shooting star")
    o3, h3, l3, c3 = (np.array([r[i] for r in up]) for i in range(4))
    assert candle_patterns(o3, h3, l3, c3, lab[:8], lookback=2) == []                          # plain bars: nothing


def test_candles_tool_is_as_of_safe_and_reads_the_latest_bar():
    t = _bars_term([(97.5, 97.6, 96.0, 97.0), (97.7, 97.75, 97.55, 97.6), (97.0, 98.3, 96.9, 98.2)])
    out = t.candles("X", "1h")
    assert out["bars_read"] == 5 and out["latest_bar"]["colour"] == "up" and "bullish engulfing" in out["read"]
    assert "candles" in t.tools_used and t.last_draw["tool"] == "candles" and out["note"].startswith("weak published evidence")
    assert 98.2 in t.shown_prices
    full, cut = term(), Terminal(FakeHistory(cut=ASOF), ASOF)
    assert full.candles("X", "2h") == cut.candles("X", "2h")                                 # prefix == full


def test_macd_and_volume_indicators_match_hand_arithmetic():
    from aise.desk.terminal import macd_lines

    t = term()
    s5, sd = t._load("X")
    c = sd.c
    m, s, h = macd_lines(c)
    fast = pd.Series(c).ewm(span=12, adjust=False).mean().to_numpy()
    slow = pd.Series(c).ewm(span=26, adjust=False).mean().to_numpy()
    assert np.allclose(m, fast - slow) and np.allclose(s, pd.Series(m).ewm(span=9, adjust=False).mean().to_numpy()) and np.allclose(h, m - s)
    out = t.indicator("X", "macd", 0, "5min")
    m5, s5l, h5 = macd_lines(s5.c)
    assert out["macd"] == round(float(m5[-1]), 4) and out["histogram"] == round(float(h5[-1]), 4) and out["spans"] == [12, 26, 9]
    assert out["momentum"] in ("building", "fading", "flat") and out["crossed_signal_this_bar"] in ("up", "down", None)
    v = t.indicator("X", "volume", 20, "5min")
    assert v["last_bar_vs_average_x"] == round(float(s5.v[-1]) / float(s5.v[-21:-1].mean()), 2)
    sess = v["session"]
    assert sess["sessions_averaged"] == 20 and sess["clock"] == "11:45" and sess["today_vs_average_x"] > 0
    vd = t.indicator("X", "volume", 20, "daily")
    assert vd["yesterday_vs_average_x"] == round(float(sd.v[-2]) / float(sd.v[-22:-2].mean()), 2) and vd["today_is_partial"] is True
    with pytest.raises(ToolError):
        Terminal(FakeHistory(days=3), ASOF).indicator("X", "macd", 0, "daily")
    full, cut = term(), Terminal(FakeHistory(cut=ASOF), ASOF)
    assert full.indicator("X", "volume", 20, "5min") == cut.indicator("X", "volume", 20, "5min")


def test_card_carries_macd_bollinger_and_volume():
    long_asof = pd.Timestamp("2024-06-05 11:45", tz=ET).tz_convert("UTC")                        # 80 sessions of history: enough for a 26-day MACD
    card = Terminal(FakeHistory(days=80), long_asof).card("X")
    assert set(card["macd_daily"]) >= {"macd", "signal", "histogram", "momentum", "crossed_signal_today"}
    assert card["bollinger_20d_position_pct"] is not None and -100 < card["bollinger_20d_position_pct"] < 200
    assert card["volume_vs_average"]["sessions_averaged"] == 20 and card["volume_vs_average"]["today_so_far_vs_same_clock_average_x"] > 0
    assert card["volume_vs_average"]["yesterday_vs_20_session_average_x"] is not None
    assert Terminal(FakeHistory(days=12), ASOF).card("X")["macd_daily"] is None                 # too little history: said, not guessed


def test_new_checks_need_their_tools_and_the_bar_stays_at_three():
    from aise.desk.terminal import CHECK_NEEDS_TOOL, MIN_CHECKS

    assert MIN_CHECKS == 3 and set(CHECKS) >= {"candle_pattern", "volume_confirms"} and len(CHECKS) == 7
    t = bounce_term()
    t.card("X")                                                                                 # the analyst loop shows the card first, every session
    t.levels("X", "2h")
    hi, lo = 11.02, 9.98
    base = {k: False for k in CHECKS}
    ok = {"symbol": "X", "action": "buy", "entry_price": None, "target_price": hi, "stop_price": lo, "time_limit_minutes": 60, "trend_context": "x",
          "checks": {**base, "level_confirmed": True, "candle_pattern": True, "volume_confirms": True}}
    errs = t.check_plan(ok)
    assert any("candle_pattern" in e and "`candles`" in e for e in errs)                           # claimed without the tool
    assert not any("volume_confirms" in e for e in errs)                                           # the card (always shown) carries volume vs average
    t.candles("X", "1h")
    assert t.check_plan(ok) == []
    t2 = bounce_term()
    t2.tools_used.discard("card")
    t2.levels("X", "2h"); t2.candles("X", "1h")
    assert any("volume_confirms" in e and "`card` or `indicator`" in e for e in t2.check_plan(ok))
    t2.indicator("X", "volume", 20, "5min")
    assert t2.check_plan(ok) == []
    # the dip-buy rule is untouched: below the 10-day average, candle + volume + level are not enough without sector strength
    t._card_flags["X"] = True
    assert any("dip buy" in e for e in t.check_plan(ok))


def test_must_look_blocks_a_verdict_until_the_tools_were_used():
    t = bounce_term()
    t.must_look = ("levels", "box", "compare")
    assert any("look first" in e for e in t.check_plan({"action": "pass"}))
    t.levels("X", "2h"); t.box("X", "1h"); t.tools_used.add("compare")
    assert t.check_plan({"action": "pass"}) == []
