"""Cost schedule: half-spread in bp per side by price bucket × time-of-day bucket (R3.2, R3.3).

Buckets are declared here; the numbers come from the measured table (M2) or, for
tests, from a flat or zero schedule. The engine looks up a per-bar cost array via
`per_bar_bp(prices, times)` and multiplies by the sweep's cost multiplier.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd

PRICE_EDGES = [20.0, 50.0, 100.0, 200.0, 500.0, np.inf]       # [20,50) [50,100) [100,200) [200,500) [500,inf)
PRICE_LABELS = ["20-50", "50-100", "100-200", "200-500", "500+"]
# 13 half-hour buckets from 09:30; bucket index = minutes since 09:30 // 30
TOD_LABELS = ["09:30", "10:00", "10:30", "11:00", "11:30", "12:00", "12:30", "13:00", "13:30", "14:00", "14:30", "15:00", "15:30"]
DAILY_TOD = 0  # daily fills at the open use the 09:30 bucket (the open auction; conservative)


def price_bucket(prices: np.ndarray) -> np.ndarray:
    """Index into PRICE_LABELS; prices below $20 fall into bucket 0 (and are flagged elsewhere)."""
    return np.clip(np.searchsorted(PRICE_EDGES, prices, side="right") - 1, 0, len(PRICE_LABELS) - 1)


def tod_bucket(times_utc: pd.Series | pd.DatetimeIndex) -> np.ndarray:
    et = pd.DatetimeIndex(times_utc).tz_convert("America/New_York")
    mins = et.hour * 60 + et.minute - (9 * 60 + 30)
    return np.clip(mins // 30, 0, len(TOD_LABELS) - 1).astype(int)


@dataclass
class CostSchedule:
    half_spread_bp: np.ndarray      # shape (n_price, n_tod)
    name: str = "unnamed"
    provenance: str = ""

    @classmethod
    def flat(cls, bp: float, name: str = "flat") -> "CostSchedule":
        return cls(np.full((len(PRICE_LABELS), len(TOD_LABELS)), float(bp)), name=name, provenance="flat baseline sensitivity case (R3.2)")

    @classmethod
    def zero(cls) -> "CostSchedule":
        return cls.flat(0.0, name="zero")

    @classmethod
    def load(cls, path: Path) -> "CostSchedule":
        js = json.loads(Path(path).read_text())
        arr = np.array(js["half_spread_bp"], dtype=float)
        return cls(arr, name=js.get("name", str(path)), provenance=js.get("provenance", ""))

    def save(self, path: Path) -> None:
        Path(path).write_text(json.dumps({"name": self.name, "provenance": self.provenance,
                                          "price_labels": PRICE_LABELS, "tod_labels": TOD_LABELS,
                                          "half_spread_bp": self.half_spread_bp.tolist()}, indent=1))

    def per_bar_bp(self, prices: np.ndarray, times_utc, track: str) -> np.ndarray:
        pb = price_bucket(np.asarray(prices, dtype=float))
        if track == "daily":
            tb = np.full(len(pb), DAILY_TOD)
        else:
            tb = tod_bucket(times_utc)
        return self.half_spread_bp[pb, tb]

    def table(self) -> pd.DataFrame:
        return pd.DataFrame(self.half_spread_bp, index=PRICE_LABELS, columns=TOD_LABELS)
