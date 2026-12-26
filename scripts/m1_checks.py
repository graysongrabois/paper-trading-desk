"""M1 remaining checks: (a) recorder snapshot for today (R16.11); (b) 1-minute bars aggregated to
5 minutes vs the vendor's 5-minute bars on 10 stocks x 1 month, with a declared tolerance."""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

from aise.alpaca import Alpaca  # noqa: E402
from aise.data.recorder import record_day  # noqa: E402
from aise.data.universe import load_monthly_lists  # noqa: E402
from aise.paths import DECLARATIONS  # noqa: E402
from aise.registry import Registry  # noqa: E402

TOL_CLOSE_BP = 1.0      # close of the rebuilt bar vs vendor bar
TOL_VOLUME_FRAC = 0.01  # volume


def log(m):
    print(time.strftime("%H:%M:%S"), m, flush=True)


def recorder(a, reg):
    lists = load_monthly_lists()
    syms = lists[sorted(k for k, v in lists.items() if v)[-1]][:30]
    d = record_day(a, syms, reg)
    log(f"recorder snapshot written: {d} ({len(list(d.iterdir()))} files)")


def aggregation_check(a, reg):
    syms = ["AAPL", "MSFT", "JPM", "XOM", "PG", "KO", "HD", "UNH", "CVX", "PEP"]
    start, end = "2024-01-02", "2024-01-31"
    rows = []
    for s in syms:
        m1 = a.bars([s], "1Min", f"{start}T00:00:00Z", f"{end}T23:59:59Z").get(s, [])
        m5 = a.bars([s], "5Min", f"{start}T00:00:00Z", f"{end}T23:59:59Z").get(s, [])
        d1 = pd.DataFrame(m1)
        d5 = pd.DataFrame(m5)
        d1["t"] = pd.to_datetime(d1["t"], utc=True)
        d5["t"] = pd.to_datetime(d5["t"], utc=True)
        d1["bucket"] = d1["t"].dt.floor("5min")
        agg = d1.groupby("bucket").agg(o=("o", "first"), h=("h", "max"), l=("l", "min"), c=("c", "last"), v=("v", "sum")).reset_index().rename(columns={"bucket": "t"})
        m = agg.merge(d5[["t", "o", "h", "l", "c", "v"]], on="t", suffixes=("_agg", "_vendor"))
        close_bp = ((m["c_agg"] / m["c_vendor"] - 1) * 1e4).abs()
        vol_frac = ((m["v_agg"] / m["v_vendor"] - 1)).abs()
        rows.append({"symbol": s, "bars_1min": len(d1), "bars_5min_vendor": len(d5), "bars_rebuilt": len(agg), "bars_matched": len(m),
                     "close_bp_max": float(close_bp.max()), "close_bp_p99": float(close_bp.quantile(0.99)),
                     "open_bp_max": float(((m["o_agg"] / m["o_vendor"] - 1) * 1e4).abs().max()),
                     "vol_frac_max": float(vol_frac.max()), "within_tol": bool(close_bp.max() <= TOL_CLOSE_BP and vol_frac.max() <= TOL_VOLUME_FRAC)})
        log(f"  {s}: matched {len(m)}/{len(d5)} bars, close max {close_bp.max():.3f} bp, vol max {vol_frac.max():.4f}")
    df = pd.DataFrame(rows)
    out = {"window": [start, end], "tolerance": {"close_bp": TOL_CLOSE_BP, "volume_frac": TOL_VOLUME_FRAC}, "all_within_tolerance": bool(df.within_tol.all()),
           "rows": df.to_dict(orient="records")}
    (DECLARATIONS / "M1_AGGREGATION_CHECK.json").write_text(json.dumps(out, indent=1))
    log(f"aggregation check: all within tolerance = {out['all_within_tolerance']}")


if __name__ == "__main__":
    a = Alpaca()
    reg = Registry()
    what = sys.argv[1] if len(sys.argv) > 1 else "all"
    if what in ("recorder", "all"):
        recorder(a, reg)
    if what in ("agg", "all"):
        aggregation_check(a, reg)
