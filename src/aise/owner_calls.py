"""The owner's own scoreboard (MASTER_PLAN §3 item 6, §10d): what each call cost or saved against what the machine would have done.

Scored in basis points of the price at the call, so a $20 stock and a $700 stock weigh the same:
    SELL_NOW   you sold at the price at the call; the machine would have ended at `counterfactual_px`.   saved = price_at_call - counterfactual_px
    HOLD       the rule wanted out at `counterfactual_px` (the first refused exit); the hold ended at `final_px`.   gain = final_px - counterfactual_px
    NEVER_BUY  the machine would have bought at `counterfactual_px` and it ended at `final_px`.   avoided = counterfactual_px - final_px (a loss avoided is positive)
Fewer than `min_calls` calls prove nothing, so no average is shown (the Scout's scoreboard does the same).
"""
from __future__ import annotations

MIN_CALLS = 20

_DIFF = {
    "SELL_NOW": lambda c: c["price_at_call"] - c["counterfactual_px"],
    "HOLD": lambda c: c["final_px"] - c["counterfactual_px"],
    "NEVER_BUY": lambda c: c["counterfactual_px"] - c["final_px"],
}


def score_calls(calls: list[dict], min_calls: int = MIN_CALLS) -> dict:
    rows = []
    for c in calls:
        p = float(c["price_at_call"])
        rows.append({"symbol": c["symbol"], "call": c["call"], "bp": round(_DIFF[c["call"]](c) / p * 1e4, 1)})
    enough = len(rows) >= min_calls
    return {"calls": rows, "n": len(rows), "enough": enough, "min_calls": min_calls,
            "mean_bp": round(sum(r["bp"] for r in rows) / len(rows), 1) if enough else None}
