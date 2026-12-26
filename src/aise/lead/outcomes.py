"""After-the-fact scoring of one day's names: 09:30 open to the last regular-hours bar's close, in basis points, before and after the measured cost.

This is for the reader (and the Scout tab), never for the agent: it runs after the day is over and nothing in it is fed back into a prompt.
One day of about six names is a description, not a result: the noise on a single day is larger than any edge worth finding.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterable

import numpy as np
import pandas as pd

from .agent import LEAD_DIR

ET = "America/New_York"


def day_returns(src: Any, symbols: Iterable[str], day: str) -> dict[str, dict]:
    """{symbol: {open, close, ret_bp, first_hour_bp}} from the data source's 5-minute bars, regular hours of `day` only. A name with no bars is omitted."""
    d = pd.Timestamp(day).tz_localize(ET)
    start, end = d + pd.Timedelta(hours=9, minutes=30), d + pd.Timedelta(hours=16)
    frames = src.intraday(sorted(set(symbols)), start.tz_convert("UTC"), end.tz_convert("UTC"))
    out = {}
    for s, df in frames.items():
        if df is None or not len(df):
            continue
        df = df[(df["t"] >= start.tz_convert("UTC")) & (df["t"] < end.tz_convert("UTC"))]
        if not len(df):
            continue
        o, c = float(df["o"].iloc[0]), float(df["c"].iloc[-1])
        hr = df[df["t"] < (start + pd.Timedelta(hours=1)).tz_convert("UTC")]
        out[s] = {"open": o, "close": c, "bars": int(len(df)), "ret_bp": round((c / o - 1) * 1e4, 1),
                  "first_hour_bp": round((float(hr["c"].iloc[-1]) / o - 1) * 1e4, 1) if len(hr) else None}
    return out


def _group(names: list[str], ret: dict, facts: dict, signs: dict | None = None) -> dict:
    """`signs` maps a symbol to +1 (bought), -1 (a "down" call, scored as if shorted) or 0 ("unclear": listed, not scored). None = everything is a buy."""
    rows = []
    for s in names:
        r = ret.get(s)
        if not r:
            continue
        sg = 1 if signs is None else signs.get(s, 1)
        cost = 2 * (facts.get(s, {}).get("half_spread_bp") or 0.0)         # the measured half-spread, paid on entry and on exit
        rows.append({"symbol": s, **r, "sign": sg, "signed_bp": round(sg * r["ret_bp"], 1), "cost_bp": round(cost, 1),
                     "net_bp": round(sg * r["ret_bp"] - cost, 1) if sg else None, "vs_spy_bp": None})
    scored = [x for x in rows if x["sign"]]
    gross = [x["signed_bp"] for x in scored]
    net = [x["net_bp"] for x in scored]
    return {"names": rows, "n": len(scored), "n_listed": len(rows), "mean_gross_bp": round(float(np.mean(gross)), 1) if gross else None,
            "mean_net_bp": round(float(np.mean(net)), 1) if net else None}


def score_day(day: str, src: Any, scout_rec: dict, lead_rec: dict, out_dir: Path = LEAD_DIR) -> dict:
    """Lead picks, the Scout's own picks, the Scout's random control, the names the Lead passed over, and SPY, all on the same day and window."""
    rows = {r["symbol"]: r for r in scout_rec["inputs"]}
    lead = [p["symbol"] for p in lead_rec["report"]["picks"]]
    passed = [p["symbol"] for p in lead_rec["report"]["passed_over"]]
    scout = [p["symbol"] for p in scout_rec["picks"]]
    ctl = [p["symbol"] for p in scout_rec["control"]]
    ret = day_returns(src, set(lead) | set(passed) | set(scout) | set(ctl) | {"SPY"}, day)
    dirs = {p["symbol"]: p.get("direction") for p in lead_rec["report"]["picks"]}           # v1 reports have no direction: every pick is scored as a buy
    signs = {s: {"up": 1, "down": -1, "unclear": 0}.get(d, 1) for s, d in dirs.items()}
    res = {"day": day, "lead_stamp": lead_rec.get("stamp"), "prompt_version": lead_rec.get("prompt_version", "lead_v1"), "directions_recorded": bool(dirs) and all(dirs.values()),
           "window": "09:30 open to the 16:00 close (last 5-minute bar), before and after 2 x the measured half-spread",
           "spy_bp": (ret.get("SPY") or {}).get("ret_bp"), "lead": _group(lead, ret, rows, signs), "scout": _group(scout, ret, rows), "control": _group(ctl, ret, rows),
           "passed_over": _group(passed, ret, rows),
           "lead_top3": _group([p["symbol"] for p in sorted(lead_rec["report"]["picks"], key=lambda p: p.get("rank") or 99)[:3]], ret, rows, signs) if all(p.get("rank") for p in lead_rec["report"]["picks"]) and lead_rec["report"]["picks"] else None,
           "note": "Described after the fact; not seen by the agent. One day of a handful of names is noise, not evidence of an edge."}
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    spy = res["spy_bp"]
    for g in res.values():
        if isinstance(g, dict) and "names" in g:
            for x in g["names"]:           # against the market on the same day, in the direction of the call
                x["vs_spy_bp"] = round(x["signed_bp"] - spy * x["sign"], 1) if spy is not None else None
    (out_dir / f"outcomes_{day}_{lead_rec.get('stamp', 'x')}.json").write_text(json.dumps(res, indent=1, sort_keys=True))
    return res


def _se(xs: list[float]):
    return round(float(np.std(xs, ddof=1) / np.sqrt(len(xs))), 1) if len(xs) >= 2 else None


def aggregate(days: list[dict]) -> dict:
    """One variant across many days (each a score_day result). The unit is the DAY: names on one day move together, so a day's mean is one observation.
    Reports the mean of the daily means with its standard error, the same minus the market, and the hit rate of individual names against the market."""
    out: dict = {"n_days": len(days), "days": [d["day"] for d in days]}
    for k in ("lead", "lead_top3", "scout", "control", "passed_over"):
        net, vs, names, hits = [], [], 0, 0
        for d in days:
            g = d.get(k)
            if not g or not g["n"]:
                continue
            sc = [x for x in g["names"] if x["sign"]]
            net.append(float(np.mean([x["net_bp"] for x in sc])))
            v = [x["vs_spy_bp"] for x in sc if x["vs_spy_bp"] is not None]
            if v:
                vs.append(float(np.mean(v)))
                hits += sum(1 for x in v if x > 0)
                names += len(v)
        out[k] = {"days_with_picks": len(net), "names": names, "mean_net_bp": round(float(np.mean(net)), 1) if net else None, "se_net_bp": _se(net),
                  "mean_vs_spy_bp": round(float(np.mean(vs)), 1) if vs else None, "se_vs_spy_bp": _se(vs), "hit_rate_vs_spy": round(hits / names, 3) if names else None}
    for other in ("control", "scout"):
        diff = [d["lead"]["mean_net_bp"] - d[other]["mean_net_bp"] for d in days if d.get("lead") and d["lead"]["n"] and d.get(other) and d[other]["n"]]
        out[f"lead_minus_{other}"] = {"days": len(diff), "mean_bp": round(float(np.mean(diff)), 1) if diff else None, "se_bp": _se(diff)}
    return out
