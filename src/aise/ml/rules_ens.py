"""EXPERIMENT_03 rules: ens_h{12,24}_{q05,q02} (declarations/EXPERIMENT_03_ENS.md).

One combined brain. A stock is bought only when
  1. the boosted-tree model AND the random forest each put this bar in their own top q% (agreement), and
  2. the measured round-trip trading cost at this bar is at most MAX_COST_BP (trade only where the toll is low).
The position is then held `hold` bars (12 = one hour, 24 = two hours) inside one session day.

h12 uses the EXPERIMENT_02 models unchanged (one-hour label). h24 uses models trained the same way on a two-hour label.
Nothing here trains or tunes: probabilities and thresholds come from the frozen model files.
"""
from __future__ import annotations

from pathlib import Path
from typing import Optional

import numpy as np

from ..engine.rules import Rule
from ..paths import ROOT
from . import train as T
from .rules_ml import MAX_HISTORY, ModelBank, _entries_to_position

MAX_COST_BP = 3.0                     # fixed from the measured cost table before any EXPERIMENT_03 result existed
HOLDS = (12, 24)
QKEYS = ("q05", "q02")
DEFAULT_DIRS = {12: ROOT / "models" / "exp02", 24: ROOT / "models" / "exp03_h24"}
_RATIONALE = ("enter only when two differently built models agree and the toll is low; fewer, larger moves against the same cost; "
              "honest prior is still no edge after costs")


def _dirs(models_dir) -> dict[int, Path]:
    """None -> the real model folders. A path -> <path>/h12 and <path>/h24 (tests and the noise audit)."""
    if models_dir is None:
        return dict(DEFAULT_DIRS)
    return {h: Path(models_dir) / f"h{h}" for h in HOLDS}


def agreement(bank: ModelBank, qkey: str, o, h, l, c, v, ts):
    """-> (entry bool per bar, details). Entry = both models at or above their own threshold AND cost <= MAX_COST_BP."""
    out = {}
    entry = None
    X = None
    for name in T.MODEL_NAMES:
        p, fold, X = bank.probabilities(name, o, h, l, c, v, ts)
        thr = bank.threshold(name, qkey, fold)
        with np.errstate(invalid="ignore"):
            ok = p >= thr                  # NaN compares False: no model or no features -> no entry
        entry = ok if entry is None else (entry & ok)
        out[name] = (p, thr, fold)
    cost = X[:, -1]
    with np.errstate(invalid="ignore"):
        cheap = cost <= MAX_COST_BP
    return entry & cheap, {"models": out, "cost": cost, "cheap": cheap}


def make_rule(bank: ModelBank, hold: int, qkey: str) -> Rule:
    def fn(o, h, l, c, v, ts):
        entry, _ = agreement(bank, qkey, o, h, l, c, v, ts)
        return _entries_to_position(entry, ts, hold)

    def extra(o, h, l, c, v, ts):
        entry, d = agreement(bank, qkey, o, h, l, c, v, ts)
        info = {"ens_quantile": qkey, "ens_hold_bars": hold, "ens_max_cost_bp": MAX_COST_BP,
                "ens_cost_bp": None if np.isnan(d["cost"][-1]) else float(d["cost"][-1]), "ens_cost_ok": bool(d["cheap"][-1]),
                "ens_entry_now": bool(entry[-1])}
        for name, (p, thr, fold) in d["models"].items():
            i = int(fold[-1])
            f = bank.folds(name)[i] if i >= 0 else None
            info[f"ens_{name}"] = {"probability": None if np.isnan(p[-1]) else float(p[-1]), "threshold": None if f is None else float(f["thresholds"][qkey]),
                                   "agrees": bool(not np.isnan(p[-1]) and f is not None and p[-1] >= f["thresholds"][qkey]),
                                   "model_file": None if f is None else f["file"], "model_sha256": None if f is None else f["sha256"]}
        return info

    return Rule(f"ens_h{hold}_{qkey}", "ens", {"models": list(T.MODEL_NAMES), "quantile": qkey, "hold": hold, "max_cost_bp": MAX_COST_BP,
                                               "label_horizon": hold, "max_history": MAX_HISTORY},
                _RATIONALE, fn, warmup=0, needs_vt=True, max_history=MAX_HISTORY, extra_features=extra)


_BANKS: dict = {}


def ens_family(models_dir: Optional[Path] = None, schedule=None, holds=HOLDS) -> list[Rule]:
    """Four Rule objects (two holds x two selectivity levels). Model banks are shared per folder."""
    rules = []
    for hold, d in _dirs(models_dir).items():
        if hold not in holds or (models_dir is None and not (d / "manifest.json").exists()):
            continue                       # e.g. the two-hour models are not trained yet: the one-hour rules still resolve
        key = str(d)
        if schedule is not None or key not in _BANKS:
            _BANKS[key] = ModelBank(d, schedule)
        rules += [make_rule(_BANKS[key], hold, q) for q in QKEYS]
    return rules
