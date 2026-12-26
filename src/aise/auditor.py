"""Independent auditor for a sandbox run (built 2026-11-05).

Read-only on the run log. It re-derives what the live system claims from sources the live system does not control:
  * the hash chain and sequence of the log itself (and the last audit's head, so a cut tail shows up);
  * every decision, recomputed from freshly re-fetched IEX bars with a SECOND implementation of the action and
    session logic and the batch path of the rule (`Rule.signal` on the whole array);
  * every order: decision, passed pre-trade check, post-trade check, size, session, console state, ledger, limits;
  * the broker's own order list and positions (not for dry runs, except one probe: a dry run must send nothing).

It deliberately imports nothing from `aise.live` or the event engine: constants are re-declared here and a test
asserts they equal the engine's. Findings carry a severity; the CLI exits 1 on any critical finding.
Output: logs/<run_id>/audit.json and logs/<run_id>/audit.md. The run log itself is never written.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from functools import partial
from pathlib import Path
from typing import Callable, Optional

import numpy as np
import pandas as pd

from .engine.rules import by_id
from .eventlog import read_log
from .paths import LOGS, REGISTRY

AUDITOR_VERSION = "1"
ET = "America/New_York"
SEVERITIES = ("critical", "high", "medium", "low", "info")
BAR = pd.Timedelta(minutes=5)
ENTRY_CUTOFF = pd.Timedelta(minutes=10)     # no entry whose fill bar opens < 10 min before the close
FORCED_EXIT = pd.Timedelta(minutes=5)       # forced exit at the bar opening 5 min before the close
FORCED_REASONS = {"EOD_FLATTEN", "BREAKER", "SESSION_CLOSE", "OWNER_SELL_NOW"}      # OWNER_SELL_NOW is also checked against the console log below
STOP_LAG_S = 30.0                           # runner polls the console every ~20 s
DEFAULT_LIMITS = dict(max_gross_exposure=2000.0, max_symbol_exposure=800.0, max_orders_per_symbol_per_min=5, max_orders_per_min=20,
                      max_orders_per_day=200, max_bought_per_day=20000.0)
DEFAULT_GUARD = dict(max_order_notional=800.0)
DEFAULT_DEADLINE_S, DEFAULT_WARMUP_DAYS = 150.0, 5
EXPLAINING_HEALTH = {"deadline_miss_no_order", "order_blocked_by_breaker", "owner_block", "order_not_filled", "buy_failed", "sell_failed", "sell_limit_failed",
                     "carry_kept", "carry_stop_stuck"}
ERROR_HEALTH = {"buy_failed", "sell_failed", "sell_limit_failed", "quote_check_failed", "refused_not_flat"}


def carry_exceptions(health_recs) -> dict:
    """Overnight carry (live/carry.py), from the run's own health records: what was adopted at the start (held from the previous session), what
    was carried at the close (with its stop order id), which stop ids this run placed, and which carried names a stop sold. The flat-after-close
    checks allow exactly the carried names, and only with a stop resting at the broker; anything else is still CRITICAL."""
    out = {"adopted": {}, "closed_overnight": [], "carried": {}, "stop_ids": set(), "stop_filled": {}}
    for h in health_recs:
        p, st = h.p, h.p.get("stage")
        if st == "carry_adopted":
            out["adopted"] = {s: float(v.get("qty") or 1.0) for s, v in (p.get("slots") or {}).items()}
            out["closed_overnight"] = list(p.get("closed") or [])
            out["stop_ids"] |= {v.get("stop_id") for v in (p.get("slots") or {}).values() if v.get("stop_id")}
        elif st == "carry_stop_placed" and p.get("id"):
            out["stop_ids"].add(p["id"])
        elif st == "carry_decision" and p.get("carry"):
            out["carried"][p["symbol"]] = (p.get("stop") or {}).get("id")
        elif st == "carry_stop_filled":
            out["stop_filled"][p["symbol"]] = p.get("order_id")
        elif st in ("flatten_all", "halted"):
            out["carried"] = {}
    out["carried"] = {s: i for s, i in out["carried"].items() if s not in out["stop_filled"]}
    return out


def _utc(x) -> pd.Timestamp:
    ts = pd.Timestamp(x)
    return ts.tz_localize("UTC") if ts.tzinfo is None else ts.tz_convert("UTC")


def _iso(ts) -> str:
    return pd.Timestamp(ts).tz_convert("UTC").isoformat().replace("+00:00", "Z")


class Rec:
    __slots__ = ("type", "p", "seq", "id", "c", "e", "a")

    def __init__(self, raw: dict):
        self.type, self.p, self.seq, self.id = raw["record_type"], raw["payload"], raw["seq"], raw["record_id"]
        self.c, self.e, self.a = _utc(raw["committed_at"]), _utc(raw["event_time"]), _utc(raw["available_at"])


class Report:
    def __init__(self):
        self.findings: list[dict] = []
        self.checks: dict[str, dict] = {}

    def test(self, cid: str, ok: bool, sev: str, msg: str, **ref) -> bool:
        c = self.checks.setdefault(cid, {"tested": 0, "failed": 0})
        c["tested"] += 1
        if not ok:
            c["failed"] += 1
            self.findings.append({"severity": sev, "check": cid, "message": msg, **{k: v for k, v in ref.items() if v is not None}})
        return ok

    def note(self, cid: str, sev: str, msg: str, **ref) -> None:
        self.findings.append({"severity": sev, "check": cid, "message": msg, **{k: v for k, v in ref.items() if v is not None}})
        self.checks.setdefault(cid, {"tested": 0, "failed": 0})

    def skip(self, cid: str, why: str, sev: str = "info") -> None:
        self.checks.setdefault(cid, {"tested": 0, "failed": 0})["skipped"] = why
        self.findings.append({"severity": sev, "check": cid, "message": f"not checked: {why}"})

    def status(self, cid: str) -> str:
        c = self.checks[cid]
        return "fail" if c["failed"] else ("skipped" if c.get("skipped") and not c["tested"] else "pass")


class Sessions:
    """Open/close of a trading day (UTC). Local calendar snapshot, else plain 09:30-16:00 ET."""

    def __init__(self, fn: Optional[Callable] = None):
        self.fn, self.cache, self._cal, self.assumed = fn, {}, None, False

    def of(self, day) -> tuple[pd.Timestamp, pd.Timestamp]:
        if day not in self.cache:
            try:
                if self.fn:
                    o, c = self.fn(day)
                else:
                    if self._cal is None:
                        from .data.calendar import TradingCalendar
                        self._cal = TradingCalendar()
                    o, c = self._cal.session(day)
                self.cache[day] = (_utc(o), _utc(c))
            except Exception:  # noqa: BLE001
                self.assumed = True
                base = pd.Timestamp(day).tz_localize(ET)
                self.cache[day] = (base.replace(hour=9, minute=30).tz_convert("UTC"), base.replace(hour=16).tz_convert("UTC"))
        return self.cache[day]

    def day_of(self, ts) -> object:
        return _utc(ts).tz_convert(ET).date()

    def close_of(self, ts) -> pd.Timestamp:
        return self.of(self.day_of(ts))[1]


def session_signal(sig: int, t: pd.Timestamp, close: pd.Timestamp) -> int:
    """The signal as the engine logs it: 0 inside the forced-exit window, else the rule's own value."""
    return 0 if t + BAR >= close - FORCED_EXIT else int(sig)


def expected_decision(sig: int, pos: int, t: pd.Timestamp, close: pd.Timestamp, prev_sig: int = 0) -> tuple[int, str, str]:
    """Second implementation of the live action + session logic: (signal, action, reason_code).
    `prev_sig` is the signal logged at the previous bar: a live entry needs a fresh 0 -> 1 flip (FABLE_REVIEW_2026-11-07 §1)."""
    nxt = t + BAR
    action, reason = "HOLD", "NO_SIGNAL"
    if sig == 1 and pos == 0:
        action, reason = "BUY", "SIGNAL"
    elif sig == 0 and pos == 1:
        action, reason = "SELL", "EXIT_RULE"
    elif sig == 1 and pos == 1:
        reason = "SIGNAL"
    if action == "BUY" and int(prev_sig) == 1:
        action, reason = "HOLD", "MID_HOLD_NO_ENTRY"
    if nxt >= close - FORCED_EXIT:
        sig = 0
        if pos == 1:
            action, reason = "SELL", "SESSION_CLOSE"
        elif action == "BUY":
            action, reason = "HOLD", "SESSION_CLOSE"
    elif action == "BUY" and not (nxt < close - ENTRY_CUTOFF):
        action, reason = "HOLD", "SESSION_CLOSE"
    return sig, action, reason


class Timeline:
    """Console state over time: [(time, status, watchlist|None)]."""

    def __init__(self, entries):
        self.entries = sorted(entries, key=lambda x: x[0])

    def at(self, t: pd.Timestamp):
        status, watch = None, None
        for (when, st, wl) in self.entries:
            if when > t:
                break
            status = st if st is not None else status
            watch = wl if wl is not None else watch
        return status, watch


def console_timeline(recs) -> Timeline:
    state, entries = "STOPPED", []
    for r in recs:
        if r.type != "operator" or r.p.get("result") != "ok":
            continue
        cmd = r.p["command"]
        wl = None
        if cmd == "START":
            state = "RUNNING"
        elif cmd == "PAUSE" and state == "RUNNING":
            state = "PAUSED"
        elif cmd == "RESUME" and state == "PAUSED":
            state = "RUNNING"
        elif cmd == "STOP":
            state = "STOPPING"
        elif cmd == "EMERGENCY_STOP":
            state = "EMERGENCY_STOP"
        elif cmd == "BREAKER_RESET":
            state = "STOPPED"
        elif cmd == "WATCHLIST_SET":
            wl = list(r.p.get("params", {}).get("symbols", []))
        entries.append((r.c, state, wl))
    return Timeline(entries)


# ---------------------------------------------------------------------------------------------------------------
class Audit:
    def __init__(self, run_id, recs, rep, *, cfg, limits, guard, deadline_s, warmup_days, sessions, now, console):
        self.run_id, self.recs, self.rep = run_id, recs, rep
        self.cfg, self.limits, self.guard, self.deadline_s, self.warmup_days = cfg, limits, guard, deadline_s, warmup_days
        self.S, self.now, self.console = sessions, now, console
        by = defaultdict(list)
        for r in recs:
            by[r.type].append(r)
        self.by = by
        self.decisions, self.execs, self.checks = by["decision"], by["execution"], by["check"]
        self.dec_by_id = {d.id: d for d in self.decisions}
        self.dry = bool(cfg.get("dry_run"))
        self.qty = float(cfg.get("qty", 1.0))
        self.stats: dict = {}

    # ---- record-level integrity --------------------------------------------------------------------------
    def check_decisions(self):
        T, rep = self.rep.test, self.rep
        seen = Counter()
        for d in self.decisions:
            p = d.p
            t = _utc(p["bar_time"])
            ref = dict(symbol=p["symbol"], bar_time=str(t), seq=d.seq)
            seen[(p["symbol"], t)] += 1
            T("decision_after_bar_close", d.a >= t + BAR, "critical", f"decision available_at {d.a} is before its bar closed ({t + BAR}): look-ahead", **ref)
            T("decision_committed_after_available", d.c >= d.a, "critical", "decision committed before its inputs were available", **ref)
            T("decision_rule_is_declared", p.get("rule_id") == self.cfg.get("rule"), "high", f"decision rule {p.get('rule_id')} != run rule {self.cfg.get('rule')}", **ref)
            op, cl = self.S.of(self.S.day_of(t))
            T("decision_in_regular_session", op <= t < cl, "high", f"decision on a bar outside regular hours ({t}); extended-hours bars must not feed the rule", **ref)
        for (s, t), n in seen.items():
            T("decision_unique_per_bar", n == 1, "high", f"{n} decisions for {s} on the bar {t}", symbol=s, bar_time=str(t))
        # Issue A: an entry must sit on a fresh 0 -> 1 flip of the LOGGED signal. Record-level (no bars needed) for every BUY that has an
        # earlier decision for the same symbol; the first decision of a symbol is judged in recompute(), against the re-fetched bar before it.
        executed = {e.p.get("decision_id") for e in self.execs}
        by_sym = defaultdict(list)
        for d in self.decisions:
            by_sym[d.p["symbol"]].append(d)
        for s, ds in by_sym.items():
            ds.sort(key=lambda d: (_utc(d.p["bar_time"]), d.seq))
            for prev, d in zip(ds, ds[1:]):
                if d.p.get("action") == "BUY":
                    T("entry_on_fresh_trigger", int(prev.p.get("signal", 0)) == 0, "critical" if d.id in executed else "high",
                      f"entry not on a fresh trigger: the previous decision ({prev.p['bar_time']}) already had signal 1 (late copy of an earlier signal)",
                      symbol=s, bar_time=str(_utc(d.p["bar_time"])), seq=d.seq)

    def check_guard_records(self):
        T, rep = self.rep.test, self.rep
        breakers = self.by["breaker"]
        for c in self.checks:
            subs = c.p.get("checks", [])
            ok = all(s["ok"] for s in subs)
            T("check_record_consistent", c.p.get("passed") == ok, "critical",
              f"check record says passed={c.p.get('passed')} but its sub-checks say {ok}", seq=c.seq, symbol=c.p.get("symbol"))
            if not ok:
                bad = [s["name"] for s in subs if not s["ok"]]
                crit = [s["name"] for s in subs if not s["ok"] and s["severity"] == "critical"]
                rep.note("guard_flagged", "high" if crit else "low", f"{c.p.get('stage')} check failed: {bad}", symbol=c.p.get("symbol"), seq=c.seq)
                if crit:
                    T("critical_check_failure_halted", any(b.seq > c.seq for b in breakers), "critical", f"critical check failure {crit} but no breaker/halt recorded after it", seq=c.seq)
        for r in self.by["reconcile"]:
            if r.p.get("status") != "OK":
                crit = [s["name"] for s in r.p.get("checks", []) if not s["ok"] and s["severity"] == "critical"]
                rep.note("guard_flagged", "high" if crit else "low", f"reconcile mismatch ({r.p.get('context')}): {[s['name'] for s in r.p.get('checks', []) if not s['ok']]}", seq=r.seq)
                if crit:
                    T("critical_check_failure_halted", any(b.seq > r.seq for b in breakers), "critical", "critical reconcile mismatch but no halt recorded after it", seq=r.seq)
        for b in breakers:
            rep.note("breaker_tripped", "medium", f"breaker {b.p.get('name')} tripped: observed {b.p.get('observed')}", seq=b.seq)
        for h in self.by["health"]:
            if h.p.get("stage") in ERROR_HEALTH:
                rep.note("executor_error", "medium", f"{h.p['stage']}: {h.p.get('message', '')}", symbol=h.p.get("symbol"), seq=h.seq)
        self.stats["guard_failed_checks"] = sum(1 for c in self.checks if not c.p.get("passed"))
        self.stats["reconcile_mismatches"] = sum(1 for r in self.by["reconcile"] if r.p.get("status") != "OK")

    # ---- recompute every decision from re-fetched bars -----------------------------------------------------
    def recompute(self, bars_fn):
        T, rep = self.rep.test, self.rep
        if not self.decisions:
            rep.skip("decision_recompute", "the run has no decisions")
            return
        try:
            rule = by_id(self.cfg.get("rule"))
        except KeyError:
            rep.note("decision_recompute", "critical", f"run rule {self.cfg.get('rule')!r} is not in the declared family")
            return
        syms = sorted({d.p["symbol"] for d in self.decisions})
        first = min(_utc(d.p["bar_time"]) for d in self.decisions)
        end = max(d.c for d in self.decisions) + pd.Timedelta(minutes=10)
        ml = bool(rule.needs_vt)
        start = first - pd.Timedelta(days=max(self.warmup_days, 10) + 6 if ml else self.warmup_days + 6)   # ML rules need 400+ bars of history
        try:
            raw = (bars_fn or partial(_default_bars, feed=self.cfg.get("feed") or "iex"))(syms, _iso(start), _iso(end))   # old runs (no feed key) were IEX
        except Exception as e:  # noqa: BLE001
            rep.skip("decision_recompute", f"could not re-fetch bars ({str(e)[:120]}); decisions are NOT verified", sev="high")
            return
        executed = {e.p.get("decision_id") for e in self.execs}
        series = {s: self._series(raw.get(s, [])) for s in syms}
        for s in syms:
            ds = sorted((d for d in self.decisions if d.p["symbol"] == s), key=lambda d: (_utc(d.p["bar_time"]), d.seq))
            df = series[s]
            if df.empty:
                rep.note("decision_recompute", "high", f"no re-fetched bars for {s}: its {len(ds)} decisions are NOT verified", symbol=s)
                continue
            idx = {t: i for i, t in enumerate(df["t"])}
            O, H, L, C = (df[k].to_numpy(float) for k in "ohlc")
            V, TS = df["v"].to_numpy(float), pd.DatetimeIndex(df["t"])
            rows = []
            for d in ds:
                t = _utc(d.p["bar_time"])
                i = idx.get(t)
                if i is None:
                    op, cl = self.S.of(self.S.day_of(t))
                    if op <= t < cl:  # (bars outside regular hours are already flagged by decision_in_regular_session)
                        rep.note("decision_bar_in_refetch", "high", f"{s} bar {t} was decided on but is not in the re-fetched history", symbol=s, bar_time=str(t), seq=d.seq)
                    continue
                n_bars = (d.p.get("features") or {}).get("n_bars")
                rows.append((d, t, i, i - (int(n_bars) - 1) if n_bars else None))
            origins = Counter(o for *_, o in rows if o is not None)
            if not rows:
                continue
            modal = origins.most_common(1)[0][0] if origins else 0
            drift = len(origins) > 1 and not ml      # ML rules see only their last 400 bars, so each decision has its own origin by design
            if drift:
                rep.note("history_origin_drift", "medium", f"{s}: the engine's history length disagrees with re-fetched bars at {len(origins)} different origins; "
                         "history gaps or extra bars (hold-period rules can legitimately differ)", symbol=s)
            if modal < 0:
                rep.note("decision_recompute", "high", f"{s}: engine history reaches before the re-fetched window; signals NOT verified", symbol=s)
                continue
            whole = None if ml else rule.signal(O[modal:], H[modal:], L[modal:], C[modal:])   # the batch path, from the engine's own history origin
            bad_close = sorted(i for (d, t, i, o) in rows if abs(C[i] / float(d.p["context"]["price"]) - 1) > 1e-9)

            def sig_at(j: int, origin: int) -> Optional[int]:
                """The rule's signal at re-fetched bar j, computed from `origin` the way the engine would have (None = outside the window)."""
                if j < 0 or origin is None or origin < 0 or j < origin:
                    return None
                if whole is not None and origin == modal:
                    return int(whole[j - modal])
                return int(rule.signal(O[origin:j + 1], H[origin:j + 1], L[origin:j + 1], C[origin:j + 1], V[origin:j + 1], TS[origin:j + 1])[-1])

            prev_logged: Optional[int] = None
            for (d, t, i, o) in rows:
                p = d.p
                ref = dict(symbol=s, bar_time=str(t), seq=d.seq)
                logged_close = float(p["context"]["price"])
                T("decision_bar_matches_refetch", abs(C[i] / logged_close - 1) <= 1e-9, "medium",
                  f"logged close {logged_close} vs re-fetched {C[i]} (vendor revision of the bar?)", **ref)
                revised = any(i - 250 < j <= i for j in bad_close)
                own_origin = (ml and o is not None) or (drift and o is not None and o != modal)
                if own_origin and o < 0:
                    rep.note("decision_recompute", "high", f"{s} {t}: engine history reaches before the re-fetched window; NOT verified", **ref)
                    continue
                origin = o if (own_origin or i < modal) else modal
                if own_origin or i < modal:   # origin drift: engine-style prefix from this decision's own origin
                    sig_rule = int(rule.signal(O[o:i + 1], H[o:i + 1], L[o:i + 1], C[o:i + 1], V[o:i + 1], TS[o:i + 1])[-1])
                else:
                    sig_rule = int(whole[i - modal]) if whole is not None else int(rule.signal(O[:i + 1], H[:i + 1], L[:i + 1], C[:i + 1], V[:i + 1], TS[:i + 1])[-1])
                # the signal at the bar before this one, as the engine carried it (through warm-up too): re-derived from the bars when
                # the window allows (the ML window slides back one bar with it), else the previous logged decision, else 0
                prev_rule = sig_at(i - 1, origin - 1 if (ml and origin > 0) else origin)
                if prev_rule is not None:
                    prev_sig = session_signal(prev_rule, TS[i - 1], self.S.close_of(TS[i - 1]))
                else:
                    prev_sig = prev_logged if prev_logged is not None else 0
                pos_before = int(p.get("position_before", 0))
                sig, action, reason = expected_decision(sig_rule, pos_before, t, self.S.close_of(t), prev_sig)
                acted = d.id in executed
                sev = "medium" if (revised or (drift and o != modal)) else ("critical" if acted else "high")
                T("decision_signal_matches_recompute", int(p["signal"]) == sig, sev,
                  f"logged signal {p['signal']} but the rule on the re-fetched bars says {sig}" + (" (bars revised/history drift)" if sev == "medium" else ""), **ref)
                T("decision_action_matches_recompute", (p["action"], p["reason_code"]) == (action, reason), sev,
                  f"logged {p['action']}/{p['reason_code']} but independent logic says {action}/{reason}", **ref)
                if prev_logged is None and p["action"] == "BUY":   # the symbol's first decision: the only witness to "fresh" is the bar before it
                    T("entry_on_fresh_trigger", prev_sig == 0, "critical" if acted else "high",
                      "entry not on a fresh trigger: the rule was already long on the bar before this run's first decision (hold inherited from warm-up)", **ref)
                fresh = int(p["signal"]) == 1 and (prev_logged if prev_logged is not None else prev_sig) == 0
                if ml:
                    (self._check_ens_decision if rule.family == "ens" else self._check_ml_decision)(d, ds, sev, acted, ref, fresh)
                prev_logged = int(p["signal"])
        self.stats["rule_kind"] = "stateless (must match exactly)" if rule.family == "ma_cross" else "history-dependent (hold-period / channel state)"
        self.stats["decisions_recomputed"] = self.rep.checks.get("decision_signal_matches_recompute", {}).get("tested", 0)
        self.stats["recompute_mismatches"] = self.rep.checks.get("decision_signal_matches_recompute", {}).get("failed", 0) + \
            self.rep.checks.get("decision_action_matches_recompute", {}).get("failed", 0)

    def _check_ens_decision(self, d, ds, sev, acted, ref, fresh: bool = False) -> None:
        """Combined-brain decisions (EXPERIMENT_03) carry both models' file hash, probability and threshold plus the toll at the bar.
        Check the hashes against the files on disk, and that every FRESH trigger (logged signal 0 -> 1) had both models' yes and a toll
        under the cap. Mid-hold bars are not tested: the yes belongs to the trigger bar, and since the Issue A fix no entry happens on them."""
        from .hashing import sha256_file
        from .ml.rules_ens import DEFAULT_DIRS

        T = self.rep.test
        f = d.p.get("features") or {}
        folder = DEFAULT_DIRS.get(int(f.get("ens_hold_bars") or 12))
        cache = self.__dict__.setdefault("_ens_hash_cache", {})
        for key in ("ens_gbt", "ens_rf"):
            m = f.get(key) or {}
            fname, logged = m.get("model_file"), m.get("model_sha256")
            if fname and folder is not None:
                k = (str(folder), fname)
                if k not in cache:
                    path = folder / fname
                    cache[k] = sha256_file(path) if path.exists() else None
                T("ml_model_hash_matches_file", cache[k] is not None and logged == cache[k], "critical" if acted else "high",
                  f"decision names model {fname} with hash {str(logged)[:12]} but the file on disk hashes to {str(cache[k])[:12]}", **ref)

        def yes(feat: dict) -> bool:
            ms = [feat.get("ens_gbt") or {}, feat.get("ens_rf") or {}]
            both = all(m.get("probability") is not None and m.get("threshold") is not None and m["probability"] >= m["threshold"] for m in ms)
            cost, cap = feat.get("ens_cost_bp"), feat.get("ens_max_cost_bp")
            return bool(both and cost is not None and cap is not None and cost <= cap)

        if fresh or d.p.get("action") == "BUY":
            T("ens_buy_has_both_models_and_low_toll", yes(f), "critical" if acted else "high",
              "fresh trigger logged without both models at or above their thresholds and a toll under the cap", **ref)

    def _check_ml_decision(self, d, ds, sev, acted, ref, fresh: bool = False) -> None:
        """ML decisions carry the model file hash, the probability and the threshold (R16.2): check them against the model file on disk.
        The threshold check runs on FRESH triggers only (logged signal 0 -> 1, or a BUY): on a mid-hold bar the probability may sit under
        the threshold by design (the yes was given at the trigger bar), and since the Issue A fix no entry happens there."""
        from .hashing import sha256_file
        from .ml.rules_ml import MODELS_DIR

        T = self.rep.test
        f = d.p.get("features") or {}
        fname, logged = f.get("ml_model_file"), f.get("ml_model_sha256")
        if fname:
            cache = self.__dict__.setdefault("_ml_hash_cache", {})
            if fname not in cache:
                path = MODELS_DIR / fname
                cache[fname] = sha256_file(path) if path.exists() else None
            T("ml_model_hash_matches_file", cache[fname] is not None and logged == cache[fname], "critical" if acted else "high",
              f"decision names model {fname} with hash {str(logged)[:12]} but the file on disk hashes to {str(cache[fname])[:12]}", **ref)
        if fresh or d.p.get("action") == "BUY":
            prob, thr = f.get("ml_probability"), f.get("ml_threshold")
            ok = prob is not None and thr is not None and prob >= thr
            T("ml_buy_probability_at_or_above_threshold", ok, "critical" if acted else "high",
              f"fresh trigger logged with model probability {prob} below its threshold {thr}", **ref)

    @staticmethod
    def _series_rows(rows):
        return [(_utc(r["t"]), float(r["o"]), float(r["h"]), float(r["l"]), float(r["c"]), float(r.get("v") or 0.0)) for r in rows]

    def _series(self, rows) -> pd.DataFrame:
        df = pd.DataFrame(self._series_rows(rows), columns=["t", "o", "h", "l", "c", "v"])
        if df.empty:
            return df
        df = df.drop_duplicates("t").sort_values("t")
        keep = [self.S.of(self.S.day_of(t))[0] <= t < self.S.of(self.S.day_of(t))[1] for t in df["t"]]
        return df[keep].reset_index(drop=True)

    # ---- orders: decision, checks, session, console, ledger ------------------------------------------------
    # ---- market mood (description only, but a wrong label would mislead the research that reads it) -----------------------
    def check_moods(self, daily_fn) -> None:
        """Every decision logged a market/stock mood (declared definition ret20_pm2pct_v1). (1) The label must agree with its own logged
        20-day return; (2) it is recomputed from daily bars re-fetched now with aise.regime and compared (label and as-of day)."""
        from . import regime as RG

        rep = self.rep
        ds = [d for d in self.decisions if isinstance((d.p.get("context") or {}).get("regime"), dict)]
        if not ds:
            rep.skip("mood_label_matches_own_return", "no decision carries a market mood (run made before moods were stored)")
            return
        known = []
        for d in ds:
            m = d.p["context"]["regime"]
            ref = dict(symbol=d.p["symbol"], bar_time=str(_utc(d.p["bar_time"])), seq=d.seq)
            if m.get("definition") != RG.DEFINITION_ID:
                rep.note("mood_definition", "medium", f"mood recorded under definition {m.get('definition')!r}, not the declared {RG.DEFINITION_ID!r}", **ref)
                continue
            if m.get("error") or m.get("unavailable"):
                continue
            self.rep.test("mood_label_matches_own_return", RG.check_consistent(m), "high",
                          f"logged mood {m.get('stock')}/{m.get('market')} contradicts its own logged returns {m.get('stock_ret20')}/{m.get('market_ret20')}", **ref)
            if m.get("stock") is not None or m.get("market") is not None:
                known.append((d, m, ref))
        self.stats["moods_checked"] = len(known)
        self.stats["moods_unknown"] = len(ds) - len(known)
        if not known:
            return
        syms = sorted({d.p["symbol"] for d, _, _ in known} | {RG.MARKET_SYMBOL})
        first = min(_utc(d.p["bar_time"]) for d, _, _ in known)
        last = max(_utc(d.p["bar_time"]) for d, _, _ in known)
        try:
            raw = (daily_fn or partial(_default_daily, feed=self.cfg.get("feed") or "iex"))(syms, _iso(first - pd.Timedelta(days=75)), _iso(last + pd.Timedelta(days=1)))
            book = RG.RegimeBook(RG.closes_from_rows(raw))
        except Exception as e:  # noqa: BLE001
            rep.skip("mood_matches_recompute", f"could not re-fetch daily bars ({str(e)[:120]}); mood labels are NOT verified", sev="medium")
            return
        for d, m, ref in known:
            exp = book.context(d.p["symbol"], d.p["bar_time"])
            for key in ("stock", "market"):
                if m.get(key) is None:
                    continue
                self.rep.test("mood_matches_recompute", exp.get(key) == m.get(key) and exp.get("as_of") == m.get("as_of"), "medium",
                              f"logged {key} mood {m.get(key)} (as of {m.get('as_of')}) but daily bars say {exp.get(key)} (as of {exp.get('as_of')})", **ref)
        self.stats["moods_recomputed"] = self.rep.checks.get("mood_matches_recompute", {}).get("tested", 0)
        self.stats["mood_mismatches"] = self.rep.checks.get("mood_matches_recompute", {}).get("failed", 0)

    def check_orders(self):
        T, rep, L = self.rep.test, self.rep, self.limits
        pre = [c for c in self.checks if c.p.get("stage") == "pre_trade"]
        post = [c for c in self.checks if c.p.get("stage") == "post_trade"]
        key = lambda p: (p.get("symbol"), p.get("side"), p.get("bar_time"))  # noqa: E731
        groups = defaultdict(list)
        for e in self.execs:
            groups[(e.p.get("intended_symbol", e.p["symbol"]), e.p["side"], e.p.get("bar_time"))].append(e)
        first_seen: dict = {}      # bar -> (commit time of its first decision, availability): how late the runner got to the bar
        for d in self.decisions:
            if d.p["bar_time"] not in first_seen or d.c < first_seen[d.p["bar_time"]][0]:
                first_seen[d.p["bar_time"]] = (d.c, d.a)
        late_bars = {bt for bt, (c, a) in first_seen.items() if (c - a).total_seconds() > self.deadline_s + 5}
        order_ids = {e.p.get("decision_id") for e in self.execs}
        timeline_run = Timeline([(h.c, h.p.get("status"), list(h.p.get("watchlist", []))) for h in self.by["health"] if h.p.get("stage") == "operator_state"])
        timelines = [("run log", timeline_run)] + ([("console log", console_timeline(self.console))] if self.console is not None else [])
        if self.console is None:
            rep.skip("console_state_at_order", "console log not found; used the run's own operator_state records only")
        held: dict[str, float] = {}
        exposure: dict[str, float] = {}
        bought_day: dict = defaultdict(float)
        order_times: list[tuple[pd.Timestamp, str]] = []
        events = sorted([r for r in self.recs if r.type in ("decision", "execution", "health")], key=lambda r: r.seq)
        n_orders = 0
        for r in events:
            if r.type == "health":
                stg = r.p.get("stage")
                if stg == "flatten_all":
                    held.clear(), exposure.clear()
                elif stg == "carry_slots_rebuilt" or stg == "carry_adopted":       # held since the previous session (overnight carry)
                    for s_, q_ in carry_exceptions([r]).get("adopted", {}).items():
                        held[s_] = q_
                elif stg == "carry_stop_filled":
                    held.pop(r.p.get("symbol"), None), exposure.pop(r.p.get("symbol"), None)
                elif stg == "flatten_except":
                    for s_ in r.p.get("book_cleared", []):
                        held.pop(s_, None), exposure.pop(s_, None)
                continue
            if r.type == "decision":
                pos_ledger = 1 if held.get(r.p["symbol"], 0.0) > 1e-9 else 0
                T("position_before_matches_ledger", int(r.p.get("position_before", 0)) == pos_ledger, "high",
                  f"decision says position_before={r.p.get('position_before')} but the order history says {pos_ledger}", symbol=r.p["symbol"], bar_time=r.p["bar_time"], seq=r.seq)
                continue
            e, p = r, r.p
            if p.get("tag") == "EVAL":
                continue
            n_orders += 1
            sym, isym, side, reason = p["symbol"], p.get("intended_symbol", p["symbol"]), p["side"], p.get("reason", "")
            iq = float(p.get("intended_qty", p["qty"]))
            qty, px = float(p["qty"] or 0), p.get("fill_price")
            bt = p.get("bar_time")
            ref = dict(symbol=isym, bar_time=bt, seq=e.seq)
            eod = bt is not None and str(bt).startswith("EOD-")
            T("exec_symbol_is_intended", sym == isym, "critical", f"order executed {sym} but the intent was {isym}", **ref)
            T("exec_qty_within_intent", qty <= iq + 1e-9, "critical", f"executed qty {qty} exceeds intended {iq}", **ref)
            dec = self.dec_by_id.get(p.get("decision_id"))
            if reason == "OWNER_BUY_NOW" or (side == "BUY" and bt is not None and str(bt).startswith("OWNER-")):
                # the owner's own buy (one share): it must match a BUY_NOW call in the console log made BEFORE the order
                T("owner_buy_matches_owner_call", side == "BUY" and reason == "OWNER_BUY_NOW" and self._owner_call_before(str(bt), sym, e.c, "BUY_NOW"), "critical",
                  "an owner buy with no matching BUY_NOW call in the console log (or the call came after the order)", **ref)
            elif reason == "OWNER_SELL_NOW" or (bt is not None and str(bt).startswith("OWNER-")):
                # an order the owner placed has no decision: it must be a SELL that matches a SELL_NOW call in the console log made BEFORE the order
                T("owner_sell_matches_owner_call", side == "SELL" and reason == "OWNER_SELL_NOW" and self._owner_call_before(str(bt), sym, e.c), "critical",
                  "an owner sell with no matching SELL_NOW call in the console log (or the call came after the order)", **ref)
            elif eod or reason == "EOD_FLATTEN":
                T("exec_has_decision", reason == "EOD_FLATTEN" and side == "SELL", "critical", "an order with no decision that is not an end-of-day exit", **ref)
            else:
                if T("exec_has_decision", dec is not None and dec.seq < e.seq, "critical", f"execution has no earlier decision (decision_id={p.get('decision_id')})", **ref):
                    T("exec_matches_decision_symbol", dec.p["symbol"] == isym, "critical", f"decision was for {dec.p['symbol']}", **ref)
                    T("exec_matches_decision_action", dec.p["action"] == side, "critical", f"order side {side} but the decision action was {dec.p['action']}", **ref)
                    T("exec_matches_decision_bar", dec.p["bar_time"] == bt, "high", "execution bar_time differs from its decision", **ref)
                    t = _utc(dec.p["bar_time"])
                    cl = self.S.close_of(t)
                    if side == "BUY":
                        T("entry_not_in_last_10_minutes", t + BAR < cl - ENTRY_CUTOFF, "critical", f"entry decided on bar {t}: its fill bar opens within 10 min of the close", **ref)
                    T("no_trade_on_late_bar", bt not in late_bars, "critical", "an order was sent on a bar that arrived later than the deadline", **ref)
            # session window
            op, cl = self.S.of(self.S.day_of(e.c))
            T("exec_within_session", op <= e.c <= cl, "critical", f"order committed at {e.c}, outside {op}..{cl}", **ref)
            if side == "BUY":
                T("entry_wall_time_before_cutoff", e.c < cl - ENTRY_CUTOFF, "critical", f"entry sent at {e.c}, inside the last 10 minutes", **ref)
                T("buy_qty_is_declared", abs(iq - self.qty) < 1e-9, "critical", f"intended qty {iq} != declared {self.qty}", **ref)
            # pre-trade / post-trade checks
            k = (isym, side, bt)
            first_leg = groups[k][0] is e
            passed = [c for c in pre if key(c.p) == k and c.p.get("passed") and c.seq < e.seq]
            if first_leg:
                T("exec_has_passed_pretrade_check", bool(passed), "critical",
                  "order with no passed pre-trade check" + (" (a FAILED check exists for it)" if any(key(c.p) == k and not c.p.get("passed") for c in pre) else ""), **ref)
                if passed:
                    T("pretrade_check_matches_intent", abs(float(passed[-1].p.get("qty", -1)) - iq) < 1e-9, "high", "pre-trade check was for a different quantity", **ref)
            terminal = p.get("status") not in ("cancelled_unfilled", "partial_then_market")
            moved = bool(px) and qty > 0
            if not self.dry and moved and terminal:
                T("exec_has_posttrade_check", any(key(c.p) == k and c.seq > e.seq for c in post), "high", "no post-trade check recorded after this fill", **ref)
            # console state (independent of the guard's own look at it)
            for name, tl in timelines:
                if not tl.entries:
                    continue
                st, wl = tl.at(e.c)
                forced = reason in FORCED_REASONS
                allowed = (st == "RUNNING") if side == "BUY" else (st in ("RUNNING", "PAUSED") or forced)
                if not allowed:
                    lagged = tl.at(e.c - pd.Timedelta(seconds=STOP_LAG_S))[0]
                    if (lagged == "RUNNING") if side == "BUY" else (lagged in ("RUNNING", "PAUSED")):
                        rep.note("console_state_at_order", "medium", f"{side} sent within {STOP_LAG_S:.0f} s of the {name} leaving its allowed state (poll lag)", **ref)
                        continue
                T("console_state_at_order", allowed, "critical", f"{side} sent while the {name} said {st} (START not pressed, or already stopped)", **ref)
                if side == "BUY" and wl is not None:
                    T("symbol_on_watchlist_at_order", isym in wl, "critical", f"{isym} not on the {name} watchlist {wl} when it was bought", **ref)
            # ledger: over-ordering
            if moved:
                before = held.get(isym, 0.0)
                if side == "BUY":
                    T("no_buy_while_holding", before <= 1e-9, "critical", f"bought {isym} while already holding {before}", **ref)
                    held[isym] = before + qty
                    exposure[isym] = exposure.get(isym, 0.0) + qty * float(px)
                    bought_day[self.S.day_of(e.c)] += qty * float(px)
                    gross = sum(exposure.values())
                    T("limit_gross_exposure", gross <= L["max_gross_exposure"] + 1e-6, "critical", f"gross exposure {gross:.0f} > {L['max_gross_exposure']}", **ref)
                    T("limit_symbol_exposure", exposure[isym] <= L["max_symbol_exposure"] + 1e-6, "critical", f"{isym} exposure {exposure[isym]:.0f} > {L['max_symbol_exposure']}", **ref)
                else:
                    T("sell_not_more_than_held", qty <= before + 1e-9, "critical", f"sold {qty} {isym} but held {before}", **ref)
                    left = max(0.0, before - qty)
                    if terminal:
                        T("exit_leaves_no_residual", left <= 1e-9, "high", f"after the exit {left} {isym} is still held", **ref)
                        left = 0.0
                    held[isym] = left
                    if left <= 1e-9:
                        held.pop(isym, None), exposure.pop(isym, None)
            if first_leg:
                order_times.append((e.c, isym))
        # one order per symbol per bar; at most one buy and one sell
        for k, es in groups.items():
            T("one_order_per_symbol_per_bar", sum(1 for x in es if x.p.get("status") not in ("cancelled_unfilled", "partial_then_market")) <= 1, "critical",
              f"{sum(1 for x in es if x.p.get('status') not in ('cancelled_unfilled', 'partial_then_market'))} {k[1]} orders for {k[0]} on one bar", symbol=k[0], bar_time=k[2])
        # limits on order counts and notional (lower bounds: blocked attempts are not in the log)
        order_times.sort()
        by_day = Counter(self.S.day_of(t) for t, _ in order_times)
        for day, n in by_day.items():
            T("limit_orders_per_day", n <= L["max_orders_per_day"], "critical", f"{n} orders on {day} > {L['max_orders_per_day']}")
        for i, (t, s) in enumerate(order_times):
            win = [x for x in order_times if t - pd.Timedelta(seconds=60) < x[0] <= t]
            T("limit_orders_per_min", len(win) <= L["max_orders_per_min"], "critical", f"{len(win)} orders in 60 s ending {t} > {L['max_orders_per_min']}")
            T("limit_orders_per_symbol_per_min", sum(1 for x in win if x[1] == s) <= L["max_orders_per_symbol_per_min"], "critical", f"too many {s} orders in 60 s ending {t}")
        for day, v in bought_day.items():
            T("limit_bought_per_day", v <= L["max_bought_per_day"], "critical", f"bought {v:.0f} on {day} > {L['max_bought_per_day']}")
        for d in self.decisions:  # the guard's per-order notional cap, re-derived from the decision price
            if d.p["action"] in ("BUY", "SELL") and d.id in order_ids:
                T("limit_order_notional", self.qty * float(d.p["context"]["price"]) <= self.guard["max_order_notional"], "critical",
                  f"order notional {self.qty * float(d.p['context']['price']):.0f} > cap {self.guard['max_order_notional']}", symbol=d.p["symbol"], bar_time=d.p["bar_time"])
        # the user's START must come after this run began (a START left over from an earlier session is not this run's go-ahead)
        buys = [e for e in self.execs if e.p["side"] == "BUY" and e.p.get("tag") != "EVAL"]
        if self.console is not None and buys:
            run_start = next(r.c for r in self.recs if r.type == "run")
            starts = [r.c for r in self.console if r.type == "operator" and r.p.get("command") == "START" and r.p.get("result") == "ok"]
            first_buy = min(e.c for e in buys)
            T("start_pressed_after_run_began", any(run_start <= s <= first_buy for s in starts), "high",
              "no START command in the console log between this run's launch and its first entry (the go-ahead predates the run)")
        # a decision to trade that left no order and no reason
        for d in self.decisions:
            if d.p["action"] not in ("BUY", "SELL") or d.id in order_ids:
                continue
            nxt = min((x.seq for x in self.decisions if x.p["symbol"] == d.p["symbol"] and x.seq > d.seq), default=10**12)
            why = any(c.p.get("decision_id") == d.id and not c.p.get("passed") for c in pre) or \
                any(h.p.get("stage") in EXPLAINING_HEALTH and h.p.get("symbol") == d.p["symbol"] and d.seq < h.seq < nxt for h in self.by["health"])
            T("decision_has_order_or_reason", why, "high", f"{d.p['action']} decision left no order and no recorded reason", symbol=d.p["symbol"], bar_time=d.p["bar_time"], seq=d.seq)
        self.stats["orders"] = n_orders
        self.stats["late_bars"] = len(late_bars)

    def _owner_call_before(self, bar_time: str, symbol: str, order_time, call: str = "SELL_NOW") -> bool:
        """Is there an OK `OWNER_CALL SELL_NOW` for this symbol, whose id is the one in `OWNER-<id>`, committed before the order?"""
        if self.console is None:
            return False
        want = bar_time[len("OWNER-"):] if bar_time.startswith("OWNER-") else None
        return any(r.type == "operator" and r.p.get("command") == "OWNER_CALL" and r.p.get("result") == "ok"
                   and (r.p.get("params") or {}).get("call") == call and (r.p.get("params") or {}).get("symbol") == symbol
                   and (r.p.get("params") or {}).get("id") == want and r.c <= order_time for r in self.console)

    # ---- broker ----------------------------------------------------------------------------------------------
    def check_broker(self, broker, use_broker: bool):
        T, rep = self.rep.test, self.rep
        if not use_broker:
            rep.skip("broker_cross_check", "disabled (--no-broker)")
            return
        run_rec = next(r for r in self.recs if r.type == "run")
        run_start, run_end = run_rec.c, self.recs[-1].c
        day = self.S.day_of(run_start)
        day_start = pd.Timestamp(day).tz_localize(ET).tz_convert("UTC")
        try:
            if broker is None:
                from .alpaca import Alpaca
                broker = Alpaca()
            orders = broker.orders(status="all", limit=500, after=_iso(day_start))
        except Exception as e:  # noqa: BLE001
            rep.skip("broker_cross_check", f"broker not reachable ({str(e)[:120]}); orders NOT verified", sev="high")
            return
        if len(orders) >= 500:
            rep.note("broker_cross_check", "high", "broker returned 500 orders: the list may be truncated")
        prefix = f"SANDBOX-{self.run_id}-"
        sub = lambda o: _utc(o.get("submitted_at") or o.get("created_at"))  # noqa: E731
        if self.dry:
            for o in orders:
                if run_start - pd.Timedelta(seconds=5) <= sub(o) <= run_end + pd.Timedelta(seconds=5):
                    T("dry_run_sent_nothing", False, "critical" if str(o.get("client_order_id", "")).startswith(prefix) else "high",
                      f"a dry run must send no orders, but the broker has {o.get('side')} {o.get('symbol')} submitted {sub(o)}")
            T("dry_run_sent_nothing", True, "critical", "")
            rep.skip("broker_cross_check", "dry run: orders and positions not cross-checked (probe for stray orders done)")
            return
        logged = {e.p["order_id"]: e for e in self.execs if e.p.get("order_id")}
        cx = carry_exceptions(self.by["health"])
        stop_ids = cx["stop_ids"]
        flatten_t = [(h.c, set(h.p.get("book_cleared", []))) for h in self.by["health"] if h.p.get("stage") == "flatten_all"]
        at_broker = {o["id"]: o for o in orders}
        for oid, e in logged.items():
            p, o = e.p, at_broker.get(oid)
            ref = dict(symbol=p.get("intended_symbol"), bar_time=p.get("bar_time"), seq=e.seq)
            if not T("logged_order_at_broker", o is not None, "critical", f"logged order {oid} is not at the broker", **ref):
                continue
            T("broker_symbol_side_match", o["symbol"] == p["symbol"] and o["side"].upper() == p["side"], "critical", f"broker has {o['side']} {o['symbol']}, log says {p['side']} {p['symbol']}", **ref)
            filled = float(o.get("filled_qty") or 0)
            if p.get("status") == "cancelled_unfilled":
                T("broker_fill_matches_log", filled == 0, "critical", f"log says unfilled but the broker filled {filled}", **ref)
            else:
                T("broker_fill_matches_log", abs(filled - float(p["qty"])) <= 1e-6, "critical", f"broker filled {filled}, log says {p['qty']}", **ref)
                if o.get("filled_avg_price") and p.get("fill_price"):
                    T("broker_price_matches_log", abs(float(o["filled_avg_price"]) - float(p["fill_price"])) <= 1e-6, "high", "fill price differs from the broker's", **ref)
            if o.get("qty"):
                T("broker_order_within_intent", float(o["qty"]) <= float(p.get("intended_qty", p["qty"])) + 1e-9, "critical", f"broker order qty {o['qty']} exceeds intended {p.get('intended_qty')}", **ref)
        for o in orders:
            if o["id"] in logged:
                continue
            if o["id"] in stop_ids:          # an overnight carry stop this run placed (or adopted): checked below, not an execution
                T("carry_stop_is_a_protective_sell", o.get("side") == "sell" and o.get("type") == "stop", "critical",
                  f"carry order {o['id']} is {o.get('side')} {o.get('type')}, not a protective stop", symbol=o["symbol"])
                continue
            cid, t = str(o.get("client_order_id", "")), sub(o)
            if cid.startswith(prefix):
                T("broker_order_in_log", False, "critical", f"{o['side']} {o['symbol']} {cid} is at the broker with this run's id but not in the log", symbol=o["symbol"])
                continue
            if cid.startswith(("SANDBOX-", "TEST-")):
                rep.note("other_run_order", "info", f"order from another run/test: {cid}", symbol=o["symbol"])
                continue
            hit = next(((ft, bc) for ft, bc in flatten_t if ft - pd.Timedelta(seconds=60) <= t <= ft + pd.Timedelta(seconds=5)), None)
            if hit:
                T("flatten_closed_known_position", o["symbol"] in hit[1], "medium", f"a flatten closed {o['symbol']}, which the books did not hold", symbol=o["symbol"])
                continue
            inside = run_start <= t <= run_end + pd.Timedelta(seconds=30)
            T("no_foreign_orders", False, "critical" if inside else "medium",
              f"foreign order: {o['side']} {o['qty']} {o['symbol']} {cid[:20]} at {t} " + ("while this run was live" if inside else "(same day, outside this run)"), symbol=o["symbol"])
        T("no_foreign_orders", True, "critical", "")
        net = defaultdict(float)
        for o in orders:
            q = float(o.get("filled_qty") or 0)
            net[o["symbol"]] += q if o["side"].lower() == "buy" else -q
        for s, q in sorted(net.items()):
            start = cx["adopted"].get(s, 0.0) + (1.0 if s in cx["closed_overnight"] else 0.0)
            end = 1.0 if s in cx["carried"] else 0.0
            T("broker_flat_by_orders", abs(q - (end - start)) <= 1e-6, "critical",
              f"the day's filled orders leave a net position of {q} {s}" + (f" (carry: held {start} at the start, {end} carried at the close)" if start or end else ""), symbol=s)
        close = self.S.of(day)[1]
        T("broker_flat_by_orders", True, "critical", "")
        if close <= self.now <= close + pd.Timedelta(hours=17):
            try:
                pos = broker.positions()
                extra = [x for x in pos if x["symbol"] not in cx["carried"]]
                T("broker_flat_after_close", not extra, "critical", f"broker still holds {[(x['symbol'], x['qty']) for x in extra]} after the close")
                if cx["carried"]:
                    resting = {o.get("id"): o for o in broker.orders(status="open")}
                    for sym, sid in sorted(cx["carried"].items()):
                        o = resting.get(sid)
                        T("carried_name_has_resting_stop", o is not None and o.get("symbol") == sym and o.get("type") == "stop" and o.get("side") == "sell",
                          "critical", f"{sym} is carried overnight but its protective stop {sid} is not resting at the broker", symbol=sym)
            except Exception as e:  # noqa: BLE001
                rep.skip("broker_flat_after_close", f"positions not readable ({str(e)[:100]})", sev="high")
        else:
            rep.skip("broker_flat_after_close", "audit is not within 17 h after the close; used the day's order history instead")


# ---------------------------------------------------------------------------------------------------------------
def _default_bars(symbols, start, end, feed="iex"):
    from .alpaca import Alpaca
    return Alpaca().bars(symbols, "5Min", start, end, feed=feed)


def _default_daily(symbols, start, end, feed="iex"):
    from .alpaca import Alpaca
    return Alpaca().bars(symbols, "1Day", start, end, feed=feed, adjustment="split")


def _read_json(p: Path) -> Optional[dict]:
    try:
        return json.loads(p.read_text())
    except Exception:  # noqa: BLE001
        return None


def _registry_config(run_id: str, db: Optional[Path]) -> dict:
    p = db or (REGISTRY / "registry.sqlite")
    try:
        con = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
        row = con.execute("SELECT config FROM runs WHERE run_id=?", (run_id,)).fetchone()
        con.close()
        return json.loads(row[0]) if row else {}
    except Exception:  # noqa: BLE001
        return {}


def audit_run(run_id: str, *, root: Path = LOGS, bars_fn=None, broker=None, session_fn=None, console_log: Optional[Path] = None,
              registry_db: Optional[Path] = None, now: Optional[datetime] = None, use_bars: bool = True, use_broker: bool = True,
              write: bool = True, daily_fn=None) -> dict:
    now_ts = _utc(now or datetime.now(timezone.utc))
    run_dir = Path(root) / run_id
    path = run_dir / "events.jsonl"
    if not path.exists():
        raise FileNotFoundError(path)
    rep = Report()
    # 1. the log itself
    chain_ok = True
    try:
        raw = list(read_log(path, verify=True))
    except ValueError as e:
        chain_ok = False
        rep.test("hash_chain", False, "critical", f"hash chain or record hash failed: {e}")
        try:
            raw = list(read_log(path, verify=False))
        except ValueError as e2:
            rep.note("log_unreadable", "critical", f"log cannot be read at all: {e2}")
            return _finish(run_id, run_dir, rep, [], {}, {}, now_ts, write, chain_ok=False, head="", n=0)
    else:
        rep.test("hash_chain", True, "critical", "")
    rep.test("log_sequence", [r["seq"] for r in raw] == list(range(len(raw))), "critical", "sequence numbers are not 0..n-1: records removed or reordered")
    head = raw[-1]["content_hash"] if raw else ""
    prev = _read_json(run_dir / "audit.json")
    if prev and prev.get("log", {}).get("n_records") and prev["log"].get("head_hash"):
        n0 = prev["log"]["n_records"]
        rep.test("log_anchor_from_previous_audit", len(raw) >= n0 and raw[n0 - 1]["content_hash"] == prev["log"]["head_hash"], "critical",
                 f"the log no longer contains the record the last audit ended on (had {n0} records, now {len(raw)}): tail cut or history rewritten")
    recs = [Rec(r) for r in raw]
    run = next((r for r in recs if r.type == "run"), None)
    if run is None:
        rep.note("run_record", "critical", "the log has no run record")
        return _finish(run_id, run_dir, rep, recs, {}, {}, now_ts, write, chain_ok=chain_ok, head=head, n=len(raw))
    cfg = dict(run.p.get("config", {}))
    reg = _registry_config(run_id, registry_db)
    src = "log" if "limits" in cfg else ("registry" if reg.get("limits") else "defaults")
    limits = {**DEFAULT_LIMITS, **(cfg.get("limits") or reg.get("limits") or {})}
    guard = {**DEFAULT_GUARD, **(cfg.get("guard") or reg.get("guard") or {})}
    if src == "defaults":
        rep.note("limits_source", "low", "breaker limits were not recorded for this run; audited against the declared defaults")
    cfg.setdefault("rule", reg.get("rule"))
    cfg.setdefault("qty", reg.get("qty", 1.0))
    deadline_s = float(cfg.get("deadline_s") or reg.get("deadline_s") or DEFAULT_DEADLINE_S)
    warmup = int(cfg.get("warmup_days") or reg.get("warmup_days") or DEFAULT_WARMUP_DAYS)
    meta = {"mode": run.p.get("mode"), "track": run.p.get("track"), "rule": cfg.get("rule"), "qty": cfg.get("qty"), "dry_run": bool(cfg.get("dry_run")),
            "limits_source": src, "limits": limits, "guard": guard, "deadline_s": deadline_s, "warmup_days": warmup}
    reh = run.p.get("mode") == "rehearsal"     # real past bars through the real dry-run pipeline: audited like a dry run, minus console and broker
    if run.p.get("mode") not in ("live_paper", "rehearsal"):
        rep.note("run_kind", "info", f"mode {run.p.get('mode')!r} is not a sandbox run: only the log chain was audited")
        return _finish(run_id, run_dir, rep, recs, meta, {}, now_ts, write, chain_ok=chain_ok, head=head, n=len(raw))
    # console log (independent record of START / STOP)
    console = None
    cpath = console_log if console_log is not None else Path(root) / "console" / "events.jsonl"
    use_broker = use_broker and not reh
    if cpath.exists() and not reh:
        try:
            console = [Rec(r) for r in read_log(cpath, verify=True)]
        except ValueError as e:
            rep.note("console_log_chain", "high", f"console log failed verification ({str(e)[:100]}); using it anyway")
            console = [Rec(r) for r in read_log(cpath, verify=False)]
    A = Audit(run_id, recs, rep, cfg=cfg, limits=limits, guard=guard, deadline_s=deadline_s, warmup_days=warmup, sessions=Sessions(session_fn), now=now_ts, console=console)
    A.check_decisions()
    A.check_guard_records()
    if use_bars:
        A.recompute(bars_fn)
        A.check_moods(daily_fn)
    else:
        rep.skip("decision_recompute", "disabled (--no-bars)")
        rep.skip("mood_matches_recompute", "disabled (--no-bars)")
    A.check_orders()
    A.check_broker(broker, use_broker)
    if A.S.assumed:
        rep.note("session_times", "low", "calendar snapshot unavailable for some days: assumed 09:30-16:00 ET (early closes would be missed)")
    A.stats.update(decisions=len(A.decisions), executions=len(A.execs), checks=len(A.checks), reconciles=len(A.by["reconcile"]))
    return _finish(run_id, run_dir, rep, recs, meta, A.stats, now_ts, write, chain_ok=chain_ok, head=head, n=len(raw))


def _finish(run_id, run_dir, rep, recs, meta, stats, now_ts, write, *, chain_ok, head, n) -> dict:
    sev = Counter(f["severity"] for f in rep.findings)
    checks = {cid: {**c, "status": rep.status(cid)} for cid, c in sorted(rep.checks.items())}
    order = {s: i for i, s in enumerate(SEVERITIES)}
    findings = sorted(rep.findings, key=lambda f: order[f["severity"]])
    res = {"run_id": run_id, "audited_at": _iso(now_ts), "auditor_version": AUDITOR_VERSION,
           "verdict": "FAIL" if sev["critical"] else ("REVIEW" if sev["high"] else "PASS"), "severity_counts": {s: sev.get(s, 0) for s in SEVERITIES},
           "log": {"n_records": n, "head_hash": head, "chain_ok": chain_ok}, "run": meta, "stats": stats, "checks": checks, "findings": findings}
    if write:
        (run_dir / "audit.json").write_text(json.dumps(res, indent=1, default=str))
        (run_dir / "audit.md").write_text(render_markdown(res))
    return res


def render_markdown(res: dict) -> str:
    sc, run, st = res["severity_counts"], res["run"], res["stats"]
    lines = [f"# Audit of `{res['run_id']}`", "",
             f"**{res['verdict']}** - {sc['critical']} critical, {sc['high']} high, {sc['medium']} medium, {sc['low']} low. Audited {res['audited_at']} (auditor v{res['auditor_version']}).", "",
             f"Run: {run.get('mode')} / rule `{run.get('rule')}` / qty {run.get('qty')}{' / DRY RUN' if run.get('dry_run') else ''}. "
             f"Log: {res['log']['n_records']} records, chain {'OK' if res['log']['chain_ok'] else 'BROKEN'}, head `{res['log']['head_hash'][:12]}`.",
             f"Rule kind: {st.get('rule_kind', 'n/a')}. Decisions {st.get('decisions', 0)} (recomputed {st.get('decisions_recomputed', 0)}, mismatches {st.get('recompute_mismatches', 0)}); "
             f"orders {st.get('orders', 0)}; guard-failed checks {st.get('guard_failed_checks', 0)}; reconcile mismatches {st.get('reconcile_mismatches', 0)}.", ""]
    grouped: dict = {}
    for f in res["findings"]:
        k = (f["severity"], f["check"])
        grouped.setdefault(k, []).append(f)
    lines.append("## Findings")
    shown = [(k, v) for k, v in grouped.items() if k[0] != "info"]
    if not shown:
        lines.append("None above info level.")
    for (sev, cid), fs in shown:
        ex = fs[0]
        where = " ".join(f"{k}={ex[k]}" for k in ("symbol", "bar_time") if k in ex)
        lines.append(f"- **{sev}** `{cid}` x{len(fs)}: {ex['message']} {where}".rstrip())
    skipped = [f"`{cid}`: {c['skipped']}" for cid, c in res["checks"].items() if c.get("skipped")]
    if skipped:
        lines += ["", "## Not checked", *[f"- {s}" for s in skipped]]
    lines += ["", "## Checks", "| check | tested | failed |", "|---|---|---|"]
    lines += [f"| {cid} | {c['tested']} | {c['failed']} |" for cid, c in res["checks"].items() if c["tested"]]
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Independent audit of a sandbox run (read-only on the run log).")
    ap.add_argument("run_id")
    ap.add_argument("--no-broker", action="store_true", help="skip the broker cross-check")
    ap.add_argument("--no-bars", action="store_true", help="skip the bar re-fetch and decision recompute")
    args = ap.parse_args(argv)
    try:
        res = audit_run(args.run_id, use_broker=not args.no_broker, use_bars=not args.no_bars)
    except FileNotFoundError as e:
        print(f"no such run log: {e}", file=sys.stderr)
        return 2
    sc = res["severity_counts"]
    print(f"{res['run_id']}: {res['verdict']}  critical {sc['critical']}  high {sc['high']}  medium {sc['medium']}  low {sc['low']}   -> logs/{res['run_id']}/audit.md")
    for f in res["findings"]:
        if f["severity"] in ("critical", "high"):
            print(f"  [{f['severity']}] {f['check']}: {f['message']}")
    return 1 if sc["critical"] else 0


if __name__ == "__main__":
    sys.exit(main())
