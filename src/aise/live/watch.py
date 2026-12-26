"""Watchlist eligibility against live quotes (R17.3)."""
from __future__ import annotations

import json

from ..alpaca import Alpaca
from ..datafeed import feed as data_feed
from ..data.universe import LISTS
from .console import eligibility


def check_watchlist(symbols: list[str], alpaca: Alpaca | None = None) -> dict[str, dict]:
    a = alpaca or Alpaca()
    q = a.latest_quotes(symbols, feed=data_feed())
    prices, spreads = {}, {}
    for s in symbols:
        qq = q.get(s) or {}
        bid, ask = qq.get("bp"), qq.get("ap")
        if bid and ask and float(ask) > float(bid) > 0:
            bid, ask = float(bid), float(ask)
            mid = (bid + ask) / 2
            prices[s] = mid
            spreads[s] = (ask - bid) / 2 / mid * 1e4
    flags = set()
    p = LISTS / "monthly" / "identity_flags.json"
    if p.exists():
        flags = set(json.loads(p.read_text()))
    return eligibility(symbols, prices, spreads, flags)


def suggest_watchlist(n: int = 5, pool: list[str] | None = None) -> list[dict]:
    """Suggested names with a 'how well we know this stock' badge, from local data only (no network).
    Well known = 5+ years of our own 5-minute bars, clean identity, price inside the measured cost table ($20-$800).
    Some history = 1-5 years. New to us = less than a year or no bars."""
    import pandas as pd

    from ..paths import RAW

    if pool is None:
        p = LISTS / "monthly" / "popular_handpicked.json"
        pool = json.loads(p.read_text())["symbols"] if p.exists() else []
        pool = list(dict.fromkeys(pool + ["AAPL", "MSFT", "JPM", "AMZN", "META", "NVDA", "COST", "WMT", "HD", "XOM", "KO", "PG"]))
    flags = set(json.loads((LISTS / "monthly" / "identity_flags.json").read_text())) if (LISTS / "monthly" / "identity_flags.json").exists() else set()
    out = []
    for s in pool:
        f = RAW / "bars" / "5min" / f"{s}.parquet"
        years, price = 0.0, None
        if f.exists():
            t = pd.read_parquet(f, columns=["t", "c"])
            if len(t):
                years = (pd.Timestamp(t["t"].iloc[-1]) - pd.Timestamp(t["t"].iloc[0])).days / 365.25
                price = float(t["c"].iloc[-1])
        ok_price = price is not None and 20 <= price <= 800
        if s in flags:
            badge, why = "New to us", "ticker identity flagged (possible reuse)"
        elif years >= 5 and ok_price:
            badge, why = "Well known", f"{years:.1f} years of 5-minute bars, price ${price:.0f}"
        elif years >= 1 and ok_price:
            badge, why = "Some history", f"{years:.1f} years of 5-minute bars"
        else:
            badge, why = "New to us", "no 5-minute history, or price outside $20-$800" if f.exists() else "no 5-minute bars on disk"
        out.append({"symbol": s, "badge": badge, "why": why, "last_price": price, "years": round(years, 1)})
    rank = {"Well known": 0, "Some history": 1, "New to us": 2}
    return sorted(out, key=lambda r: (rank[r["badge"]], -r["years"]))[:n]
