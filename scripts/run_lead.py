"""Run the Lead agent for one day (shadow: writes logs/lead/, trades nothing) and optionally score it afterwards.

Usage:  .venv/bin/python scripts/run_lead.py --day 2026-11-06 [--dry] [--model claude-sonnet-5-5] [--effort medium] [--max-usd 1.0] [--outcomes]

Needs a Scout run for that day first (scripts/run_scout.py --asof 2026-11-06T09:25): the Lead reads the Scout's logged facts and sets its
decision time to the Scout's as-of. --dry builds the input and prints its size and the estimated cost, with no model call and no cost.
--outcomes scores the day afterwards (open to close, before and after cost) into logs/lead/outcomes_<day>.json; run it only after the close.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from aise.alpaca import Alpaca  # noqa: E402
from aise.lead import agent as A  # noqa: E402
from aise.lead import news as N  # noqa: E402
from aise.scout.scout import SCOUT_DIR  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--day", required=True)
    ap.add_argument("--dry", action="store_true")
    ap.add_argument("--variant", choices=("v2", "v3"), default="v3")
    ap.add_argument("--model", default=A.MODEL)
    ap.add_argument("--effort", default=A.EFFORT)
    ap.add_argument("--max-usd", type=float, default=1.0)
    ap.add_argument("--outcomes", action="store_true", help="score the day after the close")
    ap.add_argument("--stamp", default=None, help="with --outcomes: score this report (its stamp in lead.jsonl) instead of the newest one")
    a = ap.parse_args(argv)
    rec = A.scout_record(a.day, SCOUT_DIR)
    if rec is None:
        print(f"No Scout run for {a.day}: run  .venv/bin/python scripts/run_scout.py --asof {a.day}T09:25  first.")
        return 2
    alp = Alpaca()
    if a.outcomes:
        from aise.desk.watch import DataOnly
        from aise.lead.outcomes import score_day
        from aise.scout.sources import AlpacaSource

        lead = None
        p = A.LEAD_DIR / "lead.jsonl"
        for line in (p.read_text().splitlines() if p.exists() else []):
            j = json.loads(line)
            if j.get("day") == a.day and j.get("status") == "ok" and (a.stamp in (None, j["stamp"])) and (lead is None or j["stamp"] >= lead["stamp"]):
                lead = j
        if lead is None:
            print(f"No finished Lead report for {a.day}.")
            return 2
        res = score_day(a.day, AlpacaSource(DataOnly(alp, 60)), rec, lead)
        for k in ("lead", "scout", "control", "passed_over"):
            g = res[k]
            print(f"{k:12s} n={g['n']}  mean gross {g['mean_gross_bp']} bp  net {g['mean_net_bp']} bp   " + ", ".join(f"{x['symbol']} {x['ret_bp']:+.0f}" for x in g["names"]))
        print(f"report {res['lead_stamp']} ({res['prompt_version']}); SPY {res['spy_bp']} bp. {res['note']}")
        return 0
    start, end = N.window(rec["asof"])
    raw, cut = N.fetch(alp._get, start, end, symbols=sorted(r["symbol"] for r in rec["inputs"]))
    out = A.run_lead(a.day, rec, raw, variant=a.variant, news_truncated=cut, model=a.model, effort=a.effort, max_usd=a.max_usd, dry=a.dry)
    nw = out["news"]
    print(f"{a.day}: {nw['n_articles']} headlines read{' (HIT THE PAGE CAP: newest may be missing)' if nw.get('truncated') else ''}, newest {nw.get('newest_headline')}, {nw['n_names_with_news']} names with news, {nw['n_names_shown']} shown; about {out['est_input_tokens']} input tokens, "
          f"estimated cost up to ${out['est_cost_usd']:.2f} ({out['model']}).")
    if out["status"] == "dry":
        print(out["prompt"][:3000], "\n...")
        return 0
    if out["status"] != "ok":
        print("status:", out["status"], out.get("note", ""))
        return 1
    print(f"cost ${out['cost_usd']:.3f}, {out['seconds']} s, {out['usage']}")
    print("\n" + out["report"]["market_context"])
    for p in out["report"]["picks"]:
        print(f"\n{p['symbol']} ({p['basis']}, {p['horizon']}): {p['thesis']}\n   against: {p['counter_evidence']}")
    for v in out["violations"]:
        print("VIOLATION:", v)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
