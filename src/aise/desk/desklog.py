"""SQLite log of every analyst session: what it looked at, in what order, what each tool returned, the plan.

One small file (logs/desk/desk.sqlite) instead of a folder of JSON per ticket. A replay, the cockpit and the
auditor read this; they never call the model again. `draw_json` on each tool call is what the cockpit needs
to show the user the same zoom and lines the analyst put down. Rows are only ever inserted, except that a
session is closed once.
"""
from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any, Optional

from ..paths import LOGS

DB = LOGS / "desk" / "desk.sqlite"
_DDL = """
CREATE TABLE IF NOT EXISTS sessions(
  id INTEGER PRIMARY KEY AUTOINCREMENT, started_utc TEXT NOT NULL, symbol TEXT NOT NULL, asof_utc TEXT NOT NULL,
  mode TEXT NOT NULL, model TEXT NOT NULL, effort TEXT, prompt_sha256 TEXT NOT NULL, run_id TEXT,
  status TEXT, seconds REAL, tool_calls INTEGER, input_tokens INTEGER, output_tokens INTEGER,
  cache_read_tokens INTEGER, cache_write_tokens INTEGER, plan_json TEXT, note TEXT);
CREATE TABLE IF NOT EXISTS tool_calls(
  session_id INTEGER NOT NULL REFERENCES sessions(id), seq INTEGER NOT NULL, name TEXT NOT NULL,
  input_json TEXT NOT NULL, output_json TEXT NOT NULL, draw_json TEXT, is_error INTEGER NOT NULL, ms REAL NOT NULL,
  PRIMARY KEY(session_id, seq));
CREATE TABLE IF NOT EXISTS said(
  session_id INTEGER NOT NULL REFERENCES sessions(id), seq INTEGER NOT NULL, text TEXT NOT NULL,
  PRIMARY KEY(session_id, seq));
CREATE TABLE IF NOT EXISTS session_ctx(
  session_id INTEGER PRIMARY KEY REFERENCES sessions(id), kind TEXT NOT NULL, decision_id TEXT, bar_time TEXT,
  ml_bought INTEGER NOT NULL, ml_json TEXT, aliases_json TEXT, mask_dates INTEGER NOT NULL DEFAULT 0, peers_json TEXT);
CREATE TABLE IF NOT EXISTS triggers(
  id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL, at_utc TEXT NOT NULL, kind TEXT NOT NULL, symbol TEXT NOT NULL,
  bar_time TEXT, decision_id TEXT, outcome TEXT NOT NULL, session_id INTEGER, reason TEXT);
CREATE UNIQUE INDEX IF NOT EXISTS triggers_once ON triggers(run_id, decision_id, kind) WHERE decision_id IS NOT NULL;
CREATE TABLE IF NOT EXISTS outcomes(
  session_id INTEGER PRIMARY KEY REFERENCES sessions(id), scored_utc TEXT NOT NULL, schedule TEXT NOT NULL,
  plan_json TEXT, ml_json TEXT, mlentry_json TEXT, plan_net_bp REAL, ml_net_bp REAL, mlentry_net_bp REAL);
"""


def _j(x: Any) -> str:
    return json.dumps(x, sort_keys=True, default=str)


class DeskLog:
    def __init__(self, path: Path = DB):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path, timeout=30)
        self.db.executescript(_DDL)
        self.db.commit()

    def open_session(self, *, symbol: str, asof: str, mode: str, model: str, effort: str, prompt_sha256: str, run_id: Optional[str] = None) -> int:
        cur = self.db.execute("INSERT INTO sessions(started_utc,symbol,asof_utc,mode,model,effort,prompt_sha256,run_id) VALUES(?,?,?,?,?,?,?,?)",
                              (time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), symbol, asof, mode, model, effort, prompt_sha256, run_id))
        self.db.commit()
        return int(cur.lastrowid)

    def tool_call(self, sid: int, seq: int, name: str, inp: Any, out: Any, draw: Optional[dict], is_error: bool, ms: float) -> None:
        self.db.execute("INSERT INTO tool_calls VALUES(?,?,?,?,?,?,?,?)", (sid, seq, name, _j(inp), _j(out), _j(draw) if draw else None, int(is_error), ms))
        self.db.commit()

    def said(self, sid: int, seq: int, text: str) -> None:
        self.db.execute("INSERT INTO said VALUES(?,?,?)", (sid, seq, text))
        self.db.commit()

    def close_session(self, sid: int, *, status: str, seconds: float, tool_calls: int, usage: dict, plan: Optional[dict], note: str = "") -> None:
        self.db.execute("UPDATE sessions SET status=?,seconds=?,tool_calls=?,input_tokens=?,output_tokens=?,cache_read_tokens=?,cache_write_tokens=?,plan_json=?,note=? WHERE id=? AND status IS NULL",
                        (status, seconds, tool_calls, usage.get("input", 0), usage.get("output", 0), usage.get("cache_read", 0), usage.get("cache_write", 0),
                         _j(plan) if plan is not None else None, note, sid))
        self.db.commit()

    # ----- the desk process (watch.py) and the scoreboard (score.py). Insert only. -----
    def set_ctx(self, sid: int, *, kind: str, decision_id: Optional[str], bar_time: Optional[str], ml_bought: bool, ml: Optional[dict],
                aliases: Optional[dict], mask_dates: bool, peers: Optional[list]) -> None:
        self.db.execute("INSERT OR IGNORE INTO session_ctx VALUES(?,?,?,?,?,?,?,?,?)",
                        (sid, kind, decision_id, bar_time, int(ml_bought), _j(ml) if ml is not None else None, _j(aliases or {}), int(mask_dates), _j(peers or [])))
        self.db.commit()

    def add_trigger(self, run_id: str, kind: str, symbol: str, *, bar_time: Optional[str], decision_id: Optional[str], outcome: str,
                    session_id: Optional[int] = None, reason: str = "") -> bool:
        """False when this (run, decision, kind) was already handled: the desk can be restarted without repeating itself."""
        cur = self.db.execute("INSERT OR IGNORE INTO triggers(run_id,at_utc,kind,symbol,bar_time,decision_id,outcome,session_id,reason) VALUES(?,?,?,?,?,?,?,?,?)",
                              (run_id, time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), kind, symbol, bar_time, decision_id, outcome, session_id, reason))
        self.db.commit()
        return cur.rowcount > 0

    def trigger_seen(self, run_id: str, decision_id: str, kind: str) -> bool:
        return self.db.execute("SELECT 1 FROM triggers WHERE run_id=? AND decision_id=? AND kind=?", (run_id, decision_id, kind)).fetchone() is not None

    def last_asof(self, run_id: str, symbol: str, mode: Optional[str] = None) -> Optional[str]:
        """Newest session as-of for this stock in this run; with `mode`, only sessions of that mode (a re-run keeps the old ones under another label)."""
        if mode is None:
            r = self.db.execute("SELECT MAX(asof_utc) FROM sessions WHERE run_id=? AND symbol=?", (run_id, symbol)).fetchone()
        else:
            r = self.db.execute("SELECT MAX(asof_utc) FROM sessions WHERE run_id=? AND symbol=? AND mode=?", (run_id, symbol, mode)).fetchone()
        return r[0] if r else None

    def earlier_looks(self, symbol: str, before_asof_utc: str, mode: str, n: int = 3) -> list[dict]:
        """The analyst's last `n` verdicts on this stock before `before_asof_utc` (any run, same mode): the desk's memory of the name.
        Each: asof_utc, action, reason (the plan's own words), trend_context. Nothing after the as-of time can be in it."""
        rows = self.db.execute("SELECT asof_utc, plan_json FROM sessions WHERE symbol=? AND mode=? AND asof_utc<? AND plan_json IS NOT NULL "
                               "ORDER BY asof_utc DESC LIMIT ?", (symbol, mode, before_asof_utc, int(n))).fetchall()
        out = []
        for asof, pj in rows:
            try:
                plan = json.loads(pj) if isinstance(pj, str) else (pj or {})
            except ValueError:
                plan = {}
            out.append({"asof_utc": asof, "action": plan.get("action"), "reason": (plan.get("reason") or "")[:300], "trend_context": plan.get("trend_context")})
        return out

    def spent_on(self, day_utc_prefix: str) -> tuple[int, float]:
        """(sessions, dollars) started on a UTC date 'YYYY-MM-DD'. Dollars from the stored token counts, same prices as AnalystResult.cost_usd."""
        from .analyst import cost_usd

        n, usd = 0, 0.0
        for inp, out, cr, cw in self.db.execute("SELECT COALESCE(input_tokens,0),COALESCE(output_tokens,0),COALESCE(cache_read_tokens,0),COALESCE(cache_write_tokens,0) "
                                                "FROM sessions WHERE started_utc LIKE ?", (day_utc_prefix + "%",)):
            n += 1
            usd += cost_usd({"input": inp, "output": out, "cache_read": cr, "cache_write": cw})
        return n, usd

    def add_outcome(self, sid: int, *, schedule: str, plan: Optional[dict], ml: Optional[dict], mlentry: Optional[dict]) -> bool:
        net = lambda d: None if not d or d.get("net_bp") is None else float(d["net_bp"])   # noqa: E731
        cur = self.db.execute("INSERT OR IGNORE INTO outcomes VALUES(?,?,?,?,?,?,?,?,?)",
                              (sid, time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), schedule, _j(plan) if plan else None, _j(ml) if ml else None,
                               _j(mlentry) if mlentry else None, net(plan), net(ml), net(mlentry)))
        self.db.commit()
        return cur.rowcount > 0

    def session(self, sid: int) -> dict:
        self.db.row_factory = sqlite3.Row
        s = dict(self.db.execute("SELECT * FROM sessions WHERE id=?", (sid,)).fetchone())
        s["calls"] = [dict(r) for r in self.db.execute("SELECT * FROM tool_calls WHERE session_id=? ORDER BY seq", (sid,))]
        s["said"] = [r["text"] for r in self.db.execute("SELECT text FROM said WHERE session_id=? ORDER BY seq", (sid,))]
        self.db.row_factory = None
        return s


def open_readonly(path: Path = DB) -> Optional[sqlite3.Connection]:
    """A read-only connection for the cockpit (it can never write the desk's log). None when the file does not exist yet."""
    path = Path(path)
    if not path.exists():
        return None
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=10)
    db.row_factory = sqlite3.Row
    return db
