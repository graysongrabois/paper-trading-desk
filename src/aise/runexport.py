"""Run history: after every sandbox run, write everything it recorded and learned to run_history/<run_id>/results.json and append one
comparable line to run_history/index.jsonl, so every code change can be judged against the runs before it.

Read-only on logs; writes only under run_history/. Called automatically by the runner when a run ends (halt, stop, end of day) and by
`scripts/export_run.py <run_id>` for any past run.
"""
from __future__ import annotations

import json
import statistics as st
import subprocess
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import pandas as pd

from .hashing import sha256_file
from .paths import LOGS, ROOT
from .viewer import smallville

HISTORY = ROOT / "run_history"
LABELS = HISTORY / "labels.json"     # {run_id: plain-English label}, hand-written after a run is understood; shown in results.json and the index


def read_labels(base: Optional[Path] = None) -> dict:
    p = (Path(base) if base else HISTORY) / "labels.json"
    try:
        return json.loads(p.read_text()) if p.exists() else {}
    except Exception:  # noqa: BLE001
        return {}


def label_run(run_id: str, label: str, base: Optional[Path] = None) -> dict:
    """Attach a plain-English label to a past run WITHOUT rebuilding or re-auditing it: write labels.json, then patch the label into
    run_history/<run_id>/results.json (document.label) and the run's line in index.jsonl. Nothing under logs/ is touched."""
    b = Path(base) if base else HISTORY
    labels = read_labels(b)
    labels[run_id] = label
    b.mkdir(parents=True, exist_ok=True)
    (b / "labels.json").write_text(json.dumps(labels, indent=1, sort_keys=True) + "\n")
    rp = b / run_id / "results.json"
    if rp.exists():
        doc = json.loads(rp.read_text())
        doc.setdefault("document", {})["label"] = label
        rp.write_text(json.dumps(doc, indent=1, default=str))
    idx = b / "index.jsonl"
    if idx.exists():
        rows = [json.loads(l) for l in idx.read_text().splitlines() if l.strip()]
        for r in rows:
            if r.get("run_id") == run_id:
                r["label"] = label
        idx.write_text("\n".join(json.dumps(r, default=str) for r in rows) + "\n")
    return labels


def _q(xs, p):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(p * (len(xs) - 1) + 0.5))] if xs else None


def _stats(xs):
    xs = [x for x in xs if x is not None]
    return {"n": len(xs), "min": min(xs), "median": st.median(xs), "p90": _q(xs, 0.9), "max": max(xs), "mean": st.mean(xs)} if xs else {"n": 0}


def _git() -> dict:
    def run(*a):
        return subprocess.run(["git", *a], cwd=ROOT, capture_output=True, text=True, timeout=10).stdout.strip()

    try:
        return {"commit": run("rev-parse", "HEAD"), "branch": run("rev-parse", "--abbrev-ref", "HEAD"), "uncommitted_files": len([l for l in run("status", "--short").splitlines() if l.strip()])}
    except Exception:  # noqa: BLE001
        return {"commit": None, "branch": None, "uncommitted_files": None}


def build(run_id: str, root: Path = LOGS) -> dict:
    rd = Path(root) / run_id
    raw = [json.loads(l) for l in (rd / "events.jsonl").read_text().splitlines() if l.strip()]
    snap = smallville.snapshot(run_id, root)
    by = defaultdict(list)
    for r in raw:
        by[r["record_type"]].append(r)
    run = by["run"][0]["payload"] if by["run"] else {}
    t0, t1 = pd.Timestamp(raw[0]["committed_at"]), pd.Timestamp(raw[-1]["committed_at"])
    audit = json.loads((rd / "audit.json").read_text()) if (rd / "audit.json").exists() else None
    cpath = Path(root) / "console" / "events.jsonl"
    console = [json.loads(l) for l in cpath.read_text().splitlines() if l.strip()] if cpath.exists() else []
    cons = [{"at": r["committed_at"], "command": r["payload"]["command"], "who": r["payload"]["who"], "result": r["payload"].get("result"),
             "params": {k: v for k, v in r["payload"].get("params", {}).items() if k != "checks"},
             "eligibility_seen": {s: {"ok": c["ok"], "price": c.get("price"), "half_spread_bp": c.get("half_spread_bp"), "reasons": c["reasons"]}
                                  for s, c in r["payload"].get("params", {}).get("checks", {}).items()}}
            for r in console if r["record_type"] == "operator" and t0 - pd.Timedelta(hours=2) <= pd.Timestamp(r["committed_at"]) <= t1 + pd.Timedelta(minutes=5)]
    decs = by["decision"]
    lag = [(pd.Timestamp(d["committed_at"]) - pd.Timestamp(d["available_at"])).total_seconds() for d in decs]
    preds = {p["payload"]["decision_id"]: p["payload"] for p in by["prediction"]}
    decisions = [{"record_id": d["record_id"], "seq": d["seq"], **{k: d["payload"].get(k) for k in ("symbol", "bar_time", "signal", "action", "reason_code", "position_before")},
                  "bar_et": pd.Timestamp(d["payload"]["bar_time"]).tz_convert("America/New_York").strftime("%H:%M"), "available_at": d["available_at"], "committed_at": d["committed_at"],
                  "decision_lag_s": round(l, 2), "features": d["payload"].get("features"), "prediction": preds.get(d["record_id"]), "content_hash": d["content_hash"]}
                 for d, l in zip(decs, lag)]
    check_stats: dict = defaultdict(lambda: {"ran": 0, "failed": 0})
    vals: dict = defaultdict(list)
    checks_out = []
    for c in by["check"]:
        p = c["payload"]
        for s in p["checks"]:
            check_stats[s["name"]]["ran"] += 1
            check_stats[s["name"]]["failed"] += (not s["ok"])
            for k in ("half_spread_bp", "age_s", "dev_bp"):
                if s.get(k) is not None:
                    vals[f"{p['stage']}:{s['name']}:{k}"].append(s[k])
        checks_out.append({"seq": c["seq"], "at": c["committed_at"], **{k: p.get(k) for k in ("stage", "symbol", "side", "qty", "bar_time", "decision_id", "passed", "worst", "reason")}, "checks": p["checks"],
                           "plain": next((e["text"] for e in snap["events"] if e["seq"] == c["seq"]), None)})
    per_bar: dict = defaultdict(lambda: {"decisions": 0, "buy": 0, "sell": 0, "hold": 0})
    for d in decisions:
        b = per_bar[d["bar_et"]]
        b["decisions"] += 1
        b[d["action"].lower()] += 1
    per_stock = {}
    for s in snap["symbols"]:
        ds = [d for d in decisions if d["symbol"] == s]
        cl = [d["features"]["close"] for d in ds if d["features"]]
        tr = [e for e in snap["events"] if e["kind"] == "trade" and e["symbol"] == s]
        per_stock[s] = {"decisions": len(ds), "buys": sum(d["action"] == "BUY" for d in ds), "sells": sum(d["action"] == "SELL" for d in ds), "signal_long_bars": sum(1 for d in ds if d["signal"] == 1),
                        "first_close": cl[0] if cl else None, "last_close": cl[-1] if cl else None, "move_pct": ((cl[-1] / cl[0] - 1) * 100) if len(cl) > 1 else None,
                        "closed_trades": len(tr), "closed_net_usd": sum(t["net_usd"] for t in tr), "blocked_orders": sum(1 for c in checks_out if c["symbol"] == s and not c["passed"])}
    orders = [e for e in snap["events"] if e["kind"] == "order"]
    trades = [e for e in snap["events"] if e["kind"] == "trade"]
    held = Counter()
    for e in orders:
        held[e["symbol"]] += (1 if e["side"] == "BUY" else -1) if e.get("px") else 0
    blocked = [{"symbol": c["symbol"], "side": c["side"], "bar": c["bar_time"], "why": c["plain"],
                "failed_checks": [s["name"] for s in c["checks"] if not s["ok"]]} for c in checks_out if not c["passed"]]
    blocked_by_check = Counter(n for b in blocked for n in b["failed_checks"])
    problems = [e for e in snap["events"] if e["sev"] in ("warn", "bad")]
    lat = _stats([h["payload"].get("latency_ms") for h in by["health"] if h["payload"].get("stage") == "bar_processed"])
    return {
        "document": {"what": "Everything recorded and derived for one sandbox run", "generated_at": datetime.now(timezone.utc).isoformat(), "generator": "src/aise/runexport.py", "run_id": run_id,
                     "label": read_labels().get(run_id), "paper_only": True, "not_evidence_of_profit": True,
                     "how_to_read": "summary and learned first; then decisions, checks, orders, trades; raw_records points to the complete hash-chained log in logs/ (copied in only when exported with include_raw=True)"},
        "run": {"mode": run.get("mode"), "kind": snap["kind"], "dry_run": snap["dry"], "rule": run.get("config", {}).get("rule"), "rule_in_plain_english": snap["rule_text"], "config": run.get("config"),
                "watchlist": snap["symbols"], "first_record": raw[0]["committed_at"], "last_record": raw[-1]["committed_at"], "duration_minutes": round((t1 - t0).total_seconds() / 60, 1),
                "code_hash": raw[0]["code_hash"], "git": _git(), "declaration_hash": run.get("declaration_hash"), "how_it_ended": snap["halted"]},
        "summary": {"totals": snap["totals"], "pretend_money": {**snap["money"], "note": "1 share per trade, filled at the bar close, costs estimated from the measured spread table; open positions are not in realized"},
                    "open_positions_at_end": {s: n for s, n in held.items() if n > 0}, "per_bar": dict(per_bar), "per_stock": per_stock,
                    "audit_verdict": audit and audit["verdict"], "log_chain_ok": snap["log"]["chain_ok"], "records": snap["log"]["records"]},
        "learned": {
            "timing": {"decision_lag_seconds_after_bar_available": _stats(lag), "bar_processing_latency_ms": lat, "late_bars": snap["totals"]["late_bars"],
                       "note": "a bar becomes usable finalize_lag_s after it closes (see the run config; 30 s before 2026-11-05); lag is measured from that moment to the decision being logged"},
            "safety_layer": {"checks_ran_by_name": dict(check_stats), "orders_blocked": blocked, "blocked_by_check": dict(blocked_by_check),
                             "books_checks": {"ok": snap["totals"]["reconciles"] - snap["totals"]["reconcile_bad"], "mismatches": snap["totals"]["reconcile_bad"]}, "breakers_tripped": snap["totals"]["breakers"]},
            "prices_and_spreads_seen": {k: _stats(v) for k, v in vals.items()},
            "costs": {"estimated_cost_usd_total": snap["money"]["costs_usd"], "per_order": [{"symbol": o["symbol"], "side": o["side"], "px": o["px"], "cost_bp": o["cost_bp"], "cost_usd": o["cost_usd"], "estimated": o.get("cost_est")} for o in orders],
                      "note": "dry run: no real fills exist, so cost is the measured half-spread table; real paper fills are a lower bound on real-world cost"},
            "watchlist_eligibility_history": cons,
            "by_market_mood": _mood_summary(trades),
            "observations": [
                f"{snap['totals']['decisions']} decisions over {len(per_bar)} bars for {len(snap['symbols'])} stocks; {snap['totals']['buys']} buy and {snap['totals']['sells']} sell signals led to {len(orders)} orders and {len(trades)} finished trades.",
                f"Safety layer blocked {snap['totals']['checks_failed']} of {snap['totals']['checks']} order checks; {snap['totals']['reconciles']} end-of-bar books checks, {snap['totals']['reconcile_bad']} mismatches.",
                f"Independent audit: {audit['verdict'] if audit else 'not run'}; chain intact: {snap['log']['chain_ok']}; how it ended: {snap['halted'] or 'still running / no halt'}."]},
        "decisions": decisions, "checks": checks_out,
        "orders": [{**{k: e.get(k) for k in ("seq", "et", "symbol", "side", "qty", "px", "status", "dry", "reason", "cost_bp", "cost_usd", "cost_est", "decision_id")}, "plain": e["text"]} for e in orders],
        "trades": [{k: v for k, v in t.items() if k not in ("detail", "n")} for t in trades],
        "mistakes_and_problems": [{"seq": e["seq"], "et": e["et"], "kind": e["kind"], "severity": e["sev"], "text": e["text"], "reasons": e.get("reasons"), "evidence": e.get("evidence")} for e in problems],
        "reconciles": [{"seq": r["seq"], "at": r["committed_at"], "status": r["payload"]["status"], "context": r["payload"].get("context")} for r in by["reconcile"]],
        "operator_commands": cons, "health_events": [{"seq": h["seq"], "at": h["committed_at"], **h["payload"]} for h in by["health"] if h["payload"].get("stage") != "bar_processed"],
        "bar_processing": [{"seq": h["seq"], **{k: h["payload"].get(k) for k in ("bar_time", "symbols", "latency_ms", "deadline_missed", "halted")}} for h in by["health"] if h["payload"].get("stage") == "bar_processed"],
        "audit": audit,
        "integrity": {"events_jsonl_sha256": sha256_file(rd / "events.jsonl"), "records": len(raw), "head_hash": raw[-1]["content_hash"], "chain_ok": snap["log"]["chain_ok"]},
        "raw_records": raw}


def _mood_summary(trades: list[dict]) -> dict:
    """Closed trades grouped by the market mood they were bought in (description only; see declarations/REGIME_DEFINITION_2026-11-05.md)."""
    out: dict = {}
    for t in trades:
        m = ((t.get("regime") or {}).get("market")) or "unknown"
        c = out.setdefault(m, {"trades": 0, "net_usd": 0.0})
        c["trades"] += 1
        c["net_usd"] = round(c["net_usd"] + float(t["net_usd"]), 4)
    return out


def index_line(doc: dict) -> dict:
    """One flat, comparable row per run: what changed in the code, what happened, what was caught."""
    s, r, L = doc["summary"], doc["run"], doc["learned"]
    a = doc.get("audit") or {}
    return {"run_id": doc["document"]["run_id"], "generated_at": doc["document"]["generated_at"], "label": doc["document"].get("label"), "kind": r["kind"], "dry_run": r["dry_run"], "rule": r["rule"], "symbols": r["watchlist"],
            "git_commit": r["git"]["commit"], "uncommitted_files": r["git"]["uncommitted_files"], "code_hash": r["code_hash"][:16], "duration_min": r["duration_minutes"], "ended": r["how_it_ended"],
            "decisions": s["totals"]["decisions"], "buy_signals": s["totals"]["buys"], "sell_signals": s["totals"]["sells"], "orders": s["totals"]["orders"], "trades": len(doc["trades"]),
            "checks": s["totals"]["checks"], "checks_failed": s["totals"]["checks_failed"], "blocked_by_check": L["safety_layer"]["blocked_by_check"], "books_mismatches": s["totals"]["reconcile_bad"],
            "breakers": s["totals"]["breakers"], "problems": len(doc["mistakes_and_problems"]), "late_bars": s["totals"]["late_bars"],
            "decision_lag_median_s": (L["timing"]["decision_lag_seconds_after_bar_available"] or {}).get("median"), "decision_lag_max_s": (L["timing"]["decision_lag_seconds_after_bar_available"] or {}).get("max"),
            "bar_latency_ms_p90": (L["timing"]["bar_processing_latency_ms"] or {}).get("p90"), "pretend_net_usd": s["pretend_money"]["realized_net_usd"], "est_costs_usd": s["pretend_money"]["costs_usd"],
            "audit": a.get("verdict"), "audit_critical": (a.get("severity_counts") or {}).get("critical"), "audit_high": (a.get("severity_counts") or {}).get("high"),
            "market_mood_trades": {k: v["trades"] for k, v in doc["learned"].get("by_market_mood", {}).items()}, "audit_findings": sorted({f["check"] for f in a.get("findings", []) if f["severity"] in ("critical", "high", "medium")}), "chain_ok": s["log_chain_ok"], "records": s["records"]}


def export_run(run_id: str, root: Path = LOGS, out_dir: Optional[Path] = None, copy_to: Optional[Path] = None, include_raw: bool = False) -> Path:
    """Write run_history/<run_id>/results.json and refresh this run's line in run_history/index.jsonl (re-running replaces, never duplicates)."""
    doc = build(run_id, root)
    base = Path(out_dir) if out_dir else HISTORY
    d = base / run_id
    d.mkdir(parents=True, exist_ok=True)
    path = d / "results.json"
    # The hash-chained log under logs/<run_id>/ already holds every raw record, so copying it into every history file only wastes disk
    # (about 1.3 MB per run). By default the file keeps a pointer plus the hashes that prove which log it was built from.
    out_doc = doc if include_raw else {**{k: v for k, v in doc.items() if k != "raw_records"},
                                       "raw_records": {"omitted": True, "where": f"logs/{run_id}/events.jsonl", "records": len(doc["raw_records"]),
                                                       "events_jsonl_sha256": doc["integrity"]["events_jsonl_sha256"], "head_hash": doc["integrity"]["head_hash"],
                                                       "to_include": "export_run(run_id, include_raw=True)"}}
    path.write_text(json.dumps(out_doc, indent=1, default=str))
    idx = base / "index.jsonl"
    rows = [json.loads(l) for l in idx.read_text().splitlines() if l.strip()] if idx.exists() else []
    rows = [r for r in rows if r["run_id"] != run_id] + [index_line(doc)]
    idx.write_text("\n".join(json.dumps(r, default=str) for r in rows) + "\n")
    try:   # the mood ledger and report grow with every run, so the history is read by whoever designs the next experiment
        from . import regime_report

        regime_report.refresh(doc)
    except Exception as e:  # noqa: BLE001
        print("mood report not refreshed:", str(e)[:100])
    if copy_to:
        Path(copy_to).mkdir(parents=True, exist_ok=True)
        (Path(copy_to) / f"{run_id}_results.json").write_text(path.read_text())
    return path
