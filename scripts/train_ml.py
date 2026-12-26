"""EXPERIMENT_02: build the training sample (one pass over the symbols) and fit the 7 walk-forward folds + the live model for gbt and rf.

Usage: python scripts/train_ml.py [--sample-only]
Refuses to run unless EXPERIMENT_02_ML.md is frozen in the registry with an unchanged hash. Reads only dates <= 2024-10-31.
Writes data/derived/exp02/train_sample.parquet and models/exp02/{gbt,rf}/<fold>.joblib + manifest.json.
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
from aise.ml.rules_ml import MODELS_DIR  # noqa: E402
from aise.paths import DECLARATIONS, DERIVED, RAW  # noqa: E402
from aise.registry import Registry  # noqa: E402


def log(m):
    print(time.strftime("%H:%M:%S"), m, flush=True)


def main(sample_only: bool = False):
    reg = Registry()
    frozen = reg.declaration_hash("EXPERIMENT_02_ML.md")
    if not frozen or frozen != sha256_file(DECLARATIONS / "EXPERIMENT_02_ML.md"):
        raise SystemExit("EXPERIMENT_02_ML.md is not frozen (or changed since); blocked")
    cal = TradingCalendar()
    ld = ResearchLoader(cal)
    lists = load_monthly_lists()
    union = sorted({s for v in lists.values() for s in v})
    have = set(ld.symbols("5min"))
    syms = [s for s in union if s in have]
    sched = CostSchedule.load(RAW / "quotes" / "schedule_measured.json")
    sp = DERIVED / "exp02" / "train_sample.parquet"
    if not sp.exists():
        log(f"building sample from {len(syms)} symbols")
        train.build_sample(syms, ld, lists, sp, sched, log=log)
    sample = pd.read_parquet(sp)
    log(f"sample: {len(sample):,} rows, {sample['date'].min().date()} .. {sample['date'].max().date()}, base rate {sample['y'].mean():.3f}")
    assert sample["date"].max() < pd.Timestamp("2024-11-01")
    if sample_only:
        return
    train.fit_all(sample, MODELS_DIR, sample_path=sp, log=log)
    log(f"models written to {MODELS_DIR}")


if __name__ == "__main__":
    main("--sample-only" in sys.argv)
