"""The analyst's charting terminal: the tools an LLM operates to look at a stock the way a trader does.

The LLM never receives raw bars. It calls tools (zoom to a window, put levels on it, add an indicator,
check a consolidation box, compare with other stocks, read the ML model's call) and gets numbers back.
Every tool is plain arithmetic on bars at or before `asof`; the terminal is cut at `asof` when it is
built, so no tool can reach the future (tests/test_desk_terminal.py proves prefix == full).

History does not depend on when a run started: a `HistorySource` supplies weeks of 5-minute bars and a
year of daily bars for any symbol (stored research bars, or Alpaca for live use).

Two more guarantees:
- every price the terminal shows is remembered in `shown_prices`; a trade plan may only use those prices
  (the LLM never types its own number, DESK_BUILD_BRIEF B6);
- every tool call leaves a `last_draw` record (real symbol, real time window, the lines it put down) so the
  cockpit can replay exactly what the analyst looked at, step by step.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Optional, Protocol

import numpy as np
import pandas as pd

ET = "America/New_York"
VIEWS_5MIN = {"30m": 6, "1h": 12, "2h": 24, "4h": 48, "1d": 78, "2d": 156, "1w": 390}
VIEWS_DAILY = {"1m": 21, "3m": 63, "6m": 126, "1y": 252}
VIEWS = list(VIEWS_5MIN) + list(VIEWS_DAILY)
FIBS = (0.236, 0.382, 0.5, 0.618, 0.786)
INDICATORS = ("sma", "ema", "rsi", "atr", "bollinger", "vwap", "macd", "volume")
MACD_SPANS = (12, 26, 9)                           # the usual fast, slow and signal spans (fixed; the period argument is ignored for macd)
VOLUME_PERIOD = 20                                 # "volume vs average": against the mean of the previous 20 bars (or sessions)
# candlestick patterns (owner's request, MASTER_PLAN §10c): fixed shape rules, weak published evidence, tested like fib
DOJI_BODY_SHARE = 0.10                             # body at most 10% of the bar's range
SHADOW_X_BODY = 2.0                                # a long shadow is at least twice the body
SMALL_SHADOW_X_BODY = 0.5                          # the other shadow at most half the body
PATTERN_TREND_BARS = 5                             # "after a decline / advance": the close before the pattern against the close 5 bars earlier
PATTERN_LOOKBACK = 5                               # how many of the latest bars the candles tool reads
PATH_POINTS = 24
BAND = 0.025          # a level is "touched" when a bar comes within 2.5% of the window's range of it
BOX_ZONE = 0.20       # top / bottom 20% of a box count as touching that side
# MASTER_PLAN §5 (the levels were wrong: a window extreme is the edge of a trend, not a level)
SWING_K = {"5-minute bars": 3, "daily bars": 2}   # a swing high/low must beat the k bars on each side
MIN_VISITS = 2                                     # a swing point becomes a level only after price has tested it at least twice
TREND_EDGE_SHARE = 0.10                            # a window extreme in the first 10% of bars is the trend's edge, not a level
SIDEWAYS_SLOPE = 0.25                              # |regression move over the window| under 25% of the window's range reads as sideways
NEXT_VIEW = {"30m": "1h", "1h": "2h", "2h": "4h", "4h": "1d", "1d": "2d", "2d": "1w", "1w": "1m", "1m": "3m", "3m": "6m", "6m": "1y", "1y": None}
# the owner's "several checks before a buy" (MASTER_PLAN §5.5), plus two named checks added 2026-11-07 (§10c): a candlestick pattern and volume.
# MACD and the Bollinger position are evidence for `trend_turning`, not checks of their own. The bar stays at three; each check is scored alone later.
CHECKS = ("level_confirmed", "bounce_or_box", "trend_turning", "sector_strength", "ml_opinion", "candle_pattern", "volume_confirms")
MIN_CHECKS = 3
CHECK_NEEDS_TOOL = {"level_confirmed": ("levels",), "bounce_or_box": ("box",), "sector_strength": ("compare",), "ml_opinion": ("ml_signal",),
                    "candle_pattern": ("candles",), "volume_confirms": ("card", "indicator")}


class ToolError(ValueError):
    """A tool call the terminal cannot answer (unknown symbol, not enough history). Shown to the LLM."""


class HistorySource(Protocol):
    def bars_5min(self, symbol: str, asof: pd.Timestamp) -> pd.DataFrame: ...   # columns t,o,h,l,c,v; regular session; sorted
    def bars_daily(self, symbol: str, asof: pd.Timestamp) -> pd.DataFrame: ...  # columns date,o,h,l,c,v; completed sessions


class ResearchHistory:
    """Stored bars through the research loader (which never returns the sealed sample)."""

    def __init__(self, sessions_5min: int = 45, days_daily: int = 400):
        from ..data.calendar import TradingCalendar
        from ..data.loader import ResearchLoader

        self.loader = ResearchLoader(TradingCalendar())
        self.sessions_5min, self.days_daily = sessions_5min, days_daily

    def bars_5min(self, symbol, asof):
        day = asof.tz_convert(ET).normalize().tz_localize(None)
        start = (day - pd.Timedelta(days=int(self.sessions_5min * 1.6))).strftime("%Y-%m-%d")
        return self.loader.bars(symbol, "5min", start=start, end=day.strftime("%Y-%m-%d"))[["t", "o", "h", "l", "c", "v"]]

    def bars_daily(self, symbol, asof):
        day = asof.tz_convert(ET).normalize().tz_localize(None)
        start = (day - pd.Timedelta(days=int(self.days_daily * 1.5))).strftime("%Y-%m-%d")
        end = (day - pd.Timedelta(days=1)).strftime("%Y-%m-%d")
        df = self.loader.bars(symbol, "daily", start=start, end=end, split_adjusted=True)
        return df[["date", "o", "h", "l", "c", "v"]]


class AlpacaHistory:
    """Live use: history straight from Alpaca, so the analyst can scroll back before the run started."""

    def __init__(self, alpaca, feed: Optional[str] = None, sessions_5min: int = 30, days_daily: int = 400):
        from ..data.calendar import TradingCalendar
        from ..datafeed import feed as live_feed

        self.a, self.cal = alpaca, TradingCalendar()
        self.feed = feed or live_feed()
        self.sessions_5min, self.days_daily = sessions_5min, days_daily

    def bars_5min(self, symbol, asof):
        start = (asof - pd.Timedelta(days=int(self.sessions_5min * 1.6))).strftime("%Y-%m-%dT%H:%M:%SZ")
        rows = self.a.bars([symbol], "5Min", start, asof.strftime("%Y-%m-%dT%H:%M:%SZ"), feed=self.feed, adjustment="split").get(symbol, [])
        df = pd.DataFrame(rows)
        if df.empty:
            return pd.DataFrame(columns=["t", "o", "h", "l", "c", "v"])
        df["t"] = pd.to_datetime(df["t"], utc=True)
        keep = []
        for d, g in df.groupby(df["t"].dt.tz_convert(ET).dt.normalize().dt.tz_localize(None)):
            if self.cal.is_trading_day(d):
                o, c = self.cal.session(d)
                keep.append(g[(g["t"] >= o) & (g["t"] < c)])
        out = pd.concat(keep, ignore_index=True) if keep else df.iloc[0:0]
        return out[["t", "o", "h", "l", "c", "v"]].sort_values("t").reset_index(drop=True)

    def bars_daily(self, symbol, asof):
        day = asof.tz_convert(ET).normalize()
        start = (day - pd.Timedelta(days=int(self.days_daily * 1.5))).strftime("%Y-%m-%dT00:00:00Z")
        end = (day - pd.Timedelta(days=1)).strftime("%Y-%m-%dT23:59:59Z")
        rows = self.a.bars([symbol], "1Day", start, end, feed=self.feed, adjustment="split").get(symbol, [])
        df = pd.DataFrame(rows)
        if df.empty:
            return pd.DataFrame(columns=["date", "o", "h", "l", "c", "v"])
        df["date"] = pd.to_datetime(df["t"], utc=True).dt.tz_convert(ET).dt.normalize().dt.tz_localize(None)
        return df[["date", "o", "h", "l", "c", "v"]].sort_values("date").reset_index(drop=True)


def _px(x: float) -> float:
    return round(float(x), 4 if abs(x) < 5 else 2)


def _pct(x: float) -> float:
    return round(float(x) * 100.0, 3)


def _runs(mask: np.ndarray) -> list[tuple[int, int]]:
    """(first, last) index of each run of consecutive True values."""
    idx = np.flatnonzero(mask)
    if len(idx) == 0:
        return []
    cuts = np.flatnonzero(np.diff(idx) > 1)
    starts = np.concatenate(([idx[0]], idx[cuts + 1]))
    ends = np.concatenate((idx[cuts], [idx[-1]]))
    return list(zip(starts.tolist(), ends.tolist()))


def swing_points(h: np.ndarray, l: np.ndarray, k: int) -> tuple[list[int], list[int]]:
    """Indices of swing highs (higher than the k bars on each side) and swing lows (lower than the k bars on each side).
    The first and last k bars can never be swing points: a window extreme at the edge is the trend, not a level."""
    n = len(h)
    highs, lows = [], []
    for i in range(k, n - k):
        if all(h[i] > h[i - j] for j in range(1, k + 1)) and all(h[i] > h[i + j] for j in range(1, k + 1)):
            highs.append(i)
        if all(l[i] < l[i - j] for j in range(1, k + 1)) and all(l[i] < l[i + j] for j in range(1, k + 1)):
            lows.append(i)
    return highs, lows


def _cluster(points: list[tuple[float, int, str]], tol: float) -> list[dict]:
    """Merge swing prices that sit within `tol` of each other into one level (mean price); keep what kinds of swings made it."""
    out: list[dict] = []
    for price, idx, kind in sorted(points):
        if out and price - out[-1]["prices"][-1] <= tol:
            out[-1]["prices"].append(price)
            out[-1]["idx"].append(idx)
            out[-1]["kinds"].add(kind)
        else:
            out.append({"prices": [price], "idx": [idx], "kinds": {kind}})
    for c in out:
        c["price"] = float(np.mean(c["prices"]))
    return out


def _visits(h, l, c, price, tol, lab):
    """How price behaved at a line: separate visits (runs of bars within tol), bounces and breaks, last visit label."""
    visits = _runs((l <= price + tol) & (h >= price - tol))
    bounces = crosses = 0
    for a, b in visits:
        if a == 0 or b == len(c) - 1:
            continue
        before, after = c[a - 1] > price, c[b + 1] > price
        bounces += before == after
        crosses += before != after
    return len(visits), int(bounces), int(crosses), (lab[visits[-1][1]] if visits else None)


def trend_context(h: np.ndarray, l: np.ndarray, c: np.ndarray, k: int) -> dict:
    """The trend facts every window answer carries (MASTER_PLAN §5.2): higher highs / lower lows among swing points, the slope sign of a
    simple regression through the closes, and a one-word read. Pure arithmetic on the window."""
    n = len(c)
    hi_i, lo_i = int(np.argmax(h)), int(np.argmin(l))
    rng = float(h.max() - l.min())
    slope = float(np.polyfit(np.arange(n), c, 1)[0]) if n >= 3 else 0.0
    move = slope * (n - 1)
    sh, sl = swing_points(h, l, k)
    hh = sum(1 for a, b in zip(sh, sh[1:]) if h[b] > h[a])
    lh = sum(1 for a, b in zip(sh, sh[1:]) if h[b] < h[a])
    hl = sum(1 for a, b in zip(sl, sl[1:]) if l[b] > l[a])
    ll = sum(1 for a, b in zip(sl, sl[1:]) if l[b] < l[a])
    sideways = rng <= 0 or abs(move) < SIDEWAYS_SLOPE * rng
    if sideways:
        read = "sideways"
    elif move > 0 and hh + hl >= lh + ll:
        read = "rising"
    elif move < 0 and lh + ll >= hh + hl:
        read = "falling"
    else:
        read = "sideways"
    notes = []
    if hi_i < TREND_EDGE_SHARE * n:
        notes.append("window high is the trend edge, not a level")
    if lo_i < TREND_EDGE_SHARE * n:
        notes.append("window low is the trend edge, not a level")
    return {"read": read, "slope_sign": "+" if move > 0 and not sideways else ("-" if move < 0 and not sideways else "0"),
            "regression_move_pct_of_range": round(100.0 * move / rng, 1) if rng > 0 else None,
            "higher_highs": hh, "lower_highs": lh, "higher_lows": hl, "lower_lows": ll, "swing_highs": len(sh), "swing_lows": len(sl),
            "window_high_at_bar_pct": round(100.0 * hi_i / max(n - 1, 1), 1), "window_low_at_bar_pct": round(100.0 * lo_i / max(n - 1, 1), 1),
            "note": "; ".join(notes) if notes else None}


def _ema(x: np.ndarray, span: int) -> np.ndarray:
    return pd.Series(np.asarray(x, float)).ewm(span=span, adjust=False).mean().to_numpy()


def macd_lines(c: np.ndarray, spans: tuple[int, int, int] = MACD_SPANS) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """MACD line (fast EMA minus slow EMA), its signal line (EMA of the MACD line) and the histogram (line minus signal)."""
    fast, slow, sig = spans
    m = _ema(c, fast) - _ema(c, slow)
    s = _ema(m, sig)
    return m, s, m - s


def candle_patterns(o: np.ndarray, h: np.ndarray, l: np.ndarray, c: np.ndarray, labels: list[str], lookback: int = PATTERN_LOOKBACK) -> list[dict]:
    """Named single- and two-bar patterns on the last `lookback` bars, from fixed shape rules (constants above). Each hit says which bar,
    the pattern, its usual direction, and what came before it (a decline or an advance over PATTERN_TREND_BARS bars), with the numbers
    behind the call so a reader can check it. Pure arithmetic on the bars given; nothing after the last bar is seen."""
    n = len(c)
    out: list[dict] = []
    for i in range(max(1, n - lookback), n):
        rng = float(h[i] - l[i])
        if rng <= 0:
            continue
        body = float(abs(c[i] - o[i]))
        up = float(h[i] - max(o[i], c[i]))
        lo = float(min(o[i], c[i]) - l[i])
        j = i - 1 - PATTERN_TREND_BARS
        prior = float(c[i - 1] / c[j] - 1.0) if j >= 0 else None
        after = None if prior is None or prior == 0 else ("decline" if prior < 0 else "advance")
        hits: list[tuple[str, str]] = []
        if body <= DOJI_BODY_SHARE * rng:
            hits.append(("doji", "neutral"))
        else:
            if lo >= SHADOW_X_BODY * body and up <= SMALL_SHADOW_X_BODY * body:
                hits.append(("hammer", "bullish") if after == "decline" else ("hanging man", "bearish") if after == "advance" else ("hammer shape", "neutral"))
            if up >= SHADOW_X_BODY * body and lo <= SMALL_SHADOW_X_BODY * body:
                hits.append(("shooting star", "bearish") if after == "advance" else ("inverted hammer", "bullish") if after == "decline" else ("inverted hammer shape", "neutral"))
            pb = float(abs(c[i - 1] - o[i - 1]))
            if pb > 0 and body > pb:
                if c[i] > o[i] and c[i - 1] < o[i - 1] and o[i] <= c[i - 1] and c[i] >= o[i - 1]:
                    hits.append(("bullish engulfing", "bullish"))
                if c[i] < o[i] and c[i - 1] > o[i - 1] and o[i] >= c[i - 1] and c[i] <= o[i - 1]:
                    hits.append(("bearish engulfing", "bearish"))
        for name, direction in hits:
            out.append({"at": labels[i], "bars_ago": n - 1 - i, "pattern": name, "direction": direction,
                        "after": (f"{after} of {abs(prior) * 100:.1f}% over {PATTERN_TREND_BARS} bars" if after else "no clear move before it"),
                        "body_pct_of_range": round(100.0 * body / rng, 1), "upper_shadow_x_body": (round(up / body, 2) if body > 0 else None),
                        "lower_shadow_x_body": (round(lo / body, 2) if body > 0 else None), "open": _px(o[i]), "close": _px(c[i])})
    return out


@dataclass
class _Series:
    """One symbol's bars at one timeframe, cut at asof. `labels` are what the LLM sees; `times` are real (for the cockpit)."""
    o: np.ndarray
    h: np.ndarray
    l: np.ndarray
    c: np.ndarray
    v: np.ndarray
    labels: list[str]
    times: list[str]
    t: Optional[pd.DatetimeIndex] = None


@dataclass
class Terminal:
    history: HistorySource
    asof: pd.Timestamp                         # close time of the last finished 5-minute bar (UTC)
    ml_fn: Optional[Callable[[str, pd.DataFrame], dict]] = None
    aliases: dict[str, str] = field(default_factory=dict)   # real symbol -> name shown to the LLM (replays)
    mask_dates: bool = False                   # True: times shown as D-3 10:35 instead of calendar dates
    shown_prices: set = field(default_factory=set)
    confirmed_prices: set = field(default_factory=set)   # levels that held one zoom up: the only prices a plan may use for stop and target
    tools_used: set = field(default_factory=set)         # which tools this session called (a plan's checks may only cite tools it used)
    _card_flags: dict = field(default_factory=dict)       # real symbol -> below_sma10 at the time the card was shown
    must_look: tuple = ()                                 # tools that must be used before any decision (the full look on an ML buy) (the dip-buy rule)
    last_draw: Optional[dict] = None           # what the latest tool call put on the chart (for the cockpit)
    _cache: dict = field(default_factory=dict, repr=False)

    # ----- data -----
    def _real(self, name: str) -> str:
        for real, alias in self.aliases.items():
            if alias == name:
                return real
        if self.aliases:                       # names are hidden: only the shown names are accepted
            raise ToolError(f"unknown symbol {name!r}; available: {sorted(self.aliases.values())}")
        return name

    def _load(self, name: str) -> tuple[_Series, _Series]:
        real = self._real(name)
        if real in self._cache:
            return self._cache[real]
        asof = pd.Timestamp(self.asof)
        asof = asof.tz_localize("UTC") if asof.tzinfo is None else asof.tz_convert("UTC")
        m = self.history.bars_5min(real, asof)
        if len(m):
            m = m[m["t"] + pd.Timedelta(minutes=5) <= asof].reset_index(drop=True)     # finished bars only
        if len(m) < 12:
            raise ToolError(f"not enough 5-minute history for {name}")
        t = pd.DatetimeIndex(m["t"]).tz_convert(ET)
        days = t.normalize()
        today = days[-1]
        uniq = days.unique()
        rank = {d: len(uniq) - 1 - i for i, d in enumerate(uniq)}                      # 0 = today
        close_t = t + pd.Timedelta(minutes=5)                                          # labels are bar CLOSE times, ET
        if self.mask_dates:
            labels = [f"D-{rank[d]} {x.strftime('%H:%M')}" if rank[d] else f"today {x.strftime('%H:%M')}" for d, x in zip(days, close_t)]
        else:
            labels = [x.strftime("%Y-%m-%d %H:%M") for x in close_t]
        times = [x.isoformat() for x in pd.DatetimeIndex(m["t"]).tz_convert("UTC")]    # bar OPEN times, UTC (chart convention)
        s5 = _Series(*(m[k].to_numpy(float) for k in ("o", "h", "l", "c", "v")), labels, times, t)
        d = self.history.bars_daily(real, asof)
        if len(d):
            d = d[pd.to_datetime(d["date"]) < today.tz_localize(None)].reset_index(drop=True)
        tm = np.asarray(days == today)
        if len(d) and len(uniq) > 1:   # put the daily history on today's price scale (a split inside the window would break levels)
            last_prev_close = float(s5.c[np.asarray(days == uniq[-2])][-1])
            k = last_prev_close / float(d["c"].iloc[-1])
            if abs(k - 1.0) > 0.02:
                d = d.assign(**{col: d[col] * k for col in ("o", "h", "l", "c")})
        do = np.append(d["o"].to_numpy(float), s5.o[tm][0])
        dh = np.append(d["h"].to_numpy(float), s5.h[tm].max())
        dl = np.append(d["l"].to_numpy(float), s5.l[tm].min())
        dc = np.append(d["c"].to_numpy(float), s5.c[-1])
        dv = np.append(d["v"].to_numpy(float), s5.v[tm].sum())
        n = len(dc)
        real_days = [pd.Timestamp(x).strftime("%Y-%m-%d") for x in d["date"]] + [today.strftime("%Y-%m-%d")]
        dlab = [f"D-{n - 1 - i}" for i in range(n - 1)] + ["today so far"] if self.mask_dates else real_days[:-1] + ["today so far"]
        self._cache[real] = (s5, _Series(do, dh, dl, dc, dv, dlab, real_days))
        return self._cache[real]

    def _window(self, name: str, view: str, shift: int = 0) -> tuple[_Series, slice, str]:
        if view not in VIEWS:
            raise ToolError(f"unknown view {view!r}; use one of {VIEWS}")
        s5, sd = self._load(name)
        s, n, tf = (s5, VIEWS_5MIN[view], "5-minute bars") if view in VIEWS_5MIN else (sd, VIEWS_DAILY[view], "daily bars")
        end = len(s.c) - int(max(0, shift or 0))
        if end < 2:
            raise ToolError(f"cannot scroll back {shift} bars: only {len(s.c)} {tf} of history")
        return s, slice(max(0, end - n), end), tf

    def _note(self, *prices: float) -> None:
        for p in prices:
            if p is not None and np.isfinite(p):
                self.shown_prices.add(_px(p))

    def _draw(self, tool: str, name: str, s: _Series, w: slice, tf: str, lines: list[tuple[str, float]]) -> None:
        self.last_draw = {"tool": tool, "symbol": self._real(name), "timeframe": "5min" if tf.startswith("5") else "daily",
                          "t_from": s.times[w][0], "t_to": s.times[w][-1],
                          "lines": [{"label": k, "price": _px(p)} for k, p in lines if p is not None and np.isfinite(p)]}

    def _range_positions(self, name: str) -> dict:
        """Where the last price sits in the 1-day and 1-week range of 5-minute bars (0-100%), for every window answer."""
        s5, _ = self._load(name)
        last = float(s5.c[-1])
        out = {}
        for key, n in (("position_in_1d_range_pct", VIEWS_5MIN["1d"]), ("position_in_1w_range_pct", VIEWS_5MIN["1w"])):
            hi, lo = float(s5.h[-n:].max()), float(s5.l[-n:].min())
            out[key] = round(100.0 * (last - lo) / (hi - lo), 1) if hi > lo else None
        return out

    def _trend(self, name: str, s: _Series, w: slice, tf: str) -> dict:
        t = trend_context(s.h[w], s.l[w], s.c[w], SWING_K[tf])
        return {**t, **self._range_positions(name)}

    # ----- tools -----
    def zoom(self, symbol: str, view: str, scroll_back_bars: int = 0) -> dict:
        """Look at one window: its open, high, low, close, where the price sits in the range, the shape of the path, and the trend context."""
        self.tools_used.add("zoom")
        s, w, tf = self._window(symbol, view, scroll_back_bars)
        h, l, c, lab = s.h[w], s.l[w], s.c[w], s.labels[w]
        hi, lo = float(h.max()), float(l.min())
        ih, il = int(h.argmax()), int(l.argmin())
        pick = np.unique(np.linspace(0, len(c) - 1, min(PATH_POINTS, len(c))).round().astype(int))
        self._note(hi, lo, c[-1], s.o[w][0])
        self._draw("zoom", symbol, s, w, tf, [("window high", hi), ("window low", lo)])
        trend = self._trend(symbol, s, w, tf)
        return {
            "symbol": symbol, "view": view, "timeframe": tf, "bars": int(len(c)), "from": lab[0], "to": lab[-1],
            "open": _px(s.o[w][0]), "window_high": {"price": _px(hi), "at": lab[ih]}, "window_low": {"price": _px(lo), "at": lab[il]},
            "close": _px(c[-1]), "change_pct": _pct(c[-1] / s.o[w][0] - 1.0), "range_pct_of_price": _pct((hi - lo) / lo),
            "position_in_range_pct": round(100.0 * (c[-1] - lo) / (hi - lo), 1) if hi > lo else None,
            "high_came": "before the low" if ih < il else "after the low",
            "path": [{"at": lab[i], "close": _px(c[i])} for i in pick],
            "trend": trend, **({"note": trend["note"]} if trend["note"] else {}),
        }

    def _level_rows(self, name: str, view: str, shift: int, confirm: bool) -> tuple[dict, list[dict], _Series, slice, str]:
        """Swing-point levels (tested at least twice) and Fibonacci lines from confirmed swing points for one window. Window extremes are
        reported separately and never called max/min. With confirm=True each level is also checked one zoom up (MASTER_PLAN §5.1-5.4)."""
        s, w, tf = self._window(name, view, shift)
        h, l, c, lab = s.h[w], s.l[w], s.c[w], s.labels[w]
        hi, lo = float(h.max()), float(l.min())
        if hi <= lo:
            raise ToolError("flat window: no range to draw levels on")
        rng, last = hi - lo, float(s.c[-1])          # distance is always measured from the CURRENT price
        tol = BAND * rng
        sh, sl = swing_points(h, l, SWING_K[tf])
        clusters = _cluster([(float(h[i]), i, "high") for i in sh] + [(float(l[i]), i, "low") for i in sl], tol)
        rows, untested = [], []
        for cl in clusters:
            n_vis, bounced, broke, last_visit = _visits(h, l, c, cl["price"], tol, lab)
            row = {"level": "swing " + ("high" if cl["kinds"] == {"high"} else "low" if cl["kinds"] == {"low"} else "high and low"),
                   "kind": "swing", "price": _px(cl["price"]), "from_current_price_pct": _pct(cl["price"] / last - 1.0),
                   "swing_points": len(cl["idx"]), "visits": n_vis, "bounced": bounced, "broke_through": broke, "last_visit": last_visit,
                   "tested": n_vis >= MIN_VISITS}
            (rows if row["tested"] else untested).append(row)
        # Fibonacci from the highest tested swing high and the lowest tested swing low (never from the window extremes)
        fib_hi = max((r["price"] for r in rows if "high" in r["level"]), default=None)
        fib_lo = min((r["price"] for r in rows if "low" in r["level"]), default=None)
        fib: dict = {}
        if fib_hi is not None and fib_lo is not None and fib_hi > fib_lo:
            fib = {"from_swing_low": fib_lo, "to_swing_high": fib_hi, "lines": []}
            for f in FIBS:
                price = fib_lo + f * (fib_hi - fib_lo)
                n_vis, bounced, broke, last_visit = _visits(h, l, c, price, tol, lab)
                r = {"level": f"fib {f * 100:.1f}%", "kind": "fib", "price": _px(price), "from_current_price_pct": _pct(price / last - 1.0),
                     "visits": n_vis, "bounced": bounced, "broke_through": broke, "last_visit": last_visit, "tested": n_vis >= MIN_VISITS}
                rows.append(r)
                fib["lines"].append(r["price"])
        else:
            fib = {"note": "no tested swing high and swing low in this window: no Fibonacci lines (they are drawn from swing points, not window extremes)"}
        rows.sort(key=lambda r: r["price"])
        larger = NEXT_VIEW[view]
        if confirm:
            if larger is None:
                for r in rows:
                    r["confirmed_on"] = None
                    r["confirm_note"] = "largest view: nothing to confirm against"
            else:
                try:   # same scroll on the same timeframe; a daily view above a 5-minute view ends now
                    _, big_rows, bs, bw, _ = self._level_rows(name, larger, shift if (larger in VIEWS_5MIN) == (view in VIEWS_5MIN) else 0, False)
                    big_tol = BAND * float(bs.h[bw].max() - bs.l[bw].min())
                    big_prices = [r["price"] for r in big_rows]
                except ToolError:
                    big_prices, big_tol = [], 0.0
                for r in rows:
                    near = [p for p in big_prices if abs(p - r["price"]) <= big_tol]
                    r["confirmed_on"] = larger if near else None
                    if near:
                        r["confirmed_by_price"] = _px(near[0])
        head = {"window_high": {"price": _px(hi), "at": lab[int(h.argmax())]}, "window_low": {"price": _px(lo), "at": lab[int(l.argmin())]},
                "current_price": _px(last), "position_in_range_pct": round(100.0 * (last - lo) / rng, 1), "fibonacci": fib,
                "untested_swings": [{"price": r["price"], "level": r["level"], "visits": r["visits"]} for r in untested], "larger_view": larger}
        return head, rows, s, w, tf

    def levels(self, symbol: str, view: str, scroll_back_bars: int = 0) -> dict:
        """Levels for a window: swing points tested at least twice (never the raw window extremes), Fibonacci lines drawn from those swing
        points, how price behaved at each line, whether each level holds one zoom up, and the trend context."""
        self.tools_used.add("levels")
        head, rows, s, w, tf = self._level_rows(symbol, view, int(max(0, scroll_back_bars or 0)), True)
        lab = s.labels[w]
        last = head["current_price"]
        for r in rows:
            self._note(r["price"])
            if r.get("confirmed_on"):
                self.confirmed_prices.add(r["price"])
        self._note(head["window_high"]["price"], head["window_low"]["price"], last)
        drawn = [("window high", head["window_high"]["price"]), ("window low", head["window_low"]["price"])] + \
                [(r["level"] + (" (confirmed)" if r.get("confirmed_on") else ""), r["price"]) for r in rows]
        self._draw("levels", symbol, s, w, tf, drawn)
        below = [r for r in rows if r["price"] <= last]
        above = [r for r in rows if r["price"] > last]
        trend = self._trend(symbol, s, w, tf)
        return {"symbol": symbol, "view": view, "timeframe": tf, "from": lab[0], "to": lab[-1], **head, "levels": rows,
                "confirmed_levels": [r["price"] for r in rows if r.get("confirmed_on")],
                "nearest_below": below[-1]["level"] if below else None, "nearest_above": above[0]["level"] if above else None,
                "touch_band_pct_of_range": BAND * 100, "swing_bars_each_side": SWING_K[tf], "min_visits_for_a_level": MIN_VISITS,
                "trend": trend, **({"note": trend["note"]} if trend["note"] else {}),
                "rules": "a plan's stop and target must be confirmed levels (confirmed_on set); window_high/window_low and untested swings are context only"}

    def box(self, symbol: str, view: str, scroll_back_bars: int = 0) -> dict:
        """Is price bouncing between two levels? The window BEFORE the latest bar is the box; the latest bar is judged against it."""
        self.tools_used.add("box")
        shift = int(max(0, scroll_back_bars or 0))
        s, w, tf = self._window(symbol, view, shift + 1)
        h, l, lab = s.h[w], s.l[w], s.labels[w]
        top, bottom = float(h.max()), float(l.min())
        if top <= bottom:
            raise ToolError("flat window: no box")
        height = top - bottom
        tt = _runs(h >= top - BOX_ZONE * height)
        tb = _runs(l <= bottom + BOX_ZONE * height)
        last = float(s.c[len(s.c) - 1 - shift])
        wide = slice(max(0, w.start - (w.stop - w.start)), w.stop)
        wide_rng = float(s.h[wide].max() - s.l[wide].min())
        self._note(top, bottom, last)
        self._draw("box", symbol, s, w, tf, [("box top", top), ("box bottom", bottom)])
        trend = self._trend(symbol, s, w, tf)
        return {"symbol": symbol, "view": view, "timeframe": tf, "from": lab[0], "to": lab[-1], "top": _px(top), "bottom": _px(bottom),
                "height_pct_of_price": _pct(height / bottom), "touches_of_top": len(tt), "touches_of_bottom": len(tb),
                "bouncing": bool(len(tt) >= 2 and len(tb) >= 2), "tight": bool(wide_rng > 0 and height <= 0.5 * wide_rng),
                "height_vs_twice_as_long_window_pct": round(100.0 * height / wide_rng, 1) if wide_rng > 0 else None,
                "latest_close": _px(last), "latest_close_is": "above the box (breakout)" if last > top else "below the box (breakdown)" if last < bottom else "inside the box",
                "trend": trend, **({"note": trend["note"]} if trend["note"] else {})}

    def indicator(self, symbol: str, kind: str, period: int, timeframe: str) -> dict:
        """One indicator on 5-minute or daily bars: sma, ema, rsi, atr, bollinger, vwap (today's, 5-minute only)."""
        if kind not in INDICATORS:
            raise ToolError(f"unknown indicator {kind!r}; use one of {list(INDICATORS)}")
        self.tools_used.add("indicator")
        s5, sd = self._load(symbol)
        s = s5 if timeframe == "5min" else sd
        tf = "5-minute bars" if timeframe == "5min" else "daily bars"
        c, n, p = s.c, len(s.c), int(period or 0)
        out = {"symbol": symbol, "indicator": kind, "period": p, "timeframe": tf, "close": _px(c[-1])}
        span = slice(max(0, n - max(3 * p, 24)), n)
        if kind == "macd":
            if n < MACD_SPANS[1] + MACD_SPANS[2]:
                raise ToolError(f"macd needs at least {MACD_SPANS[1] + MACD_SPANS[2]} {tf}; have {n}")
            m, sg, hist = macd_lines(c)
            crossed = "up" if hist[-1] > 0 >= hist[-2] else "down" if hist[-1] < 0 <= hist[-2] else None
            self._draw("indicator", symbol, s, span, tf, [])
            return {**out, "period": None, "spans": list(MACD_SPANS), "macd": round(float(m[-1]), 4), "signal": round(float(sg[-1]), 4),
                    "histogram": round(float(hist[-1]), 4), "histogram_one_bar_ago": round(float(hist[-2]), 4),
                    "momentum": "building" if hist[-1] > hist[-2] else "fading" if hist[-1] < hist[-2] else "flat",
                    "above_zero": bool(m[-1] > 0), "crossed_signal_this_bar": crossed,
                    "note": "line above its signal and rising = momentum with the move; a cross is the usual turning sign; evidence for trend_turning, not a check of its own"}
        if kind == "volume":
            return self._volume(symbol, s5, sd, timeframe, p or VOLUME_PERIOD, out)
        if kind == "vwap":
            if timeframe != "5min":
                raise ToolError("vwap is today's volume-weighted price: use timeframe 5min")
            tm = np.asarray(s5.t.normalize() == s5.t.normalize()[-1])
            typ = (s5.h[tm] + s5.l[tm] + s5.c[tm]) / 3.0
            if s5.v[tm].sum() <= 0:
                raise ToolError("no volume today yet")
            val = float((typ * s5.v[tm]).sum() / s5.v[tm].sum())
            self._note(val)
            first = int(np.flatnonzero(tm)[0])
            self._draw("indicator", symbol, s5, slice(first, n), tf, [("vwap", val)])
            return {**out, "period": None, "value": _px(val), "close_vs_value_pct": _pct(c[-1] / val - 1.0)}
        if p < 2 or n < p + 1:
            raise ToolError(f"need a period of at least 2 and at least {p + 1} {tf}; have {n}")

        def sma(end):
            return float(c[end - p:end].mean())

        if kind == "sma":
            val, prev = sma(n), sma(n - min(p, n - p))
        elif kind == "ema":
            e = pd.Series(c).ewm(span=p, adjust=False).mean().to_numpy()
            val, prev = float(e[-1]), float(e[-1 - min(p, n - 1)])
        elif kind == "rsi":
            dlt = np.diff(c[-(p + 1):])
            up, dn = dlt[dlt > 0].sum(), -dlt[dlt < 0].sum()
            self._draw("indicator", symbol, s, span, tf, [])
            return {**out, "value": round(100.0 if dn == 0 else 100.0 - 100.0 / (1.0 + up / dn), 1), "note": "0-100; momentum of the last `period` bars"}
        elif kind == "atr":
            tr = np.maximum(s.h[1:] - s.l[1:], np.maximum(np.abs(s.h[1:] - c[:-1]), np.abs(s.l[1:] - c[:-1])))
            val = float(tr[-p:].mean())
            self._draw("indicator", symbol, s, span, tf, [])
            return {**out, "value": _px(val), "value_pct_of_price": _pct(val / c[-1]), "note": "average true range: a typical bar's size"}
        else:  # bollinger
            mid, sd_ = sma(n), float(c[-p:].std())
            self._note(mid, mid + 2 * sd_, mid - 2 * sd_)
            self._draw("indicator", symbol, s, span, tf, [("bollinger upper", mid + 2 * sd_), ("bollinger middle", mid), ("bollinger lower", mid - 2 * sd_)])
            return {**out, "middle": _px(mid), "upper": _px(mid + 2 * sd_), "lower": _px(mid - 2 * sd_),
                    "position_pct": round(100.0 * (c[-1] - (mid - 2 * sd_)) / (4 * sd_), 1) if sd_ > 0 else None}
        self._note(val)
        self._draw("indicator", symbol, s, span, tf, [(f"{kind} {p}", val)])
        return {**out, "value": _px(val), "close_vs_value_pct": _pct(c[-1] / val - 1.0),
                "slope": "rising" if val > prev else "falling", "value_one_period_ago": _px(prev)}

    def _same_clock_volume(self, s5: _Series, sessions: int = VOLUME_PERIOD) -> dict:
        """Today's volume so far against the average volume of the previous `sessions` sessions up to the same clock time (the Scout's own
        measure of 'busy', so the analyst and the Scout agree on what relative volume means)."""
        t = s5.t
        days = t.normalize()
        today = days[-1]
        clock = (t[-1] + pd.Timedelta(minutes=5)) - today                     # the as-of clock (bar close)
        uniq = [d for d in days.unique() if d < today][-sessions:]
        today_v = float(s5.v[np.asarray(days == today)].sum())
        prior = [float(s5.v[np.asarray((days == d) & ((t - d) + pd.Timedelta(minutes=5) <= clock))].sum()) for d in uniq]
        avg = float(np.mean(prior)) if prior else 0.0
        return {"today_so_far": today_v, "same_clock_average": round(avg, 1), "sessions_averaged": len(uniq),
                "today_vs_average_x": (round(today_v / avg, 2) if avg > 0 else None), "clock": (today + clock).strftime("%H:%M")}

    def _volume(self, symbol: str, s5: _Series, sd: _Series, timeframe: str, p: int, out: dict) -> dict:
        """Volume against its own average. 5min: the last bar against the previous p bars, plus today so far against the same clock window of
        the previous 20 sessions. daily: yesterday against the previous p sessions (today's bar is partial), plus the same-clock reading."""
        if timeframe == "5min":
            if len(s5.v) < p + 1:
                raise ToolError(f"need at least {p + 1} 5-minute bars; have {len(s5.v)}")
            base = float(s5.v[-p - 1:-1].mean())
            self._draw("indicator", symbol, s5, slice(max(0, len(s5.v) - max(3 * p, 24)), len(s5.v)), "5-minute bars", [])
            return {**out, "period": p, "last_bar_volume": float(s5.v[-1]), "average_of_previous_bars": round(base, 1),
                    "last_bar_vs_average_x": (round(float(s5.v[-1]) / base, 2) if base > 0 else None), "session": self._same_clock_volume(s5),
                    "note": "above 1.5x on a move = the move has participation; evidence for volume_confirms"}
        if len(sd.v) < p + 2:
            raise ToolError(f"need at least {p + 2} daily bars; have {len(sd.v)}")
        base = float(sd.v[-p - 2:-2].mean())
        self._draw("indicator", symbol, sd, slice(max(0, len(sd.v) - max(3 * p, 24)), len(sd.v)), "daily bars", [])
        return {**out, "period": p, "yesterday_volume": float(sd.v[-2]), "average_of_previous_sessions": round(base, 1),
                "yesterday_vs_average_x": (round(float(sd.v[-2]) / base, 2) if base > 0 else None), "today_is_partial": True,
                "session": self._same_clock_volume(s5), "note": "yesterday against its 20-session average; today is read against the same clock window"}

    def candles(self, symbol: str, view: str, scroll_back_bars: int = 0) -> dict:
        """Candlestick patterns on the last five bars of a window: doji, hammer / hanging man, shooting star / inverted hammer, bullish and
        bearish engulfing, each with the numbers behind it and what came before it. Fixed shape rules; weak published evidence; a pattern
        is a check (`candle_pattern`) only when it sits at a confirmed level."""
        self.tools_used.add("candles")
        s, w, tf = self._window(symbol, view, int(max(0, scroll_back_bars or 0)))
        o, h, l, c, lab = s.o[w], s.h[w], s.l[w], s.c[w], s.labels[w]
        pats = candle_patterns(o, h, l, c, lab)
        latest = [p for p in pats if p["bars_ago"] == 0]
        last = {"at": lab[-1], "open": _px(o[-1]), "high": _px(h[-1]), "low": _px(l[-1]), "close": _px(c[-1]),
                "body_pct_of_range": (round(100.0 * abs(c[-1] - o[-1]) / (h[-1] - l[-1]), 1) if h[-1] > l[-1] else None), "colour": "up" if c[-1] > o[-1] else "down" if c[-1] < o[-1] else "flat"}
        self._note(o[-1], h[-1], l[-1], c[-1])
        self._draw("candles", symbol, s, slice(max(w.start, w.stop - PATTERN_LOOKBACK), w.stop), tf, [])
        if latest:
            read = "latest bar: " + " and ".join(f"{p['pattern']} ({p['direction']}, {p['after']})" for p in latest)
        elif pats:
            read = f"no pattern on the latest bar; last seen {pats[-1]['pattern']} ({pats[-1]['direction']}) {pats[-1]['bars_ago']} bar(s) ago"
        else:
            read = f"no named pattern in the last {PATTERN_LOOKBACK} bars"
        return {"symbol": symbol, "view": view, "timeframe": tf, "bars_read": int(min(PATTERN_LOOKBACK, len(c))), "from": lab[max(0, len(lab) - PATTERN_LOOKBACK)], "to": lab[-1],
                "patterns": pats, "latest_bar": last, "read": read,
                "rules": {"doji_body_max_pct_of_range": DOJI_BODY_SHARE * 100, "long_shadow_min_x_body": SHADOW_X_BODY, "other_shadow_max_x_body": SMALL_SHADOW_X_BODY,
                          "before_it": f"close before the pattern vs the close {PATTERN_TREND_BARS} bars earlier"},
                "note": "weak published evidence for candlestick patterns; count one as a check only at a confirmed level, with the trend block agreeing"}

    def card(self, symbol: str) -> dict:
        """The chart card: the multi-day context a chart reader keeps in view (10/20/50-day averages and their direction, 5- and 20-day
        returns, today's gap and move, where price sits in the week's and month's range, MACD, Bollinger position, volume vs average) with a
        one-line read. Shown at the start of every session, so the analyst cannot miss that a buy below the 10-day average is a dip buy."""
        self.tools_used.add("card")
        s5, sd = self._load(symbol)
        c, n, last = sd.c, len(sd.c), float(sd.c[-1])
        mas: dict = {}
        raw_ma: dict = {}
        for p_ in (10, 20, 50):
            if n >= p_ + 5:
                ma, ma5 = float(c[-p_:].mean()), float(c[-p_ - 5:-5].mean())
                raw_ma[p_] = ma
                mas[f"sma{p_}"] = {"value": _px(ma), "price_vs_pct": _pct(last / ma - 1.0), "direction": "rising" if ma > ma5 else "falling"}
            else:
                mas[f"sma{p_}"] = None
        below = (last < raw_ma[10]) if 10 in raw_ma else None     # compared with the unrounded average

        def ret(k):
            return _pct(c[-1] / c[-1 - k] - 1.0) if n > k else None

        # the trend label: the project's one definition (regime.py, ret20 +-2%), computed on completed sessions (yesterday's close vs 20 before)
        trend = None
        if n > 21:
            r20 = float(c[-2] / c[-22] - 1.0)
            trend = {"label": "bullish" if r20 > 0.02 else "bearish" if r20 < -0.02 else "sideways", "ret_20_sessions_pct": _pct(r20),
                     "above_sma50": (last > raw_ma[50]) if 50 in raw_ma else None, "definition": "ret20_pm2pct_v1 on completed sessions"}
        out = {"symbol": symbol, "price": _px(last), "trend": trend, "daily_averages": mas, "below_sma10": below,
               "today_since_open_pct": _pct(last / float(sd.o[-1]) - 1.0), "gap_vs_yesterday_close_pct": _pct(float(sd.o[-1]) / c[-2] - 1.0) if n > 1 else None,
               "last_5_days_pct": ret(5), "last_20_days_pct": ret(20)}
        for name, k in (("1w", 5), ("1m", 21)):
            if n >= k:
                hi, lo = float(sd.h[-k:].max()), float(sd.l[-k:].min())
                out[f"position_in_{name}_range_pct"] = _pct((last - lo) / (hi - lo)) if hi > lo else None
        # the famous indicators, on daily bars (today = so far), so the analyst has them without a tool call
        if n >= MACD_SPANS[1] + MACD_SPANS[2]:
            m, sg, hist = macd_lines(c)
            out["macd_daily"] = {"macd": round(float(m[-1]), 4), "signal": round(float(sg[-1]), 4), "histogram": round(float(hist[-1]), 4),
                                 "momentum": "building" if hist[-1] > hist[-2] else "fading" if hist[-1] < hist[-2] else "flat",
                                 "crossed_signal_today": "up" if hist[-1] > 0 >= hist[-2] else "down" if hist[-1] < 0 <= hist[-2] else None}
        else:
            out["macd_daily"] = None
        if n >= 20:
            mid, sd_ = float(c[-20:].mean()), float(c[-20:].std())
            out["bollinger_20d_position_pct"] = round(100.0 * (last - (mid - 2 * sd_)) / (4 * sd_), 1) if sd_ > 0 else None   # 0 = lower band, 100 = upper band
        else:
            out["bollinger_20d_position_pct"] = None
        vol = self._same_clock_volume(s5)
        out["volume_vs_average"] = {"today_so_far_vs_same_clock_average_x": vol["today_vs_average_x"], "sessions_averaged": vol["sessions_averaged"],
                                    "yesterday_vs_20_session_average_x": (round(float(sd.v[-2]) / float(sd.v[-22:-2].mean()), 2) if n >= 22 and sd.v[-22:-2].mean() > 0 else None)}
        if mas.get("sma10"):
            m = mas["sma10"]
            read = (f"Price is {'below' if below else 'above'} the 10-day average by {abs(m['price_vs_pct']):.1f}%, and that average is {m['direction']}; "
                    f"{out['last_5_days_pct']:+.1f}% over 5 days." if out["last_5_days_pct"] is not None else "")
            if trend:
                read += f" Trend label: {trend['label'].upper()} ({trend['ret_20_sessions_pct']:+.1f}% over 20 sessions)."
                if trend["label"] == "bearish":
                    read += (" In the rehearsals of Nov 2026 the ML lost most of its money in BEARISH names and holding them lost even more;"
                             " a buy here needs a reason the fall is over (a tested level that held, or a turn in the daily averages), not just a dip.")
            if below:
                read += " A buy here is a DIP BUY against the 10-day trend: it needs level_confirmed and sector_strength among its checks, or pass."
            out["read"] = read.strip()
        else:
            out["read"] = "fewer than 15 days of history: no 10-day average"
        self._card_flags[self._real(symbol)] = below
        self.last_draw = {"tool": "card", "symbol": self._real(symbol), "timeframe": "daily", "t_from": sd.times[max(0, n - 50)], "t_to": sd.times[-1],
                          "lines": [{"label": k, "price": v["value"]} for k, v in mas.items() if v]}
        return out

    def performance(self, symbol: str) -> dict:
        """How the stock has done: today, last day, week, month, and distance from its 1-year high."""
        self.tools_used.add("performance")
        _, sd = self._load(symbol)
        c, n = sd.c, len(sd.c)

        def ret(k):
            return _pct(c[-1] / c[-1 - k] - 1.0) if n > k else None

        out = {"symbol": symbol, "price": _px(c[-1]), "today_since_open_pct": _pct(c[-1] / sd.o[-1] - 1.0),
               "vs_yesterday_close_pct": ret(1), "last_5_days_pct": ret(5), "last_21_days_pct": ret(21), "last_63_days_pct": ret(63),
               "days_of_history": int(n)}
        lines = []
        if n >= 60:
            hi = float(sd.h[-252:].max())
            self._note(hi)
            lines = [("1-year high", hi)]
            out.update({"high_of_last_year": _px(hi), "below_that_high_pct": _pct(c[-1] / hi - 1.0)})
        self._draw("performance", symbol, sd, slice(max(0, n - 63), n), "daily bars", lines)
        return out

    def compare(self, symbols: list[str], view: str) -> dict:
        """The same window for several stocks side by side (peers, sector funds, the market)."""
        self.tools_used.add("compare")
        rows = []
        for sym in list(symbols)[:12]:
            try:
                s, w, _ = self._window(sym, view)
                hi, lo = float(s.h[w].max()), float(s.l[w].min())
                rows.append({"symbol": sym, "change_pct": _pct(s.c[w][-1] / s.o[w][0] - 1.0),
                             "position_in_range_pct": round(100.0 * (s.c[w][-1] - lo) / (hi - lo), 1) if hi > lo else None})
            except (ToolError, KeyError) as e:
                rows.append({"symbol": sym, "error": str(e) or "no data"})
        for i, r in enumerate(sorted((r for r in rows if "change_pct" in r), key=lambda r: -r["change_pct"]), 1):
            r["rank"] = i
        self.last_draw = {"tool": "compare", "symbols": [r["symbol"] for r in rows], "view": view, "lines": []}
        return {"view": view, "stocks": rows}

    def ml_signal(self, symbol: str) -> dict:
        """What the ML model says about this stock right now, and the inputs it used."""
        self.tools_used.add("ml_signal")
        self.last_draw = {"tool": "ml_signal", "symbol": self._real(symbol), "lines": []}
        if self.ml_fn is None:
            return {"symbol": symbol, "available": False, "note": "no ML model is connected to this terminal"}
        real = self._real(symbol)
        s5, _ = self._load(symbol)
        df = pd.DataFrame({"t": s5.t.tz_convert("UTC"), "o": s5.o, "h": s5.h, "l": s5.l, "c": s5.c, "v": s5.v})
        return {"symbol": symbol, "available": True, **self.ml_fn(real, df)}

    # ----- plan check -----
    def price_was_shown(self, price: float, tol: float = 0.0006) -> bool:
        return any(abs(price - p) <= max(0.011, tol * p) for p in self.shown_prices)

    def last_price(self, symbol: Optional[str]) -> Optional[float]:
        try:
            return float(self._load(symbol)[0].c[-1]) if symbol else None
        except (ToolError, KeyError):
            return None

    def price_is_confirmed_level(self, price: float, tol: float = 0.0006) -> bool:
        return any(abs(price - p) <= max(0.011, tol * p) for p in self.confirmed_prices)

    def check_plan(self, plan: dict) -> list[str]:
        """Problems with a submitted plan; empty list = accepted. A plan may only use prices the terminal showed; its stop and target must be
        confirmed levels (held one zoom up); a buy must cite at least MIN_CHECKS independent checks, each backed by a tool it actually used
        (MASTER_PLAN §5.3, §5.5)."""
        errs = []
        missing = [t for t in self.must_look if t not in self.tools_used]
        if missing and plan.get("action") in ("buy", "pass"):
            errs.append(f"look first: this session started on an ML buy, so call {', '.join(missing)} before deciding (a pass without looking is not a decision)")
            return errs
        if plan.get("action") == "buy":
            e, tg, st = plan.get("entry_price"), plan.get("target_price"), plan.get("stop_price")
            for name, p in (("entry_price", e), ("target_price", tg), ("stop_price", st)):
                if p is None:
                    if name != "entry_price":
                        errs.append(f"{name} is required for a buy")
                elif not self.price_was_shown(float(p)):
                    errs.append(f"{name} {p} is not a price the terminal has shown you; use a level, high, low, box edge or indicator value from a tool result")
                elif name != "entry_price" and not self.price_is_confirmed_level(float(p)):
                    errs.append(f"{name} {p} is not a confirmed level: the stop and the target must be levels from `levels` with confirmed_on set "
                                "(a swing level or Fibonacci line that also holds one zoom up); window highs/lows, box edges and untested swings may not anchor them")
            ref = float(e) if e is not None else self.last_price(plan.get("symbol"))
            if tg is not None and st is not None and ref is not None and not (float(st) < ref < float(tg)):
                errs.append(f"a buy needs stop < entry < target; got stop {st}, entry {_px(ref)}, target {tg}")
            if not plan.get("time_limit_minutes"):
                errs.append("time_limit_minutes is required for a buy")
            checks = plan.get("checks") or {}
            cited = [k for k in CHECKS if checks.get(k) is True]
            if not str(plan.get("trend_context") or "").strip():
                errs.append("a buy must state trend_context (price vs the 10-day average and its direction, from the card)")
            try:        # a masked session only accepts the shown names; an unknown name is a plan error, never a crash that leaves the session open
                real_sym = self._real(plan.get("symbol") or "")
            except ToolError:
                real_sym = None
                errs.append(f"symbol {plan.get('symbol')!r} is not one of the names shown to you")
            if real_sym is not None and self._card_flags.get(real_sym) is True and not (checks.get("level_confirmed") is True and checks.get("sector_strength") is True):
                errs.append("this is a dip buy (price below the 10-day average on the card): it needs level_confirmed and sector_strength both true, or pass")
            if len(cited) < MIN_CHECKS:
                errs.append(f"a buy must cite at least {MIN_CHECKS} independent checks as true in `checks` ({', '.join(CHECKS)}); you cited {len(cited)}")
            for k in cited:
                need = CHECK_NEEDS_TOOL.get(k)
                if need and not any(t in self.tools_used for t in need):
                    errs.append(f"checks.{k} is claimed but the `{'` or `'.join(need)}` tool was never used in this session")
        return errs


def make_ml_fn(rule_id: str = "ml_gbt_q05") -> Callable[[str, pd.DataFrame], dict]:
    """ML reading for the terminal from a frozen experiment model (the same code path the sandbox uses)."""
    from ..engine.rules import by_id

    rule = by_id(rule_id)

    def fn(symbol: str, df: pd.DataFrame) -> dict:
        d = df.iloc[-(rule.max_history or len(df)):]
        f = rule.features(d["o"].values, d["h"].values, d["l"].values, d["c"].values, d["v"].values, d["t"])
        p, thr = f.get("ml_probability"), f.get("ml_threshold")
        if p is None or thr is None:
            return {"model": rule_id, "decision": "no reading (no model for this date, or not enough history)"}
        inputs = f.get("ml_inputs") or {}
        show = {k: (None if inputs.get(k) is None else round(float(inputs[k]), 5)) for k in
                ("ret_12", "ret_78", "ret_since_open", "overnight_gap", "range_pos_78", "close_vwap", "vol_ratio_12v78") if k in inputs}
        return {"model": rule_id, "confidence_pct": round(100 * p, 1), "needs_pct": round(100 * thr, 1),
                "decision": "BUY" if p >= thr else "no buy", "what_it_means": "chance the next hour beats the trading cost",
                "some_inputs": show, "blind_spot": "this model sees about one day of history; nothing about the week, month or sector"}

    return fn
