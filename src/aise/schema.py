"""Event schema v1 (R16.1). See declarations/EVENT_SCHEMA.md.

A record is a plain dict with a fixed envelope; `make_record` fills the
envelope, validates the type-specific payload keys, and computes the content
hash. Records are immutable once written (eventlog.py).
"""
from __future__ import annotations

import os
import time
from datetime import datetime
from typing import Any, Optional

from . import SCHEMA_VERSION
from .clock import iso
from .hashing import sha256_json

RECORD_TYPES: dict[str, set[str]] = {
    "run": {"mode", "track", "config", "declaration_hash", "tag"},
    "trial": {"family", "rule_id", "params", "track", "cost_multiplier", "delay_bars", "criterion", "rationale", "k_index", "tag"},
    "decision": {"symbol", "bar_time", "signal", "action", "reason_code"},
    "prediction": {"decision_id", "expected_move_bp", "horizon_bars", "horizon_end"},
    "outcome": {"decision_id", "horizon_bars", "gross_bp", "net_bp"},
    "execution": {"decision_id", "side", "qty", "order_type", "status", "tag"},
    "health": {"stage"},
    "change": {"what", "motivated_by", "counts_as_trial"},
    "operator": {"command", "who"},
    "breaker": {"name", "threshold", "observed", "action_taken"},
    "revision": {"symbol", "bar_time", "old", "new"},
    "data_snapshot": {"name", "vendor", "files", "manifest_hash"},
    "gate": {"symbol", "check", "passed"},
    "sealed_access": {"who", "candidates", "justification"},
    "check": {"stage", "passed", "checks"},          # order integrity guard (pre_trade / post_trade)
    "reconcile": {"status", "engine", "broker"},     # engine vs book vs broker
    "audit": {"finding", "severity"},                # independent auditor findings
}

REASON_CODES = {"SIGNAL", "NO_SIGNAL", "COST_GATE", "RISK_LIMIT", "BREAKER", "DEADLINE_MISS", "SESSION_CLOSE", "WATCHLIST", "EXIT_RULE", "HOLD_PERIOD",
                "MID_HOLD_NO_ENTRY"}   # live only: the rule is long but the signal did not flip 0 -> 1 on this bar (EVENT_SCHEMA_ADDENDUM_2026-11-07)
TAGS = {"exploratory", "confirmatory", "TEST", "SANDBOX", "EVAL", "AUDIT"}


class SchemaError(ValueError):
    pass


_counter = 0


def new_id(record_type: str, t: Optional[datetime] = None) -> str:
    """Permanent id: type + ns timestamp + process + counter. Monotone within a process."""
    global _counter
    _counter += 1
    stamp = int((t.timestamp() if t else time.time()) * 1e9)
    return f"{record_type}_{stamp:020d}_{os.getpid():06d}_{_counter:08d}"


def make_record(
    record_type: str,
    payload: dict[str, Any],
    *,
    run_id: str,
    event_time: datetime,
    available_at: datetime,
    committed_at: datetime,
    trial_id: Optional[str] = None,
    code_hash: str = "",
    config_hash: str = "",
    data_snapshot_hash: str = "",
    prev_hash: str = "",
    seq: int = -1,
) -> dict[str, Any]:
    if record_type not in RECORD_TYPES:
        raise SchemaError(f"unknown record_type {record_type!r}")
    missing = RECORD_TYPES[record_type] - set(payload)
    if missing:
        raise SchemaError(f"{record_type} payload missing {sorted(missing)}")
    if record_type == "decision" and payload["reason_code"] not in REASON_CODES:
        raise SchemaError(f"bad reason_code {payload['reason_code']!r}")
    if available_at > committed_at and record_type in {"decision", "prediction", "execution", "operator", "breaker"}:
        # a decision cannot be committed before its inputs were available
        raise SchemaError(f"{record_type}: available_at {available_at} is after committed_at {committed_at}")
    rec = {
        "schema_version": SCHEMA_VERSION,
        "record_type": record_type,
        "record_id": new_id(record_type, committed_at),
        "seq": seq,
        "run_id": run_id,
        "trial_id": trial_id,
        "code_hash": code_hash,
        "config_hash": config_hash,
        "data_snapshot_hash": data_snapshot_hash,
        "event_time": iso(event_time),
        "available_at": iso(available_at),
        "committed_at": iso(committed_at),
        "prev_hash": prev_hash,
        "payload": payload,
    }
    rec["content_hash"] = sha256_json(rec)
    return rec


def verify_record(rec: dict[str, Any]) -> bool:
    body = {k: v for k, v in rec.items() if k != "content_hash"}
    return sha256_json(body) == rec.get("content_hash")
