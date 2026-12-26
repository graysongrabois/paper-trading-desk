"""Rebuild run_history/REGIME_REPORT.md (sandbox trades by market mood + every stored backtest split by mood).
Usage: python scripts/regime_report.py [--backfill]   (--backfill re-reads every run in run_history/ into the mood ledger first)
"""
import json
import sys
from pathlib import Path

from aise import regime_report as RR
from aise.paths import LOGS

if "--backfill" in sys.argv:
    from aise import runexport

    for d in sorted(RR.HISTORY.iterdir()):
        if (d / "results.json").exists():
            try:
                n = RR.update_ledger(json.loads((d / "results.json").read_text()))
                print(f"{d.name}: {n} tagged trades")
            except Exception as e:  # noqa: BLE001
                print(f"{d.name}: skipped ({str(e)[:80]})")
p = RR.write_report()
print("wrote", p)
