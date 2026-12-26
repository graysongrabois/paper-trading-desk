"""Rewrite run_history/SCOUT_SCOREBOARD.md from logs/scout/pairs.jsonl and the paired rehearsal logs. Read-only on the logs.

Usage:  .venv/bin/python scripts/scout_scoreboard.py
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from aise.scout.score import build_scout_scoreboard, scout_scoreboard_markdown  # noqa: E402


def main() -> int:
    sb = build_scout_scoreboard()
    out = ROOT / "run_history" / "SCOUT_SCOREBOARD.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(scout_scoreboard_markdown(sb, generated=time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime())))
    print(f"wrote {out.relative_to(ROOT)}: {sb['paired_days']} paired days" + ("" if sb["enough"] else f" (not enough data: needs {sb['min_paired_days']})"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
