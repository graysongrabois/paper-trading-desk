"""The pre-open routine (shadow): one or more looks before the open; held names and the watchlist first; later looks read only what is new.

Usage:  .venv/bin/python scripts/run_preopen.py --day 2026-11-06 --looks 08:30,09:25 [--holdings none|auto|AAPL,MSFT] [--watchlist none|auto|AAPL,MSFT]
                                                [--variant v3] [--dry] [--max-usd 0.5]

Look 1 reads every headline from the previous close to its time. Each later look reads ONLY headlines published since the look before, plus a one-line-per-pick
summary of that look, so its input (and its bill) is smaller. For each look the Scout is run as of that time first (read-only market data), then the Lead.
--holdings auto  reads the paper account's positions (a read-only GET); --watchlist auto reads the console's list (a file read). Both default to none.
Nothing here places an order, changes the watchlist or starts a session; it writes logs/scout and logs/lead only.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

import pandas as pd  # noqa: E402

from aise.alpaca import Alpaca  # noqa: E402
from aise.lead import agent as A  # noqa: E402
from aise.lead import news as N  # noqa: E402
from aise.lead import unusual as U  # noqa: E402
from aise.scout.scout import SCOUT_DIR  # noqa: E402


def names(arg: str, auto) -> list[str]:
    if arg == "none":
        return []
    if arg == "auto":
        return auto()
    return sorted({x.strip().upper() for x in arg.split(",") if x.strip()})


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--day", required=True)
    ap.add_argument("--looks", default="09:25", help="comma-separated ET clock times, earliest first")
    ap.add_argument("--holdings", default="none")
    ap.add_argument("--watchlist", default="none")
    ap.add_argument("--variant", choices=("v2", "v3"), default="v3")
    ap.add_argument("--dry", action="store_true")
    ap.add_argument("--max-usd", type=float, default=0.5)
    ap.add_argument("--follow-effort", default=None, help="reasoning effort for follow-up looks (default: the same as the first look)")
    ap.add_argument("--redo-from", type=int, default=1, help="looks before this number reuse their finished report instead of paying for it again")
    a = ap.parse_args(argv)
    alp = Alpaca()

    def auto_holdings():
        return sorted({p["symbol"].upper() for p in alp.positions()})

    def auto_watch():
        from aise.live.console import read_state

        return [s.upper() for s in read_state().get("watchlist", [])]

    holdings, watch = names(a.holdings, auto_holdings), names(a.watchlist, auto_watch)
    print(f"{a.day}: holdings {holdings or 'none'}, watchlist {watch or 'none'}, looks {a.looks}")
    import run_scout
    from aise.desk.watch import DataOnly
    from aise.scout.sources import AlpacaSource

    src = AlpacaSource(DataOnly(alp, 60))

    def finished(i, hhmm):
        import json

        p = A.LEAD_DIR / "lead.jsonl"
        best = None
        for line in (p.read_text().splitlines() if p.exists() else []):
            j = json.loads(line)
            if j.get("day") == a.day and j.get("status") == "ok" and j.get("variant") == a.variant and (j.get("look") or {}).get("index") == i and str(j["asof_et"])[11:16] == hhmm \
                    and j.get("prompt_version") == (A.PROMPT_VERSION_V3 if a.variant == "v3" else A.PROMPT_VERSION) and (best is None or j["stamp"] > best["stamp"]):
                best = j
        return best

    prev = None
    for i, hhmm in enumerate(a.looks.split(","), 1):
        old = finished(i, hhmm) if i < a.redo_from else None
        if old is not None:
            print(f"look {i} {hhmm}: reusing the finished report from {old['stamp']} (cost already paid)")
            prev = old
            continue
        asof = pd.Timestamp(f"{a.day}T{hhmm}").tz_localize("America/New_York")
        rec = A.scout_record(a.day, SCOUT_DIR, asof=asof.isoformat())
        if rec is None:
            run_scout.main(["--asof", f"{a.day}T{hhmm}"])
            rec = A.scout_record(a.day, SCOUT_DIR, asof=asof.isoformat())
        start, end = N.window(rec["asof"])
        raw, cut = N.fetch(alp._get, start, end, symbols=sorted({r["symbol"] for r in rec["inputs"]} | set(holdings) | set(watch)))
        unusual = U.unusual_facts(U.load_daily(src, [r["symbol"] for r in rec["inputs"]] + holdings + watch, a.day), a.day)
        out = A.run_lead(a.day, rec, raw, variant=a.variant, unusual=unusual, holdings=holdings, watchlist=watch, prior=A.summarize_prior(prev) if prev else None,
                         since=prev["asof"] if prev else None, look=i, news_truncated=cut, max_usd=a.max_usd, dry=a.dry,
                         **({"effort": a.follow_effort} if prev and a.follow_effort else {}))
        nw = out["news"]
        print(f"look {i} {hhmm}: {nw['n_articles']} headlines passed{' (new since ' + prev['asof_et'][11:16] + ')' if prev else ''}, {nw['n_names_shown']} names shown, "
              f"about {out['est_input_tokens']} input tokens; status {out['status']}" + (f", cost ${out['cost_usd']:.3f}, picks {[p['symbol'] for p in out['report']['picks']]}" if out["status"] == "ok" else ""))
        if out["status"] not in ("ok", "dry"):
            print("  ", out.get("note", ""))
            return 1
        if out["status"] == "ok":
            prev = out
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
