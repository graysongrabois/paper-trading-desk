"""M2 cost check: sample one-minute NBBO windows and measure the quoted half-spread (R3.2, R3.9, R3.10).

Sampling plan (declared, logged with the output):
- days: a seeded random sample of discovery-window trading days (2016-04-01 → 2024-10-31);
- per day: the monthly top-150 list in force; symbols drawn stratified by price bucket
  (prior raw close), `per_bucket` names per bucket where available;
- per symbol-day: one random minute inside each of the 13 half-hour buckets (or a subset);
- quotes: Alpaca SIP historical quotes for that minute (first page, ≤ 10,000 updates).
Filters (logged per window): bid>0, ask>0, ask>bid (drops locked/crossed), sizes>0,
spread ≤ 5% of mid (price-sanity), no exchange/condition filter (declared: NBBO as delivered).
Statistic per window: time-weighted mean quoted half-spread in bp of mid, plus the
median and the count. Spread provenance tier 1 (contemporaneous quotes).
"""
from __future__ import annotations

import json
import time
from datetime import timedelta
from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd

from ..data import bars as B
from ..data.calendar import TradingCalendar
from ..data.universe import load_monthly_lists
from ..paths import RAW
from .schedule import PRICE_LABELS, TOD_LABELS, CostSchedule, price_bucket

OUT = RAW / "quotes"
FILTERS = {"bid_gt_0": True, "ask_gt_0": True, "ask_gt_bid": True, "sizes_gt_0": True, "max_spread_frac_of_mid": 0.05,
           "exchange_or_condition_filter": "none (NBBO as delivered by the SIP)"}


def plan_windows(cal: TradingCalendar, n_days: int, per_bucket: int, tod_buckets: list[int], seed: int = 20261103,
                 start: str = B.DISCOVERY_START, end: str = B.DISCOVERY_END) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    lists = load_monthly_lists()
    rank_dates = sorted(k for k, v in lists.items() if v)
    days = cal.trading_days_between(max(start, rank_dates[0]), end)
    sample_days = sorted(rng.choice(days, size=min(n_days, len(days)), replace=False))
    closes = {}
    rows = []
    for d in sample_days:
        d = pd.Timestamp(d)
        rd = max(k for k in rank_dates if pd.Timestamp(k) <= d)
        syms = lists[rd]
        # prior close by symbol (raw)
        px = {}
        for s in syms:
            if s not in closes:
                df = B.load_bars(s, "daily")
                closes[s] = df.set_index(df["t"].dt.tz_convert("America/New_York").dt.normalize().dt.tz_localize(None))["c"] if len(df) else pd.Series(dtype=float)
            ser = closes[s]
            prior = ser[ser.index < d]
            if len(prior):
                px[s] = float(prior.iloc[-1])
        if not px:
            continue
        pb = price_bucket(np.array(list(px.values())))
        by_bucket: dict[int, list[str]] = {}
        for s, b in zip(px, pb):
            by_bucket.setdefault(int(b), []).append(s)
        for b, names in by_bucket.items():
            chosen = rng.choice(names, size=min(per_bucket, len(names)), replace=False)
            for s in chosen:
                o, c = cal.session(d)
                for tb in tod_buckets:
                    start_min = int(rng.integers(0, 30))
                    t0 = o + timedelta(minutes=30 * tb + start_min)
                    if t0 + timedelta(minutes=1) > c:
                        continue
                    rows.append({"date": str(d.date()), "symbol": s, "prior_close": px[s], "price_bucket": int(b),
                                 "tod_bucket": tb, "t0": t0, "t1": t0 + timedelta(minutes=1)})
    return pd.DataFrame(rows)


def window_stats(quotes: list[dict], t0: pd.Timestamp, t1: pd.Timestamp) -> dict:
    n_raw = len(quotes)
    if n_raw == 0:
        return {"n_raw": 0, "n_ok": 0, "hs_bp_tw": np.nan, "hs_bp_median": np.nan}
    q = pd.DataFrame(quotes)
    q["t"] = pd.to_datetime(q["t"], utc=True, format="ISO8601")
    bp_, ap_, bs_, as_ = q["bp"].astype(float), q["ap"].astype(float), q["bs"].astype(float), q["as"].astype(float)
    mid = (bp_ + ap_) / 2
    ok = (bp_ > 0) & (ap_ > 0) & (ap_ > bp_) & (bs_ > 0) & (as_ > 0) & ((ap_ - bp_) <= FILTERS["max_spread_frac_of_mid"] * mid)
    q = q[ok].sort_values("t")
    if q.empty:
        return {"n_raw": n_raw, "n_ok": 0, "hs_bp_tw": np.nan, "hs_bp_median": np.nan}
    hs_bp = ((q["ap"].astype(float) - q["bp"].astype(float)) / 2 / ((q["ap"].astype(float) + q["bp"].astype(float)) / 2) * 1e4).values
    # time-weighted: each quote lives until the next one (or t1)
    ts = q["t"].values.astype("datetime64[ns]").astype("int64") / 1e9
    end = t1.timestamp()
    dur = np.diff(np.append(ts, end))
    dur = np.clip(dur, 0, None)
    tw = float(np.sum(hs_bp * dur) / np.sum(dur)) if np.sum(dur) > 0 else float(np.mean(hs_bp))
    return {"n_raw": n_raw, "n_ok": int(len(q)), "hs_bp_tw": tw, "hs_bp_median": float(np.median(hs_bp))}


def run_sampling(alpaca, plan: pd.DataFrame, out_path: Path, log=print, resume: bool = True) -> pd.DataFrame:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    done = pd.read_parquet(out_path) if (resume and out_path.exists()) else pd.DataFrame()
    done_keys = set(zip(done["symbol"], done["t0"].astype(str))) if len(done) else set()
    results = []
    t_start = time.time()  # wallclock-ok: download progress only, not decision code
    todo = plan[~plan.apply(lambda r: (r["symbol"], str(r["t0"])) in done_keys, axis=1)] if done_keys else plan
    for i, r in enumerate(todo.itertuples(index=False), 1):
        t0, t1 = pd.Timestamp(r.t0), pd.Timestamp(r.t1)
        try:
            qs = alpaca.quotes(r.symbol, t0.isoformat().replace("+00:00", "Z"), t1.isoformat().replace("+00:00", "Z"), max_pages=1)
            st = window_stats(qs, t0, t1)
        except Exception as e:  # noqa: BLE001
            st = {"n_raw": -1, "n_ok": 0, "hs_bp_tw": np.nan, "hs_bp_median": np.nan, "error": str(e)[:120]}
        results.append({**r._asdict(), **st})
        if i % 100 == 0 or i == len(todo):
            part = pd.concat([done, pd.DataFrame(results)], ignore_index=True)
            part.to_parquet(out_path, compression="zstd", index=False)
            log(f"  quotes: {i}/{len(todo)} windows, {time.time() - t_start:.0f}s, requests={alpaca.requests_made}")  # wallclock-ok
    final = pd.concat([done, pd.DataFrame(results)], ignore_index=True) if results else done
    final.to_parquet(out_path, compression="zstd", index=False)
    return final


def build_schedule(windows: pd.DataFrame, n_boot: int = 2000, seed: int = 0) -> tuple[CostSchedule, pd.DataFrame]:
    """Half-spread table (median of time-weighted window values) with bootstrap 95% intervals."""
    rng = np.random.default_rng(seed)
    w = windows[(windows["n_ok"] > 0) & windows["hs_bp_tw"].notna()]
    tab = np.full((len(PRICE_LABELS), len(TOD_LABELS)), np.nan)
    rows = []
    for pb in range(len(PRICE_LABELS)):
        for tb in range(len(TOD_LABELS)):
            x = w[(w["price_bucket"] == pb) & (w["tod_bucket"] == tb)]["hs_bp_tw"].values
            if len(x) == 0:
                rows.append({"price_bucket": PRICE_LABELS[pb], "tod": TOD_LABELS[tb], "n": 0})
                continue
            med = float(np.median(x))
            boots = [np.median(rng.choice(x, size=len(x), replace=True)) for _ in range(n_boot)] if len(x) >= 5 else [med]
            lo, hi = float(np.percentile(boots, 2.5)), float(np.percentile(boots, 97.5))
            tab[pb, tb] = med
            rows.append({"price_bucket": PRICE_LABELS[pb], "tod": TOD_LABELS[tb], "n": int(len(x)), "half_spread_bp": med,
                         "ci_lo": lo, "ci_hi": hi, "mean": float(np.mean(x)), "p90": float(np.percentile(x, 90))})
    # fill empty cells from the row (price-bucket) median, flagged
    for pb in range(len(PRICE_LABELS)):
        row = tab[pb]
        if np.all(np.isnan(row)):
            row[:] = np.nanmax(tab) if not np.all(np.isnan(tab)) else 0.0
        else:
            row[np.isnan(row)] = np.nanmedian(row)
        tab[pb] = row
    sched = CostSchedule(tab, name="measured_m2", provenance="Alpaca SIP historical NBBO, one-minute windows, time-weighted quoted half-spread, median per cell; tier-1 quotes (R3.9)")
    return sched, pd.DataFrame(rows)
