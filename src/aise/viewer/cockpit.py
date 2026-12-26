"""Cockpit data layer: one run's log turned into per-bar arrays for the trading screen (COCKPIT_PLAN.md §8).

Pure presentation over the read-only log (UI-P1): no streamlit, no network, no write path. Every money and position
number the page shows is computed here and tested, never in the page. Index k is the k-th bar the run decided on; the
entry at k depends only on log records up to that bar, so the page shows the run "as of" any k by cutting the arrays
(UI-P2: nothing after the viewer clock is drawn). Only values logged with each decision are offered as chart lines.
"""
from __future__ import annotations

import csv
import json
import math
from pathlib import Path
from typing import Optional

import pandas as pd

from ..paths import DECLARATIONS, LOGS, ROOT
from . import narrate, smallville

ET = "America/New_York"
_cache: dict = {}

BRAIN = {"ma": "Moving-average rule", "chan": "Channel-breakout rule", "mom": "Momentum rule", "rev": "Reversal rule",
         "ml": "Single model", "ens": "Combined brain (trees + forest)"}
MODEL_NAME = {"gbt": "Boosted trees", "rf": "Random forest"}


def _num(x, nd: Optional[int] = None):
    """A finite float (optionally rounded) or None. NaN and infinity never reach the page (they are not valid JSON)."""
    if x is None or isinstance(x, bool):
        return None
    try:
        x = float(x)
    except (TypeError, ValueError):
        return None
    if math.isnan(x) or math.isinf(x):
        return None
    return round(x, nd) if nd is not None else x


def _records(path: Path) -> list[dict]:
    st = path.stat()
    key = (st.st_size, st.st_mtime_ns)
    hit = _cache.get(("recs", str(path)))
    if hit and hit[0] == key:
        return hit[1]
    recs = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                recs.append(json.loads(line))
            except ValueError:      # a half-written last line while the run is live
                break
    _cache[("recs", str(path))] = (key, recs)
    return recs


# ---------------------------------------------------------------- what each kind of brain puts on the screen ----------------

DATA_VERSION = 3      # bump when the shape of build()'s output changes, so a browser never reuses an older copy of the same run


def family_of(rule_id: str) -> str:
    return (rule_id or "").split("_")[0]


def rule_spec(rule_id: str, p: Optional[dict]) -> dict:
    """How this run's rule is drawn: lines on the candles, the pane under the chart, the conditions ("the vote")."""
    p = p or {}
    fam = family_of(rule_id)
    spec = {"id": rule_id, "family": fam, "params": p, "name": BRAIN.get(fam, "Rule"), "text": narrate.describe_rule(rule_id, p) if rule_id else "",
            "lines": [], "context_lines": [], "pane": None, "conditions": [], "shade": "the rule wants to hold", "hold_bars": None}
    if fam == "ma":
        fast, slow = p.get("fast"), p.get("slow")
        spec["lines"] = [{"key": f"sma_{fast}", "label": f"{fast}-bar average", "tone": "a"}, {"key": f"sma_{slow}", "label": f"{slow}-bar average", "tone": "b"}]
        spec["pane"] = {"title": "Gap between the averages", "unit": "bp", "zero": True, "series": [{"key": "gap_bp", "label": "fast minus slow", "tone": "a", "style": "line"}]}
        spec["conditions"] = [{"key": "ma", "label": f"{fast}-bar average above the {slow}-bar average", "unit": "$", "sense": ">", "short": "Averages"}]
        spec["shade"] = "fast average above slow average"
    elif fam == "chan":
        n = int(p.get("n", 0))
        spec["lines"] = [{"key": f"hh_prev_{n}", "label": f"breakout line (highest high, {n} bars)", "tone": "a"},
                         {"key": f"ll_prev_{max(1, n // 2)}", "label": f"exit line (lowest low, {max(1, n // 2)} bars)", "tone": "b"}]
        spec["conditions"] = [{"key": "breakout", "label": "close above the breakout line", "unit": "$", "sense": ">", "short": "Breakout"},
                              {"key": "floor", "label": "close not below the exit line", "unit": "$", "sense": ">=", "short": "Floor"}]
    elif fam == "mom":
        L = p.get("lookback")
        spec["lines"] = [{"key": "ref", "label": f"price {L} bars ago", "tone": "a"}]
        spec["pane"] = {"title": f"Change over the last {L} bars", "unit": "bp", "zero": True, "series": [{"key": "ret_bp", "label": "change", "tone": "a", "style": "line"}]}
        spec["conditions"] = [{"key": "mom", "label": f"price higher than {L} bars ago", "unit": "$", "sense": ">", "short": "Momentum"}]
        spec["hold_bars"] = p.get("hold")
    elif fam == "rev":
        L = p.get("lookback")
        spec["pane"] = {"title": f"Change over the last {L} bars vs the drop it needs", "unit": "bp", "zero": True,
                        "series": [{"key": "ret_bp", "label": "change", "tone": "a", "style": "line"}, {"key": "thr_bp", "label": "drop needed", "tone": "a", "style": "threshold"}]}
        spec["conditions"] = [{"key": "rev", "label": "drop bigger than the threshold", "unit": "bp", "sense": "<", "short": "Drop"}]
        spec["hold_bars"] = p.get("hold")
    elif fam == "ml":
        m = MODEL_NAME.get(p.get("model"), "Model")
        spec["name"] = f"Single model ({m.lower()})"
        spec["context_lines"] = [{"key": "sma_20", "label": "20-bar average (a model input)", "tone": "c"}, {"key": "sma_100", "label": "100-bar average (a model input)", "tone": "d"},
                                 {"key": "vwap", "label": "today's average traded price (a model input)", "tone": "e"}]
        spec["pane"] = {"title": "Model confidence", "help": "The model's chance that the next hour beats the trading cost", "unit": "%", "zero": False,
                        "series": [{"key": "p", "label": m, "tone": "a", "style": "line"}, {"key": "thr", "label": "needs", "tone": "a", "style": "threshold"}]}
        spec["conditions"] = [{"key": "model", "label": f"{m} confidence", "unit": "%", "sense": ">=", "short": "Model"}]
        spec["shade"] = "confidence beat the threshold"
        spec["hold_bars"] = p.get("hold")
    elif fam == "ens":
        hours = "two hours" if int(p.get("hold", 12)) == 24 else "hour"
        spec["context_lines"] = [{"key": "sma_20", "label": "20-bar average (a model input)", "tone": "c"}, {"key": "sma_100", "label": "100-bar average (a model input)", "tone": "d"}]
        spec["pane"] = {"title": "Model confidence", "help": f"Each model's chance that the next {hours} beats the trading cost", "unit": "%", "zero": False,
                        "series": [{"key": "gbt_p", "label": "Trees", "tone": "a", "style": "line"}, {"key": "gbt_thr", "label": "needs", "tone": "a", "style": "threshold"},
                                   {"key": "rf_p", "label": "Forest", "tone": "b", "style": "line"}, {"key": "rf_thr", "label": "needs", "tone": "b", "style": "threshold"}],
                        "strip": {"key": "cost_ok", "label": "cost low enough"}}
        spec["conditions"] = [{"key": "gbt", "label": "Boosted trees confidence", "unit": "%", "sense": ">=", "short": "Trees"},
                              {"key": "rf", "label": "Random forest confidence", "unit": "%", "sense": ">=", "short": "Forest"},
                              {"key": "cost", "label": "Trading cost (round trip)", "unit": "bp", "sense": "<=", "short": "Cost"}]
        spec["shade"] = "both models agreed and the cost was low"
        spec["hold_bars"] = p.get("hold")
    return spec


def near(value, needed, met, unit: str, sense: str) -> Optional[float]:
    """How far along one condition is, 0 to 100, for the "how close to buying" meter. 100 only when the condition is met.
    Display only: it is the logged value set against the logged need, and it never feeds a decision.
    A price against a line ("$") reads empty when it is 1% or more away; everything else is value as a share of what it needs."""
    if value is None or needed is None or met is None:
        return None
    if met:
        return 100.0
    if unit == "$":
        x = (1 - abs(value / needed - 1) * 100) * 100 if needed else 0.0
    elif sense == "<=":
        x = needed / value * 100 if value > 0 else 0.0
    else:
        x = value / needed * 100 if needed else 0.0
    return round(max(0.0, min(99.0, x)), 1)


def analyse(fam: str, p: dict, f: dict, signal: int) -> dict:
    """One decision's logged features -> what the screen shows for that bar. Nothing here is a new calculation of the rule:
    it only rearranges numbers the engine stored (plus two unit changes: a ratio shown in bp, a probability shown in %)."""
    out = {"pane": {}, "ov": {}, "cond": {}, "yes": bool(signal)}
    close = _num(f.get("close"))

    def cond(key, value, needed, met):
        out["cond"][key] = (_num(value, 4), _num(needed, 4), None if value is None or needed is None else bool(met))

    if fam == "ma":
        fa, sl = _num(f.get(f"sma_{p.get('fast')}")), _num(f.get(f"sma_{p.get('slow')}"))
        ok = fa is not None and sl is not None
        out["pane"]["gap_bp"] = _num((fa / sl - 1) * 1e4, 2) if ok and sl else None
        cond("ma", fa, sl, ok and fa > sl)
        out["yes"] = bool(ok and fa > sl)
    elif fam == "chan":
        n = int(p.get("n", 0))
        hh, ll = _num(f.get(f"hh_prev_{n}")), _num(f.get(f"ll_prev_{max(1, n // 2)}"))
        cond("breakout", close, hh, close is not None and hh is not None and close > hh)
        cond("floor", close, ll, close is not None and ll is not None and close >= ll)
    elif fam == "mom":
        r = _num(f.get(f"ret_{p.get('lookback')}"))
        ref = close / math.exp(r) if (r is not None and close is not None) else None
        out["pane"]["ret_bp"] = _num(r * 1e4, 2) if r is not None else None
        out["ov"]["ref"] = _num(ref, 4)
        cond("mom", close, ref, r is not None and r > 0)
    elif fam == "rev":
        L, kk = p.get("lookback") or 1, p.get("k") or 1.0
        r, vol = _num(f.get(f"ret_{L}")), _num(f.get("vol1_prev60"))
        thr = -float(kk) * vol * math.sqrt(float(L)) if vol is not None else None
        out["pane"]["ret_bp"] = _num(r * 1e4, 2) if r is not None else None
        out["pane"]["thr_bp"] = _num(thr * 1e4, 2) if thr is not None else None
        cond("rev", r * 1e4 if r is not None else None, thr * 1e4 if thr is not None else None, r is not None and thr is not None and r < thr)
    elif fam == "ml":
        pr, th = _num(f.get("ml_probability")), _num(f.get("ml_threshold"))
        out["pane"]["p"] = _num(pr * 100, 2) if pr is not None else None
        out["pane"]["thr"] = _num(th * 100, 2) if th is not None else None
        cv = _num((f.get("ml_inputs") or {}).get("close_vwap"))
        if cv is not None and close is not None and cv > -1:
            out["ov"]["vwap"] = _num(close / (1 + cv), 4)
        met = pr is not None and th is not None and pr >= th
        cond("model", pr * 100 if pr is not None else None, th * 100 if th is not None else None, met)
        out["yes"] = bool(met)
    elif fam == "ens":
        for name in ("gbt", "rf"):
            m = f.get(f"ens_{name}") or {}
            pr, th = _num(m.get("probability")), _num(m.get("threshold"))
            out["pane"][f"{name}_p"] = _num(pr * 100, 2) if pr is not None else None
            out["pane"][f"{name}_thr"] = _num(th * 100, 2) if th is not None else None
            cond(name, pr * 100 if pr is not None else None, th * 100 if th is not None else None, bool(m.get("agrees")))
        cost, cap = _num(f.get("ens_cost_bp")), _num(f.get("ens_max_cost_bp"))
        out["pane"]["cost_ok"] = None if cost is None else (1 if f.get("ens_cost_ok") else 0)
        cond("cost", cost, cap, bool(f.get("ens_cost_ok")))
        out["yes"] = bool(f.get("ens_entry_now"))
    return out


# ---------------------------------------------------------------- the run as arrays -----------------------------------------

def build(run_id: str, root: Path = LOGS) -> dict:
    path = Path(root) / run_id / "events.jsonl"
    if not path.exists():
        return {"run_id": run_id, "error": "no such run"}
    st = path.stat()
    key = (st.st_size, st.st_mtime_ns)
    hit = _cache.get(("build", str(path)))
    if hit and hit[0] == key:
        return hit[1]
    d = smallville._parse(path)
    out, aux = _assemble(run_id, d, _records(path))
    _cache[("build", str(path))] = (key, out, aux)
    return out


def _aux(run_id: str, root: Path) -> dict:
    build(run_id, root)
    hit = _cache.get(("build", str(Path(root) / run_id / "events.jsonl")))
    return hit[2] if hit else {"seq_k": {}, "dec_k": {}}


def _assemble(run_id: str, d: dict, recs: list[dict]) -> tuple[dict, dict]:
    qty = float(d.get("qty") or 1)
    # pass 1: the clock (one entry per bar the run decided on) and the bar index of every record
    bar_times: list[str] = []
    k_of: dict[str, int] = {}
    track = "5min"
    for r in recs:
        if r["record_type"] == "decision":
            bt = r["payload"]["bar_time"]
            track = r["payload"].get("track", track)
            if bt not in k_of:
                k_of[bt] = len(bar_times)
                bar_times.append(bt)
    n = len(bar_times)
    seq_k: dict[int, int] = {}
    dec_k: dict[str, int] = {}
    cur = 0
    for r in recs:
        t, p = r["record_type"], r["payload"]
        if t == "decision":
            cur = k_of[p["bar_time"]]
            dec_k[r["record_id"]] = cur
            seq_k[r["seq"]] = cur
        elif t == "execution" and p.get("order_type") == "modeled_next_open" and str(p.get("fill_time")) in k_of:
            seq_k[r["seq"]] = k_of[str(p["fill_time"])]     # replay: the fill happens at the next bar's open
        else:
            seq_k[r["seq"]] = cur
    stamps = [pd.Timestamp(b) for b in bar_times]
    stamps = [t.tz_localize("UTC") if t.tzinfo is None else t for t in stamps]
    et = [t.tz_convert(ET) for t in stamps]
    clock = {"iso": [t.isoformat() for t in stamps],
             "ts": [int(t.tz_localize(None).value // 10**9) for t in et],          # Eastern wall-clock seconds, so the chart axis reads in ET
             "et": [t.strftime("%H:%M") if track != "daily" else t.strftime("%b %-d") for t in et],
             "day": [t.strftime("%a %b %-d") for t in et]}

    # pass 2: per-stock arrays from the decisions
    rule_id, params = d.get("rule_id") or "", {}
    for r in recs:
        if r["record_type"] == "decision":
            mv = r["payload"].get("module_versions") or {}
            rule_id, params = mv.get("rule") or rule_id, mv.get("params") or {}
            break
    spec = rule_spec(rule_id, params)
    fam = spec["family"]
    cond_unit = {c["key"]: (c["unit"], c["sense"]) for c in spec["conditions"]}
    syms: dict[str, dict] = {}
    order: list[str] = list(d.get("symbols") or [])
    has_ohlc = False
    market_mood: list = [None] * n

    def slot(s: str) -> dict:
        if s not in syms:
            syms[s] = {k: [None] * n for k in ("o", "h", "l", "c", "v", "action", "reason", "signal", "yes", "met", "id", "text", "mood",
                                               "pos", "entry", "be", "open", "open_pct", "real", "total", "chg", "entry_k")}
            syms[s].update({"ov": {}, "pane": {}, "cond": {c["key"]: {"value": [None] * n, "needed": [None] * n, "met": [None] * n, "near": [None] * n} for c in spec["conditions"]}})
            if s not in order:
                order.append(s)
        return syms[s]

    for r in recs:
        if r["record_type"] != "decision":
            continue
        p = r["payload"]
        k, A = k_of[p["bar_time"]], slot(p["symbol"])
        f, ctx = p.get("features") or {}, p.get("context") or {}
        bar = ctx.get("bar") or {}
        A["c"][k] = _num(f.get("close"), 4)
        A["o"][k], A["h"][k], A["l"][k], A["v"][k] = _num(bar.get("o"), 4), _num(bar.get("h"), 4), _num(bar.get("l"), 4), _num(bar.get("v"), 0)
        has_ohlc = has_ohlc or A["o"][k] is not None
        A["action"][k], A["reason"][k], A["signal"][k], A["id"][k] = p.get("action"), p.get("reason_code"), int(p.get("signal") or 0), r["record_id"]
        A["text"][k] = narrate.decision_text(p)[0].split(": ", 1)[-1]
        g = ctx.get("regime") or {}
        A["mood"][k] = g.get("stock")
        if g.get("market"):
            market_mood[k] = g["market"]
        for name, val in f.items():
            if name.startswith(("sma_", "hh_prev_", "ll_prev_")) and val is not None:
                A["ov"].setdefault(name, [None] * n)[k] = _num(val, 4)
        a = analyse(fam, params, f, int(p.get("signal") or 0))
        for name, val in a["ov"].items():
            A["ov"].setdefault(name, [None] * n)[k] = val
        for name, val in a["pane"].items():
            A["pane"].setdefault(name, [None] * n)[k] = val
        mets = []
        for ck, (val, need, met) in a["cond"].items():
            if ck in A["cond"]:
                A["cond"][ck]["value"][k], A["cond"][ck]["needed"][k], A["cond"][ck]["met"][k] = val, need, met
                A["cond"][ck]["near"][k] = near(val, need, met, cond_unit[ck][0], cond_unit[ck][1])
                mets.append(bool(met))
        A["yes"][k] = 1 if a["yes"] else 0
        A["met"][k] = sum(mets) if mets else None

    # pass 3: positions and money, bar by bar, from the display events (orders, finished trades, halts)
    by_k: list[list] = [[] for _ in range(n)]
    events_out = []
    for e in d["events"]:
        k = min(max(seq_k.get(e["seq"], n - 1), 0), max(n - 1, 0))
        if n:
            by_k[k].append(e)
        eo = {x: v for x, v in e.items() if x not in ("detail", "t", "bar_iso", "position_before", "signal", "reason", "close", "seq")}
        eo["k"] = k
        events_out.append(eo)
    P = {x: [None] * n for x in ("net", "net_pct", "hold", "hold_pct", "costs", "open", "realized", "exposure", "trades", "held", "base")}
    held: dict[str, dict] = {}
    mark: dict[str, float] = {}
    base: dict[str, float] = {}
    real_sym: dict[str, float] = {}
    realized = costs = 0.0
    trades, markers = [], []
    day_first: dict[str, tuple] = {}          # stock -> (day label, first price of that day) for "change since the day's first bar"
    for k in range(n):
        for s, A in syms.items():
            if A["c"][k] is not None:
                mark[s] = A["c"][k]
                base.setdefault(s, A["c"][k])
                if day_first.get(s, ("",))[0] != clock["day"][k]:
                    day_first[s] = (clock["day"][k], A["o"][k] if A["o"][k] is not None else A["c"][k])
                A["chg"][k] = (A["c"][k] / day_first[s][1] - 1) * 100 if day_first[s][1] else None
        for e in by_k[k]:
            kind, s = e["kind"], e.get("symbol")
            if kind == "order":
                costs += e.get("cost_usd") or 0.0
                ok = e.get("status") != "cancelled_unfilled" and e.get("px")
                if ok and e.get("side") == "BUY":
                    held[s] = {"px": float(e["px"]), "cost": float(e.get("cost_usd") or 0.0), "k": k}
                    markers.append({"k": k, "symbol": s, "kind": "buy", "px": float(e["px"]), "text": e["text"], "id": e.get("decision_id")})
                elif ok and e.get("side") == "SELL":
                    held.pop(s, None)
                    markers.append({"k": k, "symbol": s, "kind": "sell", "px": float(e["px"]), "text": e["text"], "id": e.get("decision_id")})
            elif kind == "trade":
                realized += e["net_usd"]
                real_sym[s] = real_sym.get(s, 0.0) + e["net_usd"]
                trades.append({**{x: e.get(x) for x in ("symbol", "entry_px", "exit_px", "qty", "gross_usd", "cost_usd", "net_usd", "net_pct", "why", "entry_et", "exit_et",
                                                        "entry_decision_id", "exit_decision_id", "regime")},
                               "exit_k": k, "entry_k": dec_k.get(e.get("entry_decision_id"))})
            elif kind == "check" and not e.get("passed"):
                markers.append({"k": k, "symbol": s, "kind": "halt" if e["sev"] == "bad" else "blocked", "text": e["text"], "id": e.get("decision_id")})
            elif kind == "reconcile" and not e.get("ok"):
                markers.append({"k": k, "symbol": None, "kind": "halt" if e["sev"] == "bad" else "problem", "text": e["text"]})
            elif kind == "breaker" or (kind == "problem" and e["text"].startswith(("Closed everything", "HALTED"))):
                held.clear()
                markers.append({"k": k, "symbol": None, "kind": "halt", "text": e["text"]})
            elif kind == "problem":
                markers.append({"k": k, "symbol": s, "kind": "problem", "text": e["text"]})
            elif kind == "bar" and e["sev"] == "warn":
                markers.append({"k": k, "symbol": None, "kind": "late", "text": e["text"]})
            elif kind == "status" or (kind == "info" and e["text"].startswith("Operator command")):
                markers.append({"k": k, "symbol": None, "kind": "operator", "text": e["text"]})
        open_total = exposure = 0.0
        for s, A in syms.items():
            h = held.get(s)
            A["pos"][k] = 1 if h else 0
            A["real"][k] = A["total"][k] = real_sym.get(s, 0.0)
            if h:
                op = (mark.get(s, h["px"]) - h["px"]) * qty - h["cost"]
                A["entry"][k], A["be"][k], A["open"][k], A["entry_k"][k] = h["px"], h["px"] + 2 * h["cost"] / qty, op, h["k"]
                A["open_pct"][k] = op / (h["px"] * qty) * 100 if h["px"] else None
                A["total"][k] = real_sym.get(s, 0.0) + op
                open_total += op
                exposure += h["px"] * qty
        base_sum = sum(v * qty for v in base.values())
        hold = sum((mark[s] - base[s]) * qty for s in base)
        net = realized + open_total
        P["net"][k], P["open"][k], P["realized"][k], P["costs"][k], P["hold"][k] = net, open_total, realized, costs, hold
        P["net_pct"][k] = net / base_sum * 100 if base_sum else 0.0
        P["hold_pct"][k] = hold / base_sum * 100 if base_sum else 0.0
        P["exposure"][k], P["trades"][k], P["held"][k], P["base"][k] = exposure, len(trades), len(held), base_sum
    out = {"run_id": run_id, "kind": d["kind"], "mode": d["mode"], "friendly": d["friendly"], "dry": d["dry"], "qty": qty, "track": track,
           "has_ohlc": has_ohlc, "n_bars": n, "rule": spec, "clock": clock, "order": order, "symbols": syms, "portfolio": P, "market_mood": market_mood,
           "trades": trades, "markers": markers, "events": events_out, "log": d["log"], "totals": d["totals"], "halted": d["halted"],
           "etag": f"v{DATA_VERSION}-{d['log']['records']}-{d['log']['head']}"}
    return out, {"seq_k": seq_k, "dec_k": dec_k}


# ---------------------------------------------------------------- one decision's whole chain --------------------------------

def decision(run_id: str, dec_id: str, root: Path = LOGS) -> dict:
    """Everything behind one decision, in order: the bar, the rule's numbers, the safety checks, the order, the result."""
    path = Path(root) / run_id / "events.jsonl"
    if not path.exists():
        return {"error": "no such run"}
    b, aux = build(run_id, root), _aux(run_id, root)
    rec = next((r for r in _records(path) if r["record_type"] == "decision" and r["record_id"] == dec_id), None)
    if rec is None:
        return {"error": "no such decision"}
    p = rec["payload"]
    f, ctx = p.get("features") or {}, p.get("context") or {}
    k = aux["dec_k"].get(dec_id, 0)
    d = smallville._parse(path)
    pred = next((r["payload"] for r in _records(path) if r["record_type"] == "prediction" and r["payload"].get("decision_id") == dec_id), None)
    checks, orders = [], []
    for e in d["events"]:
        if e.get("decision_id") != dec_id:
            continue
        ek = aux["seq_k"].get(e["seq"], k)
        if e["kind"] == "check":
            subs = [{"name": x.get("name"), "ok": bool(x.get("ok")), "severity": x.get("severity"),
                     "phrase": (narrate.CHECK_HELP.get(x.get("name")) or ("", x.get("name", "").replace("_", " ")))[1] if x.get("ok") else narrate.check_phrase(x, {"side": e.get("side")})}
                    for x in (e.get("detail") or {}).get("checks") or []]
            checks.append({"k": ek, "et": e["et"], "stage": narrate.STAGE_LABEL.get(e.get("stage"), e.get("stage")), "passed": e["passed"], "sev": e["sev"], "text": e["text"], "subs": subs})
        elif e["kind"] == "order":
            orders.append({"k": ek, "et": e["et"], "text": e["text"], "side": e.get("side"), "px": e.get("px"), "status": e.get("status"), "dry": e.get("dry"),
                           "cost_bp": _num(e.get("cost_bp"), 2), "cost_usd": _num(e.get("cost_usd"), 4), "cost_est": e.get("cost_est")})
    trade = next((t for t in b["trades"] if dec_id in (t.get("entry_decision_id"), t.get("exit_decision_id"))), None)
    models = {name: {"probability": _num((f.get(f"ens_{name}") or {}).get("probability"), 4), "threshold": _num((f.get(f"ens_{name}") or {}).get("threshold"), 4),
                     "file_hash": ((f.get(f"ens_{name}") or {}).get("model_sha256") or "")[:12]} for name in ("gbt", "rf") if f.get(f"ens_{name}")}
    if f.get("ml_model"):
        models[f["ml_model"]] = {"probability": _num(f.get("ml_probability"), 4), "threshold": _num(f.get("ml_threshold"), 4), "file_hash": (f.get("ml_model_sha256") or "")[:12]}
    return {"id": dec_id, "k": k, "symbol": p.get("symbol"), "bar_et": b["clock"]["et"][k] if k < b["n_bars"] else "", "action": p.get("action"),
            "reason_code": p.get("reason_code"), "reason": narrate.REASONS.get(p.get("reason_code"), ""), "text": narrate.decision_text(p)[0],
            "numbers": {x: _num(v, 5) for x, v in f.items() if not isinstance(v, (dict, str, bool)) and v is not None},
            "inputs": {x: _num(v, 5) for x, v in (f.get("ml_inputs") or {}).items()}, "models": models, "mood": ctx.get("regime"),
            "bar": {"o": _num((ctx.get("bar") or {}).get("o"), 4), "h": _num((ctx.get("bar") or {}).get("h"), 4), "l": _num((ctx.get("bar") or {}).get("l"), 4),
                    "c": _num(f.get("close"), 4), "v": _num((ctx.get("bar") or {}).get("v"), 0)},
            "prediction": pred, "checks": checks, "orders": orders, "trade": trade,
            "trade_role": None if trade is None else ("entry" if trade.get("entry_decision_id") == dec_id else "exit"),
            "committed_at": rec["committed_at"], "available_at": rec["available_at"], "hash": rec["content_hash"][:16], "code": (rec.get("code_hash") or "")[:12]}


# ---------------------------------------------------------------- now: runner, console, market, limits ----------------------

def _carry_status(state: dict) -> dict:
    """Overnight carry for the screen: mode, envelope, today's calls, the runner's proposals for today and what is carried now. Read only."""
    from ..live import carry as CY

    today = pd.Timestamp.now(tz="America/New_York").strftime("%Y-%m-%d")
    cs = CY.carry_settings(state, today)
    props = {}
    try:
        js = json.loads((CY.CONSOLE_DIR / "carry_proposals.json").read_text())
        if js.get("day") == today:
            props = {k: {x: v.get(x) for x in ("carry", "why", "source", "nights", "stop_pct", "confidence")} for k, v in (js.get("proposals") or {}).items()}
    except (OSError, ValueError, AttributeError):
        props = {}
    led = CY.load_ledger(CY.LEDGER) or {}
    led_dry = CY.load_ledger(CY.LEDGER_DRY) or {}
    return {"mode": cs["mode"], "envelope": {k: getattr(cs["envelope"], k) for k in ("max_names", "max_nights", "min_stop_pct", "max_stop_pct", "max_notional")},
            "calls": cs["calls"], "proposals": props, "carried": sorted(k for k, v in led.items() if not v.get("intraday")),
            "carried_dry": sorted(k for k, v in led_dry.items() if not v.get("intraday")),
            "protected": sorted(k for k, v in led.items() if v.get("stop_id"))}


def status(run_id: Optional[str] = None, root: Path = LOGS) -> dict:
    """What is true right now. Reads the console's state and heartbeat files; writes nothing."""
    from ..live.console import read_heartbeat, read_state

    hb, state = read_heartbeat(), read_state()
    from ..live.owner import owner_state

    ow = owner_state(state)       # what the owner has asked for (live/owner.py enforces it); never raises on a damaged record
    out = {"console": {"status": state.get("status", "STOPPED"), "watchlist": state.get("watchlist", []), "halt_reason": state.get("halt_reason", ""),
                       "last_command": state.get("last_command"),
                       "owner": {"hold": sorted(ow.hold), "never_buy": sorted(ow.never_buy), "sell_now": [{"symbol": r.get("symbol"), "id": r.get("id")} for r in ow.sell_now],
                                 "buy_now": [{"symbol": r.get("symbol"), "id": r.get("id")} for r in ow.buy_now], "damaged": ow.corrupt},
                       "carry": _carry_status(state)},
           "runner": {"alive": bool(hb.get("alive")), "run_id": hb.get("run_id"), "dry_run": hb.get("dry_run"), "age_s": hb.get("age_s"), "status": hb.get("status"),
                      "held": hb.get("held") or []},
           "market": smallville.market_info(), "default_run": smallville.default_run(root), "trials": trials_used()}
    if run_id:
        path = Path(root) / run_id / "events.jsonl"
        if path.exists():
            s = smallville.snapshot(run_id, root, after=10**9)
            run = next((r["payload"] for r in _records(path)[:3] if r["record_type"] == "run"), {})
            cfg = run.get("config") or {}
            out.update({"run_id": run_id, "live": s.get("live"), "audit": s.get("audit"), "log": s.get("log"), "halted": s.get("halted"),
                        "limits": cfg.get("limits") or {}, "guard": cfg.get("guard") or {}, "feed": cfg.get("feed") or "iex", "entry": cfg.get("entry")})
    return out


def runs(root: Path = LOGS) -> list[dict]:
    """Runs for the picker, newest first, with the brain, the audit verdict and the pretend result when known."""
    hist = {}
    idx = ROOT / "run_history" / "index.jsonl"
    if idx.exists():
        for line in idx.read_text().splitlines():
            try:
                j = json.loads(line)
                hist[j["run_id"]] = j
            except ValueError:
                continue
    out = []
    for rid in smallville.runs_for_page(root):
        rule = None
        try:
            with open(Path(root) / rid / "events.jsonl") as f:
                first = json.loads(f.readline() or "{}")
            rule = ((first.get("payload") or {}).get("config") or {}).get("rule")
        except (OSError, ValueError):
            pass
        a = smallville.audit_info(Path(root) / rid, -1)
        h = hist.get(rid, {})
        out.append({"run_id": rid, "friendly": smallville.friendly(rid, root), "kind": smallville.run_kind(rid), "rule": rule or h.get("rule"),
                    "live": smallville.live_runner_is(rid), "audit": a["verdict"] if a else None, "net_usd": _num(h.get("pretend_net_usd"), 2), "trades": h.get("trades")})
    return out


def rules() -> list[dict]:
    """Every rule the sandbox can run, in plain English, with how it tested (from the stored result cards). No model is loaded."""
    hit = _cache.get("rules")
    if hit:
        return hit
    tested = {}
    for name in ("result_cards_A_5min.csv", "result_cards_A_5min_ml.csv", "result_cards_A_5min_ens.csv"):
        p = DECLARATIONS / "results" / name
        if p.exists():
            with open(p, newline="") as f:
                for row in csv.DictReader(f):
                    tested[row["rule_id"]] = {"net_bp_day": _num(row.get("mean_net_daily_bp"), 2), "passed": str(row.get("passes_pre_sealed_items")).lower() == "true"}
    from ..engine.rules import declared_family

    found = []
    try:
        from ..ml.rules_ens import ens_family

        found += [("Combined brain", r) for r in ens_family()]
    except Exception:  # noqa: BLE001  (model files missing: the group is simply not offered)
        pass
    try:
        from ..ml.rules_ml import ml_family

        found += [("Single model", r) for r in ml_family()]
    except Exception:  # noqa: BLE001
        pass
    found += [("Simple rules", r) for r in declared_family()]
    out = [{"id": r.rule_id, "group": g, "name": rule_spec(r.rule_id, r.params)["name"], "text": narrate.describe_rule(r.rule_id, r.params), "tested": tested.get(r.rule_id)}
           for g, r in found]
    _cache["rules"] = out
    return out


def trials_used() -> dict:
    """Trials counted so far per track, read-only from the registry (the honesty line: budget 300 per track)."""
    import sqlite3

    from ..paths import REGISTRY

    db = REGISTRY / "registry.sqlite"
    if not db.exists():
        return {}
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        try:
            return {str(t): int(c) for t, c in con.execute("SELECT track, COUNT(*) FROM trials GROUP BY track")}
        finally:
            con.close()
    except sqlite3.Error:
        return {}


def help_content() -> dict:
    """The safety-check guide and the hard limits, in plain English (same source as the Help page)."""
    return {"checks": [{"name": k.replace("_", " "), "when": v[0], "asks": v[1], "if_fails": v[2], "type": "skip this order" if v[3] == "soft" else "halt everything"}
                       for k, v in narrate.CHECK_HELP.items()],
            "breakers": sorted(set(narrate.BREAKERS.values()))}
