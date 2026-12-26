"""Build the training sample, fit the walk-forward folds and the live model, save them with a manifest.

Everything here is fixed by EXPERIMENT_02 (declarations/EXPERIMENT_02_ML.md). No hyperparameter search.
The sealed sample (dates >= 2024-11-01) is never read: the sample builder refuses any row at or after it.
"""
from __future__ import annotations

import json
import time
import zlib
from pathlib import Path

import numpy as np
import pandas as pd

from ..hashing import sha256_file
from . import features as F
from . import labels as L

SEED = 7
SAMPLE_FRAC = 0.07
ROW_CAP = 400_000
QUANTILES = {"q10": 0.10, "q05": 0.05, "q02": 0.02}
FEATURE_NAMES = F.NAMES + ["cost_bp"]
SEALED_START = "2024-11-01"
EVAL_START, EVAL_END = "2018-04-01", "2024-10-31"
SAMPLE_START = "2016-04-01"
MODEL_NAMES = ("gbt", "rf")


def make_model(name: str):
    from sklearn.ensemble import HistGradientBoostingClassifier, RandomForestClassifier

    if name == "gbt":
        return HistGradientBoostingClassifier(max_iter=300, max_depth=4, learning_rate=0.05, min_samples_leaf=200,
                                              l2_regularization=1.0, early_stopping=False, random_state=SEED)
    if name == "rf":
        return RandomForestClassifier(n_estimators=300, max_depth=8, min_samples_leaf=200, max_features="sqrt",
                                      max_samples=0.5, n_jobs=4, random_state=SEED)
    raise KeyError(name)


def model_inputs(X17: np.ndarray, c, ts, schedule) -> np.ndarray:
    """17 features + the round-trip cost in bp at this bar (2 x the half-spread for the bar's price and time of day)."""
    cost = 2.0 * schedule.per_bar_bp(np.asarray(c, float), pd.DatetimeIndex(ts), "5min")
    return np.column_stack([X17, cost.astype(np.float32)])


def _mix(x: np.ndarray) -> np.ndarray:
    x = (x ^ (x >> np.uint64(30))) * np.uint64(0xBF58476D1CE4E5B9)
    x = (x ^ (x >> np.uint64(27))) * np.uint64(0x94D049BB133111EB)
    return x ^ (x >> np.uint64(31))


def hash_u(symbol: str, t_ns: np.ndarray, seed: int = SEED) -> np.ndarray:
    """Seeded hash of (symbol, bar time) -> uniform in [0, 1). The same rows are picked on every run."""
    with np.errstate(over="ignore"):
        base = np.uint64(zlib.crc32(symbol.encode()) * 2654435761 % (1 << 64)) ^ np.uint64(seed * 0x9E3779B97F4A7C15 % (1 << 64))
        h = _mix(np.asarray(t_ns, dtype=np.int64).astype(np.uint64) ^ base)
    return (h >> np.uint64(11)).astype(np.float64) / float(1 << 53)


def rows_for_symbol(symbol: str, df: pd.DataFrame, schedule, member: np.ndarray, frac: float = SAMPLE_FRAC, seed: int = SEED,
                    horizon: int = L.HORIZON) -> pd.DataFrame:
    """Sampled, eligible, in-universe, fully-featured rows for one stock. df: t, o, h, l, c, v, date[, session_close]."""
    if len(df) == 0:
        return pd.DataFrame()
    assert str(df["date"].max())[:10] < SEALED_START, "sealed sample dates must never reach the ML sample"
    ts = pd.DatetimeIndex(df["t"])
    X17, _ = F.compute(df["o"].values, df["h"].values, df["l"].values, df["c"].values, df["v"].values, ts)
    X = model_inputs(X17, df["c"].values, ts, schedule)
    y, elig = L.make(df["o"].values, ts, df["session_close"].values if "session_close" in df.columns else None, schedule, horizon=horizon)
    t_ns = ts.tz_convert("UTC").asi8 if ts.tz is not None else ts.asi8
    u = hash_u(symbol, t_ns, seed)
    keep = elig & member & ~np.isnan(X).any(axis=1) & (u < frac) & (df["date"].values >= np.datetime64(SAMPLE_START))
    out = pd.DataFrame(X[keep], columns=FEATURE_NAMES)
    out.insert(0, "symbol", symbol)
    out.insert(1, "t", ts[keep])
    out.insert(2, "date", pd.DatetimeIndex(df["date"].values[keep]))
    out["u"] = u[keep]
    out["y"] = y[keep]
    return out.reset_index(drop=True)


def build_sample(symbols, loader, lists, out_path: Path, schedule, *, start: str = SAMPLE_START, end: str = EVAL_END, log=print,
                 frac: float = SAMPLE_FRAC, horizon: int = L.HORIZON) -> Path:
    """One pass over the symbols; writes the sample to out_path (parquet)."""
    from ..engine.sweep import membership_mask

    rank_dates = sorted(k for k, v in lists.items() if v)
    parts = []
    for i, s in enumerate(symbols, 1):
        df = loader.bars(s, "5min", start=start, end=end, split_adjusted=False)
        if df.empty:
            continue
        df = df.reset_index(drop=True)
        member = membership_mask(df["date"], s, lists, rank_dates)
        r = rows_for_symbol(s, df, schedule, member, frac=frac, horizon=horizon)
        if len(r):
            parts.append(r)
        if i % 25 == 0:
            log(f"  sample: {i}/{len(symbols)} symbols, {sum(len(p) for p in parts):,} rows")
    sample = pd.concat(parts, ignore_index=True)
    assert sample["date"].max() < pd.Timestamp(SEALED_START)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    sample.to_parquet(out_path, compression="zstd", index=False)
    log(f"  sample written: {len(sample):,} rows -> {out_path}")
    return out_path


# ---------------------------------------------------------------------------------------------- folds
def _d(s) -> pd.Timestamp:
    return pd.Timestamp(s)


def fold_table() -> list[dict]:
    """7 walk-forward folds (12-month test periods from 2018-04-01; last one ends 2024-10-31) + the live model."""
    folds = []
    for k in range(7):
        ts_ = _d("2018-04-01") + pd.DateOffset(years=k)
        te = min(ts_ + pd.DateOffset(years=1) - pd.Timedelta(days=1), _d(EVAL_END))
        folds.append(window_set(ts_, te))
    folds.append(window_set(_d(SEALED_START), _d("2262-01-01"), live=True, fit_start=_d("2022-11-01")))
    return folds


def window_set(test_start, test_end, live: bool = False, fit_start=None) -> dict:
    """fit = first 21 months of the 24 before the test start, threshold window = the last 3 months."""
    test_start = _d(test_start)
    fit_start = _d(fit_start) if fit_start is not None else test_start - pd.DateOffset(months=24)
    thr_start = fit_start + pd.DateOffset(months=21)
    return {"fit_start": str(fit_start.date()), "fit_end": str((thr_start - pd.Timedelta(days=1)).date()),
            "thr_start": str(thr_start.date()), "thr_end": str((test_start - pd.Timedelta(days=1)).date()),
            "test_start": str(test_start.date()), "test_end": str(_d(test_end).date()) if _d(test_end).year < 2200 else "9999-12-31", "live": live}


def check_fold_hygiene(f: dict) -> None:
    assert _d(f["fit_end"]) < _d(f["thr_start"]) <= _d(f["thr_end"]) < _d(f["test_start"]), f
    assert _d(f["thr_end"]) < _d(SEALED_START), f   # nothing used for fitting or thresholds may touch the sealed sample


def _select(sample: pd.DataFrame, a: str, b: str, cap: int | None = None) -> pd.DataFrame:
    m = (sample["date"] >= _d(a)) & (sample["date"] <= _d(b))
    r = sample[m]
    if cap is not None and len(r) > cap:
        r = r.nsmallest(cap, "u")        # the lowest hash values: a fixed, repeatable subset
    return r.sort_values(["symbol", "t"]).reset_index(drop=True)


def _shuffle_within_day(y: np.ndarray, dates: np.ndarray, seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    out = y.copy()
    for d in np.unique(dates):
        ix = np.flatnonzero(dates == d)
        out[ix] = y[rng.permutation(ix)]
    return out


def fit_fold(sample: pd.DataFrame, fold: dict, model_name: str, *, cap: int = ROW_CAP, shuffle_labels_seed: int | None = None):
    """-> (fitted model, meta). Fit on the fit window, set thresholds on the threshold window, no refit."""
    check_fold_hygiene(fold)
    tr = _select(sample, fold["fit_start"], fold["fit_end"], cap)
    th = _select(sample, fold["thr_start"], fold["thr_end"])
    assert len(tr) and len(th), f"empty window for {fold}"
    for part in (tr, th):
        assert part["date"].max() < _d(fold["test_start"]) and part["date"].max() < pd.Timestamp(SEALED_START)
    ytr = tr["y"].values
    if shuffle_labels_seed is not None:   # test-only: destroys the signal, keeps the base rate
        ytr = _shuffle_within_day(ytr, tr["date"].values, shuffle_labels_seed)
    model = make_model(model_name)
    model.fit(tr[FEATURE_NAMES].values, ytr)
    p = model.predict_proba(th[FEATURE_NAMES].values)[:, 1]
    thr = {k: float(np.quantile(p, 1 - q)) for k, q in QUANTILES.items()}
    meta = {**fold, "n_train": int(len(tr)), "n_thr": int(len(th)), "base_rate_train": float(tr["y"].mean()), "thresholds": thr}
    return model, meta


def fit_all(sample: pd.DataFrame, models_dir: Path, *, folds: list[dict] | None = None, names=MODEL_NAMES, cap: int = ROW_CAP,
            shuffle_labels_seed: int | None = None, sample_path: Path | None = None, log=print) -> dict:
    import joblib
    import sklearn

    folds = folds or fold_table()
    manifest = {"created": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "seed": SEED, "feature_names": FEATURE_NAMES,
                "libraries": {"scikit-learn": sklearn.__version__, "numpy": np.__version__, "pandas": pd.__version__, "joblib": joblib.__version__},
                "sample": None, "models": {}}
    if sample_path is not None and Path(sample_path).exists():
        manifest["sample"] = {"path": str(sample_path), "sha256": sha256_file(Path(sample_path)), "rows": int(len(sample))}
    for name in names:
        out = []
        for f in folds:
            t0 = time.time()
            model, meta = fit_fold(sample, f, name, cap=cap, shuffle_labels_seed=shuffle_labels_seed)
            d = Path(models_dir) / name
            d.mkdir(parents=True, exist_ok=True)
            path = d / f"{'live' if f['live'] else f['test_start']}.joblib"
            joblib.dump({"model": model, "thresholds": meta["thresholds"], "feature_names": FEATURE_NAMES}, path, compress=3)
            out.append({**meta, "file": str(path.relative_to(models_dir)), "sha256": sha256_file(path)})
            log(f"  {name} {'live' if f['live'] else f['test_start']}: {meta['n_train']:,} rows, base rate {meta['base_rate_train']:.3f}, "
                f"thr q05 {meta['thresholds']['q05']:.3f}  ({time.time() - t0:.0f}s)")
        manifest["models"][name] = out
    (Path(models_dir) / "manifest.json").write_text(json.dumps(manifest, indent=1))
    return manifest
