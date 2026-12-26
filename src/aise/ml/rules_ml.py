"""The six EXPERIMENT_02 rules: ml_{gbt,rf}_{q10,q05,q02}.

A bar's signal comes from the model whose test period contains the bar's date (the frozen live model for
dates >= 2024-11-01); dates before the first test period get position 0. The model's probability is
compared with the threshold fixed on the 3-month threshold window; entries hold 12 bars (inside one
session day, so the hold never chains across the overnight). Models load lazily, once per process.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd

from ..engine.rules import Rule, _enter_hold
from ..paths import ROOT, RAW
from . import features as F
from . import train as T

HOLD = 12
MAX_HISTORY = 400          # bars the live loop holds; the event engine hands ML rules no more than this
MODELS_DIR = ROOT / "models" / "exp02"
_RATIONALE = ("trade only when the model's confidence is in its top few percent; uses volume and time of day, "
              "which the 29 simple rules never saw; honest prior is no edge after costs")


class ModelBank:
    """Reads manifest.json, loads model files lazily, picks the model for each bar's date."""

    def __init__(self, models_dir: Path, schedule=None):
        self.dir = Path(models_dir)
        self.manifest = json.loads((self.dir / "manifest.json").read_text())
        self._schedule = schedule
        self._loaded: dict = {}
        self._cache: dict = {}

    @property
    def schedule(self):
        if self._schedule is None:
            from ..costs.schedule import CostSchedule

            self._schedule = CostSchedule.load(RAW / "quotes" / "schedule_measured.json")
        return self._schedule

    def folds(self, name: str) -> list[dict]:
        return self.manifest["models"][name]

    def load(self, name: str, i: int):
        key = (name, i)
        if key not in self._loaded:
            import joblib

            m = joblib.load(self.dir / self.folds(name)[i]["file"])
            if hasattr(m["model"], "n_jobs"):
                m["model"].n_jobs = 1          # single-row and per-symbol calls: no thread-pool overhead
            self._loaded[key] = m
        return self._loaded[key]

    def fold_index(self, name: str, et_dates: np.ndarray) -> np.ndarray:
        """Per bar: index of the fold whose test period contains the bar's ET date, -1 if none."""
        idx = np.full(len(et_dates), -1, dtype=int)
        for i, f in enumerate(self.folds(name)):
            lo, hi = np.datetime64(f["test_start"]), np.datetime64(f["test_end"])
            idx[(et_dates >= lo) & (et_dates <= hi)] = i
        return idx

    def probabilities(self, name: str, o, h, l, c, v, ts):
        """-> (p per bar (NaN where no model/features), fold index per bar, thresholds-by-bar helper, X)."""
        o, h, l, c, v = (np.asarray(x, float) for x in (o, h, l, c, v))
        idx = pd.DatetimeIndex(ts)
        key = (name, len(c), int(idx[0].value) if len(c) else 0, int(idx[-1].value) if len(c) else 0, float(c.sum()), float(v.sum()))
        if key in self._cache:
            return self._cache[key]
        X17, _ = F.compute(o, h, l, c, v, idx)
        X = T.model_inputs(X17, c, idx, self.schedule)
        et = idx.tz_convert("UTC") if idx.tz is not None else idx.tz_localize("UTC")
        dates = np.asarray(et.tz_convert(F.ET).tz_localize(None).normalize().values.astype("datetime64[D]"))
        fold = self.fold_index(name, dates)
        p = np.full(len(c), np.nan)
        ok = ~np.isnan(X).any(axis=1)
        for i in np.unique(fold[fold >= 0]):
            rows = np.flatnonzero((fold == i) & ok)
            if len(rows):
                p[rows] = self.load(name, int(i))["model"].predict_proba(X[rows])[:, 1]
        if len(self._cache) > 8:
            self._cache.clear()
        self._cache[key] = (p, fold, X)
        return self._cache[key]

    def threshold(self, name: str, quantile_key: str, fold: np.ndarray) -> np.ndarray:
        thr = np.array([f["thresholds"][quantile_key] for f in self.folds(name)] + [np.nan])
        return thr[fold]          # fold == -1 picks the trailing NaN


def _entries_to_position(entry: np.ndarray, ts, hold: int = HOLD) -> np.ndarray:
    """`hold`-bar holds (12 by default), restarted every session day so nothing chains across the overnight."""
    day_idx, _, _ = F.day_structure(ts)
    pos = np.zeros(len(entry), dtype=np.int8)
    for d in np.unique(day_idx[entry]):
        ix = np.flatnonzero(day_idx == d)
        pos[ix] = _enter_hold(entry[ix], hold)
    return pos


def make_rule(bank: ModelBank, model: str, qkey: str) -> Rule:
    def fn(o, h, l, c, v, ts):
        p, fold, _ = bank.probabilities(model, o, h, l, c, v, ts)
        thr = bank.threshold(model, qkey, fold)
        with np.errstate(invalid="ignore"):
            entry = p >= thr                       # NaN compares False: no model, no features -> flat
        return _entries_to_position(entry, ts)

    def extra(o, h, l, c, v, ts):
        p, fold, X = bank.probabilities(model, o, h, l, c, v, ts)
        i = int(fold[-1])
        info = {"ml_inputs": {k: (None if np.isnan(x) else float(x)) for k, x in zip(T.FEATURE_NAMES, X[-1])},
                "ml_probability": None if np.isnan(p[-1]) else float(p[-1]), "ml_model": model, "ml_quantile": qkey}
        if i >= 0:
            f = bank.folds(model)[i]
            info.update({"ml_threshold": float(f["thresholds"][qkey]), "ml_model_file": f["file"], "ml_model_sha256": f["sha256"]})
        else:
            info.update({"ml_threshold": None, "ml_model_file": None, "ml_model_sha256": None})
        return info

    return Rule(f"ml_{model}_{qkey}", "ml", {"model": model, "quantile": qkey, "hold": HOLD, "max_history": MAX_HISTORY},
                _RATIONALE, fn, warmup=0, needs_vt=True, max_history=MAX_HISTORY, extra_features=extra)


_BANKS: dict = {}


def ml_family(models_dir: Optional[Path] = None, schedule=None) -> list[Rule]:
    """Six Rule objects. The model bank is shared per models_dir so predictions are made once per symbol."""
    d = Path(models_dir or MODELS_DIR)
    key = str(d)
    if schedule is not None or key not in _BANKS:
        _BANKS[key] = ModelBank(d, schedule)
    bank = _BANKS[key]
    return [make_rule(bank, m, q) for m in T.MODEL_NAMES for q in ("q10", "q05", "q02")]
