"""Plain-English wording for the viewer. Pure functions, no streamlit, no jargon.

Every sentence is built from numbers that are in the log record it describes (UI-P6: no typed-in numbers).
"""
from __future__ import annotations

from typing import Optional

REASONS = {
    "SIGNAL": "the rule says to be long",
    "NO_SIGNAL": "no signal",
    "EXIT_RULE": "the rule says to get out",
    "SESSION_CLOSE": "too close to the 4 pm close for new buys (or closing out)",
    "WATCHLIST": "not on the watchlist",
    "DEADLINE_MISS": "too late to act on this bar",
    "COST_GATE": "costs would eat the expected gain",
    "RISK_LIMIT": "a risk limit is in the way",
    "BREAKER": "a safety breaker is active",
    "HOLD_PERIOD": "still inside the minimum holding period",
    "MID_HOLD_NO_ENTRY": "the rule is long, but it said so before this bar (or an earlier order did not fill): no late buy, waiting for a fresh signal",
}

STAGE_LABEL = {"pre_trade": "before sending", "post_trade": "after the broker answered"}


def describe_rule(rule_id: str, params: Optional[dict] = None) -> str:
    p = params or {}
    if rule_id.startswith("ma_"):
        return (f"Buy when the {p.get('fast', '?')}-bar average price is above the {p.get('slow', '?')}-bar average. "
                "Sell when it drops back below. (One bar = 5 minutes.)")
    if rule_id.startswith("chan_"):
        n = p.get("n", 0)
        return f"Buy when the price closes above the highest high of the last {n} bars. Sell when it closes below the lowest low of the last {max(1, int(n) // 2)} bars."
    if rule_id.startswith("mom_"):
        return f"Buy when the price is higher than it was {p.get('lookback', '?')} bars ago, then hold for {p.get('hold', '?')} bars."
    if rule_id.startswith("rev_"):
        return (f"Buy after a sharp drop: the last {p.get('lookback', '?')} bars fell by more than {p.get('k', '?')} times the usual wobble. "
                f"Hold for {p.get('hold', '?')} bars.")
    if rule_id.startswith("ml_"):
        kind = "boosted-trees model" if p.get("model") == "gbt" else "random-forest model"
        q = {"q10": "10%", "q05": "5%", "q02": "2%"}.get(p.get("quantile"), "a few percent")
        return (f"A {kind} reads recent price, volume and time of day and gives the chance that the next hour beats the trading cost. "
                f"Buy only when that chance is in its top {q} of the model's own history; hold {p.get('hold', 12)} bars (one hour), then sell.")
    if rule_id.startswith("ens_"):
        q = {"q05": "5%", "q02": "2%"}.get(p.get("quantile"), "few percent")
        hours = "two hours" if int(p.get("hold", 12)) == 24 else "one hour"
        beats = "the next two hours beat" if hours == "two hours" else "the next hour beats"
        return (f"Two models (boosted trees and a random forest) each give the chance that {beats} the trading cost. "
                f"Buy only when BOTH put it in their own top {q} and this stock is cheap to trade right now "
                f"(round trip at most {p.get('max_cost_bp', 3.0):g} bp); hold {p.get('hold', 12)} bars ({hours}), then sell.")
    return f"Rule {rule_id}."


def mood_phrase(payload: dict) -> str:
    """' · mood: market bearish, AAPL bullish' from the market mood stored with the decision (description only), or '' when unknown."""
    g = ((payload.get("context") or {}).get("regime")) or {}
    bits = []
    if g.get("market"):
        bits.append(f"market {g['market']}")
    if g.get("stock"):
        bits.append(f"{payload.get('symbol', 'stock')} {g['stock']}")
    return f" · mood: {', '.join(bits)}" if bits else ""


def decision_text(payload: dict) -> tuple[str, str]:
    """(sentence, severity) for one decision record. Severity is only 'ok' or 'info'; problems come from other records."""
    s, a, why = payload.get("symbol", "?"), payload.get("action", "HOLD"), payload.get("reason_code", "")
    f = payload.get("features") or {}
    rid = (payload.get("module_versions") or {}).get("rule") or payload.get("rule_id") or ""
    prm = (payload.get("module_versions") or {}).get("params") or {}
    close = f.get("close")
    px = f" at {close:.2f}" if isinstance(close, (int, float)) else ""
    detail = ""
    if rid.startswith("ma_"):
        fast, slow = f.get(f"sma_{prm.get('fast')}"), f.get(f"sma_{prm.get('slow')}")
        if fast is not None and slow is not None:
            rel = "above" if fast > slow else "below"
            detail = f" ({prm['fast']}-bar avg {fast:.2f} is {rel} the {prm['slow']}-bar avg {slow:.2f})"
        else:
            detail = " (still collecting enough history for this rule)"
    if rid.startswith("ml_"):
        prob, thr = f.get("ml_probability"), f.get("ml_threshold")
        if isinstance(prob, (int, float)) and isinstance(thr, (int, float)):
            detail = f" (the model gives a {prob:.0%} chance the next hour beats the trading cost; it needs {thr:.0%} to trade)"
        else:
            detail = " (the model has no opinion yet: not enough history or volume)"
    if rid.startswith("ens_"):
        parts, ready = [], True
        for key, name in (("ens_gbt", "trees"), ("ens_rf", "forest")):
            m = f.get(key) or {}
            pr, th = m.get("probability"), m.get("threshold")
            if isinstance(pr, (int, float)) and isinstance(th, (int, float)):
                parts.append(f"{name} {pr:.0%} ({'yes' if pr >= th else 'no'}, needs {th:.0%})")
            else:
                ready = False
        cost = f.get("ens_cost_bp")
        if ready and isinstance(cost, (int, float)):
            toll = f"toll {cost:.1f} bp ({'low enough' if f.get('ens_cost_ok') else 'too high'}, limit {f.get('ens_max_cost_bp', 3.0):g})"
            verdict = "both models agree and the toll is low" if f.get("ens_entry_now") else "no new entry"
            detail = f" ({verdict}: {', '.join(parts)}, {toll})"
        else:
            detail = " (the models have no opinion yet: not enough history or volume)"
    detail += mood_phrase(payload)
    if a == "BUY":
        return f"{s}: BUY signal{px}{detail}", "ok"
    if a == "SELL":
        if why == "SESSION_CLOSE":
            return f"{s}: SELL, closing out before the 4 pm close{px}", "ok"
        return f"{s}: SELL signal{px}{detail}", "ok"
    if why == "SIGNAL":
        return f"{s}: staying in, the rule still says long{px}{detail}", "info"
    if why == "SESSION_CLOSE":
        return f"{s}: no new buy, too close to the close{px}", "info"
    if why == "NO_SIGNAL":
        return f"{s}: nothing to do{px}{detail}", "info"
    if why == "MID_HOLD_NO_ENTRY":
        return f"{s}: no buy{px}: the rule was already saying long before this bar, so this would be a late copy; waiting for a fresh signal", "info"
    return f"{s}: hold{px}, {REASONS.get(why, why.lower())}", "info"


def check_phrase(sub: dict, payload: Optional[dict] = None) -> str:
    n = sub.get("name", "")
    g = sub.get
    side = (payload or {}).get("side", "")
    table = {
        "console_allows": lambda: f"the console says {g('status')}, not RUNNING",
        "symbol_on_watchlist": lambda: "stock is not on the watchlist",
        "qty_is_declared": lambda: f"order size {g('qty')} is not the declared size {g('declared')}",
        "notional_under_cap": lambda: f"order worth ${g('notional', 0):.0f} is over the ${g('cap', 0):.0f} cap",
        "side_consistent_with_book": lambda: f"{side or 'order'} does not fit what we hold (held {g('held')})",
        "one_action_per_symbol_per_bar": lambda: "second order for the same stock in the same 5-minute bar",
        "quote_present": lambda: "no usable price quote",
        "spread_under_cap": lambda: f"bid-ask gap too wide ({g('half_spread_bp', 0):.1f} bp)",
        "price_near_decision": lambda: f"price moved {g('dev_bp', 0):.0f} bp since the decision",
        "quote_fresh": lambda: (f"price quote was {g('age_s'):.0f} s old" if g("age_s") is not None else "price quote had no timestamp"),
        "broker_position_matches_book": lambda: f"broker holds {g('broker')} but our book says {g('book')}",
        "no_open_order_for_symbol": lambda: "an order for this stock is still open at the broker",
        "broker_reachable": lambda: "could not reach the broker to verify",
        "broker_symbol_is_intended": lambda: f"broker traded {g('broker_symbol')}, not the stock we meant",
        "broker_side_is_intended": lambda: f"broker did a {g('broker_side')}, not what we meant",
        "filled_qty_not_above_intended": lambda: f"broker filled {g('filled')}, more than the {g('intended')} we asked for",
        "fill_near_quote": lambda: f"fill was {g('dev_bp', 0):.0f} bp away from the quote",
        "engine_matches_book": lambda: "the engine and our book disagree on what we hold",
        "broker_matches_book": lambda: "the broker and our book disagree on what we hold",
        "no_resting_orders": lambda: "orders are still resting at the broker",
    }
    try:
        return table[n]()
    except Exception:  # noqa: BLE001  (a missing detail must never break the page)
        return n.replace("_", " ")


def check_text(payload: dict) -> tuple[str, str, list[str]]:
    """(sentence, severity, failed check names) for a pre_trade / post_trade `check` record."""
    subs = payload.get("checks", [])
    s, side, stage = payload.get("symbol", "?"), payload.get("side", ""), STAGE_LABEL.get(payload.get("stage"), payload.get("stage", ""))
    failed = [x for x in subs if not x.get("ok")]
    n_ok = sum(1 for x in subs if x.get("ok"))
    if not failed:
        return f"{s} {side}: all {n_ok} safety checks passed ({stage})", "ok", []
    crit = any(x.get("severity") == "critical" for x in failed)
    why = "; ".join(check_phrase(x, payload) for x in failed)
    if payload.get("stage") == "pre_trade":
        tail = "order NOT sent and everything halted" if crit else "order skipped (nothing is wrong with the system)"
    else:
        tail = "the system halted and flattened" if crit else "noted"
    return f"{s} {side} blocked ({stage}): {why}. {tail}", ("bad" if crit else "warn"), [x["name"] for x in failed]


def reconcile_text(payload: dict) -> tuple[str, str]:
    if payload.get("status") == "OK":
        return "Books match: engine, our records and the broker agree", "ok"
    failed = [x for x in payload.get("checks", []) if not x.get("ok")]
    crit = any(x.get("severity") == "critical" for x in failed)
    return "MISMATCH between engine, our records and the broker: " + "; ".join(check_phrase(x) for x in failed), ("bad" if crit else "warn")


def order_text(p: dict) -> tuple[str, str]:
    s, side, qty, px = p.get("symbol", "?"), p.get("side", ""), p.get("qty"), p.get("fill_price")
    pxs = f" at {px:.2f}" if isinstance(px, (int, float)) else ""
    st = p.get("status")
    if st == "not_sent":
        return f"{s}: pretend {side} {qty}{pxs} (dry run, nothing sent to the broker)", "ok"
    if st == "cancelled_unfilled":
        return f"{s}: {side} order did not fill and was cancelled", "warn"
    if st == "partial_then_market":
        return f"{s}: {side} partly filled, finishing at market", "warn"
    why = {"EOD_FLATTEN": " (end-of-day close-out)", "SESSION_CLOSE": " (closing before the bell)", "OWNER_SELL_NOW": " (USER OVERRIDE: you sold it)"}.get(p.get("reason"), "")
    return f"{s}: {side} {qty}{pxs} {st}{why}", "ok"


def health_text(p: dict) -> Optional[tuple[str, str, str]]:
    """(kind, sentence, severity) for the health records worth showing, else None."""
    st = p.get("stage")
    if st == "runner_started":
        return "info", "Sandbox runner started. Waiting for you to press START." + (" (dry run: no orders)" if p.get("dry_run") else ""), "info"
    if st == "console_reset_on_launch":
        return ("info", f"Cleared an old {p.get('found')} from an earlier session; you must press START again.", "warn") if p.get("reset") else None
    if st == "operator_state":
        wl = p.get("watchlist") or []
        return "status", f"Console is now {p.get('status')}" + (f" · watching {', '.join(wl)}" if wl else ""), "info"
    if st == "warmup_done":
        return "info", f"Loaded recent history for {', '.join(p.get('symbols', []))}; no orders during warm-up", "info"
    if st == "bar_processed":
        late = p.get("deadline_missed")
        return "bar", (f"{_hm(p.get('bar_time'))} bar arrived late: decided and logged, no orders" if late else f"{_hm(p.get('bar_time'))} bar processed"), ("warn" if late else "info")
    if st == "deadline_miss_no_order":
        return "problem", f"{p.get('symbol')}: {p.get('action')} decided too late to act on, no order sent", "warn"
    if st == "order_blocked_by_breaker":
        return "problem", f"{p.get('symbol')}: {p.get('side')} blocked by a safety breaker", "warn"
    if st == "owner_block":
        return "problem", p.get("message") or f"{p.get('symbol')}: {p.get('side')} refused by your call", "warn"
    if st == "owner_sell_now":
        return "problem", p.get("message") or f"{p.get('symbol')}: your sell-now call", ("info" if p.get("result") == "sold" else "warn")
    if st == "order_not_filled":
        return "problem", f"{p.get('symbol')}: the {str(p.get('side')).lower()} did not go through, so nothing changed" + (" (it will try again next bar)" if p.get("side") == "SELL" else ""), "warn"
    if st in ("buy_failed", "sell_failed", "sell_limit_failed", "quote_failed", "quote_check_failed"):
        what = {"buy_failed": "the buy order could not be placed", "sell_failed": "the exit could not be placed (it will retry)", "sell_limit_failed": "the exit order failed, trying at market",
                "quote_failed": "could not get a price quote", "quote_check_failed": "could not check the price feed"}[st]
        return "problem", f"{p.get('symbol') or 'Runner'}: {what}", "warn"
    if st == "refused_not_flat":
        return "problem", "Refused to trade: the account was not flat at the start. Flatten, then press START again.", "bad"
    if st == "partial_fill_remainder_cancelled":
        return "problem", f"{p.get('symbol')}: partial fill, rest cancelled", "warn"
    if st == "flatten_all":
        return "problem", f"Closed everything and cancelled open orders because {why_text(p.get('why'))}", "bad"
    if st == "eod_flatten":
        return "info", "End-of-day close-out done", "info"
    if st == "halted":
        return "problem", f"HALTED: {why_text(p.get('reason'))}. Manual restart required.", "bad"
    if st == "rehearsal_planted_problem":
        return "info", f"(rehearsal) planted on purpose: {p.get('what')}", "info"
    return None


BREAKERS = {
    "integrity_violation": "the integrity guard found something wrong (an order or the books did not match what we meant)",
    "max_orders_per_min": "too many orders in one minute", "max_orders_per_symbol_per_min": "too many orders for one stock in a minute",
    "max_orders_per_day": "too many orders today", "max_gross_exposure": "too much money in stocks at once",
    "max_symbol_exposure": "too much money in one stock", "max_bought_per_day": "too much bought today",
    "daily_loss_limit": "today's loss limit was reached", "cumulative_loss_stop": "the total loss limit was reached",
    "stale_feed": "the price feed went quiet", "no_log_no_trade": "the log could not be written", "min_free_disk": "the computer is nearly out of disk space",
}


def why_text(why: str) -> str:
    w = str(why or "")
    if w.startswith(("breaker:", "halt:breaker:")):
        n = w.split("breaker:", 1)[1]
        return BREAKERS.get(n, n.replace("_", " "))
    if w.startswith("halt:operator:"):
        return "you pressed " + w.split(":")[-1].replace("_", " ").lower()
    return {"end_of_day_backstop": "end-of-day safety close-out"}.get(w, w.replace("_", " "))


def breaker_text(p: dict) -> str:
    return f"SAFETY STOP: {BREAKERS.get(p.get('name'), str(p.get('name')).replace('_', ' '))}. All orders were cancelled and everything was closed; a manual restart is needed."


def _hm(bar_time: Optional[str]) -> str:
    """'2026-11-05 15:30:00+00:00' -> '10:30' (Eastern)."""
    if not bar_time:
        return "?"
    import pandas as pd

    try:
        return pd.Timestamp(bar_time).tz_convert("America/New_York").strftime("%H:%M")
    except Exception:  # noqa: BLE001
        return str(bar_time)[:16]


# ---- help guide content: one entry per guard check; a test fails if the guard gains a check that is not explained here ----
# name: (when it runs, what it asks, what happens when it fails, SOFT = skip this one order / CRITICAL = halt everything)
CHECK_HELP = {
    "console_allows": ("before an order", "Is the console on RUNNING? (Exits are allowed while PAUSED.)", "the order is not sent", "critical"),
    "symbol_on_watchlist": ("before an order", "Is this stock on your watchlist? (Selling something we already hold is always allowed.)", "the order is not sent", "critical"),
    "qty_is_declared": ("before an order", "Is the order exactly the declared size (1 share)?", "the order is not sent and everything halts: something upstream is wrong", "critical"),
    "notional_under_cap": ("before an order", "Is the order worth less than the dollar cap per order ($800)?", "the order is not sent and everything halts", "critical"),
    "side_consistent_with_book": ("before an order", "Does the order fit what we hold? No buying what we already hold, no selling what we don't.", "the order is not sent and everything halts", "critical"),
    "one_action_per_symbol_per_bar": ("before an order", "Is this the first order for this stock in this 5-minute bar?", "the duplicate is not sent and everything halts", "critical"),
    "quote_present": ("before an order", "Is there a usable bid and ask price?", "this order is skipped; the system carries on", "soft"),
    "spread_under_cap": ("before an order", "Is the gap between bid and ask narrow enough (under 10 bp each side)? A wide gap means trading would cost too much.", "this order is skipped", "soft"),
    "price_near_decision": ("before an order", "Is the current price within 1% of the price the rule decided on?", "this order is skipped", "soft"),
    "quote_fresh": ("before an order", "Is the price quote recent (under 90 seconds old)?", "this order is skipped", "soft"),
    "broker_position_matches_book": ("before an order", "Does the broker hold exactly what our own books say for this stock?", "everything halts and closes", "critical"),
    "no_open_order_for_symbol": ("before an order", "Is there no leftover open order for this stock at the broker?", "everything halts and closes", "critical"),
    "broker_reachable": ("before an order", "Could we ask the broker at all?", "this order is skipped (we do not trade blind)", "soft"),
    "broker_checks_skipped_dry_run": ("before an order", "Dry run only: broker checks are skipped because no broker is involved.", "nothing; this is informational", "soft"),
    "broker_symbol_is_intended": ("after the broker answered", "Did the broker trade the stock we meant?", "everything halts and closes", "critical"),
    "broker_side_is_intended": ("after the broker answered", "Did the broker buy when we meant buy (and sell when we meant sell)?", "everything halts and closes", "critical"),
    "filled_qty_not_above_intended": ("after the broker answered", "Did the broker fill no more than we asked for?", "everything halts and closes", "critical"),
    "fill_near_quote": ("after the broker answered", "Was the fill price close to the quote we saw?", "noted in the log", "soft"),
    "engine_matches_book": ("end of every bar", "Do the engine and our own books agree on which stocks we hold?", "everything halts and closes", "critical"),
    "broker_matches_book": ("end of every bar", "Does the broker hold exactly what our books say?", "everything halts and closes", "critical"),
    "no_resting_orders": ("end of every bar", "Are there no orders left sitting open at the broker?", "everything halts and closes", "critical"),
}
