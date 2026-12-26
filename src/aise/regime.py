"""Market mood ("regime"): Bullish / Bearish / Sideways, from the last 20 trading days of daily closes.

FROZEN DEFINITION (2026-11-05; inherited from the Markov-regime idea, not tuned on our data):
    ret20(d) = close(d) / close(d-20 trading days) - 1
    Bullish  if ret20 >  +2%        Bearish  if ret20 < -2%        Sideways otherwise.
A decision made on day D uses the label as of the PREVIOUS trading day's close (D's own close does not exist yet), for the stock
itself and for the market (SPY). Changing the window or threshold means a new `DEFINITION_ID`: old records stay readable.

This is DESCRIPTION, not a signal. It is stored with every decision and every closed trade so that, later, we can ask "does anything we
trade only work in one kind of market?" and then test that question properly (declared in advance, counted as a trial). Nothing here
changes what the system buys or sells.
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Optional

import numpy as np
import pandas as pd
from .datafeed import feed as data_feed

DEFINITION_ID = "ret20_pm2pct_v1"
WINDOW, THRESHOLD = 20, 0.02
BULL, SIDE, BEAR = 1, 0, -1
WORDS = {BULL: "bullish", SIDE: "sideways", BEAR: "bearish"}
STATES = [BEAR, SIDE, BULL]
MARKET_SYMBOL = "SPY"


def label_from_ret(r: Optional[float], threshold: float = THRESHOLD) -> Optional[int]:
    if r is None or not np.isfinite(r):
        return None
    return BULL if r > threshold else BEAR if r < -threshold else SIDE


def daily_labels(close: pd.Series, window: int = WINDOW, threshold: float = THRESHOLD) -> pd.DataFrame:
    """Per trading day: ret20 and label, using only closes up to and including that day. Index = dates."""
    close = close.dropna().astype(float)
    ret = close / close.shift(window) - 1.0
    lab = ret.map(lambda r: label_from_ret(r, threshold))
    return pd.DataFrame({"ret20": ret, "label": lab}).dropna()


def asof_previous_day(df: pd.DataFrame, day) -> Optional[pd.Series]:
    """The row for the last trading day strictly BEFORE `day` (no look-ahead)."""
    d = pd.Timestamp(day).tz_localize(None).normalize() if pd.Timestamp(day).tzinfo else pd.Timestamp(day).normalize()
    prev = df[df.index < d]
    return None if prev.empty else prev.iloc[-1]


def closes_from_rows(raw: dict) -> dict[str, pd.Series]:
    """Alpaca daily-bar rows ({symbol: [{"t", "c", ...}]}) -> {symbol: close series indexed by Eastern trading date}. Shared by the runner and the auditor."""
    return {s: pd.Series({pd.Timestamp(r["t"]).tz_convert("America/New_York").tz_localize(None).normalize(): float(r["c"]) for r in rows}).sort_index()
            for s, rows in raw.items() if rows}


class RegimeBook:
    """Daily-close history per symbol (plus the market proxy) and the mood lookup used by the live runner and the replay tools."""

    def __init__(self, closes: dict[str, pd.Series], market: str = MARKET_SYMBOL):
        self.market = market
        self.tables = {s: daily_labels(c) for s, c in closes.items() if len(c.dropna()) > WINDOW}

    @classmethod
    def from_alpaca(cls, a, symbols: list[str], end: Optional[datetime] = None, days: int = 70, feed: Optional[str] = None) -> "RegimeBook":
        """Daily bars from the Alpaca data host (read-only). `feed` is the one switch to flip when the paid real-time plan arrives."""
        from datetime import timedelta, timezone

        end = end or datetime.now(timezone.utc)
        syms = sorted(set(symbols) | {MARKET_SYMBOL})
        raw = a.bars(syms, "1Day", (end - timedelta(days=days)).isoformat().replace("+00:00", "Z"), end.isoformat().replace("+00:00", "Z"),
                     feed=feed or data_feed(), adjustment="split")
        return cls(closes_from_rows(raw))

    def context(self, symbol: str, bar_time) -> dict:
        """The record that goes into a decision's context. Always returns a dict; unknown parts are None, never an error."""
        t = pd.Timestamp(bar_time)
        day = t.tz_convert("America/New_York").tz_localize(None).normalize() if t.tzinfo else t.normalize()
        out = {"definition": DEFINITION_ID, "stock": None, "market": None, "stock_ret20": None, "market_ret20": None, "as_of": None}
        for key, sym in (("stock", symbol), ("market", self.market)):
            tab = self.tables.get(sym)
            row = None if tab is None else asof_previous_day(tab, day)
            if row is not None:
                out[key] = WORDS[int(row["label"])]
                out[f"{key}_ret20"] = round(float(row["ret20"]), 5)
                out["as_of"] = str(row.name.date())
        return out


def check_consistent(ctx: dict) -> bool:
    """A logged mood must agree with the logged ret20 under the frozen thresholds (used by tests and the report to catch bad records)."""
    if not ctx or ctx.get("definition") != DEFINITION_ID:
        return True            # other definitions are not judged here
    for key in ("stock", "market"):
        r, w = ctx.get(f"{key}_ret20"), ctx.get(key)
        if r is None or w is None:
            continue
        if WORDS[label_from_ret(r)] != w:
            return False
    return True


# ---------------------------------------------------------------- descriptive statistics (the "how sticky are moods" panel) ----------------------
def transition_matrix(labels: pd.Series) -> np.ndarray:
    idx = {s: i for i, s in enumerate(STATES)}
    counts = np.zeros((3, 3))
    arr = [idx[int(x)] for x in labels]
    for a, b in zip(arr[:-1], arr[1:]):
        counts[a, b] += 1
    rows = counts.sum(axis=1, keepdims=True)
    rows[rows == 0] = 1.0
    return counts / rows


def stationary(P: np.ndarray) -> np.ndarray:
    w, v = np.linalg.eig(P.T)
    x = np.abs(np.real(v[:, np.argmin(np.abs(w - 1.0))]))
    return x / x.sum()


def stickiness_note() -> str:
    return ("Moods look sticky mostly because the 20-day windows overlap: tomorrow's window shares 19 days with today's. "
            "Persistence here is built into the definition; it is not evidence that the market can be predicted.")


class LiveRegime:
    """Keeps a RegimeBook fresh for the live runner. `ensure()` is called from the poll loop (never from inside a decision):
    it fetches daily bars when a new stock joins the watchlist or the Eastern date changes. A failed fetch keeps the old book and
    never raises, so a data hiccup can only make the mood 'unknown', never stop trading logic."""

    def __init__(self, a, feed: Optional[str] = None):
        self.a, self.feed = a, feed          # None = whatever AISE_FEED says at the time of each fetch
        self.book: Optional[RegimeBook] = None
        self._syms: set[str] = set()
        self._day: Optional[str] = None
        self.last_error: Optional[str] = None

    def ensure(self, symbols: list[str], now: Optional[datetime] = None) -> bool:
        from datetime import timezone

        now = now or datetime.now(timezone.utc)
        today = pd.Timestamp(now).tz_convert("America/New_York").date().isoformat() if pd.Timestamp(now).tzinfo else str(pd.Timestamp(now).date())
        need = set(symbols) | {MARKET_SYMBOL}
        if self.book is not None and need <= self._syms and today == self._day:
            return False
        try:
            self.book = RegimeBook.from_alpaca(self.a, sorted(need), end=now, feed=self.feed)
            self._syms, self._day, self.last_error = need, today, None
            return True
        except Exception as e:  # noqa: BLE001
            self.last_error = str(e)[:120]
            return False

    def context(self, symbol: str, bar_time) -> dict:
        if self.book is None:
            return {"definition": DEFINITION_ID, "stock": None, "market": None, "stock_ret20": None, "market_ret20": None, "as_of": None,
                    "unavailable": self.last_error or "not loaded yet"}
        return self.book.context(symbol, bar_time)
