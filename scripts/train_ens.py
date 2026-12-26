"""EXPERIMENT_03: build the two-hour-label training sample and fit the 7 walk-forward folds + the live model for gbt and rf.

Usage: python scripts/train_ens.py
Refuses to run unless EXPERIMENT_03_ENS.md is frozen in the registry with an unchanged hash. Reads only dates <= 2024-10-31.
Writes data/derived/exp03/train_sample_h24.parquet and models/exp03_h24/{gbt,rf}/<fold>.joblib + manifest.json.
The one-hour rules reuse models/exp02 unchanged, so nothing is fitted for them here.
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import pandas as pd  # noqa: E402

from aise.costs.schedule import CostSchedule  # noqa: E402
from aise.data.calendar import TradingCalendar  # noqa: E402
from aise.data.loader import ResearchLoader  # noqa: E402
from aise.data.universe import load_monthly_lists  # noqa: E402
from aise.hashing import sha256_file  # noqa: E402
from aise.ml import train  # noqa: E402
from aise.ml.rules_ens import DEFAULT_DIRS  # noqa: E402
from aise.paths import DECLARATIONS, DERIVED, RAW  # noqa: E402
from aise.registry import Registry  # noqa: E402

HORIZON = 24


def log(m):
    print(time.strftime("%H:%M:%S"), m, flush=True)


def main():
    reg = Registry()
    frozen = reg.declaration_hash("EXPERIMENT_03_ENS.md")
    if not frozen or frozen != sha256_file(DECLARATIONS / "EXPERIMENT_03_ENS.md"):
        raise SystemExit("EXPERIMENT_03_ENS.md is not frozen (or changed since); blocked")
    cal = TradingCalendar()
    ld = ResearchLoader(cal)
    lists = load_monthly_lists()
    union = sorted({s for v in lists.values() for s in v})
    have = set(ld.symbols("5min"))
    syms = [s for s in union if s in have]
    sched = CostSchedule.load(RAW / "quotes" / "schedule_measured.json")
    sp = DERIVED / "exp03" / "train_sample_h24.parquet"
    if not sp.exists():
        log(f"building two-hour-label sample from {len(syms)} symbols")
        train.build_sample(syms, ld, lists, sp, sched, log=log, horizon=HORIZON)
    sample = pd.read_parquet(sp)
    log(f"sample: {len(sample):,} rows, {sample['date'].min().date()} .. {sample['date'].max().date()}, base rate {sample['y'].mean():.3f}")
    assert sample["date"].max() < pd.Timestamp("2024-11-01")
    out = DEFAULT_DIRS[HORIZON]
    train.fit_all(sample, out, sample_path=sp, log=log)
    log(f"models written to {out}")


if __name__ == "__main__":
    main()
