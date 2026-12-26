"""Carry against selling at the close, paired by day (scope §3: measured before anyone trusts it). Description only.

A row is one carried stock on one day: `carry_bp` = what carrying earned (sold the next session, or stopped), `flat_bp` = what selling at the
close would have earned from the same moment (0 by construction when measured from the close price). The verdict waits for `min_days` days."""
from __future__ import annotations

import statistics


def paired_overnight(rows: list[dict], min_days: int = 20) -> dict:
    days = sorted({r["day"] for r in rows})
    diffs = [float(r["carry_bp"]) - float(r["flat_bp"]) for r in rows]
    enough = len(days) >= min_days
    out = {"n_days": len(days), "n_rows": len(rows), "min_days": min_days, "enough": enough, "mean_diff_bp": None, "sd_diff_bp": None,
           "label": "description, not evidence: carry against selling at the close"}
    if enough and diffs:
        out["mean_diff_bp"] = statistics.fmean(diffs)
        out["sd_diff_bp"] = statistics.stdev(diffs) if len(diffs) > 1 else None
    return out
