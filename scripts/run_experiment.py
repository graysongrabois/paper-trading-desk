"""M6/M7: run EXPERIMENT_01 on the discovery sample for one track, write the result card, apply the
promotion gate, and (M7, only for rules passing everything else) open the sealed sample once.

Usage: python scripts/run_experiment.py daily|5min [--sealed-look]
Preconditions (checked): M3 tests green, M4 null audit PASS for the track, cost schedule present.
"""
from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

from aise.costs.schedule import CostSchedule  # noqa: E402
from aise.data import bars as B  # noqa: E402
from aise.data.calendar import TradingCalendar  # noqa: E402
from aise.data.loader import ResearchLoader  # noqa: E402
from aise.data.sealed import Gatekeeper, load_sealed_bars  # noqa: E402
from aise.data.universe import load_monthly_lists  # noqa: E402
from aise.engine.rules import by_id, declared_family  # noqa: E402
from aise.engine.sweep import load_panel, run_family  # noqa: E402
from aise.engine.vectorized import simulate_portfolio  # noqa: E402
from aise.hashing import code_hash  # noqa: E402
from aise.paths import DECLARATIONS, RAW  # noqa: E402
from aise.registry import Registry  # noqa: E402
from aise.stats import baselines as BL  # noqa: E402
from aise.stats.effective_k import effective_k  # noqa: E402
from aise.stats.pbo import cscv  # noqa: E402
from aise.stats.sharpe import cross_trial_variance, dsr, min_trl, moments, power, psr  # noqa: E402

GATE = {"dsr_K": 0.95, "dsr_k_upper": 0.90, "pbo": 0.10, "headroom": 2.0, "prior_p_h1": 0.05, "sr1_annual": 0.5}


def log(msg):
    print(time.strftime("%H:%M:%S"), msg, flush=True)


def preconditions(track: str) -> None:
    r = subprocess.run([sys.executable, "-m", "pytest", "tests/test_m3_engine.py", "tests/test_m4_stats.py", "-q", "-p", "no:warnings"],
                       cwd=ROOT, capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit("known-answer / statistics tests are not green; blocked (FIRST_BUILD_SPEC stop conditions)")
    p = DECLARATIONS / f"M4_NULL_AUDIT_{track}.json"
    if not p.exists() or json.loads(p.read_text())["verdict"] != "PASS":
        raise SystemExit(f"null-world audit for {track} missing or failed; blocked (R4.8)")


def market_series(cal: TradingCalendar, days: pd.DatetimeIndex) -> pd.Series:
    """Market return for the alpha regression: Ken French Mkt-RF + RF when the snapshot exists (R6.12),
    else the pool's equal-weight daily return as a labeled fallback."""
    from aise.data.factors import CSV, load_factors

    if CSV.exists():
        f = load_factors().reindex(days)
        m = (f["mkt_rf"] + f["rf"]).ffill().fillna(0.0)
        m.attrs["source"] = "Ken French daily Mkt-RF + RF"
        return m
    ld = ResearchLoader(cal)
    rets = {}
    for s in ld.symbols("daily")[:400]:
        df = ld.bars(s, "daily", start=str(days[0].date()), end=str(days[-1].date()), split_adjusted=True)
        if len(df) > 2:
            r = df.set_index("date")["c"].pct_change()
            rets[s] = r
    M = pd.DataFrame(rets).reindex(days)
    m = M.mean(axis=1).fillna(0.0)
    m.attrs["source"] = "pool equal-weight proxy (factor file missing)"
    return m


def main(track: str, sealed_look: bool = False, universe_name: str = "A", from_run: str | None = None):
    if sealed_look and track == "5min":
        raise SystemExit("sealed look on the 5-minute track is not implemented for the chunked runner; refusing so the single look is not wasted on a partial panel")
    preconditions(track)
    cal = TradingCalendar()
    ld = ResearchLoader(cal)
    have = set(ld.symbols(track))
    start, end = "2016-04-01", B.DISCOVERY_END
    chunked = track == "5min"  # memory-safe parallel path; only 60 stocks are held in memory for the random baseline
    if universe_name in ("B", "P"):
        from aise.data.universe import LISTS

        fname = "frozen_bluechip.json" if universe_name == "B" else "popular_handpicked.json"
        frozen = json.loads((LISTS / "monthly" / fname).read_text())
        union = frozen["symbols"]
        syms = [s for s in union if s in have]
        missing = [s for s in union if s not in have]
        panel, _ = load_panel(ld, track, syms[:60] if chunked else syms, start, end)
        universe = {s: np.ones(len(df), dtype=bool) for s, df in panel.items()}  # every slot active, no monthly screen
        n_slots = None if chunked else len(panel)
        label = frozen["label"]
    else:
        lists = load_monthly_lists()
        union = sorted({s for v in lists.values() for s in v})
        syms = [s for s in union if s in have]
        missing = [s for s in union if s not in have]
        panel, universe = load_panel(ld, track, syms[:60] if chunked else syms, start, end)
        n_slots = 150
        label = "pool: unaudited community membership list; Alpaca bars by ticker; survivors only where identity unresolved"
    days = cal.trading_days_between(start, end)
    sched_p = RAW / "quotes" / "schedule_measured.json"
    if not sched_p.exists():
        raise SystemExit("measured cost schedule missing: run scripts/cost_check_m2.py build first (M2 before M6)")
    schedule = CostSchedule.load(sched_p)
    reg = Registry()
    run_id = f"exp01_{universe_name}_{track}_{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}"
    tag = "exploratory" if universe_name == "P" else "confirmatory"
    if not from_run:
        reg.add_run(run_id, mode="sweep", track=track, tag=tag, code_hash=code_hash(),
                config={"track": track, "universe": universe_name, "n_slots": n_slots, "window": [start, end], "symbols": syms, "missing_symbols": missing, "schedule": schedule.name, "gate": GATE},
                declaration_hash=reg.declaration_hash("EXPERIMENT_01.md"),
                note="EXPERIMENT_01 discovery sample; pool: unaudited community membership list; Alpaca bars by ticker")
    log(f"{run_id}: {len(syms)} symbols ({len(missing)} of the union missing), {len(days)} days, schedule {schedule.name}")
    if chunked:
        from aise.engine.chunked import run_chunked

        if from_run:
            run_id = from_run
        results, baselines, n_slots, trials_df = run_chunked(reg, run_id, syms, "A" if universe_name == "A" else "B", n_slots, track, sched_p, days,
                                                             (start, end), tag, log=log, from_run=bool(from_run))
        assert len(trials_df) == 29, f"expected 29 trials in {run_id}, found {len(trials_df)}"
    elif from_run:
        run_id = from_run  # post-processing only; the trials already exist (crashed post-processing is not a new trial, R5.1)
        trials_df = reg.trials(track)
        trials_df = trials_df[trials_df.run_id == run_id]
        assert len(trials_df) == 29, f"expected 29 trials in {run_id}, found {len(trials_df)}"
        results = []
        for rule in declared_family():
            sigs = {s_: rule.signal(df["o"].values, df["h"].values, df["l"].values, df["c"].values) for s_, df in panel.items()}
            results.append(simulate_portfolio(panel, rule, track=track, schedule=schedule, n_slots=n_slots, universe=universe, days=days, signals=sigs))
        log(f"recomputed primary variants for {len(results)} rules from run {run_id}")
    else:
        results = run_family(reg, run_id, panel, universe, track=track, schedule=schedule, days=days, window=(start, end), log=log, n_slots=n_slots, tag=tag)
        trials_df = reg.trials(track)
        trials_df = trials_df[trials_df.run_id == run_id]
    M = pd.DataFrame({r.rule_id: r.daily_net for r in results})
    G = pd.DataFrame({r.rule_id: r.daily_gross for r in results})

    # baselines (same panel, costs, timing)
    if chunked:
        al = baselines["always_long"]
        bh = al  # buy-and-hold of the same slots is the always-long series
        ls = baselines["last_sign"]
    else:
        bh = BL.buy_and_hold(panel, universe, track=track, schedule=schedule, n_slots=n_slots, days=days)
        al = BL.always_long(panel, universe, track=track, schedule=schedule, n_slots=n_slots, days=days)
        ls = BL.last_sign(panel, universe, track=track, schedule=schedule, n_slots=n_slots, days=days)
    ftb = BL.follow_the_best_so_far(M)
    mkt = market_series(cal, days)

    srs = M.mean() / M.std(ddof=1)
    rho_best = moments(M[srs.idxmax()].values)["rho"]
    vinfo = cross_trial_variance(srs.values, len(M), rho_best)
    var_sr = vinfo["var_sr"]
    ek = effective_k(M.values)
    pbo = cscv(M.values, S=16)
    sr1 = GATE["sr1_annual"] / np.sqrt(252)
    cards = []
    for r in results:
        rid = r.rule_id
        m = moments(M[rid].values)
        dK = dsr(m["sr"], m["T"], m["skew"], m["kurt"], 29, var_sr, m["rho"])
        dU = dsr(m["sr"], m["T"], m["skew"], m["kurt"], ek["k_upper"], var_sr, m["rho"])
        dL = dsr(m["sr"], m["T"], m["skew"], m["kurt"], ek["k_lower"], var_sr, m["rho"])
        d14 = dsr(m["sr"], m["T"], m["skew"], m["kurt"], 29, var_sr, 0.0, form="2014")
        s = r.summary()
        trial = trials_df[trials_df.rule_id == rid].iloc[0]
        variants = json.loads(trial["summary"])["variants"]
        ab = BL.alpha_beta(M[rid], mkt)
        rt_cost = s["mean_cost_bp_per_trade"]
        gross_edge = s["mean_gross_bp_per_trade"]
        card = {
            "rule_id": rid, "family": r.rule_id.split("_")[0], "T_days": m["T"], "n_trades": s["n_trades"], "trade_share": s["trade_share"],
            "mean_net_daily_bp": s["mean_net_daily"] * 1e4, "mean_gross_daily_bp": s["mean_gross_daily"] * 1e4, "sharpe_daily": m["sr"],
            "skew": m["skew"], "kurt": m["kurt"], "rho": m["rho"],
            "psr_nominal": psr(m["sr"], m["T"], m["skew"], m["kurt"], m["rho"]),
            "dsr_2026_K29": dK["dsr"], "dsr_2026_kLower": dL["dsr"], "dsr_2026_kUpper": dU["dsr"], "dsr_2014_K29": d14["dsr"],
            "min_trl_days": min_trl(m["sr"], m["skew"], m["kurt"], m["rho"]), "power_at_sr1": power(m["T"], m["skew"], m["kurt"], m["rho"], sr1),
            "net_pos_1x": s["mean_net_daily"] > 0,
            "net_pos_2x": variants["cost2_delay0"]["mean_net_daily"] > 0,
            "net_pos_delay1": variants["cost1_delay1"]["mean_net_daily"] > 0,
            "gross_edge_bp_per_trade": gross_edge, "round_trip_cost_bp": rt_cost, "headroom_x": (gross_edge / rt_cost) if rt_cost else float("nan"),
            "break_even_cost_bp_per_trade": gross_edge,
            "beats_buy_and_hold": m["sr"] > (bh.daily_net.mean() / bh.daily_net.std(ddof=1)),
            "beats_last_sign": m["sr"] > (ls.daily_net.mean() / ls.daily_net.std(ddof=1)),
            "beats_always_long": m["sr"] > (al.daily_net.mean() / al.daily_net.std(ddof=1)),
            "alpha_daily_bp": ab["alpha_daily"] * 1e4, "alpha_ci95_bp": [x * 1e4 for x in ab["alpha_ci95"]], "beta": ab["beta"],
            "alpha_ci_above_zero": ab["alpha_ci95"][0] > 0,
        }
        card["gate_a_costs"] = bool(card["net_pos_1x"] and card["net_pos_2x"] and card["net_pos_delay1"])
        card["gate_b_headroom"] = bool(card["headroom_x"] >= GATE["headroom"])
        card["gate_d_stats"] = bool(card["dsr_2026_K29"] >= GATE["dsr_K"] and card["dsr_2026_kUpper"] >= GATE["dsr_k_upper"] and pbo["pbo"] <= GATE["pbo"]
                                    and card["min_trl_days"] <= card["T_days"])
        card["gate_e_baselines"] = bool(card["beats_buy_and_hold"] and card["beats_last_sign"] and card["beats_always_long"] and card["alpha_ci_above_zero"])
        card["gate_h_rationale"] = True
        card["gate_i_null_audit"] = True
        card["passes_pre_sealed_items"] = bool(card["gate_a_costs"] and card["gate_b_headroom"] and card["gate_d_stats"] and card["gate_e_baselines"])
        cards.append(card)
    cards_df = pd.DataFrame(cards)
    out_dir = DECLARATIONS / "results"
    out_dir.mkdir(exist_ok=True)
    cards_df.to_csv(out_dir / f"result_cards_{universe_name}_{track}.csv", index=False)
    random_dist = None
    best = cards_df.sort_values("sharpe_daily", ascending=False).iloc[0]
    # random same-trade-count distribution for the best rule (1,000 draws would take long on 321 names; 200 draws on 60 names, declared)
    sigs = {s: by_id(best["rule_id"]).signal(df["o"].values, df["h"].values, df["l"].values, df["c"].values) for s, df in list(panel.items())[:60]}
    rd = BL.random_same_trade_count({s: panel[s] for s in sigs}, {s: universe[s] for s in sigs}, sigs, track=track, schedule=schedule,
                                    n_draws=200, n_slots=n_slots, days=days)
    random_dist = {"n_draws": 200, "n_symbols": 60, "sharpe_daily_p95": float(rd.sharpe_daily.quantile(0.95)), "sharpe_daily_mean": float(rd.sharpe_daily.mean())}
    summary = {
        "run_id": run_id, "track": track, "K_used": 29, "K_max": 300, "effective_k": ek, "pbo": pbo, "var_sr": vinfo,
        "baselines_sharpe_daily": {"buy_and_hold": float(bh.daily_net.mean() / bh.daily_net.std(ddof=1)), "always_long": float(al.daily_net.mean() / al.daily_net.std(ddof=1)),
                                   "last_sign": float(ls.daily_net.mean() / ls.daily_net.std(ddof=1)), "follow_the_best_so_far": float(ftb.mean() / ftb.std(ddof=1)),
                                   "random_same_trade_count_best_rule": random_dist},
        "n_rules_net_positive_1x": int(cards_df.net_pos_1x.sum()), "n_rules_pass_gate_a": int(cards_df.gate_a_costs.sum()),
        "n_rules_pass_pre_sealed": int(cards_df.passes_pre_sealed_items.sum()),
        "candidates": cards_df[cards_df.passes_pre_sealed_items]["rule_id"].tolist(),
        "best_by_primary_criterion": {"rule_id": best["rule_id"], "sharpe_daily": float(best["sharpe_daily"]), "psr_nominal": float(best["psr_nominal"]),
                                      "dsr_2026_K29": float(best["dsr_2026_K29"]), "dsr_2026_kUpper": float(best["dsr_2026_kUpper"])},
        "label": label, "universe": universe_name, "n_slots": n_slots,
        "market_for_alpha": mkt.attrs.get("source", "unknown"),
        "verdict": None,
    }
    summary["verdict"] = ("NULL: no rule passes the pre-sealed gate items on the discovery sample (R12.2 path: write up the null)"
                          if not summary["candidates"] else f"{len(summary['candidates'])} candidate(s) eligible for the one sealed look (M7)")
    (out_dir / f"summary_{universe_name}_{track}.json").write_text(json.dumps(summary, indent=1, default=str))
    reg.ledger_add("build-session", f"EXPERIMENT_01 {track} discovery run {run_id}", periods=f"{start}..{end}", symbols=f"{len(panel)} names",
                   slices="result cards", motivates="none", counts_as_trial=False)
    log(json.dumps({k: v for k, v in summary.items() if k not in ("effective_k", "pbo")}, indent=1, default=str))

    if sealed_look and summary["candidates"]:
        gk = Gatekeeper(reg)
        with gk.open_once("build-session", summary["candidates"], f"EXPERIMENT_01 {track}: candidates passed gate items a,b,d,e on discovery; one-shot look (R4.3)") as sealed_root:
            looks = {}
            for rid in summary["candidates"]:
                sp = {}
                for s in panel:
                    df = load_sealed_bars(sealed_root, s, track if track != "daily" else "daily_split")
                    if len(df):
                        sp[s] = ld_prepare(df, cal, track)
                res = simulate_portfolio(sp, by_id(rid), track=track, schedule=schedule, n_slots=n_slots)
                sm = res.summary()
                looks[rid] = {"net_positive": sm["mean_net_daily"] > 0, "sharpe_daily": sm["sharpe_daily"], "n_days": sm["n_days"], "n_trades": sm["n_trades"]}
            (out_dir / f"sealed_look_{universe_name}_{track}.json").write_text(json.dumps(looks, indent=1))
            log(f"sealed look recorded: {looks}")


ML_FAMILIES = {
    # family -> which declaration, audit, model folders and earlier trials (for the cumulative matrix) it uses
    "ml": dict(exp="EXPERIMENT_02", decl="EXPERIMENT_02_ML.md", audit="M4_NULL_AUDIT_ml.json", run_tag="exp02_A_{track}_ml_", n_trials=6,
               old_prefixes=("exp01_A_5min_",), n_old=29, suffix="ml", label="ml (EXPERIMENT_02)", manifests=("exp02",), default_dirs=False),
    "ens": dict(exp="EXPERIMENT_03", decl="EXPERIMENT_03_ENS.md", audit="M4_NULL_AUDIT_ens.json", run_tag="exp03_A_{track}_ens_", n_trials=4,
                old_prefixes=("exp01_A_5min_", "exp02_A_5min_ml_"), n_old=35, suffix="ens", label="ens (EXPERIMENT_03)", manifests=("exp02", "exp03_h24"),
                default_dirs=True),
}


def main_ml(family: str = "ml"):
    """EXPERIMENT_02 (--family=ml, six ML trials) or EXPERIMENT_03 (--family=ens, four combined-brain trials) on Universe A, 5-minute
    track, through the chunked runner. Refuses unless that family's noise audit says PASS, its declaration is frozen and the models
    exist. Gate = the existing GATE plus Reality Check p < 0.05 on the cumulative Universe-A 5-minute matrix (all earlier confirmatory
    trials + the new ones), common dates 2018-04-01 .. 2024-10-31."""
    from aise.ml.rules_ml import MODELS_DIR
    from aise.paths import ROOT as _ROOT
    from aise.stats.reality_check import reality_check

    FAM = ML_FAMILIES[family]
    track = "5min"
    preconditions(track)
    p = DECLARATIONS / FAM["audit"]
    if not p.exists() or json.loads(p.read_text())["verdict"] != "PASS":
        raise SystemExit(f"{FAM['audit']}: null-world audit missing or failed; blocked (R4.8)")
    reg = Registry()
    from aise.hashing import sha256_file

    decl = DECLARATIONS / FAM["decl"]
    if not reg.declaration_hash(FAM["decl"]) or reg.declaration_hash(FAM["decl"]) != sha256_file(decl):
        raise SystemExit(f"{FAM['decl']} is not frozen or changed since; blocked")
    man_paths = [_ROOT / "models" / m / "manifest.json" for m in FAM["manifests"]]
    for mp in man_paths:
        if not mp.exists():
            raise SystemExit(f"{mp} missing: train the models first")
    man_p = man_paths[0]
    manifest = json.loads(man_p.read_text())
    cal = TradingCalendar()
    ld = ResearchLoader(cal)
    have = set(ld.symbols(track))
    lists = load_monthly_lists()
    union = sorted({s for v in lists.values() for s in v})
    syms = [s for s in union if s in have]
    ev_start, ev_end = "2018-04-01", B.DISCOVERY_END
    days = cal.trading_days_between(ev_start, ev_end)
    sched_p = RAW / "quotes" / "schedule_measured.json"
    schedule = CostSchedule.load(sched_p)
    n_slots = 150
    run_id = f"{FAM['run_tag'].format(track=track)}{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}"
    reg.add_run(run_id, mode="sweep", track=track, tag="confirmatory", code_hash=code_hash(),
                config={"track": track, "universe": "A", "family": family, "n_slots": n_slots, "evaluation_window": [ev_start, ev_end],
                        "bars_loaded_from": "2018-03-01 (feature warm-up; no position before 2018-04-01)", "symbols": syms, "schedule": schedule.name,
                        "gate": GATE, "models_manifest_sha256": {str(mp.parent.name): sha256_file(mp) for mp in man_paths}},
                declaration_hash=reg.declaration_hash(FAM["decl"]), note=f"{FAM['exp']} {FAM['n_trials']} trials ({family}), Universe A, 5-minute")
    log(f"{run_id}: {len(syms)} symbols, {len(days)} evaluation days")
    from aise.engine.chunked import run_chunked

    results, baselines, n_slots, trials_df = run_chunked(reg, run_id, syms, "A", n_slots, track, sched_p, days, ("2018-03-01", ev_end), "confirmatory",
                                                         log=log, family=family, models_dir=None if FAM["default_dirs"] else MODELS_DIR)
    assert len(trials_df) == FAM["n_trials"], f"expected {FAM['n_trials']} trials in {run_id}, found {len(trials_df)}"
    M_new = pd.DataFrame({r.rule_id: r.daily_net for r in results})
    old_ids = [t for t in reg.trials(track).trial_id if t.startswith(FAM["old_prefixes"])]
    assert len(old_ids) == FAM["n_old"], len(old_ids)
    M_old = reg.returns_matrix(old_ids).reindex(days).fillna(0.0)
    M = pd.concat([M_old, M_new], axis=1)
    K = reg.count_trials(track)
    al, ls = baselines["always_long"], baselines["last_sign"]
    mkt = market_series(cal, days)
    srs = M.mean() / M.std(ddof=1)
    rho_best = moments(M[srs.idxmax()].values)["rho"]
    vinfo = cross_trial_variance(srs.values, len(M), rho_best)
    var_sr = vinfo["var_sr"]
    ek = effective_k(M.values)
    pbo = cscv(M.values, S=16)
    rc = reality_check(M.values, B=2000, mean_block=10, seed=0, also_blocks=(5, 20))
    rc_p = dict(zip(M.columns, rc["per_column_adjusted_p"]))
    sr1 = GATE["sr1_annual"] / np.sqrt(252)
    sr_al = float(al.daily_net.mean() / al.daily_net.std(ddof=1))
    folds = [f for f in manifest["models"]["gbt"] if not f["live"]]
    cards = []
    for r in results:
        rid = r.rule_id
        m = moments(M_new[rid].values)
        dK = dsr(m["sr"], m["T"], m["skew"], m["kurt"], K, var_sr, m["rho"])
        dU = dsr(m["sr"], m["T"], m["skew"], m["kurt"], ek["k_upper"], var_sr, m["rho"])
        dL = dsr(m["sr"], m["T"], m["skew"], m["kurt"], ek["k_lower"], var_sr, m["rho"])
        d14 = dsr(m["sr"], m["T"], m["skew"], m["kurt"], K, var_sr, 0.0, form="2014")
        s = r.summary()
        variants = json.loads(trials_df[trials_df.rule_id == rid].iloc[0]["summary"])["variants"]
        ab = BL.alpha_beta(M_new[rid], mkt)
        rt_cost, gross_edge = s["mean_cost_bp_per_trade"], s["mean_gross_bp_per_trade"]
        al_s = al.summary()
        card = {
            "rule_id": rid, "family": family, "T_days": m["T"], "n_trades": s["n_trades"], "trade_share": s["trade_share"],
            "mean_net_daily_bp": s["mean_net_daily"] * 1e4, "mean_gross_daily_bp": s["mean_gross_daily"] * 1e4, "sharpe_daily": m["sr"],
            "skew": m["skew"], "kurt": m["kurt"], "rho": m["rho"], "psr_nominal": psr(m["sr"], m["T"], m["skew"], m["kurt"], m["rho"]),
            "dsr_2026_K": dK["dsr"], "dsr_2026_kLower": dL["dsr"], "dsr_2026_kUpper": dU["dsr"], "dsr_2014_K": d14["dsr"], "K_used": K,
            "min_trl_days": min_trl(m["sr"], m["skew"], m["kurt"], m["rho"]), "power_at_sr1": power(m["T"], m["skew"], m["kurt"], m["rho"], sr1),
            "net_pos_1x": s["mean_net_daily"] > 0, "net_pos_2x": variants["cost2_delay0"]["mean_net_daily"] > 0,
            "net_pos_delay1": variants["cost1_delay1"]["mean_net_daily"] > 0,
            "gross_edge_bp_per_trade": gross_edge, "round_trip_cost_bp": rt_cost, "headroom_x": (gross_edge / rt_cost) if rt_cost else float("nan"),
            "beats_buy_and_hold": m["sr"] > sr_al, "beats_last_sign": m["sr"] > (ls.daily_net.mean() / ls.daily_net.std(ddof=1)), "beats_always_long": m["sr"] > sr_al,
            "lift_gross_bp_per_day_of_full_exposure_vs_always_long": (s["mean_gross_daily"] / s["trade_share"] - al_s["mean_gross_daily"] / al_s["trade_share"]) * 1e4 if s["trade_share"] else float("nan"),
            "alpha_daily_bp": ab["alpha_daily"] * 1e4, "alpha_ci95_bp": [x * 1e4 for x in ab["alpha_ci95"]], "beta": ab["beta"],
            "alpha_ci_above_zero": ab["alpha_ci95"][0] > 0,
            "reality_check_adjusted_p": rc_p[rid], "reality_check_naive_p_if_alone": None,
        }
        card["gate_a_costs"] = bool(card["net_pos_1x"] and card["net_pos_2x"] and card["net_pos_delay1"])
        card["gate_b_headroom"] = bool(card["headroom_x"] >= GATE["headroom"])
        card["gate_d_stats"] = bool(card["dsr_2026_K"] >= GATE["dsr_K"] and card["dsr_2026_kUpper"] >= GATE["dsr_k_upper"] and pbo["pbo"] <= GATE["pbo"]
                                    and card["min_trl_days"] <= card["T_days"])
        card["gate_e_baselines"] = bool(card["beats_buy_and_hold"] and card["beats_last_sign"] and card["beats_always_long"] and card["alpha_ci_above_zero"])
        card["gate_f_reality_check"] = bool(card["reality_check_adjusted_p"] < 0.05)
        card["passes_pre_sealed_items"] = bool(card["gate_a_costs"] and card["gate_b_headroom"] and card["gate_d_stats"] and card["gate_e_baselines"] and card["gate_f_reality_check"])
        # per-fold view: does any edge live in one year only?
        card["per_fold"] = []
        for f in folds:
            x = r.daily_net[(r.daily_net.index >= f["test_start"]) & (r.daily_net.index <= f["test_end"])]
            xa = al.daily_net[(al.daily_net.index >= f["test_start"]) & (al.daily_net.index <= f["test_end"])]
            card["per_fold"].append({"test_start": f["test_start"], "test_end": f["test_end"], "n_days": int(len(x)), "mean_net_bp_per_day": float(x.mean() * 1e4),
                                     "sharpe_daily": float(x.mean() / x.std(ddof=1)) if x.std(ddof=1) > 0 else None, "always_long_mean_bp_per_day": float(xa.mean() * 1e4)})
        cards.append(card)
    cards_df = pd.DataFrame(cards)
    out_dir = DECLARATIONS / "results"
    cards_df.drop(columns=["per_fold"]).to_csv(out_dir / f"result_cards_A_5min_{FAM['suffix']}.csv", index=False)
    best = cards_df.sort_values("sharpe_daily", ascending=False).iloc[0]
    summary = {
        "run_id": run_id, "track": track, "family": FAM["label"], "K_used": K, "K_max": 300, "effective_k": ek, f"pbo_cumulative_{M.shape[1]}_columns": pbo, "var_sr": vinfo,
        "reality_check": rc, "reality_check_columns": list(M.columns),
        "baselines_sharpe_daily": {"always_long": sr_al, "last_sign": float(ls.daily_net.mean() / ls.daily_net.std(ddof=1))},
        "random_same_trade_count_baseline": "not run for the ML families (report-only item, not part of the gate)",
        "n_rules_net_positive_1x": int(cards_df.net_pos_1x.sum()), "n_rules_pass_gate_a": int(cards_df.gate_a_costs.sum()),
        "n_rules_pass_pre_sealed": int(cards_df.passes_pre_sealed_items.sum()), "candidates": cards_df[cards_df.passes_pre_sealed_items]["rule_id"].tolist(),
        "best_by_primary_criterion": {"rule_id": best["rule_id"], "sharpe_daily": float(best["sharpe_daily"]), "psr_nominal": float(best["psr_nominal"]),
                                      "dsr_2026_K": float(best["dsr_2026_K"]), "dsr_2026_kUpper": float(best["dsr_2026_kUpper"]),
                                      "reality_check_adjusted_p": float(best["reality_check_adjusted_p"])},
        "per_rule": {c["rule_id"]: {"trade_share": c["trade_share"], "n_trades": c["n_trades"], "mean_net_daily_bp": c["mean_net_daily_bp"],
                                    "mean_gross_bp_per_trade": c["gross_edge_bp_per_trade"], "round_trip_cost_bp": c["round_trip_cost_bp"],
                                    "lift_vs_always_long": c["lift_gross_bp_per_day_of_full_exposure_vs_always_long"], "per_fold": c["per_fold"]} for c in cards},
        "evaluation_window": [ev_start, ev_end], "universe": "A", "n_slots": n_slots, "market_for_alpha": mkt.attrs.get("source", "unknown"),
        "note": "trade_share counts bars loaded from 2018-03-01 (feature warm-up), about 1% more bars than the evaluation window",
    }
    summary["verdict"] = (f"NULL: no {family} trial passes the pre-sealed gate items on the discovery sample (write up the null; no second ML round without a new declared idea)"
                          if not summary["candidates"] else f"{len(summary['candidates'])} candidate(s) pass every pre-sealed item: HYPOTHESIS ONLY, stop and tell the user (a sealed look for 5-minute needs a designed step)")
    (out_dir / f"summary_A_5min_{FAM['suffix']}.json").write_text(json.dumps(summary, indent=1, default=str))
    reg.ledger_add("build-session", f"{FAM['exp']} {family} discovery run {run_id}", periods=f"{ev_start}..{ev_end}", symbols=f"{len(syms)} names", slices="result cards",
                   motivates="none", counts_as_trial=False)
    log(json.dumps({k: v for k, v in summary.items() if k not in ("effective_k", "per_rule", "reality_check") and not k.startswith("pbo_cumulative")}, indent=1, default=str))


def ld_prepare(df, cal, track):
    from datetime import timedelta

    df = df.copy()
    et = df["t"].dt.tz_convert("America/New_York")
    df["date"] = et.dt.normalize().dt.tz_localize(None)
    if track == "5min":
        keep = []
        for d, grp in df.groupby("date"):
            if cal.is_trading_day(d):
                o, c = cal.session(d)
                keep.append(grp[(grp["t"] >= o) & (grp["t"] < c)].assign(session_close=c))
        df = pd.concat(keep, ignore_index=True)
        df["available_at"] = df["t"] + timedelta(minutes=5, seconds=30)
    else:
        df["available_at"] = df["t"] + timedelta(hours=16, minutes=15)
    return df


if __name__ == "__main__":
    if any(a in ("--family=ml", "--family=ens") for a in sys.argv):
        main_ml("ens" if "--family=ens" in sys.argv else "ml")
        raise SystemExit(0)
    uni = next((a.split("=")[1] for a in sys.argv if a.startswith("--universe=")), "A")
    fr = next((a.split("=", 1)[1] for a in sys.argv if a.startswith("--from-run=")), None)
    main(sys.argv[1] if len(sys.argv) > 1 else "daily", "--sealed-look" in sys.argv, uni, fr)
