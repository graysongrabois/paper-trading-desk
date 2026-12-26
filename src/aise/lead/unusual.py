"""Unusual price and volume activity from the daily bars of sessions BEFORE the decision day (nothing from the day itself, so it is as-of safe).

The things retail traders watch, made objective: yesterday's volume against the stock's own 20-session average, yesterday's move measured in the stock's own
usual swings (a z-score), range expansion, a close at a new 20-session high or low, and the 5-session move. These are widely watched, so by themselves they are
weak evidence; the Lead agent is told that, and uses them to decide what deserves attention and whether news is already in the price.
The free feed has no block-trade or options-flow data, so "unusual trades" here means unusual volume and prints at the bar level, not individual large trades.
"""
from __future__ import annotations

from datetime import timedelta
from typing import Any, Iterable

import statistics

import pandas as pd

LOOKBACK = 20
MIN_SESSIONS = 10
MIN_UNIVERSE = 20            # fewer names than this and the day's market cannot be estimated: each stock is then judged against its own history only
COMMON_BREAKOUT = 0.15       # a breakout flag shared by more than this share of the names that day is the market's move, not the stock's


def load_daily(src: Any, symbols: Iterable[str], day: str) -> dict[str, pd.DataFrame]:
    """Daily bars for the 45 calendar days up to, and not including, `day`. `src` is a scout source (AlpacaSource or ResearchSource)."""
    d = pd.Timestamp(day)
    return src.daily(sorted(set(symbols)), (d - timedelta(days=45)).strftime("%Y-%m-%d"), (d - timedelta(days=1)).strftime("%Y-%m-%d"))


def unusual_facts(daily: dict[str, pd.DataFrame], day: str) -> dict[str, dict]:
    """{symbol: facts} from the sessions strictly before `day`. A stock with fewer than 10 prior sessions is left out."""
    cut = pd.Timestamp(day)
    out: dict[str, dict] = {}
    for s, df in daily.items():
        d = df[df["date"] < cut].tail(LOOKBACK + 1).reset_index(drop=True)
        if len(d) < MIN_SESSIONS:
            continue
        last, base = d.iloc[-1], d.iloc[:-1]
        vmean = float(base["v"].mean())
        rets = base["c"].pct_change().dropna()
        sd = float(rets.std()) if len(rets) >= 3 else 0.0
        prev_ret = float(last["c"] / d.iloc[-2]["c"] - 1.0)
        atr = float((base["h"] - base["l"]).mean())
        rng = float(last["h"] - last["l"])
        f: dict[str, Any] = {"vol_x": round(float(last["v"]) / vmean, 2) if vmean > 0 else None,
                             "move_z": round(prev_ret / sd, 2) if sd > 0 else None,
                             "range_x": round(rng / atr, 2) if atr > 0 else None,
                             "close_in_range": round(float((last["c"] - last["l"]) / rng), 2) if rng > 0 else None,
                             "ret_5d_pct": round(100.0 * float(last["c"] / d.iloc[-6]["c"] - 1.0), 1) if len(d) >= 6 else None,
                             "breakout": "20-day high" if last["c"] >= float(base["h"].max()) else ("20-day low" if last["c"] <= float(base["l"].min()) else None),
                             "sessions": int(len(d))}
        out[s] = f
    _relative_to_the_market(out)
    return out


def _relative_to_the_market(out: dict[str, dict]) -> None:
    """On a market-wide selloff on heavy volume nearly every stock is 'unusual' against its own history, which tells the agent nothing. So each stock is also
    measured against the median stock that day: vol_rel (volume ratio / median ratio), move_rel (move z minus the median z), range_rel, ret5_rel, and whether the
    breakout flag is common (shared by more than 15% of names)."""
    def med(key):
        xs = [f[key] for f in out.values() if f.get(key) is not None]
        return statistics.median(xs) if len(xs) >= MIN_UNIVERSE else None

    mv, mz, mr, m5 = med("vol_x"), med("move_z"), med("range_x"), med("ret_5d_pct")
    share = {k: sum(1 for f in out.values() if f["breakout"] == k) / max(len(out), 1) for k in ("20-day high", "20-day low")}
    for f in out.values():
        f["vol_rel"] = round(f["vol_x"] / mv, 2) if f.get("vol_x") is not None and mv else f.get("vol_x")
        f["move_rel"] = round(f["move_z"] - mz, 2) if f.get("move_z") is not None and mz is not None else f.get("move_z")
        f["range_rel"] = round(f["range_x"] / mr, 2) if f.get("range_x") is not None and mr else f.get("range_x")
        f["ret5_rel"] = round(f["ret_5d_pct"] - m5, 1) if f.get("ret_5d_pct") is not None and m5 is not None else f.get("ret_5d_pct")
        f["breakout_common"] = bool(f["breakout"]) and len(out) >= MIN_UNIVERSE and share.get(f["breakout"], 0.0) > COMMON_BREAKOUT


def describe(u: dict | None) -> str:
    """The one clause the agent reads: only what stands out against that day's market, so an ordinary name (or an ordinary day for everyone) costs no tokens."""
    if not u:
        return ""
    bits = []
    if u.get("vol_rel") is not None and u["vol_rel"] >= 1.6 and (u.get("vol_x") or 0) >= 1.5:
        bits.append(f"volume {u['vol_x']:.1f}x its 20-day average ({u['vol_rel']:.1f}x the market's)")
    if u.get("move_rel") is not None and abs(u["move_rel"]) >= 1.8:
        bits.append(f"moved {u['move_z']:+.1f} of its usual daily swings ({u['move_rel']:+.1f} vs the market)")
    if u.get("breakout") and not u.get("breakout_common"):
        bits.append(f"closed at a {u['breakout']}")
    if u.get("range_rel") is not None and u["range_rel"] >= 1.8:
        bits.append(f"range {u['range_x']:.1f}x normal")
    if u.get("ret5_rel") is not None and abs(u["ret5_rel"]) >= 8.0:
        bits.append(f"{u['ret_5d_pct']:+.0f}% over 5 sessions")
    return ("yesterday: " + ", ".join(bits)) if bits else ""
