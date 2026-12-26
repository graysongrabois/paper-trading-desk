"""Operator console (R17.2, R17.3, UI-OP1–OP5): a control channel separate from the read-only viewer.

Commands are written as `operator` records to a control log (logs/console/events.jsonl) and
mirrored in a small state file the live runner polls. The engine starts STOPPED; only an
explicit START from the operator lets strategy or sandbox trading begin (R17.11).

CLI:  python -m aise.live.console status|start|pause|resume|stop|estop|watchlist AAPL,MSFT|reset
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional
from zoneinfo import ZoneInfo

from ..clock import WallClock
from ..eventlog import EventLog
from ..paths import LOGS

CONSOLE_DIR = LOGS / "console"
STATE_FILE = CONSOLE_DIR / "state.json"
COMMANDS = {"START", "PAUSE", "RESUME", "STOP", "EMERGENCY_STOP", "WATCHLIST_SET", "BREAKER_RESET", "BATCH_START", "BATCH_CANCEL", "OWNER_CALL",
            "CARRY_MODE", "CARRY_ENVELOPE", "CARRY_CALL"}
CARRY_MODES = ("OFF", "ASK", "AUTO", "MANUAL")                       # overnight carry (live/carry.py); OFF is the default
CARRY_CALLS = ("APPROVE", "SKIP", "PLAN", "CLEAR")
CARRY_ENVELOPE_KEYS = {"max_names": (0, 5), "max_nights": (1, 10), "min_stop_pct": (0.002, 0.2), "max_stop_pct": (0.002, 0.25), "max_notional": (0, 2000),
                       "allow_weekend_auto": (0, 1), "no_bearish": (0, 1), "safety_stop_pct": (0.01, 0.10)}
PRICE_FLOOR = 20.0
MAX_PRICE_ONE_SHARE = 800.0   # one share must fit under the per-symbol exposure cap (R17.4), or the first buy would trip a breaker
MAX_WATCHLIST_FREE_STREAM = 30
OWNER_CALLS = ("SELL_NOW", "BUY_NOW", "HOLD", "RELEASE_HOLD", "NEVER_BUY", "ALLOW_BUY", "CLEAR_ALL")      # the owner's per-stock calls (live/owner.py enforces them)
_OWNER_SYM = re.compile(r"^[A-Z][A-Z.]{0,5}$")


def _now() -> str:
    return datetime.now(tz=timezone.utc).isoformat().replace("+00:00", "Z")


def read_state() -> dict:
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text())
    return {"status": "STOPPED", "watchlist": [], "updated_at": None, "last_command": None, "halt_reason": ""}


def _write_state(state: dict) -> None:
    CONSOLE_DIR.mkdir(parents=True, exist_ok=True)
    state["updated_at"] = _now()
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=1))
    tmp.replace(STATE_FILE)


HEARTBEAT_FILE = CONSOLE_DIR / "heartbeat.json"


def write_heartbeat(run_id: str, dry_run: bool, status: str, pid: int, held: Optional[list] = None) -> None:
    """`held` = the stocks the runner holds right now (the cockpit's Sell now button needs it; the runner re-checks before it sells)."""
    CONSOLE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = HEARTBEAT_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps({"at": _now(), "run_id": run_id, "dry_run": dry_run, "status": status, "pid": pid, "held": sorted(held or [])}))
    tmp.replace(HEARTBEAT_FILE)


def _runner_process_alive(pid) -> bool:
    """Is this pid a sandbox runner that is still running? Asked only when the heartbeat is stale."""
    try:
        out = subprocess.run(["ps", "-p", str(int(pid)), "-o", "command="], capture_output=True, text=True, timeout=3).stdout
    except Exception:  # noqa: BLE001
        return False
    return "aise.live.runner" in out


def read_heartbeat(max_age_s: float = 90.0) -> dict:
    """{'alive': bool, 'age_s': float|None, 'stale': bool, ...}. Alive means a heartbeat newer than max_age_s, OR an older one whose runner
    process still exists ('stale': True). The second case is the warm-up of a model brain on a long watchlist: it runs for minutes without
    a heartbeat, and calling that 'stopped' was wrong (it also let a second runner be launched beside it)."""
    if not HEARTBEAT_FILE.exists():
        return {"alive": False, "age_s": None, "stale": False}
    hb = json.loads(HEARTBEAT_FILE.read_text())
    age = (datetime.now(tz=timezone.utc) - datetime.fromisoformat(hb["at"].replace("Z", "+00:00"))).total_seconds()
    fresh = age <= max_age_s
    busy = (not fresh) and hb.get("pid") is not None and _runner_process_alive(hb["pid"])
    return {**hb, "age_s": age, "alive": fresh or busy, "stale": busy}


class Console:
    def __init__(self, who: str = "operator"):
        self.who = who
        CONSOLE_DIR.mkdir(parents=True, exist_ok=True)
        self.log = EventLog("console", WallClock(), root=LOGS, fsync=True)

    def _owner_call(self, state: dict, params: dict) -> str:
        """One per-stock call from the owner. Adds an id and a time (the log, the cockpit and the auditor refer to the call by that id).
        The call is written into `params` so the console log carries it; the runner only ever reads it from the state file."""
        call, sym = str(params.get("call") or "").upper(), str(params.get("symbol") or "").upper()
        if call not in OWNER_CALLS:
            return f"refused: unknown call; one of {list(OWNER_CALLS)}"
        owner = state.setdefault("owner", {"hold": {}, "never_buy": {}, "sell_now": [], "buy_now": []})
        for k, empty in (("hold", {}), ("never_buy", {}), ("sell_now", []), ("buy_now", [])):
            owner.setdefault(k, empty)
        if call == "CLEAR_ALL":
            state.pop("owner", None)
            return "ok"
        if not _OWNER_SYM.match(sym):
            return "refused: bad symbol"
        rec = {"id": params.get("id") or uuid.uuid4().hex[:8], "symbol": sym, "at": _now(), "who": self.who}
        params["id"] = rec["id"]
        if call == "SELL_NOW":
            owner["sell_now"].append(rec)
        elif call == "BUY_NOW":
            owner["buy_now"].append(rec)
        elif call == "HOLD":
            owner["hold"][sym] = rec
        elif call == "NEVER_BUY":
            owner["never_buy"][sym] = rec
        elif call == "RELEASE_HOLD":
            owner["hold"].pop(sym, None)
        elif call == "ALLOW_BUY":
            owner["never_buy"].pop(sym, None)
        return "ok"

    def _carry(self, state: dict, cmd: str, params: dict) -> str:
        """Overnight carry settings (the runner only reads them). Mode and envelope persist; a per-stock call counts only on the day it was made."""
        c = state.setdefault("carry", {"mode": "OFF", "envelope": {}, "calls": {}})
        c.setdefault("envelope", {}), c.setdefault("calls", {})
        if cmd == "CARRY_MODE":
            m = str(params.get("mode") or "").upper()
            if m not in CARRY_MODES:
                return f"refused: mode must be one of {list(CARRY_MODES)}"
            c["mode"] = m
            return "ok"
        if cmd == "CARRY_ENVELOPE":
            new = dict(c["envelope"])
            for k, v in (params.get("envelope") or {}).items():
                if k not in CARRY_ENVELOPE_KEYS:
                    return f"refused: unknown envelope field {k}"
                lo, hi = CARRY_ENVELOPE_KEYS[k]
                try:
                    v = float(v)
                except (TypeError, ValueError):
                    return f"refused: {k} must be a number"
                if not lo <= v <= hi:
                    return f"refused: {k} must be between {lo} and {hi}"
                new[k] = v
            c["envelope"] = new
            return "ok"
        call, sym = str(params.get("call") or "").upper(), str(params.get("symbol") or "").upper()
        if call not in CARRY_CALLS or not _OWNER_SYM.match(sym):
            return f"refused: call must be one of {list(CARRY_CALLS)} with a ticker"
        if call == "CLEAR":
            c["calls"].pop(sym, None)
            return "ok"
        day = datetime.now(tz=ZoneInfo("America/New_York")).date().isoformat()
        rec = {"call": call, "day": day, "at": _now(), "who": self.who, "id": params.get("id") or uuid.uuid4().hex[:8]}
        if call == "PLAN":
            pl = params.get("plan") or {}
            if not isinstance(pl, dict) or not isinstance(pl.get("carry"), bool):
                return "refused: a plan needs carry true/false (and nights, stop_pct)"
            rec["plan"] = {"carry": pl["carry"], "nights": int(pl.get("nights", 1)), "stop_pct": float(pl.get("stop_pct", 0.015))}
        params["id"] = rec["id"]
        c["calls"][sym] = rec
        return "ok"

    def command(self, cmd: str, params: Optional[dict] = None) -> dict:
        if cmd not in COMMANDS:
            raise ValueError(f"unknown command {cmd}; one of {sorted(COMMANDS)}")
        params = params or {}
        state = read_state()
        result = "ok"
        if cmd == "START":
            state["status"] = "RUNNING"
            state["started_at"] = _now()
            state["halt_reason"] = ""
        elif cmd == "PAUSE":
            state["status"] = "PAUSED" if state["status"] == "RUNNING" else state["status"]
        elif cmd == "RESUME":
            state["status"] = "RUNNING" if state["status"] == "PAUSED" else state["status"]
        elif cmd == "STOP":
            state["status"] = "STOPPING"
        elif cmd == "EMERGENCY_STOP":
            state["status"] = "EMERGENCY_STOP"
        elif cmd == "BREAKER_RESET":
            state["status"] = "STOPPED"
            state["halt_reason"] = ""
            state.pop("owner", None)           # R17.11: nothing the owner asked for in an earlier session carries over
        elif cmd == "OWNER_CALL":
            result = self._owner_call(state, params)
        elif cmd in ("CARRY_MODE", "CARRY_ENVELOPE", "CARRY_CALL"):
            result = self._carry(state, cmd, params)
        elif cmd == "WATCHLIST_SET":
            checks = params.get("checks", {})
            failing = [s for s, c in checks.items() if not c.get("ok") and not params.get("override", {}).get(s)]
            if failing:
                result = f"refused: {failing} fail eligibility; pass override={{symbol: reason}} to force (logged as outside the cost-sane universe)"
            else:
                state["watchlist"] = params["symbols"]
        rec = self.log.write("operator", {"command": cmd, "who": self.who, "params": params, "result": result})
        state["last_command"] = {"command": cmd, "at": rec["committed_at"], "record_id": rec["record_id"]}
        _write_state(state)
        return {"result": result, "state": state}


def eligibility(symbols: list[str], prices: dict[str, float], spreads_bp: dict[str, float], identity_flags: set[str],
                spread_cap_bp: float = 10.0) -> dict[str, dict]:
    """R17.3: price floor, spread cap, identity resolved, free-stream symbol cap."""
    out = {}
    for s in symbols:
        px = prices.get(s)
        sp = spreads_bp.get(s)
        reasons = []
        if px is None:
            reasons.append("no quote")
        elif px < PRICE_FLOOR:
            reasons.append(f"price {px:.2f} < ${PRICE_FLOOR:.0f} floor (cost in bp too high)")
        if px is not None and px > MAX_PRICE_ONE_SHARE:
            reasons.append(f"price {px:.2f} > ${MAX_PRICE_ONE_SHARE:.0f}: one share exceeds the per-symbol exposure cap")
        if sp is not None and sp > spread_cap_bp:
            reasons.append(f"half-spread {sp:.1f} bp > {spread_cap_bp} bp cap")
        if s in identity_flags:
            reasons.append("ticker identity flagged (possible reuse)")
        out[s] = {"ok": not reasons, "reasons": reasons, "price": px, "half_spread_bp": sp}
    if len(symbols) > MAX_WATCHLIST_FREE_STREAM:
        for s in symbols[MAX_WATCHLIST_FREE_STREAM:]:
            out[s]["ok"] = False
            out[s]["reasons"].append(f"beyond the {MAX_WATCHLIST_FREE_STREAM}-symbol free-stream cap")
    return out


def main(argv: list[str]) -> None:
    if not argv:
        print(json.dumps(read_state(), indent=1))
        return
    cmd = argv[0].upper()
    c = Console()
    if cmd == "STATUS":
        print(json.dumps(read_state(), indent=1))
    elif cmd == "WATCHLIST":
        syms = [s.strip().upper() for s in argv[1].split(",") if s.strip()]
        from .watch import check_watchlist

        checks = check_watchlist(syms)
        override = {}
        for a in argv[2:]:
            if a.startswith("--override="):
                for s in a.split("=", 1)[1].split(","):
                    override[s.upper()] = "operator override"
        print(json.dumps(c.command("WATCHLIST_SET", {"symbols": syms, "checks": checks, "override": override}), indent=1, default=str))
    elif cmd == "ESTOP":
        print(json.dumps(c.command("EMERGENCY_STOP"), indent=1))
    elif cmd == "RESET":
        print(json.dumps(c.command("BREAKER_RESET"), indent=1))
    else:
        print(json.dumps(c.command(cmd), indent=1))


if __name__ == "__main__":
    main(sys.argv[1:])
