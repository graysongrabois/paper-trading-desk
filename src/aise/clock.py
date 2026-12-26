"""The simulation clock (R15.6).

Decision, cost, accounting and breaker code read time ONLY through a Clock
passed to them. Replay advances a SimClock by hand; live mode uses a WallClock
that is injected once by the live runner. A test scans the engine modules for
direct wall-clock calls.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

UTC = timezone.utc


class Clock:
    def now(self) -> datetime:  # pragma: no cover - interface
        raise NotImplementedError


class SimClock(Clock):
    """A clock that only moves when told to, never backwards."""

    def __init__(self, start: datetime):
        if start.tzinfo is None:
            raise ValueError("SimClock needs a timezone-aware start")
        self._now = start.astimezone(UTC)

    def now(self) -> datetime:
        return self._now

    def advance_to(self, t: datetime) -> None:
        t = t.astimezone(UTC)
        if t < self._now:
            raise ValueError(f"SimClock cannot move backwards: {self._now} -> {t}")
        self._now = t


class WallClock(Clock):
    """Only the live runner constructs this. Engine code never calls datetime.now itself."""

    def now(self) -> datetime:
        return datetime.now(tz=UTC)


def iso(t: Optional[datetime]) -> Optional[str]:
    if t is None:
        return None
    return t.astimezone(UTC).isoformat().replace("+00:00", "Z")
