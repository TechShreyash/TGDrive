"""Backups follow changes after they settle, and at most every 15 minutes."""

from __future__ import annotations

from datetime import UTC, datetime
from itertools import pairwise

from tgdrive.recovery.schedule import (
    MINIMUM_INTERVAL_SECONDS,
    SETTLE_SECONDS,
    ChangeSchedule,
    interval_after,
    timestamp,
)


class Drive:
    """One fake clock drives both the monotonic and the wall time."""

    def __init__(self):
        self.now = 1_000_000.0
        self.schedule = ChangeSchedule(clock=lambda: self.now)
        self.last_backup = 0.0

    def due(self, current, saved):
        return self.schedule.due(current, saved, self.last_backup, self.now)


def test_backup_waits_until_changes_settle():
    drive = Drive()
    assert not drive.due(1, 1)
    assert not drive.due(2, 1)
    drive.now += 60
    assert not drive.due(3, 1), "A new change starts the wait again"
    drive.now += SETTLE_SECONDS - 1
    assert not drive.due(3, 1)
    drive.now += 1
    assert drive.due(3, 1)
    assert not drive.due(3, 3)


def test_changes_from_before_a_start_do_not_settle_again():
    """The first look comes minutes after the start."""
    drive = Drive()
    drive.last_backup = drive.now - MINIMUM_INTERVAL_SECONDS + 60
    assert not drive.due(2, 1), "The time between two backups still counts"
    drive.now += 60
    assert drive.due(2, 1)
    assert not drive.due(3, 1), "A new change settles as usual"


def test_time_between_backups_follows_the_size_of_the_drive():
    """``work`` is the processor time of the last backup, in seconds."""
    minutes = {work: interval_after(work) / 60 for work in (0, 7.5, 15, 30, 180, 257)}
    assert minutes == {0: 15, 7.5: 15, 15: 30, 30: 60, 180: 60, 257: 257 / 3}


def test_steady_changes_are_saved_about_every_fifteen_minutes():
    drive = Drive()
    saved, backups = 0, []
    assert not drive.due(0, 0)
    for revision in range(1, 3 * 3600 // 30):
        drive.now += 30
        if drive.due(revision, saved):
            saved, drive.last_backup = revision, drive.now
            backups.append(drive.now)
    pauses = {after - before for before, after in pairwise(backups)}
    assert pauses == {MINIMUM_INTERVAL_SECONDS} and len(backups) == 11


def test_recent_backup_delays_the_next_one_but_a_clock_set_back_does_not():
    drive = Drive()
    drive.last_backup = drive.now - 60
    assert not drive.due(1, 1)
    assert not drive.due(2, 1)
    drive.now += SETTLE_SECONDS
    assert not drive.due(2, 1)
    drive.now += MINIMUM_INTERVAL_SECONDS
    assert drive.due(2, 1)

    drive = Drive()
    drive.last_backup = drive.now + 7200
    assert not drive.due(1, 1)
    assert not drive.due(2, 1)
    drive.now += SETTLE_SECONDS
    assert drive.due(2, 1)


def test_saved_times_are_read_without_trusting_them():
    moment = datetime(2026, 12, 27, tzinfo=UTC)
    assert timestamp(moment.isoformat()) == moment.timestamp()
    assert timestamp(None) == timestamp("") == timestamp("yesterday") == 0
    assert timestamp(12) == 0
