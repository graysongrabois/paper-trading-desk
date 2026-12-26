"""Run-reading layer: turn a run's append-only log into plain-English display events and a live status.

The Smallville page it was written for was retired on 2026-11-05; the cockpit (viewer/cockpit.py) is built on this module, so it stays.
Pure presentation over the read-only log (UI §8, UI-P1). No streamlit import, so the cockpit server and the tests can use it. Event order is the log's order; `n` is the index in the display list and is stable because the log only grows.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd

from ..paths import LOGS, RAW
from ..schema import verify_record
from . import narrate

ET = "America/New_York"
MAX_REPLAY_EVENTS = 6000          # finished replay runs only; live sandbox runs are never thinned
_cache: dict = {}


_sched = {"obj": None}
EXIT_WHY = {"SIGNAL": "the rule said get out", "EXIT_RULE": "the rule said get out", "SESSION_CLOSE": "closing before the 4 pm bell",
            "EOD_FLATTEN": "end-of-day close-out", "EMERGENCY": "emergency close after a safety stop"}


def est_cost_bp(px: float, when) -> float:
    """Half-spread (bp) for one side from the measured cost table (M2); 3 bp flat if the table is missing."""
    try:
        if _sched["obj"] is None:
            from ..costs.schedule import CostSchedule

            p = RAW / "quotes" / "schedule_measured.json"
            _sched["obj"] = CostSchedule.load(p) if p.exists() else CostSchedule.flat(3.0)
        return float(_sched["obj"].per_bar_bp(np.array([float(px)]), pd.DatetimeIndex([pd.Timestamp(when)]), "5min")[0])
    except Exception:  # noqa: BLE001
        return 3.0


def run_kind(run_id: str) -> str:
    if run_id.startswith("sandbox_dry"):
        return "dry"
    if run_id.startswith("sandbox"):
        return "paper"
    if run_id.startswith("rehearsal"):
        return "rehearsal"
    if run_id.startswith("replay"):
        return "replay"
    return "other"


MODE_LABEL = {"dry": "DRY RUN · decisions only · no orders are sent", "paper": "PAPER SANDBOX · EXPLORATORY · fake money",
              "rehearsal": "REHEARSAL · real past bars played through the real dry-run pipeline · NOT live · nothing is sent anywhere",
              "replay": "REPLAY · event clock · no future bar drawn", "other": "EXPLORATORY"}


def _et(ts, fmt="%H:%M:%S") -> str:
    return pd.Timestamp(ts).tz_convert(ET).strftime(fmt)


def _short(v):
    return round(v, 4) if isinstance(v, float) else v


def _parse(path: Path) -> dict:
    """Read the whole log once. Cached by (size, mtime): a poll with no new records costs one stat call."""
    st = path.stat()
    key = (str(path), st.st_size, st.st_mtime_ns)
    if _cache.get(str(path), (None,))[0] == key:
        return _cache[str(path)][1]
    recs, chain_ok, break_at, prev = [], True, None, ""
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                r = json.loads(line)
            except ValueError:
                chain_ok, break_at = False, break_at if break_at is not None else len(recs)
                break
            if chain_ok and (not verify_record(r) or r.get("prev_hash") != prev):
                chain_ok, break_at = False, r.get("seq")
            prev = r.get("content_hash", prev)
            recs.append(r)
    out = _build(path.parent.name, recs)
    out["log"] = {"records": len(recs), "chain_ok": chain_ok, "break_at": break_at, "head": (recs[-1]["content_hash"][:12] if recs else "")}
    _cache[str(path)] = (key, out)
    return out


def _build(run_id: str, recs: list[dict]) -> dict:
    kind = run_kind(run_id)
    pred = {r["payload"]["decision_id"]: r["payload"] for r in recs if r["record_type"] == "prediction"}
    run = next((r["payload"] for r in recs if r["record_type"] == "run"), {})
    cfg = run.get("config", {}) or {}
    events: list[dict] = []
    symbols: list[str] = []
    rule_id, rule_params = cfg.get("rule", ""), {}
    bars: dict[str, dict] = {}
    totals = dict(bars=0, late_bars=0, decisions=0, buys=0, sells=0, orders=0, checks=0, checks_failed=0, soft=0, critical=0,
                  reconciles=0, reconcile_bad=0, breakers=0, problems=0)
    halted = None
    open_pos: dict[str, dict] = {}
    last_close: dict[str, float] = {}
    money = {"realized_net_usd": 0.0, "costs_usd": 0.0, "trades": 0}
    last_bar_at = None
    dec_regime: dict[str, dict] = {}     # decision id -> market mood at that decision (so a closed trade knows the mood it was bought in)

    def close_trade(r, sym, exit_px, why, qty, exit_cost_usd, exit_dec):
        o = open_pos.pop(sym, None)
        if not o:
            return
        gross = (exit_px - o["px"]) * qty
        cost = o["cost_usd"] + exit_cost_usd
        net = gross - cost
        money["realized_net_usd"] += net
        money["trades"] += 1
        add(r, "trade", "ok", f"{sym} trade closed: {'+' if net >= 0 else '-'}${abs(net):.2f} ({net / (o['px'] * qty) * 100:+.2f}%) after costs, because {EXIT_WHY.get(why, why)}",
            symbol=sym, entry_px=o["px"], exit_px=exit_px, qty=qty, gross_usd=gross, cost_usd=cost, net_usd=net, net_pct=net / (o["px"] * qty) * 100, why=EXIT_WHY.get(why, why),
            entry_et=o["et"], exit_et=_et(r["committed_at"]), entry_decision_id=o["dec"], exit_decision_id=exit_dec,
            regime=dec_regime.get(o["dec"]))

    def add(r, kind_, sev, text, **kw):
        ev = {"n": len(events), "seq": r["seq"], "t": r["committed_at"], "et": _et(r["committed_at"]), "kind": kind_, "sev": sev, "text": text, **kw}
        events.append(ev)
        if sev in ("warn", "bad") and kind_ not in ("check",):
            totals["problems"] += 1
        return ev

    for r in recs:
        t, p = r["record_type"], r["payload"]
        if t == "decision":
            s = p["symbol"]
            if s not in symbols:
                symbols.append(s)
            f = p.get("features") or {}
            rule_id = (p.get("module_versions") or {}).get("rule") or rule_id
            rule_params = (p.get("module_versions") or {}).get("params") or rule_params
            text, sev = narrate.decision_text(p)
            if f.get("close") is not None:
                last_close[s] = float(f["close"])
            bar = pd.Timestamp(p["bar_time"])
            b = bars.setdefault(p["bar_time"], dict(bar=_et(bar, "%H:%M"), decisions=0, buys=0, sells=0, holds=0))
            b["decisions"] += 1
            b["buys"] += p["action"] == "BUY"
            b["sells"] += p["action"] == "SELL"
            b["holds"] += p["action"] == "HOLD"
            dec_regime[r["record_id"]] = (p.get("context") or {}).get("regime")
            totals["decisions"] += 1
            totals["buys"] += p["action"] == "BUY"
            totals["sells"] += p["action"] == "SELL"
            add(r, "decision", sev, text, symbol=s, action=p["action"], reason=p["reason_code"], signal=p["signal"], close=f.get("close"),
                position_before=p.get("position_before"), bar=_et(bar, "%H:%M"), bar_iso=bar.isoformat(), id=r["record_id"],
                regime=((p.get("context") or {}).get("regime")),
                detail={"features": {k: _short(v) for k, v in f.items()}, "prediction": pred.get(r["record_id"]), "available_at": r["available_at"],
                        "committed_at": r["committed_at"], "hash": r["content_hash"][:16]})
        elif t == "check":
            text, sev, failed = narrate.check_text(p)
            totals["checks"] += 1
            if failed:
                totals["checks_failed"] += 1
                totals["critical" if sev == "bad" else "soft"] += 1
            s = p.get("symbol")
            if s and s not in symbols:
                symbols.append(s)
            bad_subs = [x for x in p.get("checks", []) if not x.get("ok")]
            add(r, "check", sev, text, symbol=s, stage=p.get("stage"), side=p.get("side"), qty=p.get("qty"), passed=bool(p.get("passed")), failed=failed,
                reasons=[narrate.check_phrase(x, p) for x in bad_subs],
                evidence=[{k: v for k, v in x.items() if k not in ("name", "ok", "severity")} | {"check": x["name"]} for x in bad_subs],
                decision_id=p.get("decision_id"), detail={"checks": p.get("checks")})
        elif t == "execution":
            text, sev = narrate.order_text(p)
            totals["orders"] += 1
            s = p.get("symbol")
            if s and s not in symbols:
                symbols.append(s)
            px_ = p.get("fill_price")
            moved = bool(px_) and p.get("status") not in ("cancelled_unfilled",) and float(p.get("qty") or 0) > 0
            cbp = p.get("realized_half_spread_bp")
            est = cbp is None
            if moved and est:
                cbp = est_cost_bp(px_, p["bar_time"] if str(p.get("bar_time", "")).startswith("20") else r["committed_at"])
            cusd = (float(px_) * float(p.get("qty") or 0) * float(cbp) / 1e4) if moved else 0.0
            money["costs_usd"] += cusd
            add(r, "order", sev, text, symbol=s, side=p.get("side"), qty=p.get("qty"), px=px_, status=p.get("status"),
                dry=p.get("status") == "not_sent" or p.get("tag") == "SANDBOX_DRY", reason=p.get("reason"), cost_bp=cbp, cost_usd=cusd, cost_est=est,
                decision_id=p.get("decision_id"), detail={k: v for k, v in p.items() if k != "broker_raw"})
            if moved and p.get("side") == "BUY":
                open_pos[s] = {"px": float(px_), "cost_usd": cusd, "et": _et(r["committed_at"]), "dec": p.get("decision_id")}
            elif moved and p.get("side") == "SELL" and p.get("status") != "partial_then_market":
                close_trade(r, s, float(px_), p.get("reason") or "EXIT_RULE", float(p.get("qty") or 0), cusd, p.get("decision_id"))
        elif t == "reconcile":
            text, sev = narrate.reconcile_text(p)
            totals["reconciles"] += 1
            totals["reconcile_bad"] += p.get("status") != "OK"
            totals["critical"] += sev == "bad"
            bad_subs = [x for x in p.get("checks", []) if not x.get("ok")]
            add(r, "reconcile", sev, text, ok=p.get("status") == "OK", context=p.get("context"), reasons=[narrate.check_phrase(x) for x in bad_subs],
                evidence=[{k: v for k, v in x.items() if k not in ("name", "ok", "severity")} | {"check": x["name"]} for x in bad_subs], detail={"checks": p.get("checks")})
        elif t == "breaker":
            totals["breakers"] += 1
            add(r, "breaker", "bad", narrate.breaker_text(p), what=p.get("name"), detail=p)
        elif t == "operator":
            add(r, "info", "info", f"Operator command: {p.get('command')} ({p.get('result')})", detail=p)
        elif t == "health":
            h = narrate.health_text(p)
            if h is None:
                continue
            kind_, text, sev = h
            if kind_ == "bar":
                totals["bars"] += 1
                totals["late_bars"] += bool(p.get("deadline_missed"))
            if p.get("stage") == "halted":
                halted = narrate.why_text(p.get("reason"))
            if p.get("stage") == "bar_processed":
                last_bar_at = r["committed_at"]
            if p.get("stage") == "flatten_all":   # closed at the broker without execution records: mark at the last price
                for sym in list(open_pos):
                    close_trade(r, sym, last_close.get(sym, open_pos[sym]["px"]), "EMERGENCY", 1.0, 0.0, None)
            extra = {"status": p.get("status"), "watchlist": p.get("watchlist")} if kind_ == "status" else ({"bar": narrate._hm(p.get("bar_time"))} if kind_ == "bar" else {})
            if kind_ == "status":
                for s in p.get("watchlist") or []:
                    if s not in symbols:
                        symbols.append(s)
            add(r, kind_, sev, text, symbol=p.get("symbol"), detail={k: v for k, v in p.items() if k != "broker_raw"}, **extra)
    if kind == "replay" and len(events) > MAX_REPLAY_EVENTS:   # only finished replays are thinned, and never fills/problems
        keep = [e for e in events if not (e["kind"] == "decision" and e["action"] == "HOLD")]
        holds = [e for e in events if e["kind"] == "decision" and e["action"] == "HOLD"]
        step = max(1, len(holds) // max(1, MAX_REPLAY_EVENTS - len(keep)))
        events = sorted(keep + holds[::step], key=lambda e: e["seq"])
        for i, e in enumerate(events):
            e["n"] = i
    last_bar = list(bars.values())[-1] if bars else None
    return {"run_id": run_id, "kind": kind, "mode": MODE_LABEL[kind], "dry": bool(cfg.get("dry_run")) or kind in ("dry", "rehearsal"),
            "rule_id": rule_id, "rule_text": narrate.describe_rule(rule_id, rule_params) if rule_id else "", "qty": cfg.get("qty", 1),
            "started": recs[0]["committed_at"] if recs else None, "finalize_lag_s": cfg.get("finalize_lag_s", 30.0), "symbols": symbols, "events": events, "totals": totals,
            "last_bar": last_bar, "halted": halted, "track": run.get("track", ""), "money": money, "last_bar_at": last_bar_at,
            "friendly": friendly_from(run_id, run)}


def friendly_from(run_id: str, run: dict) -> str:
    kind = run_kind(run_id)
    try:
        stamp = pd.Timestamp(datetime.strptime(run_id.rsplit("_", 1)[-1], "%Y%m%dT%H%M%SZ"), tz="UTC").tz_convert(ET)
        when = stamp.strftime("%a %b %-d, %-I:%M %p ET")
    except Exception:  # noqa: BLE001
        when = ""
    name = {"dry": "Dry run", "paper": "Paper sandbox", "rehearsal": "Rehearsal", "replay": "Replay", "other": "Run"}[kind]
    if kind == "rehearsal":
        day = (run.get("config") or {}).get("rehearsal_day")
        return f"{name} of {pd.Timestamp(day).strftime('%b %-d')} · started {when}" if day else f"{name} · {when}"
    return f"{name} · {when}".strip(" ·")


def friendly(run_id: str, root: Path = LOGS) -> str:
    try:
        with open(Path(root) / run_id / "events.jsonl") as f:
            first = json.loads(f.readline())
        return friendly_from(run_id, first.get("payload", {}) if first.get("record_type") == "run" else {})
    except Exception:  # noqa: BLE001
        return friendly_from(run_id, {})


def snapshot(run_id: str, root: Path = LOGS, after: int = -1) -> dict:
    """Everything the page needs: events with n > after, totals, log health, audit and the live parts (runner, console, market)."""
    path = Path(root) / run_id / "events.jsonl"
    if not path.exists():
        return {"run_id": run_id, "error": "no such run", "events": [], "symbols": []}
    d = _parse(path)
    out = {k: v for k, v in d.items() if k != "events"}
    out["total_events"] = len(d["events"])
    out["events"] = d["events"][after + 1:]
    out["audit"] = audit_info(Path(root) / run_id, d["log"]["records"])
    out["live"] = live_info(run_id, d)
    out["friendly"] = d["friendly"]
    return out


# ---------------------------------------------------------------- the parts that are about "now", not about the log --------------------------

_cal = {"obj": None, "tried": False}


def market_info(now: Optional[datetime] = None, lag_s: float = 5.0) -> dict:
    """Is the market open, and when does the current 5-minute bar close. Server-side so the page never does clock arithmetic (UI-B4)."""
    now = pd.Timestamp(now or datetime.now(timezone.utc))
    now = now.tz_localize("UTC") if now.tzinfo is None else now.tz_convert("UTC")
    et = now.tz_convert(ET)
    day = et.normalize().tz_localize(None)
    op = cl = None
    try:
        if not _cal["tried"]:
            _cal["tried"] = True
            from ..data.calendar import TradingCalendar

            _cal["obj"] = TradingCalendar()
        if _cal["obj"] is not None and _cal["obj"].is_trading_day(day):
            op, cl = _cal["obj"].session(day)
    except Exception:  # noqa: BLE001
        pass
    if op is None and et.weekday() < 5 and not _cal["obj"]:   # no calendar snapshot: plain weekday hours (holidays unknown)
        op, cl = (et.normalize().replace(hour=9, minute=30).tz_convert("UTC"), et.normalize().replace(hour=16).tz_convert("UTC"))
    is_open = bool(op is not None and op <= now < cl)
    next_close = (now.floor("5min") + pd.Timedelta(minutes=5)) if is_open else None
    since = (now - now.floor("5min")).total_seconds()
    return {"open": is_open, "now_et": et.strftime("%H:%M:%S"), "now_iso": now.isoformat(), "open_et": _et(op, "%H:%M") if op is not None else None,
            "close_et": _et(cl, "%H:%M") if cl is not None else None,
            "seconds_to_bar_close": float((next_close - now).total_seconds()) if next_close is not None else None,
            "bar_close_et": _et(next_close, "%H:%M") if next_close is not None else None,
            "finalizing": bool(is_open and since < lag_s)}   # a bar counts only lag_s seconds after it closes (the run's --finalize-lag; 30 s in runs before 2026-11-05)


def live_info(run_id: str, d: dict, now: Optional[datetime] = None) -> dict:
    kind = d["kind"]
    out = {"market": market_info(now, d.get("finalize_lag_s", 5.0)), "runner": None, "console": None, "is_live": False}
    if kind in ("dry", "paper"):
        from ..live.console import read_heartbeat, read_state

        hb, state = read_heartbeat(), read_state()
        alive = bool(hb.get("alive")) and hb.get("run_id") == run_id
        out["runner"] = {"alive": alive, "age_s": hb.get("age_s"), "stale": bool(hb.get("stale")) and alive,
                         "other_run": hb.get("run_id") if hb.get("alive") and not alive else None}
        out["console"] = {"status": state.get("status", "STOPPED"), "watchlist": state.get("watchlist", []), "halt_reason": state.get("halt_reason", "")}
        out["is_live"] = alive
    elif kind == "rehearsal":
        out["is_live"] = _rehearsal_running(run_id)
    out["now_text"] = now_sentence(kind, out, d)
    out["now_text_nohalt"] = now_sentence(kind, out, {**d, "halted": None})
    out["alerts"] = alerts_for(run_id, d, out, now)
    return out


def alerts_for(run_id: str, d: dict, live: dict, now: Optional[datetime] = None) -> list[str]:
    """Things the operator must know even if they are not looking: a runner that died while the console says RUNNING, a silent feed, a broken log."""
    out = []
    if not d["log"]["chain_ok"]:
        out.append("The log's tamper-proof chain is BROKEN. Do not trust this run.")
    r, c, m = live.get("runner"), live.get("console"), live["market"]
    if d["kind"] in ("dry", "paper") and r is not None:
        newest = default_run_name()
        if not r["alive"] and c["status"] in ("RUNNING", "PAUSED") and newest == run_id and not d.get("halted"):
            out.append("The sandbox runner has STOPPED but the console still says " + c["status"] + ". Nothing is being watched or decided.")
        if r["alive"] and c["status"] == "RUNNING" and m["open"] and d.get("last_bar_at"):
            gap = (pd.Timestamp(now or datetime.now(timezone.utc)).tz_convert("UTC") - pd.Timestamp(d["last_bar_at"])).total_seconds()
            if gap > 8 * 60:
                out.append(f"No new 5-minute bar has been processed for {gap / 60:.0f} minutes while the market is open.")
    return out


def default_run_name() -> Optional[str]:
    return default_run(LOGS)


def _rehearsal_running(run_id: str) -> bool:
    p = LOGS / run_id / "events.jsonl"
    try:
        return (datetime.now().timestamp() - p.stat().st_mtime) < 20 and not any(e["kind"] == "info" and "rehearsal finished" in e["text"] for e in _cache[str(p)][1]["events"][-3:])
    except Exception:  # noqa: BLE001
        return False


def now_sentence(kind: str, live: dict, d: dict) -> str:
    """One sentence saying what the system is doing right now, and what (if anything) you need to do."""
    t, m = d["totals"], live["market"]
    if d.get("halted"):
        return f"HALTED: {d['halted']}. Everything was cancelled and closed. A manual restart is required."
    if kind == "rehearsal":
        base = "REHEARSAL: real bars from a past day are being played through the real dry-run pipeline. Nothing here is live and no orders exist."
        return base + (f" Last bar {d['last_bar']['bar']}." if d.get("last_bar") else "")
    if kind == "replay":
        return "Replay of a recorded run. Use play, step and next trade to move through it."
    if kind == "other":
        return "A recorded run."
    r, c = live["runner"], live["console"]
    if not live["is_live"]:
        if r and r.get("other_run"):
            return f"This is an older run. The runner that is alive right now is {r['other_run']}; pick it in the Run box."
        return "The sandbox runner is not running, so this shows what the run recorded. To watch a new one, run in a terminal:  ./scripts/start_sandbox.sh --dry-run"
    if c["status"] in ("STOPPED", "STOPPING", "EMERGENCY_STOP"):
        wl = "" if c["watchlist"] else " First set a watchlist (3-5 liquid stocks) in the Operator Console."
        return "The runner is up and waiting. Nothing is decided and nothing is sent until you press START in the Operator Console." + wl
    if c["status"] == "PAUSED":
        return "Paused: decisions are still made, but no new buys. Exits are allowed."
    if not m["open"]:
        return f"Market is closed (it opens {m['open_et'] or 'next trading day'} ET). The runner is watching and will start deciding when it opens."
    if not t["bars"]:
        n = len(c["watchlist"])
        if r.get("stale"):      # busy for longer than the heartbeat window: the warm-up of a model brain (minutes on a long list)
            return (f"Warming up {n} stocks: loading the past days and running the brain over them. With a model brain and a long list this takes "
                    f"several minutes ({(r.get('age_s') or 0) / 60:.0f} min so far). The runner is busy, not stopped. No orders during warm-up.")
        return f"Loading recent history for {n} stocks and waiting for the first 5-minute bar to finish. No orders during warm-up."
    lb = d["last_bar"]
    summ = f" Last bar ({lb['bar']}): {lb['buys']} buy, {lb['sells']} sell, {lb['holds']} hold." if lb else ""
    return ("Running as a dry run: decisions and safety checks are real, orders are pretend." if d["dry"] else "Running with fake-money paper orders.") + summ


def audit_info(run_dir: Path, current_records: int) -> Optional[dict]:
    p = run_dir / "audit.json"
    if not p.exists():
        return None
    try:
        a = json.loads(p.read_text())
    except ValueError:
        return None
    top = [{"severity": f["severity"], "check": f["check"], "message": f["message"][:200]} for f in a.get("findings", []) if f["severity"] in ("critical", "high")][:5]
    return {"verdict": a.get("verdict"), "counts": a.get("severity_counts"), "audited_at": a.get("audited_at"), "top": top,
            "stale": a.get("log", {}).get("n_records") != current_records}


def live_runner_is(run_id: str) -> bool:
    try:
        from ..live.console import read_heartbeat

        hb = read_heartbeat()
        return bool(hb.get("alive")) and hb.get("run_id") == run_id
    except Exception:  # noqa: BLE001
        return False


def default_run(root: Path = LOGS) -> Optional[str]:
    """What the page should open on: the run the runner is working on right now, else the newest sandbox / rehearsal, else a replay."""
    if not Path(root).exists():
        return None
    names = sorted((p.name for p in Path(root).iterdir() if (p / "events.jsonl").exists() and p.name not in ("console", "changes")), reverse=True)
    try:
        from ..live.console import read_heartbeat

        hb = read_heartbeat()
        if hb.get("alive") and hb.get("run_id") in names:
            return hb["run_id"]
    except Exception:  # noqa: BLE001
        pass
    stamp = lambda n: n.rsplit("_", 1)[-1]   # noqa: E731  (runs end in a UTC stamp)
    live = sorted((n for n in names if n.startswith(("sandbox", "rehearsal"))), key=stamp, reverse=True)
    if live:
        return live[0]
    return next((n for n in names if n.startswith("replay")), names[0] if names else None)


def runs_for_page(root: Path = LOGS) -> list[str]:
    names = [p.name for p in Path(root).iterdir() if (p / "events.jsonl").exists() and p.name.startswith(("sandbox", "rehearsal", "replay"))] if Path(root).exists() else []
    first = default_run(root)
    return ([first] if first in names else []) + sorted((n for n in names if n != first), reverse=True)


# Backwards-compatible name used by older code/tests
def timeline(run_id: str) -> dict:
    d = snapshot(run_id)
    return {"run_id": run_id, "events": d["events"], "symbols": d["symbols"], "track": d.get("track"), "mode": d.get("mode")}
