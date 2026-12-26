"""Run the declared family over the discovery panel and record every trial (R5.1, R5.10, R16.6 tier 1)."""
from __future__ import annotations

import json
from typing import Optional

import numpy as np
import pandas as pd

from ..costs.schedule import CostSchedule
from ..data import bars as B
from ..data.calendar import TradingCalendar
from ..data.loader import ResearchLoader
from ..data.universe import load_monthly_lists
from ..registry import Registry
from .rules import Rule, declared_family
from .vectorized import PortfolioResult, simulate_portfolio


def membership_mask(dates: pd.Series, symbol: str, lists: dict[str, list[str]], rank_dates: list[str]) -> np.ndarray:
    """True on bars whose date falls in a month where `symbol` is on the list in force (point-in-time)."""
    rd_ts = pd.DatetimeIndex(pd.to_datetime(rank_dates))
    idx = np.searchsorted(rd_ts.values, dates.values.astype("datetime64[ns]"), side="right") - 1
    out = np.zeros(len(dates), dtype=bool)
    member = np.array([symbol in lists[rd] for rd in rank_dates])
    ok = idx >= 0
    out[ok] = member[idx[ok]]
    return out


def load_panel(loader: ResearchLoader, track: str, symbols: list[str], start: str, end: str,
               split_adjusted: bool = True) -> tuple[dict[str, pd.DataFrame], dict[str, np.ndarray]]:
    lists = load_monthly_lists()
    rank_dates = sorted(k for k, v in lists.items() if v)
    panel, universe = {}, {}
    for s in symbols:
        df = loader.bars(s, track, start=start, end=end, split_adjusted=(split_adjusted and track == "daily"))
        if df.empty:
            continue
        panel[s] = df
        universe[s] = membership_mask(df["date"], s, lists, rank_dates)
    return panel, universe


def run_family(registry: Registry, run_id: str, panel: dict[str, pd.DataFrame], universe: dict[str, np.ndarray], *,
               track: str, schedule: CostSchedule, days: pd.DatetimeIndex, window: tuple[str, str],
               cost_multipliers=(0.5, 1.0, 2.0, 3.0), delays=(0, 1, 2), rules: Optional[list[Rule]] = None,
               tag: str = "confirmatory", criterion: str = "net_sharpe_daily_DSR2026", log=print,
               n_slots: int = 150) -> list[PortfolioResult]:
    """One registry trial per rule (the declared K); cost x delay variants are sensitivity rows of that trial."""
    rules = rules or declared_family()
    out = []
    for i, rule in enumerate(rules, 1):
        # signals once per symbol; cost and delay sweeps reuse them
        sigs = {s: rule.signal(df["o"].values, df["h"].values, df["l"].values, df["c"].values, df["v"].values if "v" in df.columns else None, df["t"]) for s, df in panel.items()}
        variants = {}
        primary = None
        for cm in cost_multipliers:
            for d in delays:
                res = simulate_portfolio(panel, rule, track=track, schedule=schedule, cost_multiplier=cm, delay=d,
                                         n_slots=n_slots, universe=universe, days=days, signals=sigs)
                variants[f"cost{cm:g}_delay{d}"] = res.summary()
                if cm == 1.0 and d == 0:
                    primary = res
        trial_id = f"{run_id}_{track}_{rule.rule_id}"
        k = registry.add_trial(trial_id, run_id=run_id, family=rule.family, rule_id=rule.rule_id, params=rule.params, track=track,
                               cost_multiplier=1.0, delay_bars=0, criterion=criterion, rationale=rule.rationale, tag=tag,
                               window_start=window[0], window_end=window[1], status="ok", daily_returns=primary.daily_net,
                               summary={"primary": primary.summary(), "variants": variants,
                                        "gross_daily_path": _save_gross(registry, trial_id, primary.daily_gross)})
        out.append(primary)
        s = primary.summary()
        log(f"  [{i}/{len(rules)}] K={k} {rule.rule_id}: net/day {s['mean_net_daily'] * 1e4:.2f} bp, sharpe_d {s['sharpe_daily']:.3f}, "
            f"trades {s['n_trades']}, share {s['trade_share']:.2f}")
    return out


def _save_gross(registry: Registry, trial_id: str, gross: pd.Series) -> str:
    p = registry.root / "returns" / f"{trial_id}_gross.parquet"
    pd.DataFrame({"date": pd.to_datetime(gross.index), "gross_return": gross.values.astype("float64")}).to_parquet(p, compression="zstd", index=False)
    return str(p)
