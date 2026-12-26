"""Run the Scout once and print the watchlist with one sentence per name (MASTER_PLAN §3, 08:30 step). Shadow role: it writes files.

Usage:  .venv/bin/python scripts/run_scout.py [--asof now|2026-11-06T09:25] [--universe A,B,C | path.json] [--picks 6] [--source alpaca|research]
                                             [--set-console]

--asof        as-of time (ET if no zone is given); "now" = the current time. The Scout sees only bars that had finished by then.
--source      alpaca (default; the data host, bars only) or research (the stored discovery-window bars; no SPY or sector funds there).
--set-console copy the picks into the console's watchlist (an operator command, logged as who="scout"; refused for names that fail the
              live eligibility check, as the console's own CLI does). Off by default: the owner decides what the runner watches.
Writes logs/scout/scout.jsonl (everything it saw) and logs/scout/watchlist_<day>.json (the picks). Nothing here trades.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import pandas as pd  # noqa: E402

from aise.costs.schedule import CostSchedule  # noqa: E402
from aise.paths import RAW  # noqa: E402
from aise.scout.scout import ET, SCOUT_DIR, Scout, default_universe  # noqa: E402

PY_ASOF_HELP = "ET unless a zone is given"


def parse_universe(arg: str | None) -> list[str]:
    if not arg:
        return default_universe()
    p = Path(arg)
    if p.exists():
        js = json.loads(p.read_text())
        syms = js.get("symbols") if isinstance(js, dict) else js
        return sorted({str(s).upper() for s in syms})
    return sorted({s.strip().upper() for s in arg.split(",") if s.strip()})


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--asof", default="now")
    ap.add_argument("--universe", default=None)
    ap.add_argument("--picks", type=int, default=6)
    ap.add_argument("--source", choices=("alpaca", "research"), default="alpaca")
    ap.add_argument("--set-console", action="store_true")
    ap.add_argument("--out", default=str(SCOUT_DIR))
    a = ap.parse_args(argv)
    if a.asof == "now":
        asof = pd.Timestamp.now(tz="UTC")
    else:
        asof = pd.Timestamp(a.asof)
        asof = asof.tz_localize(ET) if asof.tzinfo is None else asof
    sched_p = RAW / "quotes" / "schedule_measured.json"
    schedule = CostSchedule.load(sched_p) if sched_p.exists() else CostSchedule.flat(3.0)
    if a.source == "alpaca":
        from aise.alpaca import Alpaca
        from aise.desk.watch import DataOnly
        from aise.scout.sources import AlpacaSource

        src = AlpacaSource(DataOnly(Alpaca(), 60))
    else:
        from aise.scout.sources import ResearchSource

        src = ResearchSource()
    universe = parse_universe(a.universe)
    res = Scout(src, schedule, n_picks=a.picks).run(asof, universe)
    wl = res.write(Path(a.out))
    print(f"Scout for {res.day}, as of {res.meta['asof_et']} ET ({res.meta['n_eligible']} of {res.meta['n_universe']} names eligible, source {res.meta['source']}):")
    for p in res.picks:
        print("  ", p["sentence"])
    if res.control:
        print("control sample (for the scoreboard, not a watchlist):", ", ".join(res.control_symbols()))
    for n in res.notes:
        print("note:", n)
    print(f"wrote {Path(a.out) / ('watchlist_' + res.day + '.json')}")
    if a.set_console and res.picks:
        from aise.live.console import Console
        from aise.live.watch import check_watchlist

        checks = check_watchlist(res.symbols())
        out = Console(who="scout").command("WATCHLIST_SET", {"symbols": res.symbols(), "checks": checks, "override": {}, "scout_stamp": res.meta["stamp"]})
        print("console:", out["result"])
        if out["result"] != "ok":
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
