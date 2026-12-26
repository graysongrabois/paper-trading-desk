"""The desk process: follows the newest sandbox run's log READ-ONLY and runs the analyst on a fixed schedule (DESK_BUILD_BRIEF 0.3).

It has no authority and no way to trade. Containment:
- it reads `logs/<run>/events.jsonl` and nothing else of the runner's; it never imports the runner, the console, the broker or the live package
  (tests/test_desk_watch.py checks the imports and that no order method is reachable);
- the only network object is `DataOnly`: bars and nothing else, at most 60 requests a minute;
- every session is shadow mode: a plan is logged and later scored; no decision and no order changes.

When the analyst runs (fixed in advance, in the run's own bar time, so a rehearsal behaves like a live day):
- on every ML buy decision, acted on or blocked (`ml_buy`);
- one routine look per stock at most every 30 minutes (`routine`);
- never two sessions for one stock within 15 minutes; at most `max_sessions` and `max_usd` a day (a skipped trigger is logged with its reason).
"""
from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

import pandas as pd

from ..paths import LOGS
from .analyst import cost_usd, run_analyst
from .desklog import DeskLog
from .terminal import ET, AlpacaHistory, Terminal

ROUTINE_EVERY = pd.Timedelta(minutes=30)
MIN_GAP = pd.Timedelta(minutes=15)
BAR = pd.Timedelta(minutes=5)
MARKET_SYMBOL = "SPY"
ML_RULE_PREFIXES = ("ml_", "ens_")
RUN_PREFIXES = ("sandbox", "rehearsal")
HEARTBEAT = LOGS / "desk" / "heartbeat.json"


def _bar_close(bar_time: str) -> pd.Timestamp:
    """The log stamps a bar by its OPEN time; the decision is taken at its close."""
    t = pd.Timestamp(bar_time)
    return (t.tz_localize("UTC") if t.tzinfo is None else t.tz_convert("UTC")) + BAR


class DataOnly:
    """Bars and nothing else. Wraps the project's Alpaca client so the desk process holds an object with NO order, account or cancel method,
    and rate-limits it to `per_minute` requests (the whole project's limit is higher; the desk takes a small share)."""

    def __init__(self, alpaca, per_minute: int = 60):
        from ..alpaca import _RateLimiter

        alpaca._rl = _RateLimiter(per_minute)          # this instance only; the shared limiter stays for the runner
        self._a = alpaca
        self.per_minute = per_minute

    def bars(self, *a, **k):
        return self._a.bars(*a, **k)

    @property
    def requests_made(self) -> int:
        return self._a.requests_made


class CachedHistory:
    """AlpacaHistory with the daily bars cached for the session day (they cannot change within it): fewer requests per analyst session."""

    def __init__(self, data: Any, **kw):
        self.h = AlpacaHistory(data, **kw)
        self._daily: dict[tuple[str, str], pd.DataFrame] = {}

    def bars_5min(self, symbol, asof):
        return self.h.bars_5min(symbol, asof)

    def bars_daily(self, symbol, asof):
        key = (symbol, asof.tz_convert(ET).strftime("%Y-%m-%d"))
        if key not in self._daily:
            self._daily[key] = self.h.bars_daily(symbol, asof)
        return self._daily[key]


@dataclass
class DeskConfig:
    max_sessions: int = 40
    max_usd: float = 5.0
    max_behind_min: Optional[float] = None   # live only: skip a trigger whose bar is older than this (the desk fell behind)
    mask: bool = False                       # hide names and dates from the analyst (default on for rehearsals)
    mode: str = "shadow"
    budget_per_run: bool = False             # rehearsals: count the caps per rehearsed run, not per wall-clock day (many past days run in one real day)
    routine_share: float = 0.34              # routine looks may use at most this share of max_sessions; the rest is kept for ML buys (the 2026-11-07
                                             # batches spent 250 of 278 sessions on routine looks and skipped 167 ML buys for "limit reached")
    memory_looks: int = 3                    # earlier verdicts on the same stock shown to the analyst (0 = none)


def pick_newest_run(root: Path = LOGS) -> Optional[str]:
    """The newest sandbox / rehearsal run (run ids end in a UTC stamp)."""
    names = [p.name for p in Path(root).iterdir() if p.name.startswith(RUN_PREFIXES) and (p / "events.jsonl").exists()]
    return max(names, key=lambda n: n.rsplit("_", 1)[-1]) if names else None


def logged_ml(payload: dict) -> dict:
    """The ML reading exactly as the runner logged it with the decision (never recomputed)."""
    f = payload.get("features") or {}
    rule = payload.get("rule_id", "")
    p, thr = f.get("ml_probability"), f.get("ml_threshold")
    base = {"model": rule, "as_logged_with_the_decision_at": payload.get("bar_time"), "blind_spot": "this model sees about one day of history; nothing about the week, month or sector"}
    if p is None or thr is None:
        return {**base, "decision": f"logged action: {payload.get('action')} ({payload.get('reason_code')}); no probability was logged for this rule"}
    inputs = f.get("ml_inputs") or {}
    show = {k: (None if inputs.get(k) is None else round(float(inputs[k]), 5)) for k in
            ("ret_12", "ret_78", "ret_since_open", "overnight_gap", "range_pos_78", "close_vwap", "vol_ratio_12v78") if k in inputs}
    return {**base, "confidence_pct": round(100 * float(p), 1), "needs_pct": round(100 * float(thr), 1), "decision": "BUY" if p >= thr else "no buy",
            "what_it_means": "chance the next hour beats the trading cost", "some_inputs": show}


class LogTail:
    """Reads new complete lines from a log file, read-only. A half-written last line is left for the next poll."""

    def __init__(self, path: Path):
        self.path, self.pos, self.buf = Path(path), 0, b""

    def new_records(self) -> list[dict]:
        try:
            with open(self.path, "rb") as f:
                f.seek(self.pos)
                chunk = f.read()
        except FileNotFoundError:
            return []
        self.pos += len(chunk)
        self.buf += chunk
        *lines, self.buf = self.buf.split(b"\n")
        out = []
        for ln in lines:
            if ln.strip():
                try:
                    out.append(json.loads(ln))
                except ValueError:
                    continue
        return out


@dataclass
class DeskWatch:
    run_id: str
    log_path: Path
    history: Any                                    # a HistorySource (CachedHistory in real use, a fake in tests)
    desklog: DeskLog
    cfg: DeskConfig = field(default_factory=DeskConfig)
    analyst_fn: Callable = run_analyst
    client: Any = None
    now_fn: Callable[[], pd.Timestamp] = lambda: pd.Timestamp.now(tz="UTC")
    heartbeat_path: Optional[Path] = HEARTBEAT
    watchlist: list = field(default_factory=list)   # symbols seen in decisions, in order of appearance
    latest: dict = field(default_factory=dict)      # symbol -> latest decision payload at or before the bar being handled
    is_rehearsal: bool = False
    stats: dict = field(default_factory=lambda: {"sessions": 0, "skipped": 0, "errors": 0})
    _tail: Optional[LogTail] = None
    _budget_noted: set = field(default_factory=set)

    def __post_init__(self):
        self._tail = LogTail(self.log_path)
        self.is_rehearsal = self.run_id.startswith("rehearsal")
        if self.is_rehearsal and not self.cfg.mask:
            self.cfg.mask = True

    # ----- budgets -----
    def _day(self) -> str:
        return self.now_fn().tz_convert(ET).strftime("%Y-%m-%d")

    def _counted_sessions(self) -> list[tuple]:
        """(kind, cost) of the sessions that count against the caps: this run's (budget_per_run) or today's (wall clock), and only sessions
        in the desk's current mode. A re-run relabels the old sessions (for example shadow_v1), so they must not eat the new run's budget:
        on 2026-11-08 they did, and the re-run skipped every ML buy as "12 of 12"."""
        day = self._day()
        out = []
        q = ("SELECT COALESCE(s.input_tokens,0),COALESCE(s.output_tokens,0),COALESCE(s.cache_read_tokens,0),COALESCE(s.cache_write_tokens,0),"
             "s.started_utc,s.run_id,s.mode,c.kind FROM sessions s LEFT JOIN session_ctx c ON c.session_id=s.id")
        for inp, outp, cr, cw, started, rid, mode, kind in self.desklog.db.execute(q):
            if mode != self.cfg.mode:
                continue
            if (rid == self.run_id) if self.cfg.budget_per_run else (pd.Timestamp(started, tz="UTC").tz_convert(ET).strftime("%Y-%m-%d") == day):
                out.append((kind, cost_usd({"input": inp, "output": outp, "cache_read": cr, "cache_write": cw})))
        return out

    def budget_left(self, kind: str = "ml_buy") -> tuple[bool, str]:
        """(room for another session of this kind, why not). Counted per New York calendar day of the wall clock, over every desk session that
        day; with budget_per_run (rehearsals) counted over the sessions of this run only. Routine looks get at most `routine_share` of the
        session cap, so an ML buy late in the day still finds room."""
        rows = self._counted_sessions()
        n, usd = len(rows), sum(c for _, c in rows)
        if n >= self.cfg.max_sessions:
            return False, f"daily session limit reached ({n} of {self.cfg.max_sessions})"
        if usd >= self.cfg.max_usd:
            return False, f"daily spending limit reached (${usd:.2f} of ${self.cfg.max_usd:.2f})"
        if kind == "routine":
            n_routine = sum(1 for k, _ in rows if k == "routine")
            cap = max(1, int(self.cfg.max_sessions * self.cfg.routine_share))
            if n_routine >= cap:
                return False, f"routine looks capped at {cap} of {self.cfg.max_sessions} sessions; the rest is kept for ML buys"
        return True, ""

    def _note_budget(self, why: str) -> None:
        key = (self._day(), why.split(" (")[0])
        if key not in self._budget_noted:
            self._budget_noted.add(key)
            self.desklog.add_trigger(self.run_id, "budget", "*", bar_time=None, decision_id=None, outcome="skipped", reason=why)

    # ----- the schedule -----
    def _spacing_ok(self, symbol: str, asof: pd.Timestamp, gap: pd.Timedelta) -> bool:
        last = self.desklog.last_asof(self.run_id, symbol, mode=self.cfg.mode)
        return last is None or abs(asof - pd.Timestamp(last)) >= gap

    def _terminal(self, symbol: str, asof: pd.Timestamp) -> tuple[Terminal, str, dict, list]:
        """The terminal for one session: as-of the decision bar's close, `ml_fn` answering with the numbers LOGGED with each stock's latest decision."""
        peers = [s for s in self.watchlist if s != symbol]
        names = [symbol] + peers + [MARKET_SYMBOL]
        aliases = {}
        if self.cfg.mask:
            aliases = {s: ("MARKET" if s == MARKET_SYMBOL else f"STOCK_{chr(65 + i)}") for i, s in enumerate(names)}
        shown = lambda s: aliases.get(s, s)   # noqa: E731
        latest = dict(self.latest)

        def ml_fn(real: str, df: pd.DataFrame) -> dict:
            p = latest.get(real)
            return logged_ml(p) if p else {"decision": "no reading was logged for this stock", "available": False}

        term = Terminal(self.history, asof, ml_fn=ml_fn, aliases=aliases, mask_dates=self.cfg.mask)
        return term, shown(symbol), aliases, peers

    def _memory(self, symbol: str, asof: pd.Timestamp) -> str:
        """The desk's memory of this stock: its last few verdicts before now, so a session is cumulative, not a cold start at the latest bar.
        Masked: no dates or names, only 'how long ago'. Nothing after the as-of time is ever included (the query is bounded by asof)."""
        if not self.cfg.memory_looks:
            return ""
        looks = self.desklog.earlier_looks(symbol, str(asof), self.cfg.mode, n=self.cfg.memory_looks)
        if not looks:
            return ""
        lines = []
        for lk in looks:
            try:
                ago = asof - pd.Timestamp(lk["asof_utc"]).tz_convert("UTC")
                when = f"{int(ago.total_seconds() // 60)} min ago" if ago < pd.Timedelta(days=1) else f"{ago.days} trading day(s) ago" if ago.days <= 1 else f"{ago.days} day(s) ago"
            except (TypeError, ValueError):
                when = "earlier"
            tc = f" (trend then: {lk['trend_context']})" if lk.get("trend_context") else ""
            lines.append(f"- {when}: {lk.get('action') or '?'}{tc}: {lk.get('reason') or ''}".strip())
        return ("\nYour earlier looks at THIS stock (most recent first). Build on them: say what changed since, and do not repeat an analysis that still holds.\n"
                + "\n".join(lines))

    def _run_session(self, symbol: str, payload: dict, kind: str, decision_id: str, ml_bought: bool) -> Optional[int]:
        asof = _bar_close(payload["bar_time"])
        term, shown, aliases, peers = self._terminal(symbol, asof)
        if kind == "ml_buy":
            term.must_look = ("levels", "box", "compare")      # the full look: no verdict on an ML buy without the levels, the box and the peers
        ctx = f"Other stocks on this desk's list you can compare with: {', '.join(aliases.get(s, s) for s in peers) or 'none'}. {aliases.get(MARKET_SYMBOL, MARKET_SYMBOL)} is the market fund."
        ctx += self._memory(symbol, asof)
        res = self.analyst_fn(term, shown, client=self.client, log=self.desklog, mode=self.cfg.mode, run_id=self.run_id, context=ctx)
        if res.session_id is not None:
            self.desklog.set_ctx(res.session_id, kind=kind, decision_id=decision_id, bar_time=payload["bar_time"], ml_bought=ml_bought,
                                 ml=logged_ml(payload) if ml_bought else None, aliases=aliases, mask_dates=self.cfg.mask, peers=peers)
        self.stats["sessions"] += 1
        return res.session_id

    def _handle_bar(self, bar_decisions: list[dict], newest_bar: Optional[pd.Timestamp]) -> None:
        """All decisions of one bar. ML buys first (they always get a look if the budget allows), then routine looks."""
        order = sorted(bar_decisions, key=lambda r: (0 if self._is_ml_buy(r["payload"]) else 1))
        for r in order:
            p, sym, did = r["payload"], r["payload"]["symbol"], r["record_id"]
            ml_buy = self._is_ml_buy(p)
            kind = "ml_buy" if ml_buy else "routine"
            asof = _bar_close(p["bar_time"])
            if ml_buy and self.desklog.trigger_seen(self.run_id, did, kind):
                continue
            if not ml_buy:
                last = self.desklog.last_asof(self.run_id, sym, mode=self.cfg.mode)
                if last is not None and asof - pd.Timestamp(last) < ROUTINE_EVERY:
                    continue                                           # not due: silent
                if self.desklog.trigger_seen(self.run_id, did, kind):
                    continue
            if self.cfg.max_behind_min is not None and newest_bar is not None and (newest_bar - pd.Timestamp(p["bar_time"])) > pd.Timedelta(minutes=self.cfg.max_behind_min):
                if ml_buy:
                    self.desklog.add_trigger(self.run_id, kind, sym, bar_time=p["bar_time"], decision_id=did, outcome="skipped", reason="the desk was behind: this bar is too old to look at")
                    self.stats["skipped"] += 1
                continue
            if not self._spacing_ok(sym, asof, MIN_GAP):
                if ml_buy:
                    self.desklog.add_trigger(self.run_id, kind, sym, bar_time=p["bar_time"], decision_id=did, outcome="skipped", reason="another session for this stock within 15 minutes")
                    self.stats["skipped"] += 1
                continue
            ok, why = self.budget_left(kind)
            if not ok:
                if ml_buy or not why.startswith("routine looks capped"):
                    self._note_budget(why)
                if ml_buy:
                    self.desklog.add_trigger(self.run_id, kind, sym, bar_time=p["bar_time"], decision_id=did, outcome="skipped", reason=why)
                    self.stats["skipped"] += 1
                continue
            try:
                sid = self._run_session(sym, p, kind, did, ml_buy)
            except Exception as e:  # noqa: BLE001  a bug or a data error in one session must never stop the desk
                self.stats["errors"] += 1
                self.desklog.add_trigger(self.run_id, kind, sym, bar_time=p["bar_time"], decision_id=did, outcome="skipped", reason=f"error: {type(e).__name__}: {str(e)[:200]}")
                continue
            self.desklog.add_trigger(self.run_id, kind, sym, bar_time=p["bar_time"], decision_id=did, outcome="session", session_id=sid)
            self._beat()

    @staticmethod
    def _is_ml_buy(p: dict) -> bool:
        return p.get("action") == "BUY" and str(p.get("rule_id", "")).startswith(ML_RULE_PREFIXES)

    # ----- the loop -----
    def poll(self) -> int:
        """Read what the runner wrote since last time and handle it. Returns the number of decision records seen."""
        recs = [r for r in self._tail.new_records() if r.get("record_type") == "decision"]
        by_bar: dict[str, list[dict]] = {}
        for r in recs:
            by_bar.setdefault(r["payload"]["bar_time"], []).append(r)
        newest = max((pd.Timestamp(b) for b in by_bar), default=None)
        for bar in sorted(by_bar, key=pd.Timestamp):
            for r in by_bar[bar]:
                s = r["payload"]["symbol"]
                if s not in self.watchlist:
                    self.watchlist.append(s)
                self.latest[s] = r["payload"]
            self._handle_bar(by_bar[bar], newest)
        self._beat()
        return len(recs)

    def _beat(self) -> None:
        if not self.heartbeat_path:
            return
        n, usd = self.desklog.spent_on(self.now_fn().strftime("%Y-%m-%d"))
        try:
            self.heartbeat_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.heartbeat_path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"at": self.now_fn().strftime("%Y-%m-%dT%H:%M:%SZ"), "pid": os.getpid(), "run_id": self.run_id, "sessions_today_utc": n,
                                       "usd_today_utc": round(usd, 3), "max_sessions": self.cfg.max_sessions, "max_usd": self.cfg.max_usd, **self.stats}))
            tmp.replace(self.heartbeat_path)
        except OSError:
            pass

    def run(self, *, once: bool = False, poll_s: float = 5.0, idle_exit_s: Optional[float] = None, sleep=time.sleep) -> None:
        idle_since = time.monotonic()
        while True:
            if self.poll():
                idle_since = time.monotonic()
            if once:
                return
            if idle_exit_s is not None and time.monotonic() - idle_since > idle_exit_s:
                return
            sleep(poll_s)
