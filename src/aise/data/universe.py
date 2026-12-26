"""Point-in-time candidate pool and the monthly top-150 screen (R2.11, EXPERIMENT_01 Universe).

Pool source: the free community S&P 500 membership history (unaudited [U]);
rows are (date, full ticker list) at each change. The list in force at a rank
date is the latest row on or before it: nothing after the rank date is used.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd

from ..hashing import sha256_file, sha256_json
from ..registry import Registry
from .store import finalize_snapshot, snapshot_dir, write_parquet

LISTS = snapshot_dir("lists")
PRICE_FLOOR = 20.0
TOP_N = 150
LOOKBACK_DAYS = 60


def normalize_ticker(t: str) -> str:
    return t.strip().upper().replace("-", ".")  # BRK-B -> BRK.B (Alpaca style)


def load_membership(path: Path = LISTS / "sp500_history_updated.csv") -> pd.DataFrame:
    df = pd.read_csv(path)
    df["date"] = pd.to_datetime(df["date"])
    df["tickers"] = df["tickers"].apply(lambda s: sorted({normalize_ticker(t) for t in str(s).split(",") if t.strip()}))
    return df.sort_values("date").reset_index(drop=True)


def members_as_of(membership: pd.DataFrame, date) -> list[str]:
    d = pd.Timestamp(date)
    rows = membership[membership["date"] <= d]
    if rows.empty:
        raise ValueError(f"no membership row on or before {d.date()}")
    return list(rows.iloc[-1]["tickers"])


def pool_union(membership: pd.DataFrame, start, end) -> list[str]:
    """All tickers that are members at any point in [start, end] (plus the row in force at start)."""
    s, e = pd.Timestamp(start), pd.Timestamp(end)
    out: set[str] = set(members_as_of(membership, s))
    for _, r in membership[(membership["date"] > s) & (membership["date"] <= e)].iterrows():
        out |= set(r["tickers"])
    return sorted(out)


def snapshot_lists(alpaca, registry: Optional[Registry] = None) -> str:
    """Hash the downloaded membership files and store Alpaca's active + inactive asset lists."""
    active = pd.DataFrame(alpaca.assets(status="active"))
    inactive = pd.DataFrame(alpaca.assets(status="inactive"))
    keep = [c for c in ("id", "class", "exchange", "symbol", "name", "status", "tradable", "fractionable", "shortable", "easy_to_borrow") if c in active.columns]
    write_parquet(active[keep], LISTS / "alpaca_assets_active.parquet")
    write_parquet(inactive[[c for c in keep if c in inactive.columns]], LISTS / "alpaca_assets_inactive.parquet")
    return hash_lists(registry)


def hash_lists(registry: Optional[Registry] = None) -> str:
    rows = sum(len(pd.read_parquet(LISTS / f, columns=["symbol"])) for f in ("alpaca_assets_active.parquet", "alpaca_assets_inactive.parquet"))
    return finalize_snapshot(
        LISTS, name="lists", vendor="github:fja05680/sp500 (community, unaudited) + alpaca:/v2/assets",
        params={"membership_file": "sp500_history_updated.csv", "github_commit": "a2430f2af0c7 (2026-09-07)"},
        filters={}, rows=rows, registry=registry,
        note="S&P 500 membership history is a community file; treat as [U]. Alpaca inactive list lacks some delisted names (DATA_SOURCES §2d).",
    )


def monthly_screen(membership: pd.DataFrame, daily: pd.DataFrame, rank_dates: pd.DatetimeIndex,
                   excluded: Optional[set[str]] = None, price_floor: float = PRICE_FLOOR, top_n: int = TOP_N,
                   lookback: int = LOOKBACK_DAYS) -> dict[str, list[str]]:
    """For each rank date: members as of that date, prior close >= floor, top_n by trailing
    median dollar volume over `lookback` trading days ending the day BEFORE the rank date.

    `daily` has columns symbol, date, close (raw, as traded), volume. Only rows with
    date < rank_date are used (point-in-time).
    """
    excluded = excluded or set()
    daily = daily.sort_values(["symbol", "date"])
    daily["dv"] = daily["close"] * daily["volume"]
    out: dict[str, list[str]] = {}
    g = {s: d for s, d in daily.groupby("symbol")}
    for rd in rank_dates:
        cands = [t for t in members_as_of(membership, rd) if t not in excluded]
        scores = []
        for t in cands:
            d = g.get(t)
            if d is None:
                continue
            past = d[d["date"] < rd]
            if len(past) < lookback:
                continue
            w = past.iloc[-lookback:]
            if w["close"].iloc[-1] < price_floor:
                continue
            scores.append((t, float(np.median(w["dv"].values))))
        scores.sort(key=lambda x: (-x[1], x[0]))
        out[str(rd.date())] = [t for t, _ in scores[:top_n]]
    return out


def write_monthly_lists(lists: dict[str, list[str]], membership_hash: str, excluded: list[str], registry: Optional[Registry],
                        extra: Optional[dict[str, Any]] = None) -> str:
    d = LISTS / "monthly"
    d.mkdir(parents=True, exist_ok=True)
    for rd, syms in lists.items():
        (d / f"{rd}.json").write_text(json.dumps(syms))
    union = sorted({s for v in lists.values() for s in v})
    (d / "fivemin_union.json").write_text(json.dumps(union))
    for k, v in (extra or {}).items():
        (d / f"{k}.json").write_text(json.dumps(v, indent=1))
    meta = {"membership_sha256": membership_hash, "price_floor": PRICE_FLOOR, "top_n": TOP_N, "lookback_days": LOOKBACK_DAYS,
            "excluded_tickers": sorted(excluded), "rank_dates": sorted(lists), "extra_files": sorted(extra or {})}
    (d / "meta.json").write_text(json.dumps(meta, indent=1))
    return finalize_snapshot(d, name="monthly_lists", vendor="derived", params=meta, filters={"price_floor": PRICE_FLOOR},
                             rows=sum(len(v) for v in lists.values()), registry=registry)


def load_monthly_lists() -> dict[str, list[str]]:
    d = LISTS / "monthly"
    return {p.stem: json.loads(p.read_text()) for p in sorted(d.glob("20*.json"))}
