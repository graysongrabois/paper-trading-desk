"""The Lead agent: one model call that reads the Scout's facts and the pre-open headlines and writes a structured, checkable report.

Everything the model knows is in the input we log (`logs/lead/input_<day>_<stamp>.txt`): no tools, no web search, no memory of prices asked for.
The output is forced into a fixed schema, then checked in code: a symbol that was not in the input, or an evidence id that was not shown, is
removed and counted as a violation, so a made-up citation can never reach the report. Shadow only: this module writes logs and returns text.
Cost: one call a day, about 15k tokens in and a few thousand out (the real usage is logged with every report).
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path
from typing import Any, Optional

import pandas as pd

from ..paths import LOGS
import copy

from . import candidates as C
from . import news as N
from . import unusual as U

ET = N.ET
MODEL = os.environ.get("AISE_LEAD_MODEL", "claude-sonnet-5-5")
EFFORT = os.environ.get("AISE_LEAD_EFFORT", "high")
PROMPT_VERSION = "lead_v2_2026-11-07"       # v1 (no direction field, effort medium) ran first; v2 was changed AFTER seeing v1 day-level outcomes, so its scores are not clean evidence
FALLBACK_BETA = "server-side-fallback-2026-07-01"
LEAD_DIR = LOGS / "lead"
MAX_PICKS = 8
TABLE_ROWS = 25
MAX_TOKENS = 12000
# $ per million tokens: input, output, cache read, cache write (cached price list, 2026-10-06). An unknown model is costed at the Opus rate, so the estimate errs high.
PRICES = {"claude-sonnet-5-5": (2.0, 10.0, 0.20, 2.50), "claude-opus-5-5": (4.0, 20.0, 0.20, 5.0)}

SYSTEM = """You are the lead scouter on a small paper-trading research desk for US stocks. Before each market open you decide which names are worth watching today, and why. You write a short report. You do not trade, and nothing you write is an order.

What you get: (1) a table of facts from a rule-based scout for the top names: the overnight gap, early volume against the stock's own usual, the stock's sector against the market, and the cost of trading it. A note says how complete each fact was, and a missing fact is shown as "-". (2) The headlines published between the last close and now for names in the universe, each with an id.

How to think. Start from events, not tickers. For each important headline ask: what happened, is it new, which listed company is directly affected, and which listed company is affected indirectly (a competitor, supplier, customer or peer). Then check the facts: has the stock already moved (a large gap means much of the news may already be in the price)? Is there evidence against the idea in the other headlines or in the table? Weigh what it would take for the idea to be wrong. Prefer fewer, better candidates.

Rules.
- Use only what is in the input. Do not use memory of how any day's trading turned out. If a pick rests on a headline alone, say so in data_gaps.
- Only name stocks that appear in the input. Only cite article ids that appear in the input.
- Every pick must state the strongest argument against it, and what would show the idea is wrong.
- Rate five kinds of confidence separately (event_real, exposure, impact_size, not_priced_in, timing) as low, medium or high, honestly. Most should be low or medium. A single strong headline does not make all five high.
- The honest prior is that most headlines carry no tradable edge. Picking nothing is a valid answer; between 0 and 8 picks. Do not pad.
- The desk that reads your report trades long only. Mark direction "up" for a name that looks likely to strengthen (a candidate to buy), "down" for one that looks likely to weaken (the desk will avoid it), and "unclear" when the news could move it either way. List a "down" name only when it matters for the day; negative news alone is not a reason to list it.
- For every pick give watch_for_at_open: two or three things that can be seen in the first half hour and would confirm or deny the idea (for example the gap holding, volume against its usual, the sector's direction).
- Describe; do not predict prices and do not give targets. Plain English, short sentences.
- passed_over: up to five names that looked interesting but you rejected, each with the reason. This is how your judgment gets checked later."""

CONF = {"type": "string", "enum": ["low", "medium", "high"]}
SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["market_context", "picks", "passed_over"],
    "properties": {
        "market_context": {"type": "string", "description": "two sentences: what the overnight news and the table say about the day"},
        "picks": {"type": "array", "items": {
            "type": "object", "additionalProperties": False,
            "required": ["symbol", "direction", "basis", "horizon", "thesis", "catalyst", "evidence", "second_order", "counter_evidence", "invalidation", "watch_for_at_open", "data_gaps", "confidence"],
            "properties": {
                "symbol": {"type": "string"}, "direction": {"type": "string", "enum": ["up", "down", "unclear"]},
                "basis": {"type": "string", "enum": ["news", "quant", "both"]},
                "horizon": {"type": "string", "enum": ["intraday", "1-3 days", "1-2 weeks"]},
                "thesis": {"type": "string"}, "catalyst": {"type": "string"},
                "evidence": {"type": "array", "items": {"type": "object", "additionalProperties": False, "required": ["article_id", "why"],
                                                       "properties": {"article_id": {"type": "string"}, "why": {"type": "string"}}}},
                "second_order": {"type": "string", "description": "indirect effects on other listed names, or an empty string"},
                "counter_evidence": {"type": "string"}, "invalidation": {"type": "string"}, "watch_for_at_open": {"type": "string"}, "data_gaps": {"type": "string"},
                "confidence": {"type": "object", "additionalProperties": False, "required": ["event_real", "exposure", "impact_size", "not_priced_in", "timing"],
                               "properties": {"event_real": CONF, "exposure": CONF, "impact_size": CONF, "not_priced_in": CONF, "timing": CONF}}}}},
        "passed_over": {"type": "array", "items": {"type": "object", "additionalProperties": False, "required": ["symbol", "why"],
                                                   "properties": {"symbol": {"type": "string"}, "why": {"type": "string"}}}},
    },
}
PROMPT_SHA256 = hashlib.sha256((SYSTEM + json.dumps(SCHEMA, sort_keys=True)).encode()).hexdigest()

PROMPT_VERSION_V3 = "lead_v3_2026-11-07"
SYSTEM_V3 = SYSTEM + """

Additions in this version.
- The input is grouped by priority. HELD POSITIONS come first: the desk already owns them, so for each one say in held_review whether to hold, watch closely or exit, and what changed since the last look. ON THE WATCHLIST names are already followed at no extra cost, so prefer them when the case is similar. NEW NEWS names are candidates. QUANT-LED names are in the list because of unusual numbers, not because of news: pick one only if the numbers (and any headline shown) make a case.
- When a LAST LOOK section is shown, the headlines below it are only those published since that look. Keep what still stands, revise what the new headlines change, and say what changed. Do not redo the work for names with nothing new.
- Read the tape line first. In a risk-off tape a long idea must have a reason to beat the market, not only good news; a name already gapping up on the news is usually priced in.
- Early volume shown as "-" is not evidence; do not build a case on it.
- Some names carry a "yesterday:" clause: unusual volume, an unusually large move, a breakout to a 20-day high or low. Many retail traders watch exactly these, so they are widely known and weak evidence on their own. Use them to decide what deserves attention, to judge whether a headline is already in the price, and to check whether the price action agrees with the news or contradicts it.
- Give each pick a rank: 1 is your strongest conviction. Rank only names you would actually act on."""
SCHEMA_V3 = copy.deepcopy(SCHEMA)
_pick = SCHEMA_V3["properties"]["picks"]["items"]
_pick["properties"]["rank"] = {"type": "integer", "description": "1 = strongest conviction"}
_pick["required"] = _pick["required"] + ["rank"]
SCHEMA_V3["properties"]["held_review"] = {"type": "array", "items": {"type": "object", "additionalProperties": False, "required": ["symbol", "stance", "what_changed", "why"],
    "properties": {"symbol": {"type": "string"}, "stance": {"type": "string", "enum": ["hold", "watch_closely", "exit"]}, "what_changed": {"type": "string"}, "why": {"type": "string"}}}}
SCHEMA_V3["required"] = SCHEMA_V3["required"] + ["held_review"]
PROMPT_SHA256_V3 = hashlib.sha256((SYSTEM_V3 + json.dumps(SCHEMA_V3, sort_keys=True)).encode()).hexdigest()


def cost_usd(u: dict, model: str = MODEL) -> float:
    pin, pout, pcr, pcw = PRICES.get(model, PRICES["claude-opus-5-5"])
    return (u.get("input", 0) * pin + u.get("output", 0) * pout + u.get("cache_read", 0) * pcr + u.get("cache_write", 0) * pcw) / 1e6


def _f(x: Any, d: int = 1, unit: str = "") -> str:
    return "-" if x is None else f"{x:.{d}f}{unit}"


def _facts(r: dict) -> str:
    return (f"gap {_f(r.get('gap_pct'), 1, '%')}, early volume {_f(r.get('relvol'), 1, 'x')}, sector vs market {_f(r.get('sector_vs_spy_pct'), 1, '%')}"
            f" ({r.get('sector') or 'sector unknown'}), half-spread {_f(r.get('half_spread_bp'), 1, ' bp')}, prev session {_f(r.get('prev_session_pct'), 1, '%')}, price {_f(r.get('price'), 2)}")


def render_user(day: str, asof_et: str, rows: list[dict], br: dict, coverage: dict) -> tuple[str, set[str], set[str]]:
    """The whole input as one text, plus the symbols and article ids the agent may use."""
    d = pd.Timestamp(day)
    top = sorted(rows, key=lambda r: r.get("rank") or 1e9)[:TABLE_ROWS]
    by_sym = {r["symbol"]: r for r in rows}
    L = [f"Date: {d.strftime('%A %Y-%m-%d')}. Decision time: {asof_et} ET, before the open. Headlines run from the previous close to that time.",
         f"Completeness of the scout's facts across the {coverage['n']} eligible names: overnight gap known for {coverage['gap']}, early volume for {coverage['relvol']}, "
         f"sector for {coverage['sector']}, spread for {coverage['spread']}. Before the open many stocks have not traded yet, so gap and early volume are often missing.",
         f"Headlines: {br['n_articles']} read, {br['n_names_with_news']} listed names have at least one, {br['n_names_shown']} shown below"
         f" (roundups that tag more than {N.ROUNDUP_TAGS} names were left out: {br['dropped_roundups']}).",
         ("WARNING: the headline read hit its size cap, so the newest headlines before the decision time may be missing." if br.get("truncated") else ""), "",
         "QUANT TABLE: the scout's top names by its own rank (average percentile of the facts that were available)", "rank | symbol | " + "facts"]
    allowed = set()
    for r in top:
        allowed.add(r["symbol"])
        L.append(f"{r['rank']} | {r['symbol']} | {_facts(r)}")
    L += ["", "NEWS: names with headlines, most-covered first. Line format: id | time ET | source | headline - summary"]
    ids: set[str] = set()
    for s, arts in br["names"].items():
        allowed.add(s)
        L.append(f"== {s}   [{_facts(by_sym[s])}]" if s in by_sym else f"== {s}")
        for a in arts:
            ids.add(a["id"])
            t = pd.Timestamp(a["created_at"]).tz_convert(ET).strftime("%a %H:%M")
            L.append(f"{a['id']} | {t} | {a['source']} | {a['headline']}" + (f" - {a['summary']}" if a["summary"] else ""))
    return "\n".join(L), allowed, ids


def validate(report: dict, allowed: set[str], ids: set[str]) -> tuple[dict, list[str]]:
    """Remove anything the input does not support and say what was removed. Nothing the model invents reaches the report."""
    bad: list[str] = []
    picks, seen = [], set()
    for p in report.get("picks") or []:
        s = str(p.get("symbol", "")).upper()
        if s not in allowed:
            bad.append(f"pick {s or '?'}: not in the input, removed")
            continue
        if s in seen:
            bad.append(f"pick {s}: repeated, removed")
            continue
        ev = []
        for e in p.get("evidence") or []:
            if str(e.get("article_id")) in ids:
                ev.append({"article_id": str(e["article_id"]), "why": e.get("why", "")})
            else:
                bad.append(f"pick {s}: cited article {e.get('article_id')} that was not shown, citation removed")
        if p.get("basis") in ("news", "both") and not ev:
            bad.append(f"pick {s}: basis {p.get('basis')} but no valid headline cited, removed")
            continue
        seen.add(s)
        picks.append({**p, "symbol": s, "evidence": ev})
    if len(picks) > MAX_PICKS:
        bad.append(f"{len(picks) - MAX_PICKS} picks beyond {MAX_PICKS} removed")
        picks = picks[:MAX_PICKS]
    passed = []
    for q in report.get("passed_over") or []:
        s = str(q.get("symbol", "")).upper()
        if s in allowed and s not in seen:
            passed.append({"symbol": s, "why": q.get("why", "")})
        else:
            bad.append(f"passed_over {s or '?'}: not in the input or already picked, removed")
    return {"market_context": report.get("market_context", ""), "picks": picks, "passed_over": passed[:5]}, bad


def _facts3(r: dict) -> str:
    base = (f"gap {_f(r.get('gap_pct'), 1, '%')}, early volume {_f(C.usable_relvol(r), 1, 'x')}, sector vs market {_f(r.get('sector_vs_spy_pct'), 1, '%')}"
            f" ({r.get('sector') or 'sector unknown'}), prev session {_f(r.get('prev_session_pct'), 1, '%')}, price {_f(r.get('price'), 2)}, half-spread {_f(r.get('half_spread_bp'), 1, ' bp')}")
    extra = U.describe(r.get("unusual"))
    return base + ("; " + extra if extra else "")


_TIER_TITLE = {"held": "HELD POSITIONS (priority: say whether to hold, and what changed)", "watch": "ON THE WATCHLIST (already followed)",
               "carried": "CARRIED FROM THE LAST LOOK (keep, revise or drop; say what changed)", "news": "NEW NEWS (candidates)", "quant": "QUANT-LED (unusual numbers; a headline is shown if there is one)"}


def render_user_v3(day: str, asof_et: str, rows: list[dict], tiers: list[tuple[str, str]], news: dict[str, list], stats: dict, coverage: dict,
                   prior: Optional[dict] = None, since_et: Optional[str] = None, truncated: bool = False) -> tuple[str, set[str], set[str]]:
    d = pd.Timestamp(day)
    by = {r["symbol"]: r for r in rows}
    L = [f"Date: {d.strftime('%A %Y-%m-%d')}. Decision time: {asof_et} ET, before the open.",
         "THE TAPE: " + C.tape(rows),
         f"Completeness of the scout's facts across the {coverage['n']} eligible names: overnight gap known for {coverage['gap']}, early volume for {coverage['relvol']}, sector for {coverage['sector']}. "
         "Before the open many stocks have not traded yet, so gap and early volume are often missing.",
         f"Headlines: {stats['n_articles']} " + (f"published since {since_et} ET" if since_et else "from the previous close to now") + f", {stats['n_names_with_news']} listed names have at least one; "
         f"{stats['n_names_shown']} names are shown below (roundups that tag more than {N.ROUNDUP_TAGS} names were left out: {stats['dropped_roundups']}).",
         ("WARNING: the headline read hit its size cap, so the newest headlines may be missing." if truncated else "")]
    allowed: set[str] = set()
    ids: set[str] = set()
    if prior:
        L += ["", f"LAST LOOK ({prior['asof_et']} ET): {prior.get('market_context', '')}"]
        for p in prior.get("picks", []):
            L.append(f"  #{p.get('rank', '?')} {p['symbol']} ({p.get('direction', '?')}): {p.get('thesis', '')[:200]}")
            for e in p.get("evidence", []):
                ids.add(str(e["id"]))                                    # the agent may keep citing what it cited before
                L.append(f"      evidence {e['id']} | {pd.Timestamp(e['created_at']).tz_convert(ET).strftime('%a %H:%M')} | {e['headline'][:140]}")
        for h in prior.get("held_review", []):
            L.append(f"  held {h['symbol']}: {h.get('stance')} - {h.get('why', '')[:160]}")
    for tier in C.TIERS:
        syms = [s for s, t in tiers if t == tier]
        if not syms:
            continue
        L += ["", f"== {_TIER_TITLE[tier]} =="]
        for s in syms:
            allowed.add(s)
            L.append(f"{s}   [{_facts3(by[s])}]" if s in by else f"{s}   [not in the scout's eligible list: no facts]")
            arts = news.get(s, [])
            if not arts:
                L.append("  (no new headlines)" if tier in ("held", "watch") else "")
            for a in arts:
                ids.add(a["id"])
                t = pd.Timestamp(a["created_at"]).tz_convert(ET).strftime("%a %H:%M")
                L.append(f"  {a['id']} | {t} | {a['source']} | {a['headline']}" + (f" - {a['summary']}" if a["summary"] else ""))
    return "\n".join(x for x in L if x != ""), allowed, ids


def validate_v3(report: dict, allowed: set[str], ids: set[str], held: set[str]) -> tuple[dict, list[str]]:
    """validate() plus: held_review only for names actually held (and a note for any held name it skipped); ranks become 1..n in the order given."""
    rep, bad = validate(report, allowed, ids)
    picks = sorted(rep["picks"], key=lambda p: (p.get("rank") if isinstance(p.get("rank"), int) else 10 ** 6))
    for i, p in enumerate(picks, 1):
        if p.get("rank") != i:
            p["rank"] = i
    rep["picks"] = picks
    hr, seen = [], set()
    for h in report.get("held_review") or []:
        sym = str(h.get("symbol", "")).upper()
        if sym in held and sym not in seen:
            seen.add(sym)
            hr.append({"symbol": sym, "stance": h.get("stance"), "what_changed": h.get("what_changed", ""), "why": h.get("why", "")})
        else:
            bad.append(f"held_review {sym or '?'}: not a held position or repeated, removed")
    bad += [f"held position {s} was not reviewed" for s in sorted(held - seen)]
    rep["held_review"] = hr
    return rep, bad


def summarize_prior(rec: dict) -> dict:
    """What a follow-up look is told about the previous look: its view and its picks in a line each, not its whole report (this is where the token saving comes from)."""
    r = rec.get("report") or {}
    known = {a["id"]: a for arts in (rec.get("shown") or {}).values() for a in arts}
    return {"asof_et": str(rec.get("asof_et", ""))[11:16], "market_context": r.get("market_context", ""),
            "picks": [{"symbol": p["symbol"], "direction": p.get("direction"), "rank": p.get("rank"), "thesis": p.get("thesis", ""),
                       "evidence": [{"id": e["article_id"], "created_at": known[e["article_id"]]["created_at"], "headline": known[e["article_id"]]["headline"]}
                                    for e in p.get("evidence", []) if e["article_id"] in known][:2]} for p in r.get("picks", [])],
            "held_review": r.get("held_review", [])}


def scout_record(day: str, scout_dir: Path, asof: Optional[str] = None) -> Optional[dict]:
    """The newest Scout run for `day` (the facts the agent is given come from here, nothing is recomputed)."""
    p = Path(scout_dir) / "scout.jsonl"
    best = None
    if p.exists():
        for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                j = json.loads(line)
            except ValueError:
                continue
            if asof is not None and j.get("kind") == "scout" and pd.Timestamp(j.get("asof")) != pd.Timestamp(asof):
                continue
            if j.get("kind") == "scout" and j.get("day") == day and (best is None or str(j["meta"].get("stamp", "")) >= str(best["meta"].get("stamp", ""))):
                best = j
    return best


def _coverage(rows: list[dict]) -> dict:
    return {"n": len(rows), "gap": sum(r.get("gap_pct") is not None for r in rows), "relvol": sum(r.get("relvol") is not None for r in rows),
            "sector": sum(r.get("sector_vs_spy_pct") is not None for r in rows), "spread": sum(r.get("half_spread_bp") is not None for r in rows)}


def run_lead(day: str, scout_rec: dict, raw_articles: list[dict], *, variant: str = "v3", holdings=(), watchlist=(), unusual: Optional[dict] = None, prior: Optional[dict] = None, since: Optional[str] = None, look: int = 1,
             news_truncated: bool = False, client: Any = None, model: str = MODEL, effort: str = EFFORT, max_usd: float = 1.0, dry: bool = False, out_dir: Path = LEAD_DIR) -> dict:
    """Build the input for `day` from the Scout's record and the headlines, make one model call, validate, log. `dry` builds the input and stops (no call, no cost).
    variant "v3": held names and the watchlist first, early-volume figures hidden when unreliable, a tape line, ranks, a held review. "v2": the first version, kept so the two
    can be compared on the same days. `since` (UTC time of the previous look) makes this a follow-up look: only headlines published after it are passed, with `prior` summarising that look."""
    asof = scout_rec["asof"]
    rows = sorted(scout_rec["inputs"], key=lambda r: r.get("rank") or 1e9)
    if unusual and variant == "v3":
        rows = [{**r, "unusual": unusual.get(r["symbol"])} for r in rows]
    arts = N.clean(raw_articles, asof)
    cov = _coverage(rows)
    asof_et = scout_rec["meta"]["asof_et"][11:16]
    holdings, watchlist = sorted({x.upper() for x in holdings}), sorted({x.upper() for x in watchlist})
    tiers: list = []
    if variant == "v3":
        cut = pd.Timestamp(since).tz_convert("UTC").strftime("%Y-%m-%dT%H:%M:%SZ") if since else None
        new = [a for a in arts if cut is None or a["created_at"] > cut]
        br = N.brief(new, {r["symbol"] for r in rows} | set(holdings) | set(watchlist), max_names=10_000)
        tiers = C.select(rows, br["names"], holdings, watchlist, carried=[p["symbol"] for p in (prior or {}).get("picks", [])])
        shown_names = {s: br["names"].get(s, []) for s, _ in tiers}
        br["truncated"], br["n_names_shown"] = news_truncated, len(tiers)
        since_et = pd.Timestamp(since).tz_convert(ET).strftime("%H:%M") if since else None
        text, allowed, ids = render_user_v3(day, asof_et, rows, tiers, shown_names, br, cov, prior, since_et, news_truncated)
        system, schema, pver, psha = SYSTEM_V3, SCHEMA_V3, PROMPT_VERSION_V3, PROMPT_SHA256_V3
    else:
        br = N.brief(arts, {r["symbol"] for r in rows})
        br["truncated"] = news_truncated
        text, allowed, ids = render_user(day, asof_et, rows, br, cov)
        shown_names = br["names"]
        system, schema, pver, psha = SYSTEM, SCHEMA, PROMPT_VERSION, PROMPT_SHA256
    est_in = int((len(text) + len(system)) / 2.4)             # headline text is number-heavy: v1 measured 21k real tokens for 49k characters
    pin, pout = PRICES.get(model, PRICES["claude-opus-5-5"])[:2]
    est_cost = (est_in * pin + 9000 * pout) / 1e6
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    rec = {"kind": "lead", "day": day, "asof": asof, "asof_et": scout_rec["meta"]["asof_et"], "stamp": stamp, "model": model, "effort": effort, "prompt_sha256": psha, "prompt_version": pver, "variant": variant, "unusual_names": sum(1 for r in rows if U.describe(r.get("unusual"))), "look": {"index": look, "since": since}, "holdings": holdings, "watchlist": watchlist, "tiers": dict(tiers),
           "input_sha256": hashlib.sha256(text.encode()).hexdigest(), "scout_version": scout_rec.get("version"), "est_input_tokens": est_in, "est_cost_usd": round(est_cost, 4),
           "coverage": cov, "news": {**{k: v for k, v in br.items() if k != "names"}, "n_articles_total": len(arts), "newest_headline": arts[-1]["created_at"] if arts else None}, "news_window": [N.window(asof)[0].isoformat(), asof],
           "created_at_caveat": "created_at may be Alpaca's ingest time, not the vendor's publish time [U] (notes/15 §8b)",
           "shown": {s: [{"id": a["id"], "created_at": a["created_at"], "source": a["source"], "headline": a["headline"]} for a in v] for s, v in shown_names.items()}}
    if dry:
        return {**rec, "status": "dry", "prompt": text}
    if est_cost > max_usd:
        return {**rec, "status": "over_budget", "note": f"estimated ${est_cost:.2f} is over the ${max_usd:.2f} cap; nothing was sent"}
    if client is None:
        from ..desk.analyst import load_client

        client = load_client()
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / f"input_{day}_{stamp}.txt").write_text(text)
    t0 = time.monotonic()
    usage, status, note, report, bad, raw = {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0}, "ok", "", {"market_context": "", "picks": [], "passed_over": []}, [], ""
    try:
        resp = client.with_options(timeout=240.0).beta.messages.create(
            model=model, max_tokens=MAX_TOKENS, betas=[FALLBACK_BETA], fallbacks="default",
            system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}], messages=[{"role": "user", "content": text}],
            thinking={"type": "adaptive"}, output_config={"effort": effort, "format": {"type": "json_schema", "schema": schema}})
        u = resp.usage
        usage = {"input": getattr(u, "input_tokens", 0) or 0, "output": getattr(u, "output_tokens", 0) or 0,
                 "cache_read": getattr(u, "cache_read_input_tokens", 0) or 0, "cache_write": getattr(u, "cache_creation_input_tokens", 0) or 0}
        rec["stop_reason"] = getattr(resp, "stop_reason", None)
        raw = next((b.text for b in resp.content if getattr(b, "type", "") == "text"), "")
        if rec["stop_reason"] == "refusal":
            status, note = "refused", "the model declined"
        elif rec["stop_reason"] == "max_tokens":
            status, note = "truncated", f"hit the {MAX_TOKENS}-token cap"
        else:
            try:
                report, bad = validate_v3(json.loads(raw), allowed, ids, set(holdings)) if variant == "v3" else validate(json.loads(raw), allowed, ids)
            except ValueError:
                status, note = "bad_json", "the reply was not valid JSON"
    except Exception as e:  # noqa: BLE001  any API failure is logged, never raised into a caller
        status, note = "error", f"{type(e).__name__}: {str(e)[:300]}"
    rec.update({"status": status, "note": note, "seconds": round(time.monotonic() - t0, 1), "usage": usage, "cost_usd": round(cost_usd(usage, model), 4),
                "report": report, "violations": bad, "raw": raw})
    with open(out_dir / "lead.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, sort_keys=True, default=str) + "\n")
    return rec
