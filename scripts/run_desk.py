"""The desk process: follows the newest sandbox / rehearsal run's log READ-ONLY and runs the analyst on a fixed schedule (shadow mode).

Usage:  .venv/bin/python scripts/run_desk.py [--run RUN_ID] [--max-sessions 40] [--max-usd 5] [--once] [--mask|--no-mask] [--max-behind-min N]
                                              [--idle-exit-s S] [--from-start]

It changes no decision and sends no order: it has no access to the runner, the console or the broker (only a bars-only data client).
Each session costs real money (about $0.07 with the default model); --max-usd and --max-sessions are daily caps and are enforced.
By default it handles only what the runner writes from now on; --from-start also handles what is already in the log (use for a finished rehearsal).
Then run  .venv/bin/python scripts/desk_scoreboard.py  once the trading day is over.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from aise.alpaca import Alpaca  # noqa: E402
from aise.desk.analyst import MODEL, load_client  # noqa: E402
from aise.desk.desklog import DeskLog  # noqa: E402
from aise.desk.watch import CachedHistory, DataOnly, DeskConfig, DeskWatch, pick_newest_run  # noqa: E402
from aise.paths import LOGS  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--run", default=None, help="run id (default: the newest sandbox_ / rehearsal_ run)")
    ap.add_argument("--max-sessions", type=int, default=40)
    ap.add_argument("--max-usd", type=float, default=5.0)
    ap.add_argument("--once", action="store_true", help="handle what is in the log now, then exit")
    ap.add_argument("--from-start", action="store_true", help="also handle decisions already in the log")
    ap.add_argument("--mask", dest="mask", action="store_true", default=None, help="hide stock names and dates from the analyst (default for rehearsals)")
    ap.add_argument("--no-mask", dest="mask", action="store_false")
    ap.add_argument("--max-behind-min", type=float, default=None, help="skip triggers older than this many minutes of bar time (default 20 for live runs, off for rehearsals)")
    ap.add_argument("--idle-exit-s", type=float, default=None, help="exit after this many seconds without a new decision")
    ap.add_argument("--poll-s", type=float, default=5.0)
    a = ap.parse_args(argv)
    run = a.run or pick_newest_run(LOGS)
    if not run or not (LOGS / run / "events.jsonl").exists():
        print("no sandbox or rehearsal run found in logs/")
        return 2
    rehearsal = run.startswith("rehearsal")
    cfg = DeskConfig(max_sessions=a.max_sessions, max_usd=a.max_usd, mask=bool(a.mask) if a.mask is not None else rehearsal,
                     max_behind_min=a.max_behind_min if a.max_behind_min is not None else (None if rehearsal else 20.0), budget_per_run=rehearsal)
    w = DeskWatch(run_id=run, log_path=LOGS / run / "events.jsonl", history=CachedHistory(DataOnly(Alpaca(), 60)), desklog=DeskLog(), cfg=cfg, client=load_client())
    if not a.from_start and not a.once:
        w._tail.pos = (LOGS / run / "events.jsonl").stat().st_size       # only what is written from now on
    print(f"desk following {run} (read-only). model {MODEL}. caps: {cfg.max_sessions} sessions, ${cfg.max_usd:.2f} a day. shadow mode: no orders, no decisions changed. Ctrl-C to stop.", flush=True)
    try:
        w.run(once=a.once, poll_s=a.poll_s, idle_exit_s=a.idle_exit_s)
    except KeyboardInterrupt:
        pass
    print("desk finished:", w.stats, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
