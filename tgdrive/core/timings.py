"""Small thread-safe timing records for the Performance page."""

from __future__ import annotations

import threading
import time
from collections import deque
from collections.abc import Callable
from typing import TypedDict

WINDOW_MINUTES = 5


class TimingSummary(TypedDict):
    count: int
    average_ms: float
    max_ms: float


class RecentTimings:
    """Count, average and worst duration over the last five minutes."""

    def __init__(self, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        # One [minute, count, total seconds, worst seconds] row per minute.
        self._minutes: deque[list[float]] = deque(maxlen=WINDOW_MINUTES)

    def add(self, seconds: float) -> None:
        minute = self._clock() // 60
        with self._lock:
            if not self._minutes or self._minutes[-1][0] != minute:
                self._minutes.append([minute, 0, 0.0, 0.0])
            row = self._minutes[-1]
            row[1] += 1
            row[2] += seconds
            row[3] = max(row[3], seconds)

    def snapshot(self) -> TimingSummary:
        oldest = self._clock() // 60 - WINDOW_MINUTES
        with self._lock:
            rows = [row for row in self._minutes if row[0] > oldest]
            count = int(sum(row[1] for row in rows))
            total = sum(row[2] for row in rows)
            worst = max((row[3] for row in rows), default=0.0)
        return {
            "count": count,
            "average_ms": round(total / count * 1000, 3) if count else 0.0,
            "max_ms": round(worst * 1000, 3),
        }
