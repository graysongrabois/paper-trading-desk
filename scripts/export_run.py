"""Export everything a run recorded and learned into run_history/<run_id>/results.json (and one comparable line in run_history/index.jsonl).

    .venv/bin/python scripts/export_run.py <run_id> [--download]     --download also copies the file to ~/Downloads
    .venv/bin/python scripts/export_run.py --all                      rebuild the history for every past sandbox/rehearsal run

The runner does this by itself when a run ends. Read-only on logs.
"""
import argparse
import sys
from pathlib import Path

from aise.paths import LOGS
from aise.runexport import export_run

ap = argparse.ArgumentParser()
ap.add_argument("run_id", nargs="?")
ap.add_argument("--all", action="store_true")
ap.add_argument("--download", action="store_true")
a = ap.parse_args()
runs = sorted(p.name for p in LOGS.iterdir() if (p / "events.jsonl").exists() and p.name.startswith(("sandbox", "rehearsal"))) if a.all else [a.run_id]
if not runs or runs == [None]:
    sys.exit("give a run id or --all")
for r in runs:
    try:
        p = export_run(r, copy_to=Path.home() / "Downloads" if a.download else None)
        print(p, f"{p.stat().st_size / 1e3:.0f} KB")
    except Exception as e:  # noqa: BLE001
        print(f"{r}: skipped ({str(e)[:100]})")
