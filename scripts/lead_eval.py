"""Run the pre-registered holdout test (notes/LEAD_EVAL_PREREGISTRATION_2026-11-07.md): for each day, the Scout as of 09:25 ET, then each variant of the Lead
agent, then the after-the-fact scoring, then one table per variant with the day as the unit.

Usage:  .venv/bin/python scripts/lead_eval.py --days 2026-10-26,2026-10-27 --variants v2,v3 [--max-usd 0.5] [--dry]
Idempotent: a finished report for the same day, variant and prompt version is reused, not paid for again. Nothing here trades or changes any list.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

import pandas as pd  # noqa: E402

from aise.alpaca import Alpaca  # noqa: E402
from aise.desk.watch import DataOnly  # noqa: E402
from aise.lead import agent as A  # noqa: E402
from aise.lead import news as N  # noqa: E402
from aise.lead import unusual as U  # noqa: E402
from aise.lead.outcomes import aggregate, score_day  # noqa: E402
from aise.scout.scout import SCOUT_DIR  # noqa: E402
from aise.scout.sources import AlpacaSource  # noqa: E402

VERSIONS = {"v2": A.PROMPT_VERSION, "v3": A.PROMPT_VERSION_V3}


def finished(day: str, variant: str):
    p = A.LEAD_DIR / "lead.jsonl"
    best = None
    for line in (p.read_text().splitlines() if p.exists() else []):
        j = json.loads(line)
        if j.get("day") == day and j.get("status") == "ok" and j.get("prompt_version") == VERSIONS[variant] and not (j.get("look") or {}).get("since") \
                and (best is None or j["stamp"] > best["stamp"]):
            best = j
    return best


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", required=True)
    ap.add_argument("--variants", default="v2,v3")
    ap.add_argument("--max-usd", type=float, default=0.5)
    ap.add_argument("--dry", action="store_true")
    a = ap.parse_args(argv)
    days, variants = [d.strip() for d in a.days.split(",") if d.strip()], [v.strip() for v in a.variants.split(",")]
    alp = Alpaca()
    src = AlpacaSource(DataOnly(alp, 60))
    import run_scout

    scored: dict[str, list] = {v: [] for v in variants}
    spent = 0.0
    for day in days:
        asof = pd.Timestamp(f"{day}T09:25").tz_localize("America/New_York")
        rec = A.scout_record(day, SCOUT_DIR, asof=asof.isoformat())
        if rec is None:
            run_scout.main(["--asof", f"{day}T09:25"])
            rec = A.scout_record(day, SCOUT_DIR, asof=asof.isoformat())
        raw = cut = unusual = None
        for v in variants:
            lead = finished(day, v)
            if lead is None:
                if raw is None:
                    start, end = N.window(rec["asof"])
                    raw, cut = N.fetch(alp._get, start, end, symbols=sorted(r["symbol"] for r in rec["inputs"]))
                if unusual is None:
                    unusual = U.unusual_facts(U.load_daily(src, [r["symbol"] for r in rec["inputs"]], day), day)
                lead = A.run_lead(day, rec, raw, variant=v, unusual=unusual, news_truncated=cut, max_usd=a.max_usd, dry=a.dry)
                if lead["status"] == "dry":
                    print(f"{day} {v}: dry, about {lead['est_input_tokens']} tokens, up to ${lead['est_cost_usd']:.2f}")
                    continue
                if lead["status"] != "ok":
                    print(f"{day} {v}: {lead['status']} {lead.get('note', '')}")
                    continue
                spent += lead["cost_usd"]
            sc = score_day(day, src, rec, lead)
            scored[v].append(sc)
            g = sc["lead"]
            print(f"{day} {v}: picks {[p['symbol'] + ('' if p.get('direction') in (None, 'up') else '/' + p['direction']) for p in lead['report']['picks']]}  lead {g['mean_net_bp']} bp  "
                  f"scout {sc['scout']['mean_net_bp']}  control {sc['control']['mean_net_bp']}  SPY {sc['spy_bp']}")
    if a.dry:
        return 0
    res = {v: aggregate(d) for v, d in scored.items()}
    out = A.LEAD_DIR / f"eval_{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}.json"
    out.write_text(json.dumps({"days": days, "variants": res, "model_cost_usd_this_run": round(spent, 3)}, indent=1))
    for v, r in res.items():
        print(f"\n=== {v}: {r['n_days']} days ===")
        for k in ("lead", "lead_top3", "scout", "control", "passed_over"):
            g = r[k]
            print(f"  {k:12s} days {g['days_with_picks']:2d}  names {g['names']:3d}  net {g['mean_net_bp']} ± {g['se_net_bp']} bp   vs market {g['mean_vs_spy_bp']} ± {g['se_vs_spy_bp']} bp   beat market {g['hit_rate_vs_spy']}")
        print(f"  lead minus control {r['lead_minus_control']}   lead minus scout {r['lead_minus_scout']}")
    print(f"\nmodel cost this run ${spent:.2f}; saved {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
