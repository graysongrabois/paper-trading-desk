"""Pre-open headlines for the Lead agent, cut at the as-of time (nothing published later is ever shown).

Source: Alpaca's news endpoint (read-only GETs with the paper data keys; free-plan access verified, notes/15 §8b). `created_at` is used as the
earliest time an article could be known. Whether that is the vendor's publish time or Alpaca's ingest time is still open [U], so the cut is a
best effort, stated in every report. The window runs from the previous session's close to the as-of time, so a Monday run includes the weekend.
"""
from __future__ import annotations

import re
from collections import defaultdict
from typing import Any, Callable

import pandas as pd

from ..secrets import DATA_HOST

ET = "America/New_York"
URL = f"{DATA_HOST}/v1beta1/news"
MAX_PAGES = 40                  # 50 articles a page; with the universe filter a window from the close to the open holds a few hundred to a couple of thousand
ROUNDUP_TAGS = 6                # an article tagging more names than this is a roundup, not news about each of them
PER_NAME = 3                    # headlines shown per name
MAX_NAMES = 60                  # names with news shown to the agent
SUMMARY_CHARS = 200


def window(asof) -> tuple[pd.Timestamp, pd.Timestamp]:
    """(previous session's 16:00 ET close, as-of), both UTC. The previous business day: a holiday is not looked up, so the window may be a day long."""
    a = pd.Timestamp(asof)
    a = a.tz_localize("UTC") if a.tzinfo is None else a.tz_convert("UTC")
    et_day = a.tz_convert(ET).normalize().tz_localize(None)
    start = (et_day - pd.offsets.BDay(1)).tz_localize(ET) + pd.Timedelta(hours=16)
    return start.tz_convert("UTC"), a


def fetch(get: Callable[[str, dict], Any], start: pd.Timestamp, end: pd.Timestamp, symbols: list[str] | None = None, max_pages: int = MAX_PAGES) -> tuple[list[dict], bool]:
    """Page through the endpoint oldest first, only articles tagged with at least one of `symbols`. Returns (articles, truncated): truncated is True when
    the page cap stopped the read while more articles were waiting, so the newest headlines (the pre-open ones) may be missing and the report says so.
    `get(url, params)` returns the decoded JSON (Alpaca()._get)."""
    out: list[dict] = []
    token = None
    for _ in range(max_pages):
        p = {"start": start.strftime("%Y-%m-%dT%H:%M:%SZ"), "end": end.strftime("%Y-%m-%dT%H:%M:%SZ"), "sort": "asc", "limit": 50, "include_content": "false"}
        if symbols:
            p["symbols"] = ",".join(symbols)
        if token:
            p["page_token"] = token
        js = get(URL, p)
        out += js.get("news", [])
        token = js.get("next_page_token")
        if not token:
            return out, False
    return out, True


def _norm(h: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (h or "").lower()).strip()


def clean(articles: list[dict], asof) -> list[dict]:
    """Keep only what was knowable at `asof` (created_at <= asof), drop repeats (same id or same headline), keep only the fields the agent sees."""
    a = pd.Timestamp(asof)
    a = a.tz_localize("UTC") if a.tzinfo is None else a.tz_convert("UTC")
    seen_id, seen_h, out = set(), set(), []
    for x in sorted(articles, key=lambda r: r.get("created_at") or ""):
        try:
            t = pd.Timestamp(x["created_at"]).tz_convert("UTC")
        except (KeyError, ValueError, TypeError):
            continue
        h = _norm(x.get("headline"))
        if t > a or not h or str(x.get("id")) in seen_id or h in seen_h:
            continue
        seen_id.add(str(x.get("id")))
        seen_h.add(h)
        out.append({"id": str(x["id"]), "created_at": t.strftime("%Y-%m-%dT%H:%M:%SZ"), "source": x.get("source"), "headline": (x.get("headline") or "").strip(),
                    "summary": (x.get("summary") or "").strip()[:SUMMARY_CHARS], "symbols": [str(s).upper() for s in x.get("symbols") or []]})
    return out


def brief(articles: list[dict], eligible: set[str], per_name: int = PER_NAME, max_names: int = MAX_NAMES) -> dict:
    """The headlines grouped by the eligible names they are about: most-covered names first, newest headlines first, roundups left out."""
    by: dict[str, list[dict]] = defaultdict(list)
    roundups = 0
    for x in articles:
        if len(x["symbols"]) > ROUNDUP_TAGS:
            roundups += 1
            continue
        for s in x["symbols"]:
            if s in eligible:
                by[s].append(x)
    ranked = sorted(by, key=lambda s: (-len(by[s]), s))[:max_names]
    names = {s: sorted(by[s], key=lambda r: r["created_at"], reverse=True)[:per_name] for s in ranked}
    return {"names": names, "n_articles": len(articles), "n_names_with_news": len(by), "n_names_shown": len(names), "dropped_roundups": roundups,
            "n_headlines_shown": len({x["id"] for v in names.values() for x in v})}
