"""When a changed drive is due for its next backup."""

from __future__ import annotations

import time
from datetime import datetime

# Back up once changes stop for this long.
SETTLE_SECONDS = 10 * 60
# Leave at least this long between two backups of a busy drive.
MINIMUM_INTERVAL_SECONDS = 60 * 60
# How often a loop looks for changes in memory. It sends no database command.
LOOK_INTERVAL_SECONDS = 15
FIRST_RETRY_SECONDS = 30
MAXIMUM_RETRY_SECONDS = 60 * 60


def retry_seconds(attempts: int) -> int:
    """Wait longer after each failure in a row, up to an hour."""
    return min(MAXIMUM_RETRY_SECONDS, FIRST_RETRY_SECONDS * 2 ** min(attempts - 1, 10))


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

    def due(self, current, saved, last_backup_at: float, now: float) -> bool:
        """Return whether ``current`` should replace the backup of ``saved``.

        Changes must settle first, but steady activity delays a backup by no
        more than the minimum interval.
        """
        tick = self._clock()
        if current == saved:
            self._seen, self._unsaved = current, False
            return False
        if not self._unsaved:
            self._unsaved, self._unsaved_since = True, tick
        if current != self._seen:
            self._seen, self._changed_at = current, tick
        # A clock set back must not postpone backups until it catches up.
        if 0 <= now - last_backup_at < MINIMUM_INTERVAL_SECONDS:
            return False
        return (
            tick - self._changed_at >= SETTLE_SECONDS
            or tick - self._unsaved_since >= MINIMUM_INTERVAL_SECONDS
        )
