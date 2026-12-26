"""Read-only probe of Alpaca's news endpoint (notes/15 §8 open facts; FABLE_REVIEW_2026-11-07 §3.4).

Three questions, answered only from what the endpoint returns to OUR paper keys (no order, no account change, a handful of GETs):
  1. Access: does the free (Basic) plan get `GET /v1beta1/news` at all (200) or a 403 "subscription does not permit"?
  2. Pre-market coverage: over the last 5 weekdays, how many articles have created_at between 04:00 and 09:30 ET, versus 09:30-16:00?
  3. What `created_at` means: how far `updated_at` sits from `created_at`, the second-level granularity, and whether articles arrive in
     created_at order. (Whether created_at is the vendor's publish time or Alpaca's ingest time cannot be proven from the payload alone;
     the probe reports what is observable and the note labels the rest [U].)
Prints a summary and writes the raw counts (no article text) to the given --out JSON.
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from datetime import timedelta
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from aise.alpaca import Alpaca, AlpacaError  # noqa: E402
from aise.secrets import DATA_HOST  # noqa: E402

ET = "America/New_York"
URL = f"{DATA_HOST}/v1beta1/news"


def page(a: Alpaca, params: dict, max_pages: int = 6) -> list[dict]:
    out, token = [], None
    for _ in range(max_pages):
        p = dict(params, limit=50, include_content="false")
        if token:
            p["page_token"] = token
        js = a._get(URL, p, retries=2)
        out += js.get("news", [])
        token = js.get("next_page_token")
        if not token:
            break
    return out


def iso(ts: pd.Timestamp) -> str:
    return ts.tz_convert("UTC").strftime("%Y-%m-%dT%H:%M:%SZ")


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT / "declarations" / "results" / "news_probe.json"))
    ap.add_argument("--days", type=int, default=5)
    args = ap.parse_args(argv)
    a = Alpaca()
    res: dict = {"probed_at": pd.Timestamp.now(tz="UTC").isoformat(), "endpoint": URL, "plan_note": "paper keys as configured; plan not read from the API"}
    # 1. access
    try:
        js = a._get(URL, {"symbols": "AAPL", "limit": 5, "include_content": "false"}, retries=1)
        res["access"] = {"ok": True, "status": 200, "articles_returned": len(js.get("news", [])), "keys_in_article": sorted((js.get("news") or [{}])[0].keys())}
    except AlpacaError as e:
        res["access"] = {"ok": False, "error": str(e)[:300]}
        print(json.dumps(res, indent=1))
        Path(args.out).write_text(json.dumps(res, indent=1))
        return
    # 2. pre-market coverage over the last N weekdays
    today = pd.Timestamp.now(tz=ET).normalize().tz_localize(None)
    days = [d for d in pd.bdate_range(end=today - timedelta(days=1), periods=args.days)]
    cover = []
    sources, gaps, order_ok, granular = Counter(), [], 0, Counter()
    for d in days:
        d = pd.Timestamp(d).tz_localize(ET)       # midnight ET of that weekday
        pre = page(a, {"start": iso(d + pd.Timedelta(hours=4)), "end": iso(d + pd.Timedelta(hours=9, minutes=30)), "sort": "asc"})
        reg = page(a, {"start": iso(d + pd.Timedelta(hours=9, minutes=30)), "end": iso(d + pd.Timedelta(hours=16)), "sort": "asc"})
        cover.append({"day": d.strftime("%Y-%m-%d"), "pre_market_0400_0930": len(pre), "regular_0930_1600": len(reg),
                      "earliest_pre_market_et": pd.Timestamp(pre[0]["created_at"]).tz_convert(ET).strftime("%H:%M:%S") if pre else None})
        for art in pre + reg:
            sources[art.get("source")] += 1
            c, u = pd.Timestamp(art["created_at"]), pd.Timestamp(art["updated_at"])
            gaps.append((u - c).total_seconds())
            granular["created_at has seconds" if c.second or c.microsecond else "created_at on a whole minute"] += 1
        cs = [pd.Timestamp(x["created_at"]) for x in pre]
        order_ok += int(cs == sorted(cs))
    g = pd.Series(gaps) if gaps else pd.Series(dtype=float)
    res["coverage"] = cover
    res["created_at"] = {"n_articles": int(len(gaps)), "updated_minus_created_s": {"min": float(g.min()), "median": float(g.median()), "p90": float(g.quantile(0.9)), "max": float(g.max())} if len(g) else None,
                         "share_updated_equals_created_pct": round(100 * float((g == 0).mean()), 1) if len(g) else None,
                         "granularity": dict(granular), "pre_market_pages_in_created_at_order": f"{order_ok}/{len(days)}",
                         "sources": dict(sources)}
    res["summary"] = {
        "access": "free plan: news endpoint answered 200 with our paper keys" if res["access"]["ok"] else "refused",
        "pre_market": f"{sum(c['pre_market_0400_0930'] for c in cover)} pre-market articles over {len(days)} weekdays (vs {sum(c['regular_0930_1600'] for c in cover)} in regular hours)",
        "created_at": "see created_at block; publish-vs-ingest cannot be decided from the payload alone"}
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(res, indent=1, default=str))
    print(json.dumps(res, indent=1, default=str))


if __name__ == "__main__":
    main()
