"""Diagnostics pack (R16.10), produced on the slow path for a replay/live run or a trial:
- forward outcomes of HOLDs vs trades (selection bias check, R16.3)
- hit rate vs base rate and lift by time-of-day / price bucket
- realized vs modeled cost waterfall (live runs: execution records)
- stability across sub-periods (yearly net mean and Sharpe)
- alpha-decay monitor: PSR of the recent Sharpe vs the earlier Sharpe (LdP26 staged use)
- deadline-miss and breaker/gate rates (health records)
"""
from __future__ import annotations

import json

import numpy as np
import pandas as pd

from ..eventlog import read_log
from .sharpe import moments, psr


def _records(run_id, root, rtype):
    return [r for r in read_log(root / run_id / "events.jsonl") if r["record_type"] == rtype]


def holds_vs_trades(run_id, root) -> pd.DataFrame:
    rows = [r["payload"] for r in _records(run_id, root, "outcome")]
    if not rows:
        return pd.DataFrame()
    df = pd.DataFrame(rows)
    g = df.groupby(["horizon_bars", "signal"]).agg(n=("net_bp", "size"), mean_gross_bp=("gross_bp", "mean"), mean_net_bp=("net_bp", "mean"),
                                                   hit_rate_gross=("gross_bp", lambda x: float((x > 0).mean())))
    base = df.groupby("horizon_bars")["gross_bp"].apply(lambda x: float((x > 0).mean())).rename("base_rate")
    g = g.reset_index().merge(base.reset_index(), on="horizon_bars")
    g["lift"] = g["hit_rate_gross"] / g["base_rate"]
    return g


def by_bucket(run_id, root) -> pd.DataFrame:
    dec = {r["record_id"]: r["payload"] for r in _records(run_id, root, "decision")}
    rows = []
    for r in _records(run_id, root, "outcome"):
        p = r["payload"]
        d = dec.get(p["decision_id"])
        if not d:
            continue
        ctx = d.get("context", {})
        rows.append({"h": p["horizon_bars"], "signal": p["signal"], "net_bp": p["net_bp"], "gross_bp": p["gross_bp"],
                     "tod": (ctx.get("time_of_day") or "")[:2], "price_bucket": int(np.searchsorted([50, 100, 200, 500], ctx.get("price", 0)))})
    if not rows:
        return pd.DataFrame()
    df = pd.DataFrame(rows)
    return df[df.signal == 1].groupby(["h", "tod", "price_bucket"]).agg(n=("net_bp", "size"), mean_net_bp=("net_bp", "mean"),
                                                                       hit=("gross_bp", lambda x: float((x > 0).mean()))).reset_index()


def cost_waterfall(run_id, root) -> dict:
    ex = [r["payload"] for r in _records(run_id, root, "execution")]
    live = [e for e in ex if e.get("realized_half_spread_bp") is not None]
    if not live:
        return {"n": 0, "note": "modeled fills only (replay); realized cost needs live/paper executions"}
    df = pd.DataFrame(live)
    return {"n": int(len(df)), "modeled_half_spread_bp_mean": float(df.get("modeled_half_spread_bp", pd.Series(dtype=float)).mean()),
            "realized_half_spread_bp_mean": float(df["realized_half_spread_bp"].mean()), "slippage_vs_mid_bp_mean": float(df["slippage_vs_mid_bp"].mean()),
            "paper_to_reality_gap_note": "paper fills are a lower bound on real cost (R17.8)"}


def stability(daily_net: pd.Series) -> pd.DataFrame:
    s = daily_net.copy()
    s.index = pd.to_datetime(s.index)
    g = s.groupby(s.index.year)
    return pd.DataFrame({"n_days": g.size(), "mean_net_bp": g.mean() * 1e4, "sharpe_daily": g.apply(lambda x: x.mean() / x.std(ddof=1) if x.std(ddof=1) > 0 else np.nan)})


def alpha_decay(daily_net: pd.Series, recent_days: int = 252) -> dict:
    s = daily_net.dropna()
    if len(s) < 2 * recent_days:
        return {"note": "not enough history for a recent-vs-earlier comparison"}
    early, recent = s.iloc[:-recent_days], s.iloc[-recent_days:]
    me, mr = moments(early.values), moments(recent.values)
    p = psr(mr["sr"], mr["T"], mr["skew"], mr["kurt"], mr["rho"], sr0=me["sr"])
    return {"sr_early": me["sr"], "sr_recent": mr["sr"], "psr_recent_vs_early": p,
            "reading": "<< 0.5 suggests decay or a structural break (LdP26 p.29); not evidence of profitability either way"}


def health_rates(run_id, root) -> dict:
    h = [r["payload"] for r in _records(run_id, root, "health")]
    bars = [x for x in h if x.get("stage") == "bar_processed"]
    br = _records(run_id, root, "breaker")
    return {"bars_processed": len(bars), "deadline_miss_rate": float(np.mean([bool(x.get("deadline_missed")) for x in bars])) if bars else None,
            "latency_ms_p95": float(np.percentile([x["latency_ms"] for x in bars], 95)) if bars else None, "breaker_trips": len(br)}


def pack(run_id, root, daily_net: pd.Series | None = None) -> dict:
    out = {"run_id": run_id, "holds_vs_trades": holds_vs_trades(run_id, root).to_dict(orient="records"),
           "by_bucket": by_bucket(run_id, root).to_dict(orient="records"), "cost_waterfall": cost_waterfall(run_id, root),
           "health": health_rates(run_id, root)}
    if daily_net is not None:
        out["stability_by_year"] = stability(daily_net).to_dict(orient="index")
        out["alpha_decay"] = alpha_decay(daily_net)
    return json.loads(json.dumps(out, default=str))
