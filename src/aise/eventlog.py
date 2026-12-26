"""Append-only, hash-chained JSONL event log (R5.2, R8.1, R8.5, R16.1).

One file per run: logs/<run_id>/events.jsonl. Each record carries prev_hash of
the previous record; the reader verifies the chain. A write failure raises, so
"no log, no trade" can be enforced by the caller (R17.4).
"""
from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator, Optional

from .clock import Clock
from .hashing import canonical_json, code_hash as _code_hash
from .paths import LOGS
from .schema import make_record, verify_record


class LogWriteError(RuntimeError):
    pass


class EventLog:
    def __init__(
        self,
        run_id: str,
        clock: Clock,
        *,
        root: Path = LOGS,
        config_hash: str = "",
        data_snapshot_hash: str = "",
        code_hash_value: Optional[str] = None,
        fsync: bool = True,
    ):
        self.run_id = run_id
        self.clock = clock
        self.dir = root / run_id
        self.dir.mkdir(parents=True, exist_ok=True)
        self.path = self.dir / "events.jsonl"
        self.config_hash = config_hash
        self.data_snapshot_hash = data_snapshot_hash
        self.code_hash = code_hash_value if code_hash_value is not None else _code_hash()
        self.fsync = fsync
        self._seq, self._prev_hash = self._resume()
        self._fh = open(self.path, "a", encoding="utf-8")
        self.failed = False

    def _resume(self) -> tuple[int, str]:
        seq, prev = 0, ""
        if self.path.exists():
            for rec in read_log(self.path, verify=False):
                seq = rec["seq"] + 1
                prev = rec["content_hash"]
        return seq, prev

    def write(
        self,
        record_type: str,
        payload: dict[str, Any],
        *,
        event_time: Optional[datetime] = None,
        available_at: Optional[datetime] = None,
        trial_id: Optional[str] = None,
    ) -> dict[str, Any]:
        now = self.clock.now()
        rec = make_record(
            record_type,
            payload,
            run_id=self.run_id,
            trial_id=trial_id,
            event_time=event_time or now,
            available_at=available_at or now,
            committed_at=now,
            code_hash=self.code_hash,
            config_hash=self.config_hash,
            data_snapshot_hash=self.data_snapshot_hash,
            prev_hash=self._prev_hash,
            seq=self._seq,
        )
        line = canonical_json(rec) + "\n"
        try:
            self._fh.write(line)
            self._fh.flush()
            if self.fsync:
                os.fsync(self._fh.fileno())
        except Exception as e:  # noqa: BLE001
            self.failed = True
            raise LogWriteError(str(e)) from e
        self._seq += 1
        self._prev_hash = rec["content_hash"]
        return rec

    def close(self) -> None:
        try:
            self._fh.close()
        except Exception:  # noqa: BLE001
            pass


def read_log(path: Path, verify: bool = True) -> Iterator[dict[str, Any]]:
    prev = ""
    with open(path, "r", encoding="utf-8") as f:
        for i, line in enumerate(f):
            line = line.strip()
            if not line:
                continue
            rec = json.loads(line)
            if verify:
                if not verify_record(rec):
                    raise ValueError(f"{path}: content hash mismatch at seq {rec.get('seq')} (line {i + 1})")
                if rec["prev_hash"] != prev:
                    raise ValueError(f"{path}: hash chain broken at seq {rec.get('seq')} (line {i + 1})")
                prev = rec["content_hash"]
            yield rec


def verify_chain(path: Path) -> int:
    """Return the number of valid records; raise on the first break."""
    n = 0
    for _ in read_log(path, verify=True):
        n += 1
    return n
