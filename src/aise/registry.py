"""Append-only trial registry in SQLite (R5.1, R5.2, R5.3, R8.2).

Tables: runs, trials, declarations, snapshots, looks (sealed-sample looks),
ledger (design-data ledger, R16.7). UPDATE and DELETE raise via triggers.
Daily return series live as Parquet next to the database (registry/returns/).
"""
from __future__ import annotations

import json
import platform
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import numpy as np
import pandas as pd

from .hashing import canonical_json, sha256_file, sha256_json
from .paths import REGISTRY

_DDL = """
CREATE TABLE IF NOT EXISTS declarations (
  name TEXT PRIMARY KEY, sha256 TEXT NOT NULL, declared_at TEXT NOT NULL, path TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS runs (
  run_id TEXT PRIMARY KEY, mode TEXT NOT NULL, track TEXT, tag TEXT NOT NULL, started_at TEXT NOT NULL,
  code_hash TEXT NOT NULL, config_hash TEXT NOT NULL, data_snapshot_hash TEXT, declaration_hash TEXT,
  libraries TEXT NOT NULL, seed INTEGER, config TEXT NOT NULL, note TEXT);
CREATE TABLE IF NOT EXISTS trials (
  trial_id TEXT PRIMARY KEY, run_id TEXT NOT NULL, k_index INTEGER NOT NULL, family TEXT NOT NULL,
  rule_id TEXT NOT NULL, params TEXT NOT NULL, track TEXT NOT NULL, cost_multiplier REAL NOT NULL,
  delay_bars INTEGER NOT NULL, criterion TEXT NOT NULL, rationale TEXT, tag TEXT NOT NULL,
  window_start TEXT, window_end TEXT, status TEXT NOT NULL, returns_path TEXT, summary TEXT,
  created_at TEXT NOT NULL, FOREIGN KEY(run_id) REFERENCES runs(run_id));
CREATE TABLE IF NOT EXISTS snapshots (
  manifest_hash TEXT PRIMARY KEY, name TEXT NOT NULL, vendor TEXT NOT NULL, retrieved_at TEXT NOT NULL,
  rows INTEGER, files TEXT NOT NULL, params TEXT, filters TEXT, note TEXT);
CREATE TABLE IF NOT EXISTS looks (
  look_id INTEGER PRIMARY KEY AUTOINCREMENT, who TEXT NOT NULL, candidates TEXT NOT NULL,
  justification TEXT NOT NULL, opened_at TEXT NOT NULL, result TEXT);
CREATE TABLE IF NOT EXISTS ledger (
  entry_id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL, who TEXT NOT NULL, what TEXT NOT NULL,
  periods TEXT, symbols TEXT, slices TEXT, motivates TEXT, counts_as_trial INTEGER NOT NULL DEFAULT 0);
"""

_TRIGGERS = """
CREATE TRIGGER IF NOT EXISTS no_update_{t} BEFORE UPDATE ON {t} BEGIN SELECT RAISE(ABORT, 'append-only: {t}'); END;
CREATE TRIGGER IF NOT EXISTS no_delete_{t} BEFORE DELETE ON {t} BEGIN SELECT RAISE(ABORT, 'append-only: {t}'); END;
"""


def _now() -> str:
    return datetime.now(tz=timezone.utc).isoformat().replace("+00:00", "Z")


def library_versions() -> dict[str, str]:
    import duckdb, pyarrow, scipy  # noqa: E401

    return {
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "numpy": np.__version__,
        "pandas": pd.__version__,
        "pyarrow": pyarrow.__version__,
        "duckdb": duckdb.__version__,
        "scipy": scipy.__version__,
    }


class Registry:
    def __init__(self, root: Path = REGISTRY):
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / "returns").mkdir(exist_ok=True)
        self.db = self.root / "registry.sqlite"
        self.con = sqlite3.connect(self.db)
        self.con.executescript(_DDL)
        for t in ("declarations", "runs", "trials", "snapshots", "looks", "ledger"):
            self.con.executescript(_TRIGGERS.format(t=t))
        self.con.commit()

    # ----- declarations -----
    def declare(self, name: str, path: Path) -> str:
        h = sha256_file(path)
        row = self.con.execute("SELECT sha256 FROM declarations WHERE name=?", (name,)).fetchone()
        if row:
            if row[0] != h:
                raise RuntimeError(
                    f"declaration {name} changed since it was frozen ({row[0][:12]} -> {h[:12]}); "
                    "record a change and declare under a new name"
                )
            return h
        self.con.execute("INSERT INTO declarations VALUES (?,?,?,?)", (name, h, _now(), str(path)))
        self.con.commit()
        return h

    def declaration_hash(self, name: str) -> Optional[str]:
        row = self.con.execute("SELECT sha256 FROM declarations WHERE name=?", (name,)).fetchone()
        return row[0] if row else None

    # ----- runs -----
    def add_run(self, run_id: str, *, mode: str, track: Optional[str], tag: str, code_hash: str,
                config: dict[str, Any], data_snapshot_hash: Optional[str] = None,
                declaration_hash: Optional[str] = None, seed: Optional[int] = None, note: str = "") -> str:
        config_hash = sha256_json(config)
        self.con.execute(
            "INSERT INTO runs VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (run_id, mode, track, tag, _now(), code_hash, config_hash, data_snapshot_hash, declaration_hash,
             canonical_json(library_versions()), seed, canonical_json(config), note),
        )
        self.con.commit()
        return config_hash

    # ----- trials -----
    def next_k(self, track: str) -> int:
        row = self.con.execute("SELECT COALESCE(MAX(k_index),0) FROM trials WHERE track=?", (track,)).fetchone()
        return int(row[0]) + 1

    def count_trials(self, track: str, tag: Optional[str] = None) -> int:
        if tag:
            return self.con.execute("SELECT COUNT(*) FROM trials WHERE track=? AND tag=?", (track, tag)).fetchone()[0]
        return self.con.execute("SELECT COUNT(*) FROM trials WHERE track=?", (track,)).fetchone()[0]

    def add_trial(self, trial_id: str, *, run_id: str, family: str, rule_id: str, params: dict[str, Any],
                  track: str, cost_multiplier: float, delay_bars: int, criterion: str, rationale: str,
                  tag: str, window_start: str, window_end: str, status: str,
                  daily_returns: Optional[pd.Series] = None, summary: Optional[dict[str, Any]] = None,
                  k_max: int = 300) -> int:
        k = self.next_k(track)
        if k > k_max:
            raise RuntimeError(f"trial budget exhausted for track {track}: K_max={k_max} (R12.2); write up the null")
        returns_path = None
        if daily_returns is not None:
            returns_path = str(self.root / "returns" / f"{trial_id}.parquet")
            df = pd.DataFrame({"date": pd.to_datetime(daily_returns.index), "net_return": daily_returns.values.astype("float64")})
            df.to_parquet(returns_path, compression="zstd", index=False)
        self.con.execute(
            "INSERT INTO trials VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (trial_id, run_id, k, family, rule_id, canonical_json(params), track, float(cost_multiplier), int(delay_bars),
             criterion, rationale, tag, window_start, window_end, status, returns_path,
             canonical_json(summary or {}), _now()),
        )
        self.con.commit()
        return k

    def trials(self, track: Optional[str] = None) -> pd.DataFrame:
        q = "SELECT * FROM trials" + (" WHERE track=?" if track else "")
        df = pd.read_sql_query(q, self.con, params=(track,) if track else None)
        return df

    def returns_matrix(self, trial_ids: list[str]) -> pd.DataFrame:
        cols = {}
        for tid in trial_ids:
            row = self.con.execute("SELECT returns_path FROM trials WHERE trial_id=?", (tid,)).fetchone()
            if row and row[0]:
                s = pd.read_parquet(row[0]).set_index("date")["net_return"]
                cols[tid] = s
        return pd.DataFrame(cols)

    # ----- snapshots -----
    def add_snapshot(self, manifest_hash: str, *, name: str, vendor: str, rows: int, files: dict[str, str],
                     params: dict[str, Any], filters: dict[str, Any], note: str = "") -> None:
        if self.con.execute("SELECT 1 FROM snapshots WHERE manifest_hash=?", (manifest_hash,)).fetchone():
            return
        self.con.execute("INSERT INTO snapshots VALUES (?,?,?,?,?,?,?,?,?)",
                         (manifest_hash, name, vendor, _now(), rows, canonical_json(files), canonical_json(params),
                          canonical_json(filters), note))
        self.con.commit()

    # ----- sealed looks & ledger -----
    def looks(self) -> int:
        return self.con.execute("SELECT COUNT(*) FROM looks").fetchone()[0]

    def add_look(self, who: str, candidates: list[str], justification: str, result: str = "") -> None:
        self.con.execute("INSERT INTO looks (who,candidates,justification,opened_at,result) VALUES (?,?,?,?,?)",
                         (who, canonical_json(candidates), justification, _now(), result))
        self.con.commit()

    def ledger_add(self, who: str, what: str, *, periods: str = "", symbols: str = "", slices: str = "",
                   motivates: str = "", counts_as_trial: bool = False) -> None:
        self.con.execute("INSERT INTO ledger (at,who,what,periods,symbols,slices,motivates,counts_as_trial) VALUES (?,?,?,?,?,?,?,?)",
                         (_now(), who, what, periods, symbols, slices, motivates, int(counts_as_trial)))
        self.con.commit()

    def close(self) -> None:
        self.con.close()
