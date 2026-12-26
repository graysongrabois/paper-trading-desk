"""Data for the makeover screens (MASTER_PLAN §9): Command, Stock and the multi-day Rehearsal view.

Read-only. It reads the desk log (SQLite, read-only mode), the run logs and `run_history/index.jsonl`, and builds plain dicts.
Nothing here can write a log, place an order, press Start or change a decision. Money here is in basis points (bp) per trade, the
unit the shadow books are scored in (one equal-size trade each); dollars appear only where the engine's own run reports them.

The three shadow books follow `desk.score.build_scoreboard` exactly (same filters), so a total here equals the scoreboard's total.
"""
from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path
from typing import Any, Optional

import pandas as pd

from ..desk.desklog import open_readonly
from ..paths import ROOT
from . import cockpit, smallville
from .deskview import DeskView, _j, et_sec, iso, unalias

BOOKS = ("ml_only", "ml_plus_veto", "ml_entry_llm_plan")
BOOK_TEXT = {
    "ml_only": "The ML alone: every ML buy, held one hour.",
    "ml_plus_veto": "The ML, but the analyst may cancel a buy (a pass removes it).",
    "ml_entry_llm_plan": "The ML picks the entry; the analyst's plan (target, stop, time limit) decides the exit.",
}
FEED_LIMIT = 12


def _cost(js: Optional[str]) -> Optional[float]:
    d = _j(js, None)
    return d.get("cost_bp") if isinstance(d, dict) else None


def _net(js: Optional[str]) -> Optional[float]:
    d = _j(js, None)
    return d.get("net_bp") if isinstance(d, dict) else None


def _day_et(asof_utc: str) -> str:
    t = pd.Timestamp(asof_utc)
    t = t.tz_localize("UTC") if t.tzinfo is None else t
    return t.tz_convert("America/New_York").strftime("%Y-%m-%d")


class Screens:
    def __init__(self, root: Path, desk: DeskView, index: Optional[Path] = None):
        self.root, self.desk = Path(root), desk
        self.index = Path(index) if index else ROOT / "run_history" / "index.jsonl"

    # ------------------------------------------------------------------ shared reads
    def _rows(self, run_ids: Optional[set[str]] = None, rehearsal_only: bool = False) -> list[dict]:
        """One row per finished shadow session that was an ML buy and has been scored, oldest first, with each book's net and cost."""
        db = open_readonly(self.desk.db_path)
        if db is None:
            return []
        try:
            raw = db.execute("""SELECT s.id, s.run_id, s.symbol, s.asof_utc, s.plan_json, c.ml_bought, o.session_id AS scored,
                                       o.plan_json AS oplan, o.ml_json AS oml, o.mlentry_json AS oent, o.ml_net_bp, o.mlentry_net_bp
                                FROM sessions s JOIN session_ctx c ON c.session_id=s.id LEFT JOIN outcomes o ON o.session_id=s.id
                                WHERE s.status IS NOT NULL AND s.mode='shadow' ORDER BY s.asof_utc, s.id""").fetchall()
        finally:
            db.close()
        out = []
        for r in raw:
            if run_ids is not None and r["run_id"] not in run_ids:
                continue
            if rehearsal_only and not str(r["run_id"] or "").startswith("rehearsal"):
                continue
            if not r["ml_bought"] or r["scored"] is None:
                continue
            plan = _j(r["plan_json"], None)
            books: dict[str, Optional[dict]] = {b: None for b in BOOKS}
            if r["ml_net_bp"] is not None:
                books["ml_only"] = {"net_bp": r["ml_net_bp"], "cost_bp": _cost(r["oml"]) or 0.0}
                if not (plan and plan.get("action") == "pass"):
                    books["ml_plus_veto"] = {"net_bp": r["ml_net_bp"], "cost_bp": _cost(r["oml"]) or 0.0}
            if r["mlentry_net_bp"] is not None:
                books["ml_entry_llm_plan"] = {"net_bp": r["mlentry_net_bp"], "cost_bp": _cost(r["oent"]) or 0.0}
            out.append({"id": r["id"], "run_id": r["run_id"], "symbol": r["symbol"], "asof": iso(r["asof_utc"]), "asof_ts": et_sec(r["asof_utc"]),
                        "day": _day_et(r["asof_utc"]), "books": books})
        return out

    @staticmethod
    def _curves(rows: list[dict]) -> dict:
        """Equity per book: running sum of net bp over its trades, in time order. One point per trade; `x` is the trade's place in the shared time order, so the books line up."""
        curves = {}
        for b in BOOKS:
            cum = cost = 0.0
            pts = []
            for gi, r in enumerate(rows):
                x = r["books"][b]
                if x is None:
                    continue
                cum += x["net_bp"]
                cost += x["cost_bp"]
                pts.append({"i": len(pts), "x": gi, "session": r["id"], "symbol": r["symbol"], "day": r["day"], "asof_ts": r["asof_ts"], "net_bp": round(x["net_bp"], 2), "cum_bp": round(cum, 2)})
            curves[b] = {"points": pts, "trades": len(pts), "total_bp": round(cum, 2), "cost_bp": round(cost, 2), "text": BOOK_TEXT[b]}
        return curves

    @staticmethod
    def _day_totals(rows: list[dict], day: str) -> dict:
        out = {}
        for b in BOOKS:
            xs = [r["books"][b] for r in rows if r["day"] == day and r["books"][b] is not None]
            out[b] = {"trades": len(xs), "net_bp": round(sum(x["net_bp"] for x in xs), 2), "cost_bp": round(sum(x["cost_bp"] for x in xs), 2)}
        return out

    def _index(self) -> dict[str, dict]:
        out = {}
        if self.index.exists():
            for line in self.index.read_text().splitlines():
                try:
                    j = json.loads(line)
                    out[j["run_id"]] = j
                except (ValueError, KeyError):
                    continue
        return out

    # ------------------------------------------------------------------ Command
    def command(self) -> dict:
        rows = self._rows(rehearsal_only=True)
        curves = self._curves(rows)
        days = sorted({r["day"] for r in rows})
        latest = days[-1] if days else None
        today = {"day": latest, "books": self._day_totals(rows, latest) if latest else {}}
        run_id = smallville.default_run(self.root)
        engine = None
        if run_id:
            try:
                d = cockpit.build(run_id, self.root)
                if not d.get("error") and d.get("portfolio"):
                    P = d["portfolio"]
                    engine = {"run_id": run_id, "friendly": d.get("friendly"), "net_usd": cockpit._num(P["net"][-1], 2) if P["net"] else None,
                              "costs_usd": cockpit._num(P["costs"][-1], 2) if P["costs"] else None, "trades": len(d.get("trades") or []), "dry": d.get("dry"),
                              "day": (d.get("clock") or {}).get("day", [None])[-1] if (d.get("clock") or {}).get("day") else None}
            except Exception as e:  # noqa: BLE001 (a half-written log must not blank the screen)
                engine = {"run_id": run_id, "error": str(e)[:120]}
        db = open_readonly(self.desk.db_path)
        counts = {"sessions": 0, "scored": 0, "running": 0}
        if db is not None:
            try:
                counts["sessions"] = db.execute("SELECT COUNT(*) FROM sessions WHERE mode='shadow'").fetchone()[0]
                counts["scored"] = db.execute("SELECT COUNT(*) FROM outcomes").fetchone()[0]
                counts["running"] = db.execute("SELECT COUNT(*) FROM sessions WHERE status IS NULL").fetchone()[0]
            finally:
                db.close()
        return {"strip": "PAPER, nothing trades until Start", "books": curves, "days": days, "today": today, "engine": engine, "desk": self.desk.desk_status(),
                "counts": counts, "unit": "bp per trade, summed (every trade the same size, after costs)", "enough": counts["scored"] >= 300}

    # ------------------------------------------------------------------ live desk feed
    def feed(self, after: int = 0, limit: int = FEED_LIMIT) -> dict:
        """Sessions newer than `after` plus any still running, oldest first, each with its tool calls, what it said and its plan."""
        db = open_readonly(self.desk.db_path)
        if db is None:
            return {"sessions": [], "max_done_id": after, "desk": self.desk.desk_status(), "log": False}
        try:
            ids = [r[0] for r in db.execute("SELECT id FROM sessions WHERE id>? OR status IS NULL ORDER BY id DESC LIMIT ?", (after, limit))]
            top = db.execute("SELECT COALESCE(MAX(id),0) FROM sessions WHERE status IS NOT NULL").fetchone()[0]
        finally:
            db.close()
        out = []
        for sid in sorted(ids):
            s = self.desk.session(sid)
            if not s:
                continue
            s["running"] = s["status"] is None
            out.append(s)
        return {"sessions": out, "max_done_id": top, "desk": self.desk.desk_status(), "log": True}

    # ------------------------------------------------------------------ rehearsal batches
    def _rehearsals(self) -> list[dict]:
        idx = self._index()
        runs = []
        for p in sorted(self.root.iterdir()) if self.root.exists() else []:
            if not (p.name.startswith("rehearsal_") and (p / "events.jsonl").exists()):
                continue
            try:
                with open(p / "events.jsonl") as f:
                    cfg = ((json.loads(f.readline() or "{}").get("payload") or {}).get("config")) or {}
            except (OSError, ValueError):
                continue
            day = cfg.get("rehearsal_day")
            if not day:
                continue
            h = idx.get(p.name, {})
            runs.append({"run_id": p.name, "day": day, "rule": cfg.get("rule") or h.get("rule"), "symbols": sorted(h.get("symbols") or []),
                         "net_usd": h.get("pretend_net_usd"), "trades": h.get("trades"), "audit": smallville.audit_info(p, -1)})
        runs.sort(key=lambda r: r["run_id"])        # run ids start with a UTC stamp: launch order
        return runs

    def _scout_roles(self) -> dict[str, dict]:
        """run_id -> {'batch', 'role', 'day'} from the Scout's pairs file (logs/scout/pairs.jsonl): which rehearsal runs were Scout-picked days and
        which were their engine-only control runs. Read-only; missing file = no Scout runs."""
        p = self.root / "scout" / "pairs.jsonl"
        out: dict[str, dict] = {}
        if not p.exists():
            return out
        for line in p.read_text().splitlines():
            try:
                j = json.loads(line)
            except ValueError:
                continue
            if j.get("kind") != "scout_pair":
                continue
            if j.get("picked_run"):
                out[j["picked_run"]] = {"batch": j.get("batch"), "role": "picked", "day": j.get("day"), "picked": j.get("picked") or []}
            if j.get("control_run"):
                out[j["control_run"]] = {"batch": j.get("batch"), "role": "control", "day": j.get("day")}
        return out

    def _batches(self) -> list[list[dict]]:
        """A batch is a stretch of consecutive launches with one rule and one stock list whose days keep going forward. Scout-picked days
        (different names each day) are grouped by the Scout batch that made them; their engine-only control runs are left out of this view
        (they have no desk sessions; the Scout scoreboard reads them)."""
        roles = self._scout_roles()
        groups: list[list[dict]] = []
        for r in self._rehearsals():
            sr = roles.get(r["run_id"])
            if sr and sr["role"] == "control":
                continue
            r["scout_batch"] = sr["batch"] if sr else None
            g = groups[-1] if groups else None
            if g and g[-1]["scout_batch"] is not None and g[-1]["scout_batch"] == r["scout_batch"] and r["day"] > g[-1]["day"]:
                g.append(r)
            elif g and r["scout_batch"] is None and g[-1]["scout_batch"] is None and g[-1]["rule"] == r["rule"] and g[-1]["symbols"] == r["symbols"] and r["day"] > g[-1]["day"]:
                g.append(r)
            else:
                groups.append([r])
        return groups

    @staticmethod
    def _batch_symbols(g: list[dict]) -> tuple[list[str], bool]:
        if g[0].get("scout_batch"):
            return sorted({s for r in g for s in r["symbols"]}), True
        return g[0]["symbols"], False

    def batches(self) -> dict:
        rows = self._rows(rehearsal_only=True)
        out = []
        for g in self._batches():
            ids = {r["run_id"] for r in g}
            br = [r for r in rows if r["run_id"] in ids]
            cur = self._curves(br)
            syms, scout = self._batch_symbols(g)
            out.append({"id": g[0]["run_id"], "rule": g[0]["rule"], "symbols": syms, "scout": scout, "days": len(g), "first_day": g[0]["day"], "last_day": g[-1]["day"],
                        "scored_trades": len(br), "totals": {b: {"trades": cur[b]["trades"], "total_bp": cur[b]["total_bp"]} for b in BOOKS}})
        out.reverse()
        return {"batches": out}

    def batch(self, batch_id: str) -> Optional[dict]:
        g = next((x for x in self._batches() if x[0]["run_id"] == batch_id), None)
        if g is None:
            return None
        ids = {r["run_id"] for r in g}
        rows = [r for r in self._rows(rehearsal_only=True) if r["run_id"] in ids]
        half = len(g) // 2
        by_run = defaultdict(list)
        db = open_readonly(self.desk.db_path)
        if db is not None:
            try:
                for r in db.execute("""SELECT s.id, s.run_id, s.symbol, s.asof_utc, s.status, s.plan_json, s.tool_calls, c.kind, COALESCE(c.ml_bought,0) AS ml_bought,
                                              c.aliases_json, o.plan_net_bp, o.ml_net_bp, o.mlentry_net_bp, o.session_id AS scored
                                       FROM sessions s LEFT JOIN session_ctx c ON c.session_id=s.id LEFT JOIN outcomes o ON o.session_id=s.id
                                       WHERE s.mode='shadow' ORDER BY s.asof_utc, s.id"""):
                    if r["run_id"] in ids:
                        plan = _j(r["plan_json"], None) or {}
                        al = _j(r["aliases_json"], {})
                        by_run[r["run_id"]].append({"id": r["id"], "symbol": r["symbol"], "asof": iso(r["asof_utc"]), "asof_ts": et_sec(r["asof_utc"]), "status": r["status"],
                                                    "kind": r["kind"] or "unknown", "ml_bought": bool(r["ml_bought"]), "action": plan.get("action"), "confidence": plan.get("confidence"),
                                                    "reason": (unalias(plan.get("reason"), al) or "")[:240], "scored": r["scored"] is not None, "plan_net_bp": r["plan_net_bp"],
                                                    "ml_net_bp": r["ml_net_bp"], "mlentry_net_bp": r["mlentry_net_bp"]})
            finally:
                db.close()
        days = []
        for i, r in enumerate(g, 1):
            upto = [x for x in rows if x["day"] <= r["day"]]
            cur = self._curves(upto)
            days.append({"n": i, "day": r["day"], "run_id": r["run_id"], "kind": "PRACTICE" if i <= half else "EXAM", "audit": (r["audit"] or {}).get("verdict") if r["audit"] else None,
                         "engine_net_usd": r["net_usd"], "engine_trades": r["trades"], "books": self._day_totals(rows, r["day"]), "symbols": r["symbols"],
                         "cum_bp": {b: cur[b]["total_bp"] for b in BOOKS}, "sessions": by_run.get(r["run_id"], [])})
        syms, scout = self._batch_symbols(g)
        note = ("Days are numbered oldest first. The first half are PRACTICE days (the prompt and tools may be tweaked); the second half are EXAM days "
                "(looked at once, after tweaking stops). A batch this size shows the mechanism, not a verdict.")
        if scout:
            note = "The Scout picked each day's names before the open (see run_history/SCOUT_SCOREBOARD.md for picked vs unpicked). " + note
        return {"id": batch_id, "rule": g[0]["rule"], "symbols": syms, "scout": scout, "days": days, "curves": self._curves(rows), "note": note, "unit": "bp per trade, summed"}

    # ------------------------------------------------------------------ Stock
    def stock(self, run: str, symbol: str) -> Optional[dict]:
        try:
            d = cockpit.build(run, self.root)
        except Exception:  # noqa: BLE001  (a log with no bars yet)
            return None
        symbol = symbol or (d.get("order") or [""])[0]
        if d.get("error") or symbol not in (d.get("symbols") or {}):
            return None
        A, clk = d["symbols"][symbol], d["clock"]
        pane = A.get("pane") or {}
        trades = []
        for t in d.get("trades") or []:
            if t["symbol"] != symbol:
                continue
            ek, xk = t.get("entry_k"), t.get("exit_k")
            trades.append({"entry_k": ek, "exit_k": xk, "entry_ts": clk["ts"][ek] if ek is not None else None, "exit_ts": clk["ts"][xk] if xk is not None else None,
                           "entry_px": t["entry_px"], "exit_px": t["exit_px"], "net_usd": cockpit._num(t["net_usd"], 2), "cost_usd": cockpit._num(t["cost_usd"], 4),
                           "buy_note": A["text"][ek] if ek is not None else None, "sell_note": t.get("why"), "sell_text": A["text"][xk] if xk is not None else None})
        sessions = []
        db = open_readonly(self.desk.db_path)
        if db is not None:
            try:
                for r in db.execute("""SELECT s.id, s.asof_utc, s.status, s.plan_json, c.kind, COALESCE(c.ml_bought,0) AS ml_bought, c.aliases_json FROM sessions s
                                       LEFT JOIN session_ctx c ON c.session_id=s.id WHERE s.run_id=? AND s.symbol=? ORDER BY s.asof_utc, s.id""", (run, symbol)):
                    plan = _j(r["plan_json"], None) or {}
                    sessions.append({"id": r["id"], "asof": iso(r["asof_utc"]), "asof_ts": et_sec(r["asof_utc"]), "kind": r["kind"] or "unknown", "ml_bought": bool(r["ml_bought"]),
                                     "action": plan.get("action"), "status": r["status"]})
            finally:
                db.close()
        return {"run_id": run, "symbol": symbol, "friendly": d.get("friendly"), "symbols": d["order"], "t": clk["ts"], "et": clk["et"],
                **{k: A[k] for k in ("o", "h", "l", "c", "v")},
                "ribbon": {"p": pane.get("p"), "thr": pane.get("thr"), "title": d["rule"].get("pane", {}).get("title") if d["rule"].get("pane") else None,
                           "label": "The ML's chance that the next hour beats the trading cost, against the chance it needs"},
                "trades": trades, "sessions": sessions, "fan": self.fan(symbol)}

    @staticmethod
    def fan(symbol: str = "") -> dict:
        """The forecast fan is EXPERIMENT_10 (MASTER_PLAN §6) and has no model yet. The three counters have their places and say so."""
        none = "no model yet"
        return {"symbol": symbol, "status": "no_model_yet", "status_text": none,
                "counters": [{"key": "band_hit_rate", "label": "band hit rate", "target": "80% (much higher or lower both mean miscalibrated)", "value": None, "text": none},
                             {"key": "median_direction", "label": "median direction", "target": "better than 50% after costs", "value": None, "text": none},
                             {"key": "no_skill_band", "label": "no-skill band", "target": "a band from recent volatility, same width rule, to beat", "value": None, "text": none}],
                "horizons_bars": [1, 2, 3, 6, 9, 12]}
