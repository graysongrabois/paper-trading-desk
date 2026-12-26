"""Turn market-mood tags into something future work can use: a compact ledger of sandbox trades by mood, a mood breakdown of every
stored backtest, and a short report that says what is (not) worth testing next.

Rules baked into the report so it cannot mislead:
  * Description, not evidence. Every cell is on the discovery period or on tiny sandbox samples.
  * Many cells means many chances for luck: backtest cells carry a Bonferroni-adjusted p over ALL cells shown; a cell is only called a
    "candidate worth declaring a test for" if it survives that AND has >= MIN_DAYS days AND is net-positive.
  * Sandbox cells with fewer than MIN_TRADES trades are shown greyed as "too few to say anything".
  * Anything promoted from this report must be declared first (mood rule fixed in advance), run through the noise audit and counted in K.
"""
from __future__ import annotations

import json
import math
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd

from . import regime as RG
from .paths import ROOT

HISTORY = ROOT / "run_history"
LEDGER = HISTORY / "regime_ledger.jsonl"
REPORT = HISTORY / "REGIME_REPORT.md"
BREAKDOWN = ROOT / "declarations" / "results" / "regime_breakdown_history.json"
MIN_TRADES, MIN_DAYS = 30, 60
MOODS = ["bullish", "sideways", "bearish"]


# ------------------------------------------------------------------------------ sandbox ledger (grows with every run)
def ledger_rows(doc: dict) -> list[dict]:
    """One compact row per closed trade of a run, with the mood it was bought in. `doc` is runexport.build()'s result."""
    run = doc["run"]
    rid = doc["document"]["run_id"]
    out = []
    for t in doc["trades"]:
        g = t.get("regime") or {}
        out.append({"run_id": rid, "kind": run.get("kind"), "rule": run.get("rule"), "symbol": t["symbol"], "entry_et": t.get("entry_et"),
                    "day": str(run.get("first_record", ""))[:10], "net_pct": round(float(t["net_pct"]), 4), "net_usd": round(float(t["net_usd"]), 4),
                    "cost_usd": round(float(t["cost_usd"]), 4), "why": t.get("why"), "market": g.get("market"), "stock": g.get("stock"),
                    "market_ret20": g.get("market_ret20"), "stock_ret20": g.get("stock_ret20"), "mood_def": g.get("definition"),
                    "mood_consistent": RG.check_consistent(g) if g else None})
    return out


def update_ledger(doc: dict, path: Path = LEDGER) -> int:
    """Idempotent: replaces this run's rows, keeps everyone else's."""
    rid = doc["document"]["run_id"]
    keep = [l for l in (path.read_text().splitlines() if path.exists() else []) if l.strip() and json.loads(l)["run_id"] != rid]
    new = ledger_rows(doc)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(keep + [json.dumps(r) for r in new]) + ("\n" if keep or new else ""))
    return len(new)


def sandbox_table(rows: list[dict]) -> list[dict]:
    cells = defaultdict(list)
    for r in rows:
        cells[(r["rule"], r["kind"], r["market"] or "unknown")].append(r)
    out = []
    for (rule, kind, mood), rs in sorted(cells.items()):
        x = np.array([r["net_pct"] for r in rs])
        out.append({"rule": rule, "kind": kind, "market_mood": mood, "trades": len(rs), "days": len({r["day"] for r in rs}), "mean_net_pct": float(x.mean()),
                    "win_rate": float((x > 0).mean()), "enough": len(rs) >= MIN_TRADES})
    return out


# ------------------------------------------------------------------------------ historical backtests by market mood
def market_mood_series(days: pd.DatetimeIndex) -> pd.Series:
    """Market mood (the label as of the PREVIOUS trading day) for each given day, from the Ken French market series."""
    from .data.factors import load_factors

    f = load_factors()
    idx = (1.0 + (f["mkt_rf"] + f["rf"])).cumprod()
    lab = RG.daily_labels(idx)["label"]
    prev = lab.shift(1)                                    # label known at the previous close
    return prev.reindex(days, method="ffill").map(lambda v: RG.WORDS.get(int(v)) if pd.notna(v) else None)


def _cell(x: pd.Series) -> dict:
    n = len(x)
    if n < 2:
        return {"days": n, "mean_bp": None, "t": None, "p": None}
    m, s = float(x.mean()), float(x.std(ddof=1))
    t = m / (s / math.sqrt(n)) if s > 0 else 0.0
    p = math.erfc(abs(t) / math.sqrt(2))                   # two-sided, normal approximation
    return {"days": n, "mean_bp": m * 1e4, "t": t, "p": p}


def backtest_breakdown(registry=None) -> dict:
    from .registry import Registry

    reg = registry or Registry()
    tr = reg.trials()
    tr = tr[tr.returns_path.notna() & (tr.tag != "AUDIT")]
    M = reg.returns_matrix(list(tr.trial_id))
    mood = market_mood_series(M.index)
    cells = []
    meta = tr.set_index("trial_id")
    for tid in M.columns:
        r = M[tid].dropna()
        for m in MOODS:
            sel = r[mood.reindex(r.index) == m]
            c = _cell(sel)
            cells.append({"trial_id": tid, "rule": meta.loc[tid, "rule_id"], "track": meta.loc[tid, "track"], "run": meta.loc[tid, "run_id"], "mood": m, **c})
    n_cells = sum(1 for c in cells if c["p"] is not None)
    for c in cells:
        c["p_bonferroni"] = None if c["p"] is None else min(1.0, c["p"] * n_cells)
        c["candidate"] = bool(c["p"] is not None and c["p_bonferroni"] < 0.05 and c["days"] >= MIN_DAYS and c["mean_bp"] > 0)
    mk = _market_context(mood)
    return {"generated_at": datetime.now(timezone.utc).isoformat(), "definition": RG.DEFINITION_ID, "n_cells": n_cells,
            "expected_false_hits_at_5pct": round(0.05 * n_cells, 1), "cells_p_below_0.05": sum(1 for c in cells if c["p"] is not None and c["p"] < 0.05),
            "candidates": [c for c in cells if c["candidate"]], "market_by_mood": mk, "cells": cells}


def _market_context(mood: pd.Series) -> dict:
    from .data.factors import load_factors

    f = load_factors().reindex(mood.index)
    r = (f["mkt_rf"] + f["rf"]).dropna()
    return {m: _cell(r[mood.reindex(r.index) == m]) for m in MOODS}


# ------------------------------------------------------------------------------ the report
def write_report(ledger_path: Path = LEDGER, out: Path = REPORT, backtest: Optional[dict] = None, write_json: bool = True) -> Path:
    rows = [json.loads(l) for l in ledger_path.read_text().splitlines() if l.strip()] if ledger_path.exists() else []
    sb = sandbox_table(rows)
    bt = backtest if backtest is not None else _safe_backtest()
    L = [f"# Market-mood report (auto-generated {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC)", "",
         f"Mood definition `{RG.DEFINITION_ID}`: Bullish / Bearish if the last 20 trading days moved more than +2% / -2%, else Sideways; a decision uses "
         "yesterday's label. **This is description, not evidence.** " + RG.stickiness_note(), "",
         "## How to use this report",
         "1. Look for a pattern in section 2 or 3. 2. If one stands out, do NOT act on it: write down the exact mood rule and the trade rule first "
         "(a new declaration), run the noise audit, then test it; it counts toward K (trials used so far are in BUILD_STATUS.md). "
         "3. If nothing stands out, that is the normal result: say so and move on.", ""]
    L += ["## 1. What the sandbox has recorded", f"{len(rows)} closed trades in the mood ledger (`run_history/regime_ledger.jsonl`), from "
          f"{len({r['run_id'] for r in rows})} run(s). Rehearsal and dry-run trades are pretend: 1 share, filled at the bar close, estimated costs.", ""]
    if sb:
        L += ["## 2. Sandbox trades by market mood", "| Rule | Run type | Market mood | Trades | Days | Mean net % per trade | Win rate | Usable? |", "|---|---|---|---|---|---|---|---|"]
        for c in sb:
            L.append(f"| {c['rule']} | {c['kind']} | {c['market_mood']} | {c['trades']} | {c['days']} | {c['mean_net_pct']:+.3f} | {c['win_rate']:.0%} | "
                     f"{'yes' if c['enough'] else f'too few (<{MIN_TRADES}), ignore'} |")
        L.append("")
    else:
        L += ["## 2. Sandbox trades by market mood", "No tagged trades yet. They appear after the next run that has market-mood tags (rehearsal or sandbox).", ""]
    if bt:
        L += ["## 3. Every stored backtest, split by market mood (discovery period, net of costs)",
              f"{bt['n_cells']} cells (trial x mood). By pure chance about {bt['expected_false_hits_at_5pct']} cells would show p < 0.05; "
              f"{bt['cells_p_below_0.05']} do, but the cells are strongly correlated (every long-only rule shares the same market moves), so that count overstates independent evidence. Candidates are cells that survive a Bonferroni correction over all {bt['n_cells']} cells, have >= {MIN_DAYS} days and are net-positive.", ""]
        mk = bt["market_by_mood"]
        L += ["The market itself by mood (mean daily return, bp): " + ", ".join(f"{m} {mk[m]['mean_bp']:+.1f} ({mk[m]['days']} days)" for m in MOODS if mk[m]["mean_bp"] is not None), ""]
        cand = bt["candidates"]
        if cand:
            L += ["**Candidates (hypotheses only):**", "| Trial | Track | Mood | Days | Mean net bp/day | p (Bonferroni) |", "|---|---|---|---|---|---|"]
            L += [f"| {c['rule']} | {c['track']} | {c['mood']} | {c['days']} | {c['mean_bp']:+.2f} | {c['p_bonferroni']:.3f} |" for c in cand]
        else:
            L += ["**Candidates: none.** No rule or model earns a net profit in any one market mood that survives correcting for the number of cells looked at."]
        best = sorted([c for c in bt["cells"] if c["p"] is not None and c["days"] >= MIN_DAYS], key=lambda c: -c["mean_bp"])[:5]
        L += ["", "Best five cells by mean net bp/day (for context, not candidates unless listed above):", "| Trial | Track | Mood | Days | Mean net bp/day | p (raw) |", "|---|---|---|---|---|---|"]
        L += [f"| {c['rule']} | {c['track']} | {c['mood']} | {c['days']} | {c['mean_bp']:+.2f} | {c['p']:.3f} |" for c in best]
        L.append("")
        if write_json:
            BREAKDOWN.parent.mkdir(parents=True, exist_ok=True)
            BREAKDOWN.write_text(json.dumps(bt, indent=1, default=str))
    L += ["## 4. When the better data plan arrives",
          "Switch the feed in one place (`LiveRegime(a, feed=...)` / `RegimeBook.from_alpaca(..., feed=...)`), re-measure the cost schedule, re-ingest bars, "
          "then re-run this report: the ledger keeps the old rows under their own run ids, so IEX-era and full-market-era results stay separable.", ""]
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(L))
    return out


def _safe_backtest() -> Optional[dict]:
    try:
        return backtest_breakdown()
    except Exception as e:  # noqa: BLE001
        return {"n_cells": 0, "expected_false_hits_at_5pct": 0, "cells_p_below_0.05": 0, "candidates": [], "market_by_mood": {m: {"mean_bp": None, "days": 0} for m in MOODS},
                "cells": [], "error": str(e)[:200]}


def refresh(doc: dict, backtest: bool = True) -> Path:
    """Called when a run ends: add its tagged trades to the ledger and rewrite the report."""
    update_ledger(doc)
    return write_report(backtest=None if backtest else {"n_cells": 0, "expected_false_hits_at_5pct": 0, "cells_p_below_0.05": 0, "candidates": [],
                                                       "market_by_mood": {m: {"mean_bp": None, "days": 0} for m in MOODS}, "cells": []}, write_json=backtest)
