"""The Scout's scoreboard: picked against unpicked, under the same rule, paired by day (MASTER_PLAN §7).

Each `rehearse_many.py --scout` day runs the rule twice: once on the Scout's picks (with the desk) and once on a control sample of
the eligible names it did not pick (engine only). Both are ordinary rehearsal runs; `scout/pairs.jsonl` says which two belong
together. For each run we read the finished trades from its log and turn them into **net basis points per name-day**: the sum of
the trades' net bp divided by the number of names in that set (a name with no trade counts 0, because the rule had the chance and
did nothing). The pair's difference is picked minus control on the same day, so the market's own move cancels out.

"Not enough data" until `MIN_PAIRED_DAYS` paired days exist. Until then only counts are shown; afterwards the mean difference, the
number of days the picks did better, and a plain caveat. This is a mechanism check and a description. The registered test is
EXPERIMENT_09 (FABLE_REVIEW_2026-11-07 §4), not this page.
"""
from __future__ import annotations

import ctypes
import gc
from pathlib import Path
from typing import Callable, Optional

import json

import numpy as np

from ..paths import LOGS
from .scout import read_pairs

MIN_PAIRED_DAYS = 20


_RUN_CACHE: dict[tuple, tuple] = {}      # (kind, run_id) -> (file stamp, result). A finished run's log never changes, so the scoreboard
                                         # re-reads only new runs (120 runs took 60 s per Scout-tab load on the 1-CPU server, 2026-11-08).


def _stamp(path: Path):
    try:
        st = path.stat()
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def _cached(kind: str, run_id: str, path: Path, compute: Callable[[], Optional[dict]]) -> Optional[dict]:
    key, stamp = (kind, run_id), _stamp(path)
    hit = _RUN_CACHE.get(key)
    if hit is not None and hit[0] == stamp and stamp is not None:
        return hit[1]
    out = compute()
    if stamp is not None and out is not None:
        _RUN_CACHE[key] = (stamp, out)
    _give_back_memory()
    return out


def _give_back_memory() -> None:
    """Each run is rebuilt as a full cockpit view (hundreds of MB of short-lived objects). glibc keeps that memory, so ~100 runs grew the
    server's viewer to ~1.2 GB and the 2 GB machine ran out of memory (2026-11-08). Collect and hand it back after every run."""
    gc.collect()
    try:
        ctypes.CDLL("libc.so.6").malloc_trim(0)
    except (OSError, AttributeError):        # not glibc (macOS): nothing to trim
        pass


def run_result(run_id: str, root: Path = LOGS) -> Optional[dict]:
    """Finished trades of one rehearsal run as bp: {'trades', 'net_bp_sum', 'cost_bp_sum', 'symbols'}; None if the log is unreadable."""
    return _cached("run", run_id, Path(root) / run_id / "events.jsonl", lambda: _run_result(run_id, root))


def _run_result(run_id: str, root: Path = LOGS) -> Optional[dict]:
    try:
        from ..viewer import cockpit, smallville

        path = str(Path(root) / run_id / "events.jsonl")
        keys = [(cockpit._cache, ("recs", path)), (cockpit._cache, ("build", path)), (smallville._cache, path)]
        warm = [k in c for c, k in keys]            # a run the cockpit already holds stays held; the ones this scoreboard pass loads are dropped again
        d = cockpit.build(run_id, root)
        for (c, k), was in zip(keys, warm):
            if not was:
                c.pop(k, None)      # the three viewer caches keep every run's full records and view (MBs each): ~100 runs made the server's viewer 1.2 GB
    except Exception:  # noqa: BLE001  (a half-written or missing log)
        return None
    if d.get("error"):
        return None
    net = cost = 0.0
    n = 0
    for t in d.get("trades") or []:
        px, qty = t.get("entry_px"), t.get("qty") or 1.0
        if not px:
            continue
        notional = float(px) * float(qty)
        net += float(t.get("net_usd") or 0.0) / notional * 1e4
        cost += float(t.get("cost_usd") or 0.0) / notional * 1e4
        n += 1
    return {"trades": n, "net_bp_sum": round(net, 3), "cost_bp_sum": round(cost, 3), "symbols": list(d.get("order") or [])}


HOLD_COST_BP = 6.0      # a flat 3 bp half-spread each side (the rehearsal engine's own flat schedule) for the "held all day" comparison


def hold_result(run_id: str, root: Path = LOGS) -> Optional[dict]:
    """The "just hold it" book for one run: buy every name at the close of the engine's FIRST live bar, sell at the close of its last bar,
    flat cost both sides. From the logged decisions' closes (run_history/<run>/results.json), so the same bars the engine saw. None if absent."""
    p = Path(root).parent / "run_history" / run_id / "results.json"
    return _cached("hold", run_id, p, lambda: _hold_result(p))


def _hold_result(p: Path) -> Optional[dict]:
    try:
        d = json.loads(p.read_text())
    except (OSError, ValueError):
        return None
    first: dict[str, float] = {}
    last: dict[str, float] = {}
    for r in d.get("decisions") or []:
        c = (r.get("features") or {}).get("close")
        if c is None:
            continue
        first.setdefault(r["symbol"], float(c))
        last[r["symbol"]] = float(c)
    if not first:
        return None
    bp = {s: (last[s] / first[s] - 1.0) * 1e4 - HOLD_COST_BP for s in first}
    return {"names": len(bp), "hold_bp_sum": round(sum(bp.values()), 3), "per_name": {s: round(v, 1) for s, v in bp.items()}}


def build_scout_scoreboard(pairs: Optional[list[dict]] = None, result_fn: Callable[[str], Optional[dict]] = run_result,
                           hold_fn: Callable[[str], Optional[dict]] = hold_result) -> dict:
    pairs = read_pairs() if pairs is None else pairs
    days = []
    for p in sorted(pairs, key=lambda x: (x["day"], x.get("written_utc", ""))):
        if not p.get("control_run"):
            continue
        a, b = result_fn(p["picked_run"]), result_fn(p["control_run"])
        if a is None or b is None or not p.get("picked") or not p.get("control"):
            continue
        pa = a["net_bp_sum"] / len(p["picked"])
        pb = b["net_bp_sum"] / len(p["control"])
        ha, hb = hold_fn(p["picked_run"]), hold_fn(p["control_run"])
        hold = {"picked_hold_bp_per_name": round(ha["hold_bp_sum"] / len(p["picked"]), 2) if ha else None,
                "control_hold_bp_per_name": round(hb["hold_bp_sum"] / len(p["control"]), 2) if hb else None}
        hold["diff_hold_bp_per_name"] = (round(hold["picked_hold_bp_per_name"] - hold["control_hold_bp_per_name"], 2)
                                         if ha and hb else None)
        # the third set: names the Scout excluded as bearish (tests the ban itself; absent on runs made without --bearish-set)
        hold["bearish_bp_per_name"] = hold["bearish_hold_bp_per_name"] = None
        if p.get("bearish_run") and p.get("bearish"):
            c, hc = result_fn(p["bearish_run"]), hold_fn(p["bearish_run"])
            if c is not None:
                hold["bearish_bp_per_name"] = round(c["net_bp_sum"] / len(p["bearish"]), 2)
            if hc is not None:
                hold["bearish_hold_bp_per_name"] = round(hc["hold_bp_sum"] / len(p["bearish"]), 2)
        hold["engine_start_et"] = p.get("engine_start_et")
        days.append({"day": p["day"], "rule": p.get("rule"), "batch": p.get("batch"), "picked": p["picked"], "control": p["control"],
                     "picked_trades": a["trades"], "control_trades": b["trades"], "picked_cost_bp": a["cost_bp_sum"], "control_cost_bp": b["cost_bp_sum"],
                     "picked_bp_per_name": round(pa, 2), "control_bp_per_name": round(pb, 2), "diff_bp_per_name": round(pa - pb, 2), **hold})
    seen = {}
    for d in days:                     # one pair per day (the latest written wins, so a re-run replaces, never double counts)
        seen[d["day"]] = d
    days = [seen[k] for k in sorted(seen)]
    diffs = [d["diff_bp_per_name"] for d in days]
    hdiffs = [d["diff_hold_bp_per_name"] for d in days if d.get("diff_hold_bp_per_name") is not None]
    bear = [d for d in days if d.get("bearish_bp_per_name") is not None]
    enough = len(days) >= MIN_PAIRED_DAYS
    return {"paired_days": len(days), "min_paired_days": MIN_PAIRED_DAYS, "enough": enough, "days": days,
            "pairs_seen": len(pairs), "pairs_without_control": sum(1 for p in pairs if not p.get("control_run")),
            "mean_diff_bp_per_name": round(float(np.mean(diffs)), 2) if enough and diffs else None,
            "days_picked_better": sum(1 for x in diffs if x > 0) if enough else None,
            "mean_diff_hold_bp_per_name": round(float(np.mean(hdiffs)), 2) if enough and hdiffs else None,
            "days_picked_better_hold": sum(1 for x in hdiffs if x > 0) if enough else None,
            "bearish_days": len(bear), "mean_bearish_bp_per_name": round(float(np.mean([d["bearish_bp_per_name"] for d in bear])), 2) if enough and bear else None,
            "mean_bearish_hold_bp_per_name": round(float(np.mean([d["bearish_hold_bp_per_name"] for d in bear if d.get("bearish_hold_bp_per_name") is not None] or [np.nan])), 2) if enough and bear else None,
            "mean_control_hold_bp_per_name": round(float(np.mean([d["control_hold_bp_per_name"] for d in days if d.get("control_hold_bp_per_name") is not None] or [np.nan])), 2) if enough else None,
            "mean_picked_hold_bp_per_name": round(float(np.mean([d["picked_hold_bp_per_name"] for d in days if d.get("picked_hold_bp_per_name") is not None] or [np.nan])), 2) if enough else None,
            "picked_trades": sum(d["picked_trades"] for d in days), "control_trades": sum(d["control_trades"] for d in days)}


def scout_scoreboard_markdown(sb: dict, *, generated: str) -> str:
    L = [f"# Scout scoreboard (generated {generated})", "",
         "**Shadow mode.** The Scout proposes names; nothing trades until the owner presses Start. Paper only.", "",
         "What is compared: on each rehearsal day the same rule ran on the Scout's picks and on a control sample of the eligible names it did "
         "not pick (same size, drawn at random, seed = the day). The number per set is **net basis points per name-day**: the finished trades' "
         "net bp (after the measured cost, both sides) summed and divided by the number of names in the set; a name with no trade counts 0. "
         "The difference is picked minus control on the same day.", "",
         f"- Paired days so far: **{sb['paired_days']}** (needs {sb['min_paired_days']} before any difference is shown)",
         f"- Trades: {sb['picked_trades']} on picked names, {sb['control_trades']} on control names",
         f"- Scout runs recorded without a control run: {sb['pairs_without_control']}", ""]
    if sb["enough"]:
        L += [f"**Mean difference: {sb['mean_diff_bp_per_name']:+.2f} bp per name-day; the picks did better on {sb['days_picked_better']} of {sb['paired_days']} days.** "
              "Descriptive only: this is one setting of one picker with no multiple-testing correction. The registered test is EXPERIMENT_09.", ""]
        if sb.get("mean_diff_hold_bp_per_name") is not None:
            L += [f"**Held all day instead** (buy at the engine's first bar, sell at the close, {HOLD_COST_BP:.0f} bp cost): picks minus control "
                  f"{sb['mean_diff_hold_bp_per_name']:+.2f} bp per name-day; picks better on {sb['days_picked_better_hold']} of {sb['paired_days']} days. "
                  "This is the picker judged on its own, without the 5-minute rule's exits.", ""]
        if sb.get("bearish_days"):
            L += [f"**The bearish ban, tested** on {sb['bearish_days']} days with a third set (a random sample of the names the Scout excluded as bearish): "
                  f"5-minute rule {sb['mean_bearish_bp_per_name']:+.2f} bp per name-day on bearish names (picks and control are above); "
                  f"held all day, bearish names {sb['mean_bearish_hold_bp_per_name']:+.2f} vs picks {sb['mean_picked_hold_bp_per_name']:+.2f} "
                  f"and control {sb['mean_control_hold_bp_per_name']:+.2f}. Same caveat: one sample of days, descriptive.", ""]
    else:
        L += [f"**Not enough data** ({sb['paired_days']} of {sb['min_paired_days']} paired days). No difference is shown until then.", ""]
    L += ["| Day | Rule | Picked names | Picked trades | Picked bp/name | Control trades | Control bp/name | Difference | Held all day: picks − control | Bearish set, held all day |",
          "|---|---|---|---|---|---|---|---|---|---|"]
    for d in sb["days"]:
        hd, bh = d.get("diff_hold_bp_per_name"), d.get("bearish_hold_bp_per_name")
        hold_s = ("n/a" if hd is None else f"{hd:+.1f}") if sb["enough"] else "not enough data"
        bear_s = ("n/a" if bh is None else f"{bh:+.1f}") if sb["enough"] else ("not enough data" if bh is not None else "n/a")
        L.append(f"| {d['day']} | {d['rule'] or '?'} | {', '.join(d['picked'])} | {d['picked_trades']} | "
                 + (f"{d['picked_bp_per_name']:+.1f} | {d['control_trades']} | {d['control_bp_per_name']:+.1f} | {d['diff_bp_per_name']:+.1f} | {hold_s} | {bear_s} |" if sb["enough"]
                    else f"not enough data | {d['control_trades']} | not enough data | not enough data | {hold_s} | {bear_s} |"))
    if not sb["days"]:
        L.append("| (no paired days yet) | | | | | | | | | |")
    L += ["", "How to read it: a positive difference means the rule made more on the names the Scout picked than on the names it skipped, that day, "
          "after costs. Many days of small positive differences would be interesting; a few days mean nothing either way.", ""]
    return "\n".join(L)
