"""Score the analyst's plans (after the trading day is over) and write run_history/DESK_SCOREBOARD.md.

Usage:  .venv/bin/python scripts/desk_scoreboard.py [--offline]
        --offline   do not fetch bars (only rewrite the scoreboard from what is already scored)
Insert only: sessions that cannot be scored yet (the day is not over) are left for the next run.
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from aise.costs.schedule import CostSchedule  # noqa: E402
from aise.desk.desklog import DeskLog  # noqa: E402
from aise.desk.score import build_scoreboard, score_pending, scoreboard_markdown  # noqa: E402
from aise.paths import RAW  # noqa: E402


def main(argv: list[str]) -> int:
    sched_p = RAW / "quotes" / "schedule_measured.json"
    schedule = CostSchedule.load(sched_p) if sched_p.exists() else CostSchedule.flat(3.0)
    log = DeskLog()
    if "--offline" not in argv:
        from aise.alpaca import Alpaca
        from aise.desk.terminal import AlpacaHistory
        from aise.desk.watch import DataOnly

        print("scored:", score_pending(log, AlpacaHistory(DataOnly(Alpaca(), 60), sessions_5min=2), schedule=schedule))
    sb = build_scoreboard(log.db)
    out = ROOT / "run_history" / "DESK_SCOREBOARD.md"
    out.write_text(scoreboard_markdown(sb, generated=time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime()), schedule_name=schedule.name))
    print(f"wrote {out.relative_to(ROOT)}: {sb['sessions']} sessions, {sb['buys']} buys, {sb['passes']} passes, {sb['scored']} scored")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
