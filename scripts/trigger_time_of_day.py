"""Count-only look at WHEN the ML rules trigger (FABLE_REVIEW_2026-11-07 §2.1; MASTER_PLAN §10 step 1).

For each rule, over the discovery sample only (bars from 2018-03-01 for feature warm-up, counted from 2018-04-01 to 2024-10-31,
Universe A membership), count the fresh triggers (signal 0 -> 1) per 5-minute bar of the day (78 bins) and the number of bars in
each bin. It reads NO returns and NO prices after the trigger: the only inputs are the bars the rule itself sees, and the only output
is a count table. It is therefore not a registry row, but the look is written up in notes/16_ml_trigger_time_of_day.md.

Pre-stated bar (review §2.2): if the first 6 bars (09:30-10:00 ET) hold more than 3x their uniform share of triggers (uniform =
6/78 = 7.7%, so more than 23.1%), one trial "no entry in the first N bars" is declared, N = the smallest number of opening bars that
contains the spike. Otherwise no trial.

Usage: .venv/bin/python scripts/trigger_time_of_day.py [--sample 40] [--seed 7] [--rules ml_gbt_q10,ens_h12_q05]
Writes notes/16_ml_trigger_time_of_day.md and declarations/results/trigger_time_of_day.json.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from aise.data.bars import DISCOVERY_END  # noqa: E402
from aise.data.calendar import TradingCalendar  # noqa: E402
from aise.data.loader import ResearchLoader  # noqa: E402
from aise.data.universe import load_monthly_lists  # noqa: E402
from aise.engine.rules import by_id  # noqa: E402
from aise.engine.sweep import membership_mask  # noqa: E402

ET = "America/New_York"
LOAD_FROM, COUNT_FROM = "2018-03-01", "2018-04-01"      # as EXPERIMENT_02: features warm up for a month before anything is counted
BINS = 78


def bin_of(ts: pd.DatetimeIndex) -> np.ndarray:
    et = ts.tz_convert(ET)
    return ((et.hour * 60 + et.minute) - (9 * 60 + 30)) // 5


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--sample", type=int, default=40, help="number of names drawn from the 5-minute store (0 = all)")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--rules", default="ml_gbt_q10,ens_h12_q05")
    args = ap.parse_args(argv)
    rules = [by_id(r) for r in args.rules.split(",")]
    cal = TradingCalendar()
    ld = ResearchLoader(cal)
    syms = sorted(ld.symbols("5min"))
    if args.sample and args.sample < len(syms):
        syms = sorted(np.random.default_rng(args.seed).choice(syms, size=args.sample, replace=False).tolist())
    lists = load_monthly_lists()
    rank_dates = sorted(k for k, v in lists.items() if v)
    bars_per_bin = np.zeros(BINS, dtype=np.int64)
    trig = {r.rule_id: np.zeros(BINS, dtype=np.int64) for r in rules}
    used, t0 = [], time.time()
    for k, s in enumerate(syms):
        df = ld.bars(s, "5min", start=LOAD_FROM, end=DISCOVERY_END)
        if df.empty or "v" not in df.columns:
            continue
        df = df.reset_index(drop=True)
        ts = pd.DatetimeIndex(df["t"])
        mask = membership_mask(df["date"], s, lists, rank_dates) & (pd.to_datetime(df["date"]).values >= np.datetime64(COUNT_FROM))
        b = bin_of(ts)
        ok = mask & (b >= 0) & (b < BINS)
        bars_per_bin += np.bincount(b[ok], minlength=BINS)
        o, h, l, c, v = (df[x].to_numpy(float) for x in ("o", "h", "l", "c", "v"))
        for r in rules:
            sig = r.signal(o, h, l, c, v, ts).astype(np.int8)
            fresh = np.zeros(len(sig), dtype=bool)
            fresh[0] = sig[0] == 1
            fresh[1:] = (sig[1:] == 1) & (sig[:-1] == 0)
            trig[r.rule_id] += np.bincount(b[ok & fresh], minlength=BINS)
        used.append(s)
        print(f"[{k + 1}/{len(syms)}] {s}: {int(ok.sum())} bars counted; {time.time() - t0:.0f}s", flush=True)
    labels = [(pd.Timestamp("2000-01-01 09:30") + pd.Timedelta(minutes=5 * i)).strftime("%H:%M") for i in range(BINS)]
    out = {"what": "count-only look: fresh ML triggers (signal 0 -> 1) per 5-minute bar of the day; no returns read",
           "window": [COUNT_FROM, DISCOVERY_END], "universe": "A (point-in-time top-150 membership), sampled names", "names": used, "n_names": len(used),
           "sample_seed": args.seed, "bins": labels, "bars_per_bin": bars_per_bin.tolist(), "uniform_share_pct": round(100 / BINS, 2),
           "pre_stated_bar": "first 6 bars > 3x uniform share (> 23.1% of triggers) -> one declared trial 'no entry in the first N bars'", "rules": {}}
    lines = [f"# 16 — When do the ML rules trigger? (count-only look, {time.strftime('%Y-%m-%d')})", "",
             "Approved in `FABLE_REVIEW_2026-11-07.md` §2.1; produced by `scripts/trigger_time_of_day.py`. **No returns and no prices after a trigger were read.**",
             "This is a counted exploration, not a registry trial (no outcome was looked at). Labels: [S] computed here from stored bars; [I] inference.", "",
             "- Data: Universe A membership (point-in-time top-150), "
             + (f"**{len(syms)} names sampled at random** (seed {args.seed}) from the {len(ld.symbols('5min'))} names in the 5-minute store ({len(used)} had bars in the window), "
                if args.sample and args.sample < len(ld.symbols("5min")) else f"**all {len(ld.symbols('5min'))} names in the 5-minute store ({len(used)} had bars in the window)**, ")
             + f"bars {COUNT_FROM} to {DISCOVERY_END} (discovery sample only; features warm up from {LOAD_FROM}). Sealed sample untouched.",
             f"- A 'trigger' is a bar where the rule's signal turns 0 → 1 (the entry bar). Bars in a bin: {int(bars_per_bin.sum()):,} in total. Uniform share per bin = 1/78 = 1.3%.",
             "- Pre-stated bar (review §2.2): the first 6 bars (09:30–10:00 ET) hold more than 3× their uniform share (6/78 = 7.7%, so > 23.1% of all triggers) → one declared trial 'no entry in the first N bars'. Otherwise no trial.", ""]
    for r in rules:
        tr = trig[r.rule_id]
        total = int(tr.sum())
        share = 100 * tr / total if total else np.zeros(BINS)
        per_k = 1000 * tr / np.maximum(bars_per_bin, 1)
        first6 = float(share[:6].sum())
        # smallest N (1..12) whose cumulative share first exceeds 3x its own uniform share, i.e. where the opening spike ends
        cum = np.cumsum(share)
        spike_n = next((n for n in range(6, 0, -1) if cum[n - 1] > 3 * 100 * n / BINS), None)
        verdict = "TRIGGERS a declared trial" if first6 > 3 * 100 * 6 / BINS else "does NOT trigger a trial"
        out["rules"][r.rule_id] = {"triggers_total": total, "triggers_per_bin": tr.tolist(), "share_pct_per_bin": [round(x, 2) for x in share],
                                   "triggers_per_1000_bars": [round(x, 3) for x in per_k], "first_6_bars_share_pct": round(first6, 2),
                                   "first_6_bars_uniform_share_pct": round(100 * 6 / BINS, 2), "three_x_bar_pct": round(3 * 100 * 6 / BINS, 2),
                                   "verdict": verdict, "smallest_opening_window_with_spike_bars": spike_n}
        lines += [f"## {r.rule_id}", "", f"[S] {total:,} fresh triggers in {int(bars_per_bin.sum()):,} bars. First 6 bars (09:30–10:00 ET): **{first6:.1f}%** of all triggers "
                  f"(uniform 7.7%, 3× bar 23.1%) → **{verdict}**." + (f" Smallest opening window that holds the spike: {spike_n} bars." if spike_n else ""), "",
                  "| bar (ET) | bars | triggers | per 1,000 bars | share of triggers |", "|---|---|---|---|---|"]
        for i in range(BINS):
            flag = " **" if i < 6 else " "
            lines.append(f"|{flag}{labels[i]}{'**' if i < 6 else ''} | {int(bars_per_bin[i]):,} | {int(tr[i]):,} | {per_k[i]:.2f} | {share[i]:.1f}% |")
        lines.append("")
    lines += ["## What this does and does not say", "",
              "- [I] A high opening share means the model's inputs (gap, first-hour range, volume ratio) light up at the open; whether those trades lose after costs is **unknown here by design** (no returns read).",
              "- [I] If a trial is declared, N is fixed from this table before any return is read (review §2.2); K goes up by one. One trial, not a ladder.",
              "- Sample, not the whole universe: a count on more names could move the shares a little; the opening pattern is the question, not the exact percentage.",
              "", f"Raw numbers: `declarations/results/trigger_time_of_day.json`. Run time {time.time() - t0:.0f} s on {len(used)} names."]
    (ROOT / "notes" / "16_ml_trigger_time_of_day.md").write_text("\n".join(lines) + "\n")
    (ROOT / "declarations" / "results").mkdir(parents=True, exist_ok=True)
    (ROOT / "declarations" / "results" / "trigger_time_of_day.json").write_text(json.dumps(out, indent=1))
    for rid, info in out["rules"].items():
        print(f"{rid}: {info['triggers_total']} triggers; first 6 bars {info['first_6_bars_share_pct']}% -> {info['verdict']}")


if __name__ == "__main__":
    main()
