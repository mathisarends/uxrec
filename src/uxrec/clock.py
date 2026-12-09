"""The session clock.

Every record carries ``t``: milliseconds since session start. The recorder owns
that clock and fixes ``t = 0`` at the instant it starts the capture process.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Self


@dataclass(frozen=True, slots=True)
class SessionClock:
    """Maps recorder, page and CDP timestamps onto one session time axis."""

    wall_ms: float
    """Wall-clock time at ``t = 0``, in milliseconds since the Unix epoch."""

    perf_ns: int
    """``time.perf_counter_ns()`` at ``t = 0``."""

    @classmethod
    def start(cls) -> Self:
        return cls(wall_ms=time.time() * 1000.0, perf_ns=time.perf_counter_ns())

    def now(self) -> int:
        """Session time of this instant, from the monotonic clock."""
        return round((time.perf_counter_ns() - self.perf_ns) / 1_000_000)

    def from_epoch_ms(self, epoch_ms: float) -> int:
        """Session time of a page timestamp.

        Pages stamp events with ``performance.timeOrigin + performance.now()``,
        which is milliseconds since the Unix epoch.
        """
        return round(epoch_ms - self.wall_ms)

    def from_epoch_s(self, epoch_s: float) -> int:
        """Session time of a CDP wall-clock timestamp (seconds since the epoch)."""
        return round(epoch_s * 1000.0 - self.wall_ms)
