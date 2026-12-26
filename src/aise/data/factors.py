"""Kenneth French daily factors (R6.12): market excess return and the risk-free rate, as a hashed snapshot.

Source file: F-F_Research_Data_Factors_daily.csv (percent units, YYYYMMDD rows, footer lines).
Downloaded 2026-11-03 from the Data Library (built from the 202609 CRSP database per its header).
"""
from __future__ import annotations

from pathlib import Path
from typing import Optional

import pandas as pd

from ..registry import Registry
from .store import finalize_snapshot, snapshot_dir

FACTORS = snapshot_dir("factors")
CSV = FACTORS / "F-F_Research_Data_Factors_daily.csv"


def load_factors(path: Path = CSV) -> pd.DataFrame:
    """Daily frame indexed by date with columns mkt_rf, smb, hml, rf as DECIMAL returns."""
    rows = []
    with open(path, encoding="latin-1") as f:
        for line in f:
            parts = line.strip().split(",")
            if len(parts) == 5 and parts[0].strip().isdigit() and len(parts[0].strip()) == 8:
                rows.append(parts)
    df = pd.DataFrame(rows, columns=["date", "mkt_rf", "smb", "hml", "rf"])
    df["date"] = pd.to_datetime(df["date"].str.strip(), format="%Y%m%d")
    for c in ("mkt_rf", "smb", "hml", "rf"):
        df[c] = df[c].astype(float) / 100.0
    return df.set_index("date").sort_index()


def hash_factors(registry: Optional[Registry] = None) -> str:
    return finalize_snapshot(FACTORS, name="factors_ff3_daily", vendor="Kenneth R. French Data Library (CRSP 202609 build)",
                             params={"file": CSV.name}, filters={}, rows=len(load_factors()), registry=registry)
