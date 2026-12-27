"""Channel-wide gap between sent messages, learned from Telegram's FloodWaits."""

from __future__ import annotations

import time
from collections.abc import Callable

# Shortest gap, as a share of the starting gap, however many bots there are.
MIN_SHARE = 0.25
# Slowest gap after repeated FloodWaits, in starting gaps.
MAX_SHARE = 4.0
# Accepted messages before the gap shrinks once.
STEP_SENDS = 10
STEP_FACTOR = 0.8
# How long a gap that caused a FloodWait stays off limits.
MEMORY_SECONDS = 3600.0


class SendPace:
    """Start at one message per ``interval`` and speed up while Telegram accepts it.

    Telegram asks each bot to send about one message per second to one chat, so
    the gap never drops below the share of one bot. A FloodWait doubles the gap
    and keeps it above the gap that caused the wait for an hour.
    """

    def __init__(
        self, interval: float, *, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self.start = max(0.0, interval)
        self.interval = self.start
        self._clock = clock
        self._accepted = 0
        self._limit = 0.0
        self._limit_until = 0.0

    def sent(self, bots: int) -> None:
        self._accepted += 1
        if self._accepted < STEP_SENDS:
            return
        self._accepted = 0
        floor = self.start * max(MIN_SHARE, 1 / max(1, bots))
        if self._clock() < self._limit_until:
            floor = max(floor, self._limit)
        self.interval = max(floor, self.interval * STEP_FACTOR)

    def flooded(self) -> None:
        self._accepted = 0
        self._limit = min(self.start, self.interval * 1.5)
        self._limit_until = self._clock() + MEMORY_SECONDS
        self.interval = min(self.start * MAX_SHARE, max(self.start, self.interval * 2))
