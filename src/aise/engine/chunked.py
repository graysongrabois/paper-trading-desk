"""Memory-safe, parallel family runner (used for the 5-minute track, where 321 stocks do not fit in 8 GB).

Loops symbol-outer instead of rule-outer: each worker loads ONE stock, runs every rule and every
cost x delay variant on it, and adds the result into running sums (daily gross/net returns and trade
statistics). Portfolio return = sum over stocks / n_slots, exactly as `simulate_portfolio` computes it;
`tests/test_m6_chunked.py` proves the two agree. Baselines (always-long, last-sign) ride along.
"""
from __future__ import annotations

import pickle
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import dataclass, field
from typing import Optional

import numpy as np
import pandas as pd

from ..costs.schedule import CostSchedule
from ..data.calendar import TradingCalendar
from ..data.loader import ResearchLoader
from ..data.universe import load_monthly_lists
from ..paths import REGISTRY
from ..registry import Registry
from .rules import declared_family
from .sweep import _save_gross, membership_mask
from .vectorized import _max_drawdown, simulate_symbol

VARIANTS = [(cm, d) for cm in (0.5, 1.0, 2.0, 3.0) for d in (0, 1, 2)]
PRIMARY = "cost1_delay0"
BASELINE_NAMES = ("always_long", "last_sign")


def vkey(cm: float, d: int) -> str:
    return f"cost{cm:g}_delay{d}"


def _empty(n_days: int) -> dict:
    return {"gross": np.zeros(n_days), "net": np.zeros(n_days), "n_trades": 0, "sum_gross_bp": 0.0, "sum_net_bp": 0.0,
            "sum_cost_bp": 0.0, "bars_long": 0, "bars_total": 0}


def _accumulate(acc: dict, key: tuple, res, days: pd.DatetimeIndex) -> None:
    a = acc.setdefault(key, _empty(len(days)))
    ix = days.get_indexer(res.daily_net.index)
    ok = ix >= 0
    a["gross"][ix[ok]] += res.daily_gross.values[ok]
    a["net"][ix[ok]] += res.daily_net.values[ok]
    tr = res.trades
    a["n_trades"] += int(len(tr))
    if len(tr):
        a["sum_gross_bp"] += float(tr["gross_bp"].sum())
        a["sum_net_bp"] += float(tr["net_bp"].sum())
        a["sum_cost_bp"] += float(tr["cost_bp"].sum())
    a["bars_long"] += int(res.bars_long)
    a["bars_total"] += int(res.bars_total)


def _family_rules(family: str, models_dir=None, schedule=None):
    if family == "ml":
        from ..ml.rules_ml import ml_family

        return ml_family(models_dir, schedule)
    if family == "ens":
        from ..ml.rules_ens import ens_family

        return ens_family(models_dir, schedule)
    return declared_family()


def run_chunk(args: tuple) -> dict:
    """Worker: all rules x variants + baselines for a list of symbols. Returns the accumulators."""
    symbols, track, universe_kind, start, end, schedule_path, day_strs, rule_ids = args[:8]
    family, models_dir = (args[8], args[9]) if len(args) > 8 else ("declared", None)
    cal = TradingCalendar()
    sched = CostSchedule.load(schedule_path)
    days = pd.DatetimeIndex(day_strs)
    rules = _family_rules(family, models_dir, sched)
    rules = [r for r in rules if rule_ids is None or r.rule_id in rule_ids]
    lists = load_monthly_lists() if universe_kind == "A" else None
    rank_dates = sorted(k for k, v in lists.items() if v) if lists else None
    acc: dict = {}
    n_with_bars = 0
    for s in symbols:
        df = ResearchLoader(cal).bars(s, track, start=start, end=end, split_adjusted=(track == "daily"))
        if df.empty:
            continue
        n_with_bars += 1
        keep = ["t", "o", "h", "l", "c", "date"] + (["v"] if "v" in df.columns else []) + (["session_close"] if "session_close" in df.columns else [])
        df = df[keep].reset_index(drop=True)
        mask = membership_mask(df["date"], s, lists, rank_dates) if universe_kind == "A" else np.ones(len(df), dtype=bool)
        o, h, l, c = (df[k].values for k in ("o", "h", "l", "c"))
        v = df["v"].values if "v" in df.columns else None
        for rule in rules:
            sig = rule.signal(o, h, l, c, v, df["t"])
            for cm, d in VARIANTS:
                res = simulate_symbol(s, df, rule, track=track, schedule=sched, cost_multiplier=cm, delay=d, in_universe=mask, signal=sig)
                _accumulate(acc, (rule.rule_id, vkey(cm, d)), res, days)
        ones = np.ones(len(df), np.int8)
        last = np.zeros(len(df), np.int8)
        last[1:] = c[1:] > c[:-1]
        for name, sg in (("always_long", ones), ("last_sign", last)):
            res = simulate_symbol(s, df, rules[0], track=track, schedule=sched, cost_multiplier=1.0, delay=0, in_universe=mask, signal=sg)
            _accumulate(acc, (name, PRIMARY), res, days)
        del df
    acc["_n_symbols"] = n_with_bars
    return acc


def merge(parts: list[dict], n_days: int) -> dict:
    out: dict = {"_n_symbols": 0}
    for p in parts:
        out["_n_symbols"] += p.get("_n_symbols", 0)
        for k, a in p.items():
            if k == "_n_symbols":
                continue
            m = out.setdefault(k, _empty(n_days))
            m["gross"] += a["gross"]
            m["net"] += a["net"]
            for f in ("n_trades", "sum_gross_bp", "sum_net_bp", "sum_cost_bp", "bars_long", "bars_total"):
                m[f] += a[f]
    return out


@dataclass
class AccResult:
    """Same fields and `summary()` as PortfolioResult, built from running sums."""
    rule_id: str
    n_slots: int
    daily_gross: pd.Series
    daily_net: pd.Series
    a: dict = field(repr=False)

    @classmethod
    def build(cls, rule_id: str, a: dict, days: pd.DatetimeIndex, n_slots: int) -> "AccResult":
        return cls(rule_id, n_slots, pd.Series(a["gross"] / n_slots, index=days), pd.Series(a["net"] / n_slots, index=days), a)

    @property
    def trade_share(self) -> float:
        return self.a["bars_long"] / self.a["bars_total"] if self.a["bars_total"] else float("nan")

    def summary(self) -> dict:
        r, g, a = self.daily_net, self.daily_gross, self.a
        n = a["n_trades"]
        return {
            "n_days": int(len(r)), "mean_net_daily": float(r.mean()), "mean_gross_daily": float(g.mean()),
            "std_net_daily": float(r.std(ddof=1)) if len(r) > 1 else float("nan"),
            "sharpe_daily": float(r.mean() / r.std(ddof=1)) if len(r) > 1 and r.std(ddof=1) > 0 else float("nan"),
            "total_net": float(np.prod(1 + r.values) - 1), "total_gross": float(np.prod(1 + g.values) - 1),
            "n_trades": int(n), "trade_share": float(self.trade_share),
            "mean_net_bp_per_trade": a["sum_net_bp"] / n if n else float("nan"),
            "mean_gross_bp_per_trade": a["sum_gross_bp"] / n if n else float("nan"),
            "mean_cost_bp_per_trade": a["sum_cost_bp"] / n if n else float("nan"),
            "max_drawdown": float(_max_drawdown(r)), "units": "simple returns per day; bp = 1e-4 of notional",
        }


def _acc_path(run_id: str):
    d = REGISTRY / "chunked"
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{run_id}.pkl"


def run_chunked(registry: Registry, run_id: str, symbols: list[str], universe_kind: str, n_slots: Optional[int], track: str,
                schedule_path, days: pd.DatetimeIndex, window: tuple[str, str], tag: str, log=print, from_run: bool = False,
                workers: int = 4, n_chunks: int = 16, criterion: str = "net_sharpe_daily_DSR2026", k_max: int = 300,
                family: str = "declared", models_dir=None):
    """Returns (results in declared-rule order, baselines dict, n_slots, trials_df). With from_run, reload the saved sums
    (post-processing after a crash is not a new trial, R5.1)."""
    rules = _family_rules(family, models_dir, CostSchedule.load(schedule_path) if family in ("ml", "ens") else None)
    day_strs = [str(d.date()) for d in days]
    if from_run:
        acc = pickle.loads(_acc_path(run_id).read_bytes())
    else:
        chunks = [symbols[i::n_chunks] for i in range(n_chunks) if symbols[i::n_chunks]]
        parts = []
        with ProcessPoolExecutor(max_workers=workers) as ex:
            futs = {ex.submit(run_chunk, (ch, track, universe_kind, window[0], window[1], str(schedule_path), day_strs, None, family, None if models_dir is None else str(models_dir))): i for i, ch in enumerate(chunks)}
            for n, f in enumerate(as_completed(futs), 1):
                parts.append(f.result())
                log(f"  chunk {n}/{len(chunks)} done ({sum(p['_n_symbols'] for p in parts)} symbols with bars)")
        acc = merge(parts, len(days))
        _acc_path(run_id).write_bytes(pickle.dumps(acc))
    slots = n_slots or acc["_n_symbols"]
    results = [AccResult.build(r.rule_id, acc[(r.rule_id, PRIMARY)], days, slots) for r in rules]
    baselines = {name: AccResult.build(name, acc[(name, PRIMARY)], days, slots) for name in BASELINE_NAMES}
    if not from_run:
        for rule, primary in zip(rules, results):
            variants = {vkey(cm, d): AccResult.build(rule.rule_id, acc[(rule.rule_id, vkey(cm, d))], days, slots).summary() for cm, d in VARIANTS}
            trial_id = f"{run_id}_{track}_{rule.rule_id}"
            k = registry.add_trial(trial_id, run_id=run_id, family=rule.family, rule_id=rule.rule_id, params=rule.params, track=track,
                                   cost_multiplier=1.0, delay_bars=0, criterion=criterion, rationale=rule.rationale, tag=tag,
                                   window_start=window[0], window_end=window[1], status="ok", daily_returns=primary.daily_net,
                                   summary={"primary": primary.summary(), "variants": variants,
                                            "gross_daily_path": _save_gross(registry, trial_id, primary.daily_gross)}, k_max=k_max)
            s = primary.summary()
            log(f"  K={k} {rule.rule_id}: net/day {s['mean_net_daily'] * 1e4:.2f} bp, sharpe_d {s['sharpe_daily']:.3f}, trades {s['n_trades']}, share {s['trade_share']:.2f}")
    t = registry.trials(track)
    return results, baselines, slots, t[t.run_id == run_id]
