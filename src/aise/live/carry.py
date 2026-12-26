"""Overnight carry (OVERNIGHT_CARRY_SCOPE.md; spec tests/test_overnight_carry_spec.py). Built 2026-11-08 at the owner's request; DEFAULT OFF.

What it does: a stock the 5-minute rule still wants at the close may be kept overnight instead of being force-sold, protected by a stop order that
rests AT THE BROKER (so a stopped runner or a closed Mac cannot leave it naked), written to a ledger, and adopted by the next morning's runner.

Who decides (scope §4b): mode OFF (default: today's behaviour exactly), ASK (the plan is proposed; the owner approves stock by stock; no answer =
sell), AUTO (the AI's plan, clipped to the envelope; without a usable plan the baseline model rule), MANUAL (the owner alone; no answer = sell).
The ENVELOPE (max names, max nights, stop distance range, notional cap, no weekend carry in AUTO) is enforced here without reading any AI text,
and the AI or the owner can ask for less than the envelope, never more.

Fail-safe rules, in one place:
  * any doubt (missing or non-finite confidence, threshold, entry price; unreadable ledger; stop not confirmed) = SELL, exactly as today;
  * no naked carry: the stop is placed and confirmed BEFORE the name is kept; otherwise it is sold at the close;
  * breaker trips, Emergency stop and every `flatten_all` still sell carried names (the forced paths never consult this module);
  * at launch, a position or an order the ledger does not know = refuse to start (as today), nothing is touched.
Nothing here places an order by itself: the runner calls the broker; this module decides and keeps the books.
"""
from __future__ import annotations

import json
import math
import os
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from .console import CONSOLE_DIR

LEDGER = CONSOLE_DIR / "carry.json"            # live (paper) carries
LEDGER_DRY = CONSOLE_DIR / "carry_dry.json"    # dry-run carries: same logic, no broker
PLANS_DIR = CONSOLE_DIR                         # the AI desk may write carry_plans_<day>.json here (one plan per symbol); read only
MODES = ("OFF", "ASK", "AUTO", "MANUAL")
DEFAULT_MODE = "OFF"
DECIDE_FROM_BEFORE_CLOSE_MIN = 20.0             # proposals are shown from 15:40 (time to answer before the forced exit)
FREEZE_BEFORE_CLOSE_MIN = 5.5                   # final at 15:54:30: before the 15:50 bar (decided ~15:55:05) whose forced SELL the gate refuses


def _finite(x) -> bool:
    try:
        return x is not None and math.isfinite(float(x))
    except (TypeError, ValueError):
        return False


def _now() -> str:
    return datetime.now(tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ------------------------------------------------------------------ the baseline model rule (scope §3)
@dataclass
class CarryConfig:
    enabled: bool = False
    max_names: int = 2
    max_sessions: int = 3
    stop_pct: float = 0.015


def carry_decision(slot: dict, cfg: CarryConfig, *, stop_ok: bool, already_carrying: int) -> dict:
    """Carry iff carry is on, the slot is held, the rule is still long on the last bar AND its confidence is at least the ENTRY threshold, the caps
    hold and the protective stop is in place. Anything missing or odd = sell (today's behaviour)."""
    if not cfg.enabled:
        return {"carry": False, "why": "carry is off: sold at the close as always"}
    for k in ("signal", "confidence", "entry_threshold", "entry_px"):
        if not _finite(slot.get(k)):
            return {"carry": False, "why": f"{k} missing or not a number: any doubt = sell"}
    if int(slot.get("position", 0)) != 1:
        return {"carry": False, "why": "not held"}
    if int(slot["signal"]) != 1:
        return {"carry": False, "why": "the rule no longer wants it"}
    if float(slot["confidence"]) < float(slot["entry_threshold"]):
        return {"carry": False, "why": f"confidence {float(slot['confidence']):.3f} is under the entry threshold {float(slot['entry_threshold']):.3f}"}
    if already_carrying >= cfg.max_names:
        return {"carry": False, "why": f"already carrying {already_carrying} (cap {cfg.max_names})"}
    if int(slot.get("sessions_carried", 0)) >= cfg.max_sessions:
        return {"carry": False, "why": f"carried {slot.get('sessions_carried')} nights already (cap {cfg.max_sessions})"}
    if not stop_ok:
        return {"carry": False, "why": "the protective stop could not be placed or confirmed: no naked carry, sold"}
    return {"carry": True, "why": f"rule still long, confidence {float(slot['confidence']):.3f} >= entry threshold {float(slot['entry_threshold']):.3f}"}


# ------------------------------------------------------------------ who decides (scope §4b)
@dataclass
class Envelope:
    max_names: int = 2
    max_nights: int = 3
    min_stop_pct: float = 0.01
    max_stop_pct: float = 0.04
    max_notional: float = 800.0
    allow_weekend_auto: bool = False   # the owner may allow AUTO to carry over a weekend (console CARRY_ENVELOPE); default: never without approval
    no_bearish: bool = True            # never carry a stock whose 20-session label is bearish (conservative; it only removes carries)
    safety_stop_pct: float = 0.03      # every position bought gets this stop at the broker at once, so a crashed runner or a lost server
                                       # never leaves it unprotected; on restart the runner adopts it from the ledger

    @classmethod
    def from_state(cls, d: Optional[dict]) -> "Envelope":
        e = cls()
        if isinstance(d, dict):
            for k, v in d.items():
                if hasattr(e, k) and _finite(v):
                    setattr(e, k, type(getattr(e, k))(v))
        e.max_names, e.max_nights = max(0, int(e.max_names)), max(1, int(e.max_nights))
        e.min_stop_pct = max(0.002, e.min_stop_pct)
        e.max_stop_pct = max(e.min_stop_pct, e.max_stop_pct)
        e.safety_stop_pct = min(max(e.safety_stop_pct, 0.01), 0.10)
        return e


def _valid_plan(p: Any) -> bool:
    if not isinstance(p, dict) or not isinstance(p.get("carry"), bool):
        return False
    if not p["carry"]:
        return True
    return isinstance(p.get("nights"), (int, float)) and _finite(p["nights"]) and int(p["nights"]) >= 1 and _finite(p.get("stop_pct")) and float(p["stop_pct"]) > 0


def _clip(carry: bool, nights, stop_pct, env: Envelope, source: str, why: str) -> dict:
    n = max(1, min(int(nights), env.max_nights)) if carry else 0
    sp = min(max(float(stop_pct), env.min_stop_pct), env.max_stop_pct)
    return {"carry": bool(carry) and env.max_names > 0, "nights": n, "stop_pct": sp, "source": source, "why": why}


def resolve(*, mode: str, ai: Any, owner: Any, envelope: Envelope, baseline: bool, next_session_gap_days: int = 1) -> dict:
    """One stock's final answer. `owner` is None (no answer), "APPROVE", "SKIP" or a plan dict {carry, nights, stop_pct}."""
    env = envelope
    default_stop = min(max(0.015, env.min_stop_pct), env.max_stop_pct)
    weekend = next_session_gap_days > 1
    mode = (mode or DEFAULT_MODE).upper()
    if mode not in MODES or mode == "OFF":
        return {"carry": False, "nights": 0, "stop_pct": default_stop, "source": "off", "why": "carry is off"}
    if isinstance(owner, dict) and _valid_plan(owner):          # an owner's own plan wins in every mode (still inside the envelope)
        return _clip(owner["carry"], owner.get("nights", 1), owner.get("stop_pct", default_stop), env, "owner", "your own call")
    if owner == "SKIP":
        return {"carry": False, "nights": 0, "stop_pct": default_stop, "source": "owner", "why": "you said sell at the close"}
    ai_ok = _valid_plan(ai)
    if mode == "AUTO":
        if weekend and owner != "APPROVE" and not env.allow_weekend_auto:
            return {"carry": False, "nights": 0, "stop_pct": default_stop, "source": "weekend_rule", "why": "no weekend carry in AUTO without your approval"}
        if ai_ok:
            return _clip(ai["carry"], ai.get("nights", 1), ai.get("stop_pct", default_stop), env, "ai", str(ai.get("reason", ""))[:300])
        return _clip(bool(baseline), 1, default_stop, env, "baseline", "no usable AI plan: the model rule decided")
    if mode == "ASK":
        if owner == "APPROVE":
            if ai_ok and ai["carry"]:
                return _clip(True, ai.get("nights", 1), ai.get("stop_pct", default_stop), env, "owner", "you approved the proposed plan")
            return _clip(True, 1, default_stop, env, "owner", "you approved (one night, default stop)")
        return {"carry": False, "nights": 0, "stop_pct": default_stop, "source": "no_answer", "why": "no answer: sold at the close"}
    # MANUAL: the AI's plan is shown, not used
    if owner == "APPROVE":
        return _clip(True, 1, default_stop, env, "owner", "you approved (one night, default stop)")
    return {"carry": False, "nights": 0, "stop_pct": default_stop, "source": "no_answer", "why": "manual mode, no call: sold at the close"}


def cap_names(cands: list[dict], envelope: Envelope) -> list[dict]:
    """Keep at most `max_names` of the stocks that resolved to carry, the most confident first."""
    yes = [c for c in cands if c.get("carry")]
    yes.sort(key=lambda c: (-(float(c["confidence"]) if _finite(c.get("confidence")) else -1.0), c.get("symbol", "")))
    return yes[: max(0, envelope.max_names)]


def plan_record(ai_plan: Any, *, mode: str, owner: Any, source: str, inputs: Optional[dict] = None) -> dict:
    return {"mode": mode, "owner": owner, "source": source, "ai_plan": ai_plan if isinstance(ai_plan, dict) else None,
            "inputs": dict(inputs or {}), "decided_at": _now()}


def stop_price(entry_or_last: float, stop_pct: float) -> float:
    return round(float(entry_or_last) * (1.0 - float(stop_pct)), 2)


def load_plans(day: str, root: Optional[Path] = None) -> dict:
    """The AI desk's carry plans for the day, {symbol: plan}; missing or unreadable = {} (the baseline rule then applies in AUTO)."""
    p = Path(root if root is not None else PLANS_DIR) / f"carry_plans_{day}.json"
    try:
        js = json.loads(p.read_text())
        return {str(k).upper(): v for k, v in js.items()} if isinstance(js, dict) else {}
    except (OSError, ValueError):
        return {}


# ------------------------------------------------------------------ the ledger
def load_ledger(path: Optional[Path]) -> Optional[dict]:
    """{symbol: entry}. Missing file = {} (nothing carried). Unreadable = None (treated as "nothing carried" at the close and "refuse unless flat"
    at launch)."""
    if path is None:
        return {}
    p = Path(path)
    if not p.exists():
        return {}
    try:
        js = json.loads(p.read_text())
        if not isinstance(js, dict) or not all(isinstance(v, dict) for v in js.values()):
            return None
        return js
    except (OSError, ValueError):
        return None


def save_ledger(path: Optional[Path], ledger: dict) -> None:
    if path is None:
        return
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(ledger, indent=1, sort_keys=True))
    os.replace(tmp, p)


# ------------------------------------------------------------------ the close
def close_sequence(engine, executor, guard, day: str, *, approved: set, ledger_path: Optional[Path], stops: Optional[dict] = None,
                   plans: Optional[dict] = None) -> dict:
    """Replaces `runner.eod_flatten` on a day with approved carries. Every held name NOT approved is sold through the books (reason
    EOD_FLATTEN), then a broker backstop that spares only the carried names; the carried names stay held in the engine and the book and are
    written to the ledger with their stop order id. With nothing approved this is exactly `eod_flatten`."""
    from .runner import engine_positions, eod_flatten

    held = set(getattr(executor, "held_qty", {}) or {})
    carried = sorted(set(approved) & held)
    if not carried:
        out = eod_flatten(engine, executor, guard, day)
        out["carried"] = []
        return out
    sold = []
    for s in sorted(held - set(carried)):
        st = engine.slots.get(s)
        ref = st.last_close if st is not None else executor.entry_px.get(s, 0.0)
        executor.set_context(decision_id=None, bar_time=f"EOD-{day}", rule_id=engine.rule.rule_id, reason="EOD_FLATTEN")
        if executor.sell(s, ref, None):
            sold.append(s)
    backstop = executor.flatten_except(set(carried), "end_of_day_backstop_except_carried") if hasattr(executor, "flatten_except") else {}
    for s, st in engine.slots.items():
        if s not in carried:
            st.position = 0
    ledger = load_ledger(ledger_path) or {}
    for s in carried:
        st = engine.slots.get(s)
        prev = ledger.get(s, {})
        ledger[s] = {"symbol": s, "qty": float(executor.held_qty.get(s, 1.0)), "entry_px": float(executor.entry_px.get(s, getattr(st, "entry_px", 0.0) or 0.0)),
                     "entry_time": str(getattr(st, "entry_time", "") or prev.get("entry_time", "")), "stop_id": (stops or {}).get(s, {}).get("id"),
                     "stop_price": (stops or {}).get(s, {}).get("price"), "sessions_carried": int(prev.get("sessions_carried", 0)),
                     "carried_on": day, "plan": (plans or {}).get(s), "intraday": False, "written_utc": _now()}
    for s in list(ledger):
        if s not in carried:
            ledger.pop(s)
    save_ledger(ledger_path, ledger)
    if guard is not None:
        guard.reconcile(engine_positions(engine), context="end_of_day_carry")
    return {"sold_through_books": sold, "carried": carried, **(backstop or {})}


def forced_paths_sell_carried() -> bool:
    """Documentation as code: breaker trips, Emergency stop and halts call `executor.flatten_all`, which cancels every order (the carry stops
    included) and closes every position. This module is never consulted on those paths (tests/test_overnight_carry_build.py proves it)."""
    return True


# ------------------------------------------------------------------ the next morning
def adopt(positions: list, orders: list, ledger: Optional[dict]) -> dict:
    """Compare the broker with the ledger at launch. ok=False means refuse to start (as today). A ledger name the broker no longer holds = its stop
    filled overnight (`closed`). Every held name must be in the ledger and still have its own resting stop; no other order may be open."""
    pos = {str(p.get("symbol")): float(p.get("qty", 0) or 0) for p in positions}
    if ledger is None:
        ok = not pos and not orders
        return {"ok": ok, "slots": {}, "closed": [], "why": "" if ok else "the carry ledger is unreadable and the account is not flat"}
    known_stops = {v.get("stop_id"): s for s, v in ledger.items() if v.get("stop_id")}
    for o in orders:
        if o.get("id") not in known_stops or known_stops[o.get("id")] != o.get("symbol") or pos.get(o.get("symbol"), 0) <= 0:
            return {"ok": False, "slots": {}, "closed": [], "why": f"an open order the ledger does not know: {o.get('symbol')} {o.get('id')}"}
    slots, closed = {}, []
    for s, q in pos.items():
        if s not in ledger:
            return {"ok": False, "slots": {}, "closed": [], "why": f"the broker holds {s}, which the carry ledger does not know"}
        sid = ledger[s].get("stop_id")
        if not any(o.get("id") == sid and o.get("symbol") == s for o in orders):
            return {"ok": False, "slots": {}, "closed": [], "why": f"{s} is held but its protective stop is gone"}
        if abs(q - float(ledger[s].get("qty", 1.0))) > 1e-9:
            return {"ok": False, "slots": {}, "closed": [], "why": f"{s}: the broker holds {q}, the ledger says {ledger[s].get('qty')}"}
        e = ledger[s]
        slots[s] = {"position": 1, "qty": q, "entry_px": float(e.get("entry_px") or 0.0), "entry_time": e.get("entry_time"), "stop_id": sid,
                    "stop_price": e.get("stop_price"), "sessions_carried": int(e.get("sessions_carried", 0)) + 1}
    closed = sorted(s for s in ledger if s not in pos)
    return {"ok": True, "slots": slots, "closed": closed, "why": ""}


class CarryGate:
    """Sits on `engine.breakers` outside the owner gate. Refuses ONLY the engine's forced SESSION_CLOSE sell of a name that has been approved to
    carry (its stop is resting); every other order goes to the inner gate unchanged. The breakers keep the last word."""

    def __init__(self, inner, engine, carried: set, log=None):
        self.inner, self.engine, self.carried, self.log = inner, engine, set(carried), log
        self.state = getattr(inner, "state", None)

    def allow_order(self, symbol, price, now=None, qty=1.0, side="BUY"):
        slot = self.engine.slots.get(symbol)
        if side == "SELL" and symbol in self.carried and slot is not None and slot.last_reason == "SESSION_CLOSE":
            if self.log is not None:
                self.log.write("health", {"stage": "carry_kept", "symbol": symbol, "price": price,
                                          "message": f"{symbol} is carried overnight: the close sale is skipped; its stop rests at the broker"})
            return False
        return self.inner.allow_order(symbol, price, now, qty, side)


# ------------------------------------------------------------------ the runner's side (one object per runner process)
def carry_settings(state: dict, today: str) -> dict:
    """The console's carry settings: {"mode", "envelope", "calls": {SYM: call}} with only TODAY's calls (nothing an owner said on another day
    counts). Missing or damaged = mode OFF."""
    c = state.get("carry") if isinstance(state, dict) else None
    if not isinstance(c, dict):
        return {"mode": "OFF", "envelope": Envelope(), "calls": {}}
    mode = str(c.get("mode", "OFF")).upper()
    calls = {}
    for sym, v in (c.get("calls") or {}).items():
        if isinstance(v, dict) and v.get("day") == today:
            calls[str(sym).upper()] = v.get("plan") if v.get("call") == "PLAN" else v.get("call")
    return {"mode": mode if mode in MODES else "OFF", "envelope": Envelope.from_state(c.get("envelope")), "calls": calls}


def latest_decisions(log_path: Path, cache: dict) -> dict:
    """{symbol: {"signal", "confidence", "entry_threshold", "bar_time"}} from the run's own event log (what the auditor sees). Cached by size."""
    try:
        size = Path(log_path).stat().st_size
    except OSError:
        return {}
    if cache.get("size") == size:
        return cache.get("out", {})
    out = dict(cache.get("out", {}))
    with open(log_path, "rb") as f:
        f.seek(cache.get("pos", 0))
        for line in f:
            if b'"record_type":"decision"' not in line:
                continue
            try:
                r = json.loads(line)
            except ValueError:
                continue
            p = r.get("payload") or {}
            fe = p.get("features") or {}
            out[p.get("symbol")] = {"signal": p.get("signal"), "confidence": fe.get("ml_probability"), "entry_threshold": fe.get("ml_threshold"),
                                    "bar_time": p.get("bar_time"), "action": p.get("action"), "reason": p.get("reason_code"),
                                    "trend": ((p.get("context") or {}).get("regime") or {}).get("stock")}
        cache["pos"] = f.tell()
    cache.update(size=size, out=out)
    return out


class CarryDesk:
    """Everything the runner does about overnight carry, so runner.py only calls four methods. Off unless the runner was launched with
    --allow-carry AND the console's carry mode is not OFF (two keys)."""

    def __init__(self, *, log, executor, engine, dry: bool, ledger_path: Optional[Path] = None, plans_dir: Optional[Path] = None):
        self.log, self.ex, self.engine, self.dry = log, executor, engine, dry
        self.path = ledger_path or (LEDGER_DRY if dry else LEDGER)
        self.plans_dir = plans_dir
        self.pending: dict = {}           # adopted at launch, applied once the engine has warmed the symbol
        self.carried: set = set()         # approved today (frozen), their stops resting
        self.frozen_for: Optional[str] = None
        self.proposals: dict = {}
        self._cache: dict = {}
        self.adopted_today: dict = {}

    # ---- launch
    def at_launch(self, positions: list, orders: list) -> dict:
        ledger = load_ledger(self.path)
        if self.dry:
            led = ledger or {}
            positions = [{"symbol": s, "qty": v.get("qty", 1)} for s, v in led.items()]
            orders = [{"symbol": s, "id": v.get("stop_id"), "type": "stop"} for s, v in led.items() if v.get("stop_id")]
            ledger = led
        res = adopt(positions, orders, ledger)
        if res["ok"]:
            self.pending = dict(res["slots"])
            if ledger:
                new = {s: {**ledger[s], "sessions_carried": res["slots"][s]["sessions_carried"]} for s in res["slots"]}
                # a dry run has no broker to compare with tomorrow, so its ledger is emptied once adopted (the close rewrites it if it carries again)
                save_ledger(self.path, {} if self.dry else new)
        self.log.write("health", {"stage": "carry_adopted" if res["ok"] else "carry_adopt_refused", "slots": res["slots"], "closed": res["closed"],
                                  "why": res["why"], "dry_run": self.dry, "ledger": str(self.path)})
        return res

    def symbols_to_watch(self) -> list[str]:
        return sorted(self.pending)

    def apply_adoption(self, guard=None) -> list[str]:
        """Called after warm-up: carried names whose engine slot now exists become held (position 1, entry price and time)."""
        done = []
        for s, v in list(self.pending.items()):
            st = self.engine.slots.get(s)
            if st is None:
                continue
            st.position = 1
            st.entry_px = float(v.get("entry_px") or 0.0)
            try:
                import pandas as pd
                st.entry_time = pd.Timestamp(v.get("entry_time")) if v.get("entry_time") else None
            except (ValueError, TypeError):
                st.entry_time = None
            st.entry_cost_bp = 0.0
            self.ex.adopt_carried({s: v})
            self.adopted_today[s] = v
            self.pending.pop(s)
            done.append(s)
        if done:
            self.log.write("health", {"stage": "carry_slots_rebuilt", "symbols": done, "message": f"carried overnight and now held again: {done}"})
            if guard is not None:
                from .runner import engine_positions
                guard.reconcile(engine_positions(self.engine), context="carry_adopted")
        return done

    # ---- the last 20 minutes
    def step(self, state: dict, *, now_ts, next_close, next_open, today: str, halted: bool) -> set:
        cs = carry_settings(state, today)
        mins = (next_close - now_ts).total_seconds() / 60.0
        if halted or cs["mode"] == "OFF" or self.frozen_for == today or mins > DECIDE_FROM_BEFORE_CLOSE_MIN or mins < 0:
            return self.carried
        env = cs["envelope"]
        try:
            gap_days = max(1, (next_open.tz_convert("America/New_York").normalize() - now_ts.tz_convert("America/New_York").normalize()).days)
        except Exception:  # noqa: BLE001
            gap_days = 1
        dec = latest_decisions(getattr(self.log, "path", ""), self._cache)
        plans = load_plans(today, self.plans_dir)
        props = {}
        for s in sorted(self.ex.held_qty):
            st = self.engine.slots.get(s)
            d = dec.get(s, {})
            sl = {"symbol": s, "position": 1 if (st is not None and st.position == 1) else 0, "entry_px": self.ex.entry_px.get(s),
                  "sessions_carried": int(self.adopted_today.get(s, {}).get("sessions_carried", 0)), "signal": d.get("signal"),
                  "confidence": d.get("confidence"), "entry_threshold": d.get("entry_threshold")}
            base = carry_decision(sl, CarryConfig(enabled=True, max_names=env.max_names, max_sessions=env.max_nights), stop_ok=True, already_carrying=0)
            r = resolve(mode=cs["mode"], ai=plans.get(s), owner=cs["calls"].get(s), envelope=env, baseline=base["carry"], next_session_gap_days=gap_days)
            if r["carry"] and env.no_bearish and d.get("trend") == "bearish":
                r = {**r, "carry": False, "why": "its 20-session label is bearish: not carried (sold at the close)"}
            if r["carry"] and sl["sessions_carried"] >= env.max_nights:
                r = {**r, "carry": False, "why": f"already carried {sl['sessions_carried']} nights (cap {env.max_nights})"}
            notional = float(self.ex.entry_px.get(s) or 0) * float(self.ex.held_qty.get(s) or 0)
            if r["carry"] and notional > env.max_notional:
                r = {**r, "carry": False, "why": f"position ${notional:.0f} is over the carry cap ${env.max_notional:.0f}"}
            props[s] = {**r, "symbol": s, "confidence": sl["confidence"], "baseline": base, "ai_plan": plans.get(s), "owner": cs["calls"].get(s),
                        "mode": cs["mode"], "gap_days": gap_days, "last_close": getattr(st, "last_close", None)}
        if props != self.proposals:
            self.proposals = props
            save_ledger(Path(CONSOLE_DIR) / "carry_proposals.json", {"day": today, "mode": cs["mode"], "freeze_at_min_before_close": FREEZE_BEFORE_CLOSE_MIN,
                                                               "envelope": asdict(env), "proposals": props})
        if mins > FREEZE_BEFORE_CLOSE_MIN:
            return self.carried
        # freeze: cap, place the stops, keep only the names whose stop is confirmed
        keep = cap_names(list(props.values()), env)
        approved = set()
        for c in keep:
            s = c["symbol"]
            ref = c.get("last_close") or self.ex.entry_px.get(s)
            old = self.ex.carry_stops.get(s)
            if old and self.ex.release_carry_stop(s) != "released":      # a re-carried name gets a fresh stop at today's level
                continue
            r = self.ex.place_carry_stop(s, stop_price(ref, c["stop_pct"])) if ref else {"ok": False}
            if r.get("ok"):
                approved.add(s)
        for s, c in props.items():
            final = s in approved
            why = c["why"] if (final or not c["carry"]) else "the protective stop could not be placed or the name cap was full: sold at the close"
            self.log.write("health", {"stage": "carry_decision", "symbol": s, "carry": final, "why": why, "source": c["source"], "mode": c["mode"],
                                      "nights": c["nights"] if final else 0, "stop_pct": c["stop_pct"], "stop": self.ex.carry_stops.get(s) if final else None,
                                      "record": plan_record(c.get("ai_plan"), mode=c["mode"], owner=c.get("owner"), source=c["source"],
                                                            inputs={"confidence": c.get("confidence"), "baseline": c["baseline"], "gap_days": c["gap_days"]})})
        self.carried, self.frozen_for = approved, today
        return approved

    # ---- during the day: a safety stop at the broker for every position, and a ledger that a restart can trust
    def protect(self, state: dict, today: str) -> list[str]:
        """Every held name without a stop gets one (entry x (1 - safety_stop_pct)), and the ledger lists every held name with its stop. If the
        runner or the server dies mid-day, the stop protects the position and the next launch adopts it (adopt() needs the ledger and the stop)."""
        env = carry_settings(state, today)["envelope"]
        placed = []
        for s in sorted(self.ex.held_qty):
            if s in self.ex.carry_stops:
                continue
            px = self.ex.entry_px.get(s)
            if px:
                r = self.ex.place_carry_stop(s, stop_price(px, env.safety_stop_pct))
                if r.get("ok"):
                    placed.append(s)
        self._sync_ledger(today)
        return placed

    def _sync_ledger(self, today: str) -> None:
        led = load_ledger(self.path) or {}
        new = {}
        for s in sorted(self.ex.held_qty):
            st = self.ex.carry_stops.get(s)
            if not st:
                continue
            prev = led.get(s, {})
            sl = self.engine.slots.get(s)
            new[s] = {"symbol": s, "qty": float(self.ex.held_qty[s]), "entry_px": float(self.ex.entry_px.get(s) or 0.0),
                      "entry_time": str(getattr(sl, "entry_time", "") or prev.get("entry_time", "")), "stop_id": st["id"], "stop_price": st.get("price"),
                      "sessions_carried": int(prev.get("sessions_carried", self.adopted_today.get(s, {}).get("sessions_carried", 0))),
                      "carried_on": prev.get("carried_on"), "intraday": s not in self.carried, "written_utc": _now()}
        if new != {k: {**v, "written_utc": new.get(k, {}).get("written_utc")} for k, v in led.items()}:
            save_ledger(self.path, new)

    def poll_stops(self) -> list[str]:
        """A stop can fill while the runner watches (the price fell through it). Read each stop's state; a filled one closes the book and the
        engine slot BEFORE the next reconcile, so the guard does not mistake it for a broker mismatch."""
        if not hasattr(self.ex, "stop_status"):
            return []
        sold = []
        for s, st in list(self.ex.carry_stops.items()):
            o = self.ex.stop_status(st["id"])
            if o and o.get("status") == "filled":
                self.ex._book_stop_fill(s, float(o.get("filled_avg_price") or st.get("price") or 0.0), st["id"])
                sl = self.engine.slots.get(s)
                if sl is not None:
                    sl.position = 0
                sold.append(s)
        return sold

    def gate(self, inner):
        return CarryGate(inner, self.engine, self.carried, self.log) if self.carried else inner

    def allowed_resting(self) -> set:
        return {v["id"] for v in self.ex.carry_stops.values() if v.get("id")}

    # ---- the close and after
    def at_close(self, engine, executor, guard, day: str) -> Optional[dict]:
        if not self.carried:
            if load_ledger(self.path):
                save_ledger(self.path, {})
            return None
        return close_sequence(engine, executor, guard, day, approved=self.carried, ledger_path=self.path, stops=executor.carry_stops,
                              plans={s: self.proposals.get(s) for s in self.carried})

    def keep_on_stop(self, market_open: bool) -> bool:
        """Stop pressed after the close with names carried and their stops resting: keep them (that is the point). Before the close: no."""
        led = load_ledger(self.path) or {}
        return (not market_open) and bool(led) and all(s in self.ex.carry_stops for s in led)

    def clear(self) -> None:
        """A halt or Emergency stop sold everything: nothing is carried."""
        save_ledger(self.path, {})
        self.carried = set()
