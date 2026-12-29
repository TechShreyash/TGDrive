"""When a changed drive is due for its next backup."""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import datetime

# Back up once changes stop for this long.
SETTLE_SECONDS = 10 * 60
# Leave at least this long between two backups of a busy drive.
MINIMUM_INTERVAL_SECONDS = 15 * 60
# A backup reads the whole catalog, so a larger drive waits longer: up to an hour
# while a backup uses less than 1 % of one processor core, and beyond that as long
# as it needs to stay at about 5 %.
USUAL_INTERVAL_SECONDS = 60 * 60
WORK_TO_USUAL_INTERVAL = 120
WORK_TO_INTERVAL = 20
# Other work follows a start, and often another restart. Nothing is due before.
QUIET_START_SECONDS = 5 * 60
# How often a loop looks for changes in memory. It sends no database command.
LOOK_INTERVAL_SECONDS = 15
# Telegram asks for at most about a day. A saved time that is further away was
# written while the server's clock was wrong, and must not stop backups until then.
LONGEST_WAIT_SECONDS = 2 * 24 * 60 * 60
FIRST_RETRY_SECONDS = 30
MAXIMUM_RETRY_SECONDS = 60 * 60


def retry_seconds(attempts: int) -> int:
    """Wait longer after each failure in a row, up to an hour."""
    return min(MAXIMUM_RETRY_SECONDS, FIRST_RETRY_SECONDS * 2 ** min(attempts - 1, 10))


def seconds_until(moment: float | None, now: float) -> float:
    """Return how long a saved time asks to wait, or 0 when it is over."""
    left = (moment or 0) - now
    return left if 0 < left <= LONGEST_WAIT_SECONDS else 0.0


def interval_after(work_seconds: float) -> float:
    """Return how long to wait after a backup that took this processor time."""
    return max(
        MINIMUM_INTERVAL_SECONDS,
        min(USUAL_INTERVAL_SECONDS, WORK_TO_USUAL_INTERVAL * work_seconds),
        WORK_TO_INTERVAL * work_seconds,
    )


def outdated(created_at, work_seconds: float, now: float) -> bool:
    """Return whether an unsent backup is so old that a new one is due anyway."""
    return not 0 <= now - timestamp(created_at) < interval_after(work_seconds)


def timed[**P, T](
    function: Callable[P, T], *args: P.args, **kwargs: P.kwargs
) -> tuple[T, float]:
    """Return the result and the processor time this thread used for it."""
    started = time.thread_time()
    result = function(*args, **kwargs)
    return result, time.thread_time() - started


def timestamp(value) -> float:
    """Return a saved ISO time in seconds, or 0 when there is none."""
    if not value:
        return 0.0
    try:
        return datetime.fromisoformat(value).timestamp()
    except TypeError, ValueError, OverflowError, OSError:
        return 0.0


class ChangeSchedule:
    """Watch the drive's revision in memory; it never asks the database."""

    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._seen: object = None
        self._changed_at = self._unsaved_since = 0.0
        self._unsaved = False

    def due(
        self,
        current,
        saved,
        last_backup_at: float,
        now: float,
        interval: float = MINIMUM_INTERVAL_SECONDS,
    ) -> bool:
        """Return whether ``current`` should replace the backup of ``saved``.

        ``interval`` must have passed since the last backup. Changes must also
        settle, but steady activity delays a backup by no more than the interval,
        and never by more than an hour.
        """
        tick = self._clock()
        if current == saved:
            self._seen, self._unsaved = current, False
            return False
        if not self._unsaved:
            self._unsaved, self._unsaved_since = True, tick
        if current != self._seen:
            # Changes that the first look finds are from before it.
            settled = SETTLE_SECONDS if self._seen is None else 0
            self._seen, self._changed_at = current, tick - settled
        # A clock set back must not postpone backups until it catches up.
        if 0 <= now - last_backup_at < interval:
            return False
        return (
            tick - self._changed_at >= SETTLE_SECONDS
            or tick - self._unsaved_since >= min(interval, USUAL_INTERVAL_SECONDS)
        )
