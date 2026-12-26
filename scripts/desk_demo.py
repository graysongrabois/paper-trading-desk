"""Run the analyst once on a past moment and print what it looked at and what it decided.

Usage:  .venv/bin/python scripts/desk_demo.py SYMBOL YYYY-MM-DD HH:MM [--peers A,B,C] [--no-ml] [--show-name] [--dry]
        (time is New York time; the as-of is the close of the 5-minute bar ending then)
        --dry        build the terminal and print three tool results; no model call, no cost
        --show-name  show the real symbol and dates (default hides them: STOCK_A, D-3 10:35, to limit memory of the period)

A demo of the MECHANISM on stored research bars. It is not evidence of skill: the model may remember the
period, and one session proves nothing. The sealed sample cannot be reached (the research loader refuses).
Each run with the model costs real money (printed at the end). No orders, no broker, no registry.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import pandas as pd  # noqa: E402

from aise.desk.analyst import run_analyst  # noqa: E402
from aise.desk.desklog import DeskLog  # noqa: E402
from aise.desk.terminal import ResearchHistory, Terminal, make_ml_fn  # noqa: E402


def main(argv: list[str]) -> int:
    pos = [a for a in argv if not a.startswith("--")]
    if len(pos) < 3:
        print(__doc__)
        return 2
    sym, day, hhmm = pos[0].upper(), pos[1], pos[2]
    peers = next((a.split("=", 1)[1].upper().split(",") for a in argv if a.startswith("--peers=")), [])
    asof = pd.Timestamp(f"{day} {hhmm}", tz="America/New_York").tz_convert("UTC")
    show = "--show-name" in argv
    names = [sym] + [p for p in peers if p != sym]
    aliases = {} if show else {s: f"STOCK_{chr(65 + i)}" for i, s in enumerate(names)}
    term = Terminal(ResearchHistory(), asof, ml_fn=None if "--no-ml" in argv else make_ml_fn("ml_gbt_q05"), aliases=aliases, mask_dates=not show)
    shown = aliases.get(sym, sym)
    if "--dry" in argv:
        for out in (term.zoom(shown, "2h"), term.levels(shown, "2d"), term.box(shown, "1h")):
            print(json.dumps(out, indent=1)[:1800], "\n")
        return 0
    ctx = f"Similar stocks you can compare with: {', '.join(aliases.get(p, p) for p in names[1:])}." if len(names) > 1 else ""
    log = DeskLog()
    res = run_analyst(term, shown, log=log, mode="demo", context=ctx)
    s = log.session(res.session_id)
    print(f"\n=== analyst session {res.session_id}: {sym} as of {day} {hhmm} ET  ({s['model']}, effort {s['effort']}) ===")
    for c in s["calls"]:
        inp = json.loads(c["input_json"])
        if c["name"] == "submit_plan":
            continue
        arg = ", ".join(f"{k}={v}" for k, v in inp.items() if k != "symbol" and v not in (0, None))
        print(f"  {c['seq'] + 1:>2}. {c['name']:<12} {inp.get('symbol', '')} {arg}{'   [error]' if c['is_error'] else ''}")
    for t in s["said"]:
        print("  said:", t[:400])
    print(f"\nstatus: {res.status}   tool calls: {res.tool_calls}   time: {res.seconds:.0f}s   tokens in/out: "
          f"{res.usage.get('input', 0) + res.usage.get('cache_read', 0) + res.usage.get('cache_write', 0)}/{res.usage.get('output', 0)}   approx cost: ${res.cost_usd:.3f}")
    if res.note:
        print("note:", res.note)
    if res.plan:
        print("plan:", json.dumps(res.plan, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
