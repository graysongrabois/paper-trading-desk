"""The cockpit's control channel (COCKPIT_PLAN.md §5, §8; UI-OP1, UI-OP2): the ONLY code in the viewer that can change anything.

Every command goes through `Console.command`, exactly like the Operator Console page, so it is written to the console's
hash-chained log as an operator event before the runner sees it. This module cannot place, size or edit an order.
What it can do:
    /control/command    START | PAUSE | RESUME | STOP | EMERGENCY_STOP | BREAKER_RESET
    /control/watchlist  set the watchlist (eligibility checked against live quotes; an override needs a typed reason). While RUNNING or PAUSED a name
                        can be added, or removed (its position is kept to the close, or sold now); see below
    /control/owner_call Sell now | Hold | Never buy for one stock (and the two releases); live/owner.py is what enforces them
    /control/launch     start the sandbox runner as a DRY RUN (always --dry-run; it waits STOPPED for the operator's START)
    /control/rehearse   replay a past day through the dry-run pipeline (never touches the console, heartbeat or broker)
Launching with paper orders is deliberately not offered here: that stays in the terminal until the live path is reviewed.
"""
from __future__ import annotations

import re
import subprocess
import sys
from typing import Optional

from ..paths import LOGS, ROOT

COMMANDS = ("START", "PAUSE", "RESUME", "STOP", "EMERGENCY_STOP", "BREAKER_RESET")
NEED_RUNNER = ("START", "PAUSE", "RESUME", "STOP")
_SYM = re.compile(r"^[A-Z][A-Z.]{0,5}$")
_popen = subprocess.Popen          # tests replace this
_rehearsal: dict = {"proc": None}


def _who(body: dict) -> str:
    return re.sub(r"[^A-Za-z0-9 _.-]", "", str(body.get("who") or "operator"))[:40] or "operator"


def _symbols(raw, most: int) -> Optional[list[str]]:
    if not isinstance(raw, list) or not raw or len(raw) > most:
        return None
    out = [str(s).strip().upper() for s in raw]
    return out if all(_SYM.match(s) for s in out) and len(set(out)) == len(out) else None


def _rule_ok(rule: str) -> bool:
    from . import cockpit

    return isinstance(rule, str) and any(r["id"] == rule for r in cockpit.rules())


def _console(who: str, cmd: str, params: Optional[dict] = None) -> dict:
    from ..live.console import Console

    c = Console(who=who)
    try:
        return c.command(cmd, params)
    finally:
        c.log.close()      # one writer at a time on the console's hash chain


def handle(path: str, body: dict) -> tuple[int, dict]:
    """-> (HTTP status, JSON). Anything not explicitly allowed is refused."""
    from ..live.console import read_heartbeat, read_state

    who = _who(body)
    if path == "/control/command":
        cmd = str(body.get("cmd") or "").upper()
        if cmd not in COMMANDS:
            return 400, {"error": f"unknown command; one of {list(COMMANDS)}"}
        hb, state = read_heartbeat(), read_state()
        if cmd in NEED_RUNNER and not hb.get("alive"):
            return 409, {"error": "No sandbox runner is running, so this would do nothing. Launch one first."}
        if cmd == "START" and not state.get("watchlist"):
            return 409, {"error": "Set a watchlist first; Start with an empty watchlist does nothing."}
        res = _console(who, cmd)
        return 200, {"ok": True, "cmd": cmd, "result": res["result"], "status": res["state"]["status"]}

    if path == "/control/watchlist":
        syms = _symbols(body.get("symbols"), 30)
        if syms is None:
            return 400, {"error": "symbols must be 1 to 30 different tickers"}
        override = {str(k).upper(): str(v)[:200] for k, v in (body.get("override") or {}).items() if len(str(v).strip()) >= 5} if isinstance(body.get("override"), dict) else {}
        state0 = read_state()
        status0 = state0.get("status", "STOPPED")
        if status0 not in ("STOPPED", "RUNNING", "PAUSED"):
            return 409, {"error": f"The session is {status0.lower().replace('_', ' ')}; the list cannot change now."}
        before = list(state0.get("watchlist") or [])
        removed = [x for x in before if x not in syms] if status0 != "STOPPED" else []
        action = str(body.get("removed_action") or "keep").lower()
        if action not in ("keep", "sell"):
            return 400, {"error": "removed_action must be keep or sell"}
        from ..live.watch import check_watchlist

        checks = check_watchlist([x for x in syms if x not in before] if status0 != "STOPPED" else syms)      # a running list: only the NEW names need the eligibility look
        if status0 != "STOPPED":
            checks = {**{x: {"ok": True, "reasons": [], "price": None, "half_spread_bp": None} for x in syms if x in before}, **checks}
        params = {"symbols": syms, "checks": checks, "override": override}
        source = re.sub(r"[^a-z_]", "", str(body.get("source") or "").lower())[:20]       # where the owner got the names from (for example "scout", "lead"); only logged
        if source:
            params["source"] = source
        if status0 != "STOPPED":
            # Running list. A name taken off first gets a Never buy (so a buy decided a moment before can never reach the guard's
            # "on the watchlist" check, which would be critical), and its position, if any, either stays until the close or is sold now.
            # A name put back lifts the Never buy that the removal put there.
            held_now = set(read_heartbeat().get("held") or [])
            for x in removed:
                _console("watchlist_remove", "OWNER_CALL", {"call": "NEVER_BUY", "symbol": x})
                if action == "sell" and x in held_now:
                    _console(who, "OWNER_CALL", {"call": "SELL_NOW", "symbol": x})
            from ..live.owner import owner_state

            for x in syms:
                if x in owner_state(read_state()).never_buy and ((read_state().get("owner") or {}).get("never_buy", {}).get(x) or {}).get("who") == "watchlist_remove":
                    _console(who, "OWNER_CALL", {"call": "ALLOW_BUY", "symbol": x})
            params["running"] = True
            params["removed"] = removed
        res = _console(who, "WATCHLIST_SET", params)
        return (200 if res["result"] == "ok" else 409), {"ok": res["result"] == "ok", "result": res["result"], "checks": checks, "watchlist": res["state"].get("watchlist", []),
                                                         "removed": removed, "held_kept": sorted(x for x in removed if x in set(read_heartbeat().get("held") or [])) if action == "keep" else []}

    if path == "/control/owner_call":
        # Sell now / Hold / Never buy for ONE stock (live/owner.py enforces them; OWNER_CONTROLS_SCOPE.md). Refusals are not logged: nothing happened.
        from ..live.console import OWNER_CALLS

        call, sym = str(body.get("call") or "").upper(), str(body.get("symbol") or "").strip().upper()
        if call not in OWNER_CALLS or call == "CLEAR_ALL":
            return 400, {"error": f"unknown call; one of {[c for c in OWNER_CALLS if c != 'CLEAR_ALL']}"}
        if not _SYM.match(sym):
            return 400, {"error": "bad ticker"}
        hb, state = read_heartbeat(), read_state()
        if not hb.get("alive"):
            return 409, {"error": "No sandbox runner is running, so this would do nothing."}
        if state.get("status") not in ("RUNNING", "PAUSED"):
            return 409, {"error": f"The session is {str(state.get('status')).lower().replace('_', ' ')}; your call would not be read. Start it first."}
        if call == "SELL_NOW" and sym not in (hb.get("held") or []):
            return 409, {"error": f"{sym} is not held right now, so there is nothing to sell."}
        if call == "BUY_NOW":
            if sym in (hb.get("held") or []):
                return 409, {"error": f"{sym} is already held."}
            if sym not in (state.get("watchlist") or []):
                return 409, {"error": f"{sym} is not on the watchlist; add it first."}
            if state.get("status") != "RUNNING":
                return 409, {"error": "The session is paused: Pause means no new buys."}
        if call in ("HOLD", "NEVER_BUY") and sym not in (state.get("watchlist") or []):
            return 409, {"error": f"{sym} is not on the watchlist."}
        res = _console(who, "OWNER_CALL", {"call": call, "symbol": sym})
        if res["result"] != "ok":
            return 409, {"error": res["result"]}
        return 200, {"ok": True, "call": call, "symbol": sym, "owner": res["state"].get("owner") or {}}

    if path == "/control/carry":
        # overnight carry (live/carry.py): mode OFF | ASK | AUTO | MANUAL, the envelope, and per-stock Approve / Skip for today.
        # The runner acts on it only if it was launched with --allow-carry; the reply says so.
        what = str(body.get("what") or "").lower()
        if what == "mode":
            res = _console(who, "CARRY_MODE", {"mode": str(body.get("mode") or "").upper()})
        elif what == "envelope":
            res = _console(who, "CARRY_ENVELOPE", {"envelope": body.get("envelope") or {}})
        elif what == "call":
            sym = str(body.get("symbol") or "").strip().upper()
            if not _SYM.match(sym):
                return 400, {"error": "bad ticker"}
            res = _console(who, "CARRY_CALL", {"call": str(body.get("call") or "").upper(), "symbol": sym, "plan": body.get("plan")})
        else:
            return 400, {"error": "what must be mode, envelope or call"}
        if res["result"] != "ok":
            return 409, {"error": res["result"]}
        return 200, {"ok": True, "carry": res["state"].get("carry") or {}}

    if path == "/control/launch":
        rule, entry = body.get("rule"), body.get("entry", "cross")
        if not _rule_ok(rule) or entry not in ("cross", "patient"):
            return 400, {"error": "unknown rule or entry style"}
        if read_heartbeat().get("alive"):
            return 409, {"error": "A sandbox runner is already running. Stop it before launching another."}
        LOGS.mkdir(exist_ok=True)
        cmd = ["bash", str(ROOT / "scripts" / "start_sandbox.sh"), "--dry-run", "--rule", rule, "--entry", entry]   # --dry-run is not optional here
        _popen(cmd, cwd=ROOT, stdout=open(LOGS / "sandbox_runner.out", "ab"), stderr=subprocess.STDOUT, start_new_session=True)
        return 200, {"ok": True, "launched": "dry run", "rule": rule, "entry": entry, "note": "The runner starts STOPPED and waits for your Start."}

    if path == "/control/rehearse":
        rule = body.get("rule")
        syms = _symbols(body.get("symbols"), 8)
        try:
            delay = min(10.0, max(0.0, float(body.get("delay", 1.0))))
        except (TypeError, ValueError):
            return 400, {"error": "delay must be a number of seconds"}
        if not _rule_ok(rule) or syms is None:
            return 400, {"error": "unknown rule, or symbols must be 1 to 8 different tickers"}
        p = _rehearsal["proc"]
        if p is not None and p.poll() is None:
            return 409, {"error": "A rehearsal is already running."}
        LOGS.mkdir(exist_ok=True)
        cmd = [sys.executable, str(ROOT / "scripts" / "rehearse_sandbox.py"), "--symbols", ",".join(syms), "--rule", rule, "--delay", str(delay)]
        if body.get("clean", True):
            cmd.append("--clean")
        _rehearsal["proc"] = _popen(cmd, cwd=ROOT, stdout=open(LOGS / "rehearsal_runner.out", "ab"), stderr=subprocess.STDOUT, start_new_session=True)
        return 200, {"ok": True, "launched": "rehearsal", "rule": rule, "symbols": syms, "note": "A new REHEARSAL run will appear in a few seconds."}

    return 404, {"error": "unknown control"}
