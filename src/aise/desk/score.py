"""Scoring the analyst's plans after the bars exist (DESK_BUILD_BRIEF 0.3 step 2, B6 shadow books).

Same convention as the engine: decide at a bar's close, fill at the NEXT bar's open, exit decisions are taken at a bar's close
and filled at the next open, no entry at a bar opening in the last 10 minutes, forced exit at the bar opening 5 minutes before
the close. Costs: the measured half-spread (bp) at the price and time of each fill, charged on both sides.

Honest simplifications, stated on the scoreboard too:
- The engine has no intrabar fills. A target or stop counts when a bar CLOSES at or beyond it, and the exit is filled at the next open.
- A limit entry price from the plan fills at the next open only if that open is at or below the limit. Otherwise "not filled".
- The analyst never sees these results; nothing here changes an order.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Optional

import numpy as np
import pandas as pd

from ..costs.schedule import CostSchedule
from ..engine.vectorized import ENTRY_CUTOFF_BEFORE_CLOSE, FORCED_EXIT_BEFORE_CLOSE

BAR = pd.Timedelta(minutes=5)
ML_HOLD_BARS = 12            # the ML rules hold one hour (module_versions.params.hold in the decision log)
MIN_SESSIONS_FOR_COMPARISON = 300


@dataclass
class TradeResult:
    status: str                      # scored | not_filled | cutoff | no_bars | pending
    exit_reason: Optional[str] = None  # target | stop | time | forced | hold
    entry_t: Optional[str] = None
    entry_px: Optional[float] = None
    exit_t: Optional[str] = None
    exit_px: Optional[float] = None
    gross_bp: Optional[float] = None
    cost_bp: Optional[float] = None
    net_bp: Optional[float] = None

    def as_dict(self) -> dict:
        return {k: v for k, v in asdict(self).items() if v is not None}


def _cost_bp(schedule: CostSchedule, price: float, t: pd.Timestamp) -> float:
    return float(schedule.per_bar_bp(np.array([price]), pd.DatetimeIndex([t]), "5min")[0])


def _done(entry_t, entry_px, exit_t, exit_px, reason, schedule) -> TradeResult:
    gross = (exit_px / entry_px - 1.0) * 1e4
    cost = _cost_bp(schedule, entry_px, entry_t) + _cost_bp(schedule, exit_px, exit_t)
    return TradeResult("scored", reason, str(entry_t), round(entry_px, 4), str(exit_t), round(exit_px, 4), round(gross, 3), round(cost, 3), round(gross - cost, 3))


def simulate_plan(bars: pd.DataFrame, asof: pd.Timestamp, *, close: pd.Timestamp, schedule: CostSchedule, target: Optional[float] = None,
                  stop: Optional[float] = None, limit_minutes: Optional[int] = None, entry_limit: Optional[float] = None,
                  hold_bars: Optional[int] = None) -> TradeResult:
    """One long trade decided at `asof` (the close of the decision bar). Give target/stop/limit_minutes for the analyst's plan,
    or hold_bars for the ML's fixed hold. `bars`: columns t (bar OPEN, UTC), o, c; must reach the day's close or the result is "pending"."""
    asof = pd.Timestamp(asof)
    b = bars[bars["t"] >= asof].reset_index(drop=True)
    if b.empty or pd.Timestamp(b["t"].iloc[0]) != asof:
        return TradeResult("no_bars")                       # the next bar does not exist (yet)
    entry_t, entry_px = pd.Timestamp(b["t"].iloc[0]), float(b["o"].iloc[0])
    if entry_t >= close - ENTRY_CUTOFF_BEFORE_CLOSE:
        return TradeResult("cutoff")
    if entry_limit is not None and entry_px > float(entry_limit):
        return TradeResult("not_filled")
    forced_open = close - FORCED_EXIT_BEFORE_CLOSE
    n = len(b)
    for j in range(n):
        nxt_open_t = pd.Timestamp(b["t"].iloc[j]) + BAR
        if j + 1 >= n:
            return TradeResult("pending")                   # the bar we would exit on does not exist (yet)
        c = float(b["c"].iloc[j])
        reason = None
        if hold_bars is not None:
            if j + 1 >= hold_bars:
                reason = "hold"
        else:
            if stop is not None and c <= stop:
                reason = "stop"
            elif target is not None and c >= target:
                reason = "target"
            elif limit_minutes and (nxt_open_t - entry_t) >= pd.Timedelta(minutes=int(limit_minutes)):
                reason = "time"
        if nxt_open_t >= forced_open:
            reason = reason or "forced"
        if reason:
            return _done(entry_t, entry_px, nxt_open_t, float(b["o"].iloc[j + 1]), reason, schedule)
    return TradeResult("pending")


# ---------------------------------------------------------------- scoring sessions from the log
def _plan_of(row) -> Optional[dict]:
    import json

    return json.loads(row["plan_json"]) if row["plan_json"] else None


def score_pending(log, history, *, schedule: CostSchedule, now: Optional[pd.Timestamp] = None, calendar=None, settle_minutes: int = 20) -> dict:
    """Score every closed session that has something to score and whose trading day is over. Insert only.
    `history.bars_5min(symbol, asof)` supplies bars; the calendar supplies the real close (early closes)."""
    import json

    from ..data.calendar import TradingCalendar

    cal = calendar or TradingCalendar()
    now = pd.Timestamp.now(tz="UTC") if now is None else pd.Timestamp(now)
    log.db.row_factory = __import__("sqlite3").Row
    rows = log.db.execute("""SELECT s.*, c.kind AS ckind, c.ml_bought AS ml_bought FROM sessions s LEFT JOIN session_ctx c ON c.session_id=s.id
                             LEFT JOIN outcomes o ON o.session_id=s.id WHERE s.status IS NOT NULL AND s.mode='shadow' AND o.session_id IS NULL ORDER BY s.id""").fetchall()
    log.db.row_factory = None
    out = {"scored": 0, "pending": 0, "nothing_to_score": 0, "no_bars": 0}
    by_day: dict[tuple[str, str], pd.DataFrame] = {}
    for r in rows:
        plan = _plan_of(r)
        buy = bool(plan and plan.get("action") == "buy")
        ml_bought = bool(r["ml_bought"])
        if not buy and not ml_bought:
            out["nothing_to_score"] += 1
            continue
        asof = pd.Timestamp(r["asof_utc"])
        asof = asof.tz_localize("UTC") if asof.tzinfo is None else asof.tz_convert("UTC")
        day = asof.tz_convert("America/New_York").normalize().tz_localize(None)
        if not cal.is_trading_day(day):
            out["no_bars"] += 1
            continue
        _, close = cal.session(day)
        if now < close + pd.Timedelta(minutes=settle_minutes):
            out["pending"] += 1                              # the day is not over: bars after the decision do not all exist yet
            continue
        key = (r["symbol"], day.strftime("%Y-%m-%d"))
        if key not in by_day:
            by_day[key] = history.bars_5min(r["symbol"], close + pd.Timedelta(minutes=1))
        bars = by_day[key]
        pr = ml = me = None
        if buy:
            pr = simulate_plan(bars, asof, close=close, schedule=schedule, target=float(plan["target_price"]), stop=float(plan["stop_price"]),
                               limit_minutes=int(plan["time_limit_minutes"]), entry_limit=plan.get("entry_price"))
            if ml_bought:
                me = simulate_plan(bars, asof, close=close, schedule=schedule, target=float(plan["target_price"]), stop=float(plan["stop_price"]),
                                   limit_minutes=int(plan["time_limit_minutes"]))
        if ml_bought:
            ml = simulate_plan(bars, asof, close=close, schedule=schedule, hold_bars=ML_HOLD_BARS)
        results = [x for x in (pr, ml, me) if x is not None]
        if any(x.status in ("pending", "no_bars") for x in results):
            out["no_bars" if any(x.status == "no_bars" for x in results) else "pending"] += 1
            continue
        log.add_outcome(r["id"], schedule=schedule.name, plan=pr.as_dict() if pr else None, ml=ml.as_dict() if ml else None, mlentry=me.as_dict() if me else None)
        out["scored"] += 1
    return out


# ---------------------------------------------------------------- the scoreboard
def _mean(xs: list[float]) -> Optional[float]:
    return float(np.mean(xs)) if xs else None


def build_scoreboard(db) -> dict:
    """Numbers for DESK_SCOREBOARD.md from a connection to desk.sqlite (read-only is enough)."""
    import json

    db.row_factory = __import__("sqlite3").Row
    rows = db.execute("""SELECT s.id, s.symbol, s.status, s.plan_json, s.run_id, c.kind AS ckind, COALESCE(c.ml_bought,0) AS ml_bought,
                                o.plan_net_bp, o.ml_net_bp, o.mlentry_net_bp, o.plan_json AS oplan, o.session_id AS scored
                         FROM sessions s LEFT JOIN session_ctx c ON c.session_id=s.id LEFT JOIN outcomes o ON o.session_id=s.id
                         WHERE s.status IS NOT NULL AND s.mode='shadow' ORDER BY s.id""").fetchall()
    trig = db.execute("SELECT kind, outcome, COUNT(*) n FROM triggers GROUP BY kind, outcome").fetchall()
    db.row_factory = None
    n = len(rows)
    plans = [(r, json.loads(r["plan_json"]) if r["plan_json"] else None) for r in rows]
    buys = [r for r, p in plans if p and p.get("action") == "buy"]
    passes = [r for r, p in plans if p and p.get("action") == "pass"]
    no_plan = [r for r, p in plans if not p]
    ml_buy = [(r, p) for r, p in plans if r["ml_bought"]]
    agree = sum(1 for r, p in ml_buy if p and p.get("action") == "buy")
    judged = sum(1 for r, p in ml_buy if p)
    scored = [r for r in rows if r["scored"] is not None]
    mlr = [r for r in scored if r["ml_bought"]]

    def book(vals):
        v = [x for x in vals if x is not None]
        return {"trades": len(v), "mean_net_bp": _mean(v), "total_net_bp": float(np.sum(v)) if v else None}

    books = {
        "ml_only": book([r["ml_net_bp"] for r in mlr]),
        "ml_plus_veto": book([r["ml_net_bp"] for r, p in ((r, json.loads(r["plan_json"]) if r["plan_json"] else None) for r in mlr) if not (p and p.get("action") == "pass")]),
        "ml_entry_llm_plan": book([r["mlentry_net_bp"] for r in mlr if r["mlentry_net_bp"] is not None]),
        "analyst_plan": book([r["plan_net_bp"] for r in scored if r["plan_net_bp"] is not None]),
    }
    return {"sessions": n, "buys": len(buys), "passes": len(passes), "no_plan": len(no_plan), "ml_buy_sessions": len(ml_buy), "ml_judged": judged, "agree": agree,
            "scored": len(scored), "books": books, "enough": n >= MIN_SESSIONS_FOR_COMPARISON,
            "triggers": {f"{k}/{o}": c for k, o, c in trig}}


def scoreboard_markdown(sb: dict, *, generated: str, schedule_name: str) -> str:
    def f(x, d=1):
        return "—" if x is None else f"{x:+.{d}f}"

    enough = sb["enough"]
    nd = f"not enough data ({sb['sessions']} of {MIN_SESSIONS_FOR_COMPARISON} sessions)"
    L = [f"# Desk scoreboard (generated {generated})", "",
         "**Shadow mode.** The analyst changes no decision and no order. Paper only. Nothing here is evidence of skill until there is far more data.", "",
         "## What the analyst did", "",
         f"- Sessions reviewed: **{sb['sessions']}** (buy plans {sb['buys']}, passes {sb['passes']}, no plan because of a timeout, error or refusal {sb['no_plan']})",
         f"- Sessions on an ML buy: {sb['ml_buy_sessions']}; the analyst gave a verdict on {sb['ml_judged']} and agreed (also bought) on {sb['agree']}"
         + (f" ({100 * sb['agree'] / sb['ml_judged']:.0f}%)" if sb["ml_judged"] else ""),
         f"- Sessions with a result scored so far: {sb['scored']}",
         f"- Triggers: " + (", ".join(f"{k} {v}" for k, v in sorted(sb["triggers"].items())) or "none logged"), "",
         "## The four books (B6)", "",
         "Same fill model, same costs, same flagged trades. `ml_only`: what the ML's own one-hour hold made on every ML buy the analyst reviewed. "
         "`ml_plus_veto`: the same, minus the ones the analyst passed on. `ml_entry_llm_plan`: ML entry (next open) with the analyst's target, stop and time limit, on the ML buys it also wanted. "
         "`owner_calls`: **not built yet** (needs the \"my call\" button). `analyst_plan` (extra): the analyst's own plan as written, on every buy plan including routine looks.", "",
         "### Comparison", "",
         ("Differences between books: " + ("see the raw table below; this is still a small sample." if enough else f"**{nd}**. No book beats another until the sample is large (B6 asks for 500 reviewed trades with 150 vetoes).")), "",
         "### Raw results so far (descriptive only, not a comparison)", "",
         "| Book | Trades | Mean net, bp per trade | Total net, bp |", "|---|---|---|---|"]
    for name in ("ml_only", "ml_plus_veto", "ml_entry_llm_plan", "analyst_plan"):
        b = sb["books"][name]
        L.append(f"| {name} | {b['trades']} | " + (f(b["mean_net_bp"]) if enough else "not enough data") + f" | {f(b['total_net_bp'])} |")
    L += ["| owner_calls | not built | — | — |", "",
          "## How a plan is scored", "",
          "- Decide at a bar's close, fill at the next open (the engine's rule). No entry in the last 10 minutes; forced exit at 15:55 ET.",
          "- A target or stop counts when a bar closes at or beyond it; the exit fills at the next open. The engine has no intrabar fills.",
          "- A limit entry price fills only if the next open is at or below it; otherwise the plan is \"not filled\" and has no result.",
          f"- Costs: measured half-spread at each fill, both sides (schedule: {schedule_name}).",
          "- The ML's own result is its fixed one-hour hold from the same next open.", ""]
    return "\n".join(L)
