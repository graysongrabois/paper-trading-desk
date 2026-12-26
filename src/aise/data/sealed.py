"""The sealed sample and its gatekeeper (R4.3, R1.4, R12.3f).

Bars dated on or after SEALED_START live under sealed/, which is chmod 000 after
ingest. The research loader (`loader.py`) never touches sealed/ and refuses any
request whose window crosses SEALED_START. `Gatekeeper.open_once` is the only
reader: it records the look in the registry and refuses a second look.
"""
from __future__ import annotations

import os
import stat
from contextlib import contextmanager
from pathlib import Path

import pandas as pd

from ..paths import SEALED
from ..registry import Registry


class SealedAccessError(PermissionError):
    pass


def lock(path: Path = SEALED) -> None:
    if not path.exists():
        return
    for root, dirs, files in os.walk(path, topdown=False):
        for f in files:
            os.chmod(os.path.join(root, f), 0)
        for d in dirs:
            os.chmod(os.path.join(root, d), 0)
    os.chmod(path, 0)


def _unlock(path: Path = SEALED) -> None:
    os.chmod(path, stat.S_IRWXU)
    for root, dirs, files in os.walk(path):
        for d in dirs:
            os.chmod(os.path.join(root, d), stat.S_IRWXU)
        for f in files:
            os.chmod(os.path.join(root, f), stat.S_IRUSR | stat.S_IWUSR)


def is_locked(path: Path = SEALED) -> bool:
    return path.exists() and not os.access(path, os.R_OK)


class Gatekeeper:
    """The one allowed look. `max_looks` is 1 by declaration."""

    def __init__(self, registry: Registry, max_looks: int = 1, path: Path = SEALED):
        self.registry = registry
        self.max_looks = max_looks
        self.path = path

    @contextmanager
    def open_once(self, who: str, candidates: list[str], justification: str):
        if self.registry.looks() >= self.max_looks:
            raise SealedAccessError(f"the sealed sample has already been opened {self.registry.looks()} time(s); no second look (R4.3)")
        if not candidates:
            raise SealedAccessError("no candidates named; the sealed sample is opened only for rules that passed everything else")
        if len(justification.strip()) < 20:
            raise SealedAccessError("justification too short")
        self.registry.add_look(who, candidates, justification)
        _unlock(self.path)
        try:
            yield self.path
        finally:
            lock(self.path)


def load_sealed_bars(path_root: Path, symbol: str, track: str) -> pd.DataFrame:
    """Only callable inside Gatekeeper.open_once (the directory is unreadable otherwise)."""
    p = path_root / "bars" / track / f"{symbol}.parquet"
    if not p.exists():
        return pd.DataFrame()
    return pd.read_parquet(p)
