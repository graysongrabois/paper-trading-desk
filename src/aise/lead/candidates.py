"""Which names the Lead agent is shown, in priority order, and how the numbers about them are cleaned (v3).

Tiers, highest first: **held** positions (always shown, whatever else happens), the current **watchlist** (already followed, so no warm-up cost), names **carried** from the previous look (a follow-up look must keep them in view), **news**
names (a listed company with headlines, most-covered first), and a few **quant**-only names (no headline but unusual numbers). A name is in one tier only.
Nothing here reads a broker or the console: the caller passes `holdings` and `watchlist` in, so this module cannot place an order.
"""
from __future__ import annotations

import statistics
from typing import Iterable

MIN_BASELINE_SHARES = 500.0     # a stock's own usual pre-open volume below this is too small to divide by (NKE: a 50-share baseline made 15k shares read as 306x)
MAX_NEWS = 40
MAX_QUANT = 10
TIERS = ("held", "watch", "carried", "news", "quant")


def usable_relvol(r: dict):
    """Early volume against the stock's own usual, or None when the usual is too thin to mean anything."""
    rv = r.get("relvol")
    if rv is None:
        return None
    base = r.get("window_volume_avg")
    return None if base is not None and base < MIN_BASELINE_SHARES else rv


def info_score(r: dict) -> float:
    """0 to 1: how much unusual information the numbers carry. Spread is deliberately not here: it is a cost, not a reason to look."""
    g = abs(r.get("gap_pct") or 0.0)
    rv = usable_relvol(r)
    sv = abs(r.get("sector_vs_spy_pct") or 0.0)
    pv = abs(r.get("prev_session_pct") or 0.0)
    u = r.get("unusual") or {}
    vx = max((u.get("vol_rel") or 1.0) - 1.0, 0.0)           # against the median stock that day, so a market-wide spike does not make every name look unusual
    z = abs(u.get("move_rel") or 0.0)
    return (0.30 * min(g, 10.0) / 10.0 + 0.20 * (min(rv, 5.0) / 5.0 if rv else 0.0) + 0.10 * min(sv, 3.0) / 3.0 + 0.05 * min(pv, 8.0) / 8.0
            + 0.15 * min(vx, 3.0) / 3.0 + 0.10 * min(z, 4.0) / 4.0 + (0.10 if u.get("breakout") and not u.get("breakout_common") else 0.0))


def select(rows: list[dict], news: dict[str, list], holdings: Iterable[str] = (), watchlist: Iterable[str] = (), *, carried: Iterable[str] = (), max_news: int = MAX_NEWS,
           max_quant: int = MAX_QUANT) -> list[tuple[str, str]]:
    """[(symbol, tier)] in the order they are shown. Held names come first even if the Scout never saw them (a price outside the filter, say)."""
    by = {r["symbol"]: r for r in rows}
    out: list[tuple[str, str]] = []
    seen: set[str] = set()

    def add(s: str, tier: str) -> None:
        if s not in seen:
            seen.add(s)
            out.append((s, tier))

    for s in sorted({x.upper() for x in holdings}):
        add(s, "held")
    for s in sorted({x.upper() for x in watchlist}):
        add(s, "watch")
    for s in dict.fromkeys(x.upper() for x in carried):                      # the previous look's picks, in its own order: they must stay in front of the agent
        add(s, "carried")
    for s in sorted((s for s in news if s in by), key=lambda s: (-len(news[s]), s))[:max_news]:
        add(s, "news")
    rest = sorted((r for r in rows if r["symbol"] not in seen and info_score(r) > 0.0), key=lambda r: (-info_score(r), r["symbol"]))[:max_quant]
    for r in rest:
        add(r["symbol"], "quant")
    return out


def tape(rows: list[dict]) -> str:
    """One line on how the market behaved in the last session, from the eligible names' own moves. A cheap stand-in for a regime read."""
    pv = [r["prev_session_pct"] for r in rows if r.get("prev_session_pct") is not None]
    if len(pv) < 20:
        return "Last session: too few names with a prior-session move to describe the market."
    down = sum(1 for x in pv if x < 0) / len(pv)
    big = sum(1 for x in pv if x <= -5.0) / len(pv)
    return (f"Last session across {len(pv)} eligible names: the typical stock moved {statistics.median(pv):+.1f}%, {100 * down:.0f}% fell, "
            f"{100 * big:.0f}% fell 5% or more. {'A risk-off tape: long ideas need a reason to beat it.' if statistics.median(pv) <= -1.0 else ''}".strip())
