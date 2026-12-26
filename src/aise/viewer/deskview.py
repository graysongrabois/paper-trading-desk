"""The cockpit's read side for the analyst desk: the sessions of a run, one session as a list of steps to replay, and history bars
for any symbol and window (so the chart can scroll back past the moment the run started, as far as the analyst did).

Read-only: the desk log is opened with SQLite's read-only mode, and the only network call is a bars request through the desk's
bars-only client. Nothing here can write the log, place an order or change a decision.
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any, Callable, Optional

import pandas as pd

from ..desk.analyst import cost_usd
from ..desk.desklog import DB, open_readonly
from ..desk.terminal import ET
from ..desk.watch import HEARTBEAT

BAR = pd.Timedelta(minutes=5)
HEARTBEAT_FRESH_S = 90
MAX_5MIN_SESSIONS = 35
MAX_DAILY_BARS = 420


def _j(s: Optional[str], default: Any = None) -> Any:
    try:
        return json.loads(s) if s else default
    except ValueError:
        return default


def _utc(s: str) -> pd.Timestamp:
    t = pd.Timestamp(s)
    return t.tz_localize("UTC") if t.tzinfo is None else t.tz_convert("UTC")


def et_sec(s) -> int:
    """Eastern wall-clock seconds, the unit the main chart's time axis uses (so the axis reads in New York time)."""
    return int(_utc(s).tz_convert(ET).tz_localize(None).value // 10**9)


def iso(s: str) -> str:
    return _utc(s).strftime("%Y-%m-%dT%H:%M:%SZ")


def _win(t, tf):
    """A window edge from the draw record in the chart's own unit: ET wall-clock seconds (5min) or 'YYYY-MM-DD' (daily)."""
    if not t:
        return None
    return t if tf == "daily" else et_sec(t)


def unalias(text: Any, aliases: dict) -> Any:
    """Put the real stock names back into text the analyst wrote about STOCK_A (the cockpit shows the user the real names)."""
    if not isinstance(text, str) or not aliases:
        return text
    for real, shown in sorted(aliases.items(), key=lambda kv: -len(kv[1])):
        text = re.sub(rf"\b{re.escape(shown)}\b", real, text)
    return text


def _f(x, d=2, sign=False) -> str:
    if x is None:
        return "n/a"
    return f"{x:+.{d}f}" if sign else f"{x:.{d}f}"


def describe(name: str, inp: dict, out: dict, sym: str, aliases: dict) -> str:
    """One plain sentence for a step of a session: what the analyst asked for and what came back."""
    if not isinstance(out, dict):
        return name
    if "rejected" in out:
        return "The plan was rejected: " + unalias("; ".join(out["rejected"]), aliases)
    if "error" in out:
        return f"That call failed: {unalias(out['error'], aliases)}"
    back = inp.get("scroll_back_bars") or 0
    scroll = f", scrolled back {back} bars" if back else ""
    if name == "zoom":
        lo_, hi_ = out.get("window_low") or out.get("low") or {}, out.get("window_high") or out.get("high") or {}      # old sessions used low/high
        tr = (out.get("trend") or {}).get("read")
        return (f"Zoomed on {sym} over {inp.get('view')}{scroll}: {out.get('open')} to {out.get('close')} ({_f(out.get('change_pct'), sign=True)}%), "
                f"window low {lo_.get('price')}, window high {hi_.get('price')}; the price sits {_f(out.get('position_in_range_pct'), 0)}% of the way up the range"
                + (f"; trend reads {tr}" if tr else "") + ".")
    if name == "levels":
        conf = out.get("confirmed_levels")
        tail = (f" {len(conf)} level(s) also hold one zoom up." if conf is not None else "")
        return (f"Put {'swing-point' if 'confirmed_levels' in out else 'min, max'} and Fibonacci lines on {sym} over {inp.get('view')}{scroll}. Price {out.get('current_price')} is {_f(out.get('position_in_range_pct'), 0)}% up the range; "
                f"nearest line below: {out.get('nearest_below')}, above: {out.get('nearest_above')}." + tail)
    if name == "box":
        return (f"Checked {sym} for a box over {inp.get('view')}{scroll}: {out.get('bottom')} to {out.get('top')}, top touched {out.get('touches_of_top')} times, "
                f"bottom {out.get('touches_of_bottom')}; {'bouncing' if out.get('bouncing') else 'not bouncing'}, {'tight' if out.get('tight') else 'not tight'}; the latest close is {out.get('latest_close_is')}.")
    if name == "indicator":
        k = out.get("indicator")
        if k == "bollinger":
            return f"Bollinger bands on {sym} ({out.get('timeframe')}): {out.get('lower')} / {out.get('middle')} / {out.get('upper')}; price is {_f(out.get('position_pct'), 0)}% of the way across the bands."
        label = f"{str(k).upper()}{'' if k == 'vwap' else ' ' + str(out.get('period'))}"
        extra = f", {out.get('slope')}" if out.get("slope") else ""
        pct = f", price is {_f(out.get('close_vs_value_pct'), sign=True)}% from it" if out.get("close_vs_value_pct") is not None else ""
        return f"{label} on {sym} ({out.get('timeframe')}): {out.get('value')}{pct}{extra}."
    if name == "performance":
        return (f"Performance of {sym}: today {_f(out.get('today_since_open_pct'), sign=True)}%, 5 days {_f(out.get('last_5_days_pct'), sign=True)}%, 21 days "
                f"{_f(out.get('last_21_days_pct'), sign=True)}%, 63 days {_f(out.get('last_63_days_pct'), sign=True)}%; {_f(out.get('below_that_high_pct'), sign=True)}% from its 1-year high.")
    if name == "compare":
        rows = sorted((r for r in out.get("stocks", []) if "change_pct" in r), key=lambda r: r.get("rank", 99))
        if not rows:
            return "Compared stocks: no data came back."
        return (f"Compared {len(rows)} stocks over {inp.get('view')}: best {unalias(rows[0]['symbol'], aliases)} {_f(rows[0]['change_pct'], sign=True)}%, "
                f"worst {unalias(rows[-1]['symbol'], aliases)} {_f(rows[-1]['change_pct'], sign=True)}%.")
    if name == "ml_signal":
        if out.get("confidence_pct") is not None:
            return f"Read the ML model for {sym}: {out.get('confidence_pct')}% confidence, needs {out.get('needs_pct')}%, so {out.get('decision')}."
        return f"Read the ML model for {sym}: {unalias(str(out.get('decision') or out.get('note') or 'no reading'), aliases)}"
    if name == "submit_plan":
        return "Submitted the plan." if out.get("accepted") else "Plan not accepted."
    return name


def plan_text(plan: Optional[dict], aliases: dict) -> dict:
    if not plan:
        return {}
    return {**plan, "reason": unalias(plan.get("reason"), aliases), "wrong_if": unalias(plan.get("wrong_if"), aliases)}


class DeskView:
    def __init__(self, db_path: Path = DB, heartbeat: Path = HEARTBEAT, history_factory: Optional[Callable[[], Any]] = None):
        self.db_path, self.heartbeat, self.history_factory = Path(db_path), Path(heartbeat), history_factory
        self._history: Any = None
        self._cache: dict[tuple, dict] = {}

    # ----- the desk process -----
    def desk_status(self) -> dict:
        try:
            hb = json.loads(self.heartbeat.read_text())
            age = time.time() - pd.Timestamp(hb["at"]).timestamp()
            return {**hb, "alive": age < HEARTBEAT_FRESH_S, "age_s": round(age)}
        except (OSError, ValueError, KeyError):
            return {"alive": False}

    # ----- sessions of a run -----
    def sessions(self, run_id: str) -> dict:
        db = open_readonly(self.db_path)
        if db is None:
            return {"sessions": [], "triggers": [], "desk": self.desk_status(), "log": False}
        try:
            rows = db.execute("""SELECT s.*, c.kind AS ckind, COALESCE(c.ml_bought,0) AS ml_bought, o.plan_net_bp, o.ml_net_bp, o.mlentry_net_bp, o.session_id AS scored
                                 FROM sessions s LEFT JOIN session_ctx c ON c.session_id=s.id LEFT JOIN outcomes o ON o.session_id=s.id
                                 WHERE s.run_id=? ORDER BY s.asof_utc, s.id""", (run_id,)).fetchall()
            trig = db.execute("SELECT kind, symbol, bar_time, outcome, reason FROM triggers WHERE run_id=? AND outcome='skipped' ORDER BY id DESC LIMIT 30", (run_id,)).fetchall()
            ctxs = {r["session_id"]: _j(r["aliases_json"], {}) for r in db.execute("SELECT session_id, aliases_json FROM session_ctx")}
        finally:
            db.close()
        out = []
        for r in rows:
            plan = _j(r["plan_json"], None)
            al = ctxs.get(r["id"], {})
            reason = (plan or {}).get("reason") or ""
            out.append({"id": r["id"], "symbol": r["symbol"], "asof": iso(r["asof_utc"]), "asof_ts": et_sec(r["asof_utc"]), "kind": r["ckind"] or "unknown", "status": r["status"],
                        "action": (plan or {}).get("action"), "confidence": (plan or {}).get("confidence"), "ml_bought": bool(r["ml_bought"]),
                        "agrees_with_ml": (plan or {}).get("agrees_with_ml"), "reason": unalias(reason, al)[:220], "tool_calls": r["tool_calls"],
                        "seconds": None if r["seconds"] is None else round(r["seconds"], 1),
                        "cost_usd": round(cost_usd({"input": r["input_tokens"] or 0, "output": r["output_tokens"] or 0, "cache_read": r["cache_read_tokens"] or 0,
                                                    "cache_write": r["cache_write_tokens"] or 0}), 4),
                        "scored": r["scored"] is not None, "plan_net_bp": r["plan_net_bp"], "ml_net_bp": r["ml_net_bp"], "mlentry_net_bp": r["mlentry_net_bp"]})
        return {"sessions": out, "triggers": [dict(t) for t in trig], "desk": self.desk_status(), "log": True}

    # ----- one session, as steps -----
    def session(self, sid: int) -> Optional[dict]:
        db = open_readonly(self.db_path)
        if db is None:
            return None
        try:
            s = db.execute("SELECT * FROM sessions WHERE id=?", (sid,)).fetchone()
            if s is None:
                return None
            c = db.execute("SELECT * FROM session_ctx WHERE session_id=?", (sid,)).fetchone()
            calls = db.execute("SELECT * FROM tool_calls WHERE session_id=? ORDER BY seq", (sid,)).fetchall()
            said = [r["text"] for r in db.execute("SELECT text FROM said WHERE session_id=? ORDER BY seq", (sid,))]
            o = db.execute("SELECT * FROM outcomes WHERE session_id=?", (sid,)).fetchone()
        finally:
            db.close()
        al = _j(c["aliases_json"], {}) if c else {}
        real = s["symbol"]
        steps = []
        for r in calls:
            inp, out, draw = _j(r["input_json"], {}), _j(r["output_json"], {}), _j(r["draw_json"], None)
            if r["name"] == "submit_plan" and r["is_error"]:
                kind_name = "plan_rejected"
            else:
                kind_name = r["name"]
            sym = (draw or {}).get("symbol") or unalias(inp.get("symbol", real), al)
            step = {"seq": r["seq"], "name": kind_name, "symbol": sym, "text": describe(r["name"], inp, out, sym, al), "error": bool(r["is_error"]),
                    "tf": (draw or {}).get("timeframe"), "t_from": _win((draw or {}).get("t_from"), (draw or {}).get("timeframe")),
                    "t_to": _win((draw or {}).get("t_to"), (draw or {}).get("timeframe")),
                    "lines": (draw or {}).get("lines") or [], "view": inp.get("view"), "back": inp.get("scroll_back_bars") or 0}
            if r["name"] == "compare":
                step["compare"] = [{"symbol": unalias(x["symbol"], al), "change_pct": x.get("change_pct"), "rank": x.get("rank")} for x in (out or {}).get("stocks", []) if "change_pct" in x]
            if r["name"] == "ml_signal" and isinstance(out, dict):
                step["ml"] = {k: out.get(k) for k in ("confidence_pct", "needs_pct", "decision") if out.get(k) is not None}
            steps.append(step)
        plan = _j(s["plan_json"], None)
        return {"id": s["id"], "run_id": s["run_id"], "symbol": real, "asof": iso(s["asof_utc"]), "asof_ts": et_sec(s["asof_utc"]), "status": s["status"], "note": s["note"],
                "model": s["model"], "mode": s["mode"], "kind": c["kind"] if c else "unknown", "ml_bought": bool(c["ml_bought"]) if c else False,
                "ml": _j(c["ml_json"], None) if c else None, "masked": bool(c["mask_dates"]) if c else False, "steps": steps,
                "plan": plan_text(plan, al), "said": [unalias(t, al) for t in said], "seconds": s["seconds"],
                "outcome": ({"plan": _j(o["plan_json"], None), "ml": _j(o["ml_json"], None), "mlentry": _j(o["mlentry_json"], None)} if o else None)}

    # ----- history bars -----
    def _hist(self):
        if self._history is None:
            if self.history_factory is None:
                raise RuntimeError("no history source configured")
            self._history = self.history_factory()
        return self._history

    def bars(self, symbol: str, tf: str, to: str) -> dict:
        """Bars for `symbol` up to and including the last finished 5-minute bar at `to` (UTC). 5min: unix seconds of the bar open. daily: 'YYYY-MM-DD'."""
        asof = _utc(to)
        key = (symbol, tf, asof.isoformat())
        if key in self._cache:
            return self._cache[key]
        h = self._hist()
        m = h.bars_5min(symbol, asof)
        m = m[m["t"] + BAR <= asof].reset_index(drop=True) if len(m) else m
        if tf == "5min":
            keep = m.tail(78 * MAX_5MIN_SESSIONS)
            out = {"tf": "5min", "symbol": symbol, "asof": asof.strftime("%Y-%m-%dT%H:%M:%SZ"),
                   "t": [et_sec(x) for x in keep["t"]], **{k: [float(v) for v in keep[k]] for k in ("o", "h", "l", "c", "v")}}
        else:
            d = h.bars_daily(symbol, asof)
            today_str = asof.tz_convert(ET).strftime("%Y-%m-%d")
            rows = [(pd.Timestamp(r.date).strftime("%Y-%m-%d"), float(r.o), float(r.h), float(r.l), float(r.c), float(r.v)) for r in d.itertuples()]
            rows = [r for r in rows if r[0] < today_str]                       # whole sessions before the as-of day only; today is built below from finished 5-minute bars
            if len(m):
                day = m["t"].dt.tz_convert(ET).dt.normalize()
                today = m[day == day.iloc[-1]]
                rows.append((day.iloc[-1].strftime("%Y-%m-%d"), float(today["o"].iloc[0]), float(today["h"].max()), float(today["l"].min()), float(today["c"].iloc[-1]), float(today["v"].sum())))
            rows = rows[-MAX_DAILY_BARS:]
            out = {"tf": "daily", "symbol": symbol, "asof": asof.strftime("%Y-%m-%dT%H:%M:%SZ"), "t": [r[0] for r in rows],
                   **{k: [r[i + 1] for r in rows] for i, k in enumerate(("o", "h", "l", "c", "v"))}}
        if len(self._cache) > 48:
            self._cache.pop(next(iter(self._cache)))
        self._cache[key] = out
        return out


def default_history_factory():
    """The desk's bars-only Alpaca client at the live feed, 60 requests a minute. Raises if the paper keys are not available."""
    from ..alpaca import Alpaca
    from ..desk.watch import CachedHistory, DataOnly

    return CachedHistory(DataOnly(Alpaca(), 60))
