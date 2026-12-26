"""Order integrity guard: fixed, fast checks around every order (DECISION_INTEGRITY D1, D3, D9, D16; T16).

Three jobs, all recorded in the append-only log so every mistake leaves evidence:
  1. pre_trade   — before an order is sent: is this the stock the rule chose, the declared size, a sane price,
                   not a duplicate, consistent with what we hold? A failed check blocks the order.
  2. post_trade  — after the broker answers: did the broker do what we meant (same stock, same side, no more
                   than the intended quantity, a fill near the quote)?
  3. reconcile   — do the engine, our own book and the broker agree on what is held and what is resting?

Severity: SOFT failures skip this one order (stale quote, wide spread, price moved). CRITICAL failures mean the
system's picture of the world is wrong (wrong stock, oversize, position mismatch, unknown order): the guard calls
`on_violation`, which trips a breaker: halt, cancel, flatten, manual restart.

These are deterministic code on purpose: a checker that can block an order must be replayable and fast.
AI reviewers work afterwards on the log (advisory only; AGENT_ROLE_TRIAGE A10).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Callable, Optional

SOFT, CRITICAL = "soft", "critical"


@dataclass
class GuardLimits:
    max_order_notional: float = 800.0     # $ per order (the per-symbol cap, R17.4)
    max_half_spread_bp: float = 10.0      # skip the trade if the quoted half-spread is wider (R17.9)
    max_price_dev_bp: float = 100.0       # quote mid vs the decision bar's close
    max_quote_age_s: float = 60.0
    max_fill_dev_bp: float = 30.0         # fill vs quote mid at submission (cap is 10 bp + tolerance)


@dataclass
class Intent:
    symbol: str
    side: str            # BUY | SELL
    qty: float
    ref_price: float     # the decision bar's close
    decision_id: Optional[str]
    bar_time: str
    rule_id: str = ""
    reason: str = "SIGNAL"   # SIGNAL | EXIT_RULE | SESSION_CLOSE | EOD_FLATTEN | BREAKER


class OrderGuard:
    def __init__(self, log, clock, limits: GuardLimits, *, declared_qty: float, watchlist: Callable[[], list],
                 console_status: Callable[[], str], book: Callable[[], dict], broker=None,
                 on_violation: Optional[Callable[[str, dict], None]] = None, allowed_resting: Optional[Callable[[], set]] = None):
        self.log, self.clock, self.limits = log, clock, limits
        self.declared_qty, self.watchlist, self.console_status, self.book = declared_qty, watchlist, console_status, book
        self.broker = broker                  # None in a dry run: broker-side checks are skipped and marked so
        self.on_violation = on_violation
        self.allowed_resting = allowed_resting or (lambda: set())   # order ids that may rest (the overnight carry stops, live/carry.py)
        self.acted: set[tuple[str, str, str]] = set()   # (symbol, bar_time, side)
        self.stats = {"pre_pass": 0, "pre_block": 0, "post_fail": 0, "reconcile_mismatch": 0, "critical": 0, "pre_retry": 0}
        self.last_failed: list[str] = []      # names of the checks that failed in the most recent pre_trade

    # ------------------------------------------------------------------
    def _record(self, stage: str, intent: Optional[Intent], results: list[dict], extra: Optional[dict] = None) -> bool:
        passed = all(r["ok"] for r in results)
        worst = CRITICAL if any((not r["ok"]) and r["severity"] == CRITICAL for r in results) else (SOFT if not passed else None)
        payload = {"stage": stage, "passed": passed, "worst": worst, "checks": results, **(extra or {})}
        if intent is not None:
            payload.update({"symbol": intent.symbol, "side": intent.side, "qty": intent.qty, "decision_id": intent.decision_id,
                            "bar_time": intent.bar_time, "reason": intent.reason})
        self.log.write("check", payload)
        if worst == CRITICAL:
            self.stats["critical"] += 1
            if self.on_violation:
                failed = [r["name"] for r in results if not r["ok"] and r["severity"] == CRITICAL]
                self.on_violation("integrity_violation", {"stage": stage, "failed": failed, "symbol": intent.symbol if intent else None})
        return passed

    @staticmethod
    def _c(name: str, ok: bool, severity: str, **detail) -> dict:
        return {"name": name, "ok": bool(ok), "severity": severity, **detail}

    # ------------------------------------------------------------------
    def pre_trade(self, intent: Intent, bid: Optional[float], ask: Optional[float], quote_time: Optional[datetime], attempt: int = 0) -> bool:
        """attempt > 0 = the executor is looking at a fresh quote for the same order after a quote-quality failure (same checks, all rerun)."""
        L, c = self.limits, self._c
        now = self.clock.now()
        status = self.console_status()
        forced = intent.reason in ("EOD_FLATTEN", "BREAKER", "SESSION_CLOSE")
        book = self.book()
        held = float(book.get(intent.symbol, 0.0))
        res = [
            c("console_allows", status == "RUNNING" or (intent.side == "SELL" and (status == "PAUSED" or forced)), CRITICAL, status=status),
            c("symbol_on_watchlist", intent.symbol in self.watchlist() or (intent.side == "SELL" and held > 0), CRITICAL),
            c("qty_is_declared", (intent.qty == self.declared_qty) if intent.side == "BUY" else (0 < intent.qty <= max(held, self.declared_qty)), CRITICAL,
              qty=intent.qty, declared=self.declared_qty),
            c("notional_under_cap", intent.qty * intent.ref_price <= L.max_order_notional, CRITICAL, notional=intent.qty * intent.ref_price, cap=L.max_order_notional),
            c("side_consistent_with_book", (held == 0) if intent.side == "BUY" else (held > 0), CRITICAL, held=held),
            c("one_action_per_symbol_per_bar", (intent.symbol, intent.bar_time, intent.side) not in self.acted, CRITICAL),
        ]
        # a forced exit goes out even on a poor quote: getting flat matters more. The owner's Sell now is the same kind of order: it is sent at the
        # live quote, and the decision price (the last finished bar's close) is up to five minutes old by design, so "price near decision" cannot apply.
        if not ((forced or intent.reason == "OWNER_SELL_NOW") and intent.side == "SELL"):
            have_q = bool(bid and ask and ask > bid > 0)
            mid = (bid + ask) / 2 if have_q else None
            res.append(c("quote_present", have_q, SOFT))
            if have_q:
                hs = (ask - bid) / 2 / mid * 1e4
                dev = abs(mid / intent.ref_price - 1) * 1e4
                age = (now - quote_time).total_seconds() if quote_time else None
                res += [c("spread_under_cap", hs <= L.max_half_spread_bp, SOFT, half_spread_bp=hs),
                        c("price_near_decision", dev <= L.max_price_dev_bp, SOFT, dev_bp=dev),
                        c("quote_fresh", age is not None and age <= L.max_quote_age_s, SOFT, age_s=age)]
        if self.broker is not None:
            try:
                bpos = {p["symbol"]: float(p["qty"]) for p in self.broker.positions()}
                open_syms = [o["symbol"] for o in self.broker.open_orders()]
                bheld = bpos.get(intent.symbol, 0.0)
                res += [c("broker_position_matches_book", abs(bheld - held) < 1e-9, CRITICAL, broker=bheld, book=held),
                        c("no_open_order_for_symbol", intent.symbol not in open_syms, CRITICAL)]
            except Exception as e:  # noqa: BLE001  (cannot verify -> do not trade; D9 fail-safe)
                res.append(c("broker_reachable", False, SOFT, error=str(e)[:120]))
        else:
            res.append(c("broker_checks_skipped_dry_run", True, SOFT))
        self.last_failed = [r["name"] for r in res if not r["ok"]]
        if attempt:
            self.stats["pre_retry"] += 1
        ok = self._record("pre_trade", intent, res, {"attempt": attempt} if attempt else None)
        if ok:
            self.acted.add((intent.symbol, intent.bar_time, intent.side))
            self.stats["pre_pass"] += 1
        else:
            self.stats["pre_block"] += 1
        return ok

    def post_trade(self, intent: Intent, fill) -> bool:
        """`fill` is the broker adapter's record of what the broker did (symbol, side, qty, fill_price, quotes, raw)."""
        c, L = self._c, self.limits
        raw = getattr(fill, "raw", None) or {}
        b_sym = raw.get("symbol", fill.symbol)
        b_side = (raw.get("side") or fill.side or "").upper()
        mid = (fill.quote_bid + fill.quote_ask) / 2 if (fill.quote_bid and fill.quote_ask) else None
        dev = abs(fill.fill_price / mid - 1) * 1e4 if (mid and fill.fill_price) else None
        res = [
            c("broker_symbol_is_intended", b_sym == intent.symbol, CRITICAL, broker_symbol=b_sym),
            c("broker_side_is_intended", b_side == intent.side, CRITICAL, broker_side=b_side),
            c("filled_qty_not_above_intended", float(fill.qty or 0) <= intent.qty + 1e-9, CRITICAL, filled=fill.qty, intended=intent.qty),
            c("fill_near_quote", dev is None or dev <= L.max_fill_dev_bp, SOFT, dev_bp=dev),
        ]
        ok = self._record("post_trade", intent, res)
        if not ok:
            self.stats["post_fail"] += 1
        return ok

    def reconcile(self, engine_positions: dict, context: str = "cycle") -> bool:
        """Engine slots vs our book vs the broker (positions and resting orders). Any disagreement is critical."""
        c = self._c
        book = {s: q for s, q in self.book().items() if q}
        res = [c("engine_matches_book", set(engine_positions) == set(book), CRITICAL, engine=sorted(engine_positions), book=sorted(book))]
        if self.broker is not None:
            try:
                bpos = {p["symbol"]: float(p["qty"]) for p in self.broker.positions()}
                open_orders = self.broker.open_orders()
                res += [c("broker_matches_book", bpos == {s: float(q) for s, q in book.items()}, CRITICAL, broker=bpos, book=book),
                        c("no_resting_orders", not [o for o in open_orders if o.get("id") not in self.allowed_resting()], CRITICAL,
                          open_orders=[o.get("symbol") for o in open_orders], allowed=sorted(self.allowed_resting()))]
            except Exception as e:  # noqa: BLE001
                res.append(c("broker_reachable", False, SOFT, error=str(e)[:120]))
        passed = all(r["ok"] for r in res)
        self.log.write("reconcile", {"status": "OK" if passed else "MISMATCH", "context": context, "engine": sorted(engine_positions),
                                     "broker": next((r.get("broker") for r in res if r["name"] == "broker_matches_book"), None), "checks": res})
        if not passed:
            self.stats["reconcile_mismatch"] += 1
            if any((not r["ok"]) and r["severity"] == CRITICAL for r in res):
                self.stats["critical"] += 1
                if self.on_violation:
                    self.on_violation("integrity_violation", {"stage": "reconcile", "failed": [r["name"] for r in res if not r["ok"]], "context": context})
        return passed
