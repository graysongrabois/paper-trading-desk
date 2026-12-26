"""M2 cost check. Usage: python scripts/cost_check_m2.py pilot|full|build

pilot : ~30 windows to validate the plumbing
full  : the declared sampling plan (~10,000 windows; ~1 h at 200 requests/min when nothing else runs)
build : build the half-spread table + break-even edge from the sampled windows, write the schedule and report
"""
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
from aise.costs import sample_quotes as Q  # noqa: E402
from aise.costs.schedule import PRICE_LABELS, TOD_LABELS  # noqa: E402
from aise.data.calendar import TradingCalendar  # noqa: E402
from aise.data.store import finalize_snapshot  # noqa: E402
from aise.registry import Registry  # noqa: E402

OUT = Q.OUT
PLAN = {"pilot": dict(n_days=2, per_bucket=1, tod_buckets=[0, 6, 12]),
        "full": dict(n_days=60, per_bucket=3, tod_buckets=list(range(13)))}   # 60 days x ~5 buckets x 3 names x 13 = ~10k windows


def log(msg):
    print(time.strftime("%H:%M:%S"), msg, flush=True)


def main(what: str):
    cal = TradingCalendar()
    if what in PLAN:
        p = PLAN[what]
        plan = Q.plan_windows(cal, **p)
        log(f"{what}: {len(plan)} windows planned; filters {Q.FILTERS}")
        (OUT).mkdir(parents=True, exist_ok=True)
        (OUT / f"plan_{what}.json").write_text(json.dumps({"plan": p, "n_windows": int(len(plan)), "filters": Q.FILTERS, "seed": 20261103}, indent=1))
        res = Q.run_sampling(Alpaca(), plan, OUT / f"windows_{what}.parquet", log=log)
        ok = res[res["n_ok"] > 0]
        log(f"done: {len(res)} windows, {len(ok)} with usable quotes; median half-spread {ok['hs_bp_tw'].median():.2f} bp")
    elif what == "build":
        reg = Registry()
        w = pd.read_parquet(OUT / "windows_full.parquet") if (OUT / "windows_full.parquet").exists() else pd.read_parquet(OUT / "windows_pilot.parquet")
        sched, cells = Q.build_schedule(w)
        sched.save(OUT / "schedule_measured.json")
        cells.to_csv(OUT / "cells.csv", index=False)
        tab = sched.table().round(2)
        # break-even gross edge per round trip = 2 x half-spread (entry + exit), at 1x cost
        be = (2 * sched.table()).round(2)
        report = ["# M2 cost check: quoted half-spread (bp of mid, per side), median of time-weighted one-minute windows",
                  f"windows sampled: {len(w)}, usable: {int((w['n_ok'] > 0).sum())}, plan: {json.loads((OUT / ('plan_full.json' if (OUT / 'plan_full.json').exists() else 'plan_pilot.json')).read_text())['plan']}",
                  "", "## Half-spread by price bucket (rows) x time of day (columns)", tab.to_markdown(),
                  "", "## Break-even GROSS edge per round trip at 1x cost (bp) = 2 x half-spread", be.to_markdown(),
                  "", "## Cells with bootstrap 95% intervals", cells.round(2).to_markdown(index=False),
                  "", "Provenance: tier 1 contemporaneous NBBO (R3.9); filters logged in plan json (R3.10). Fees assumed zero (sensitivity: add 0.1-0.3 bp/side [U])."]
        (OUT / "M2_REPORT.md").write_text("\n".join(report))
        finalize_snapshot(OUT, name="quotes_cost_check", vendor="alpaca:/v2/stocks/{sym}/quotes sip", params={"plan": "see plan_*.json"},
                          filters=Q.FILTERS, rows=int(len(w)), registry=reg)
        print("\n".join(report[:8]))
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "pilot")
