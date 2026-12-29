"""The slow checks that prove files and the newest backup are really there."""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from tests.recovery.test_main_channel_backup import CHANNEL, Channel, installation
from tests.support.recovery_fixtures import settings as recovery_settings
from tgdrive.core import encryption
from tgdrive.recovery import storage_check
from tgdrive.recovery.backup import BackupError
from tgdrive.recovery.storage_check import (
    LONGEST_PAUSE_SECONDS,
    PAUSE_AFTER_RESTORE_SECONDS,
    PAUSE_SECONDS,
    StorageCheck,
)


class Files(Channel):
    """A channel that also holds file parts, read up to 100 at a time."""

    def __init__(self):
        super().__init__()
        self.parts: dict[int, int] = {}
        self.reads: list[list[int]] = []
        self.on_read = None

    async def get_messages(self, _channel, *, message_ids):
        if isinstance(message_ids, int):
            return await super().get_messages(_channel, message_ids=message_ids)
        assert _channel == CHANNEL and len(message_ids) <= 100
        self.reads.append(message_ids)
        result = [
            SimpleNamespace(id=row, document=SimpleNamespace(file_size=self.parts[row]))
            if row in self.parts
            else None
            for row in message_ids
        ]
        if self.on_read:
            self.on_read()
        return result


@pytest.fixture
def channel():
    return Files()


@pytest.fixture
def drive(tmp_path, channel, monkeypatch):
    monkeypatch.setattr(storage_check, "FILES_PER_STEP", 2)
    encryption.configure(recovery_settings(tmp_path).encryption_key)
    result = installation(tmp_path / "one", channel)
    for number in range(5):
        result.store.add_file("/", f"file {number}.bin", 1000 + number, 10 + number)
        channel.parts[1000 + number] = 10 + number
    # The test of the pinned backup has its own tests below.
    set_test(result, ok=True, age=timedelta())
    yield result
    result.store.close()


def set_test(drive, *, ok, age):
    checked = (datetime.now(UTC) - age).isoformat()
    drive.replica.journal.set("restore_test", {"ok": ok, "checked_at": checked})


async def finish(check, store):
    """Run a whole round and return the pauses between its steps."""
    pauses = [await check.step(store)]
    while pauses[-1] != LONGEST_PAUSE_SECONDS:
        pauses.append(await check.step(store))
        assert len(pauses) < 50
    return pauses


async def test_missing_files_are_listed_by_name(drive, channel):
    del channel.parts[1001]
    channel.parts[1003] = 999
    pauses = await finish(StorageCheck(drive.service), drive.store)
    assert set(pauses[:-1]) == {PAUSE_SECONDS}
    shown = drive.replica.status()["missing_files"]
    assert shown["count"] == 2 and shown["complete"] and shown["checked_at"]
    assert {(row["name"], row["reason"]) for row in shown["files"]} == {
        ("file 1.bin", "missing"),
        ("file 3.bin", "changed"),
    }
    # Listing a file changes nothing about it.
    assert len(list(drive.backend.db.nodes.find({"kind": "file"}))) == 5


async def test_finished_round_sends_nothing_for_a_week(drive, channel):
    check = StorageCheck(drive.service)
    await finish(check, drive.store)
    asked = len(channel.reads)
    leases = len(channel.leases)
    for _ in range(5):
        assert await check.step(drive.store) == LONGEST_PAUSE_SECONDS
    assert len(channel.reads) == asked
    # One request in the hour asks what is pinned.
    assert len(channel.leases) == leases
    old = (datetime.now(UTC) - timedelta(days=8)).isoformat()
    drive.replica.journal.set("document_check", {"finished_at": old})
    set_test(drive, ok=True, age=timedelta())
    assert await check.step(drive.store) == PAUSE_SECONDS
    assert len(channel.reads) > asked


async def test_unreachable_channel_never_lists_every_file_as_missing(drive, channel):
    channel.parts.clear()

    async def no_access():
        raise RuntimeError("Synthetic lost channel access")

    drive.service._verify_channel = no_access
    check = StorageCheck(drive.service)
    with pytest.raises(RuntimeError, match="lost channel access"):
        await check.step(drive.store)
    assert drive.replica.status()["missing_files"] is None


async def test_file_deleted_during_the_check_is_not_listed(drive, channel):
    del channel.parts[1001]
    channel.on_read = lambda: drive.backend.db.nodes.delete_many({"name": "file 1.bin"})
    await finish(StorageCheck(drive.service), drive.store)
    assert drive.replica.status()["missing_files"]["count"] == 0


async def test_backup_test_in_between_keeps_the_progress_of_the_round(drive, channel):
    assert await drive.service.snapshot_now(drive.store)
    check = StorageCheck(drive.service)
    await check.step(drive.store)
    drive.replica.journal.set("restore_test", None)
    await check.step(drive.store)
    assert drive.replica.status()["restore_test"]["ok"]
    await finish(check, drive.store)
    asked = [row for read in channel.reads for row in read]
    assert len(asked) == len(set(asked)) == 5


async def test_restart_continues_the_round(drive, channel, monkeypatch):
    monkeypatch.setattr(storage_check, "STEPS_PER_SAVE", 1)
    first = StorageCheck(drive.service)
    del channel.parts[1000], channel.parts[1004]
    await first.step(drive.store)
    asked = {row for read in channel.reads for row in read}
    channel.reads.clear()
    await finish(StorageCheck(drive.service), drive.store)
    again = {row for read in channel.reads for row in read}
    assert len(asked & again) == 0
    assert drive.replica.status()["missing_files"]["count"] == 2


async def test_restore_that_did_not_check_every_file_is_completed_soon(drive, channel):
    finished = datetime.now(UTC).isoformat()
    drive.replica.journal.set("document_check", {"finished_at": finished})
    drive.replica.journal.set(
        "missing_files", {"count": 0, "files": [], "checked": 1, "complete": False}
    )
    del channel.parts[1002]
    pauses = await finish(StorageCheck(drive.service), drive.store)
    assert set(pauses[:-1]) == {PAUSE_AFTER_RESTORE_SECONDS}
    shown = drive.replica.status()["missing_files"]
    assert shown["complete"] and shown["count"] == 1


async def test_pinned_backup_is_opened_once_a_week_without_changes(drive, channel):
    drive.replica.journal.set("restore_test", None)
    check = StorageCheck(drive.service)
    assert not check._test_due(), "There is no backup to test yet"
    assert await drive.service.snapshot_now(drive.store)
    before = drive.store.export()
    await check.step(drive.store)
    test = drive.replica.status()["restore_test"]
    assert test["ok"] and test["error"] is None
    assert (test["revision"], test["files"]) == (drive.store.revision, 5)
    assert drive.store.export() == before
    assert not list((drive.replica.directory / "recovery-staging").glob("*"))
    assert not list(drive.replica.directory.glob(".pinned-*"))
    assert not check._test_due()
    set_test(drive, ok=True, age=timedelta(days=8))
    assert check._test_due()


@pytest.mark.parametrize("change", ["unpinned", "older one", "another server"])
async def test_changed_pin_is_noticed_within_an_hour(
    drive, channel, monkeypatch, change
):
    service, store = drive.service, drive.store
    clock = SimpleNamespace(time=time.time, monotonic=lambda: now)
    monkeypatch.setattr(storage_check, "time", clock)
    now = 10_000.0
    assert await service.snapshot_now(store)
    older = channel.pin
    store.create_folder("/", "New")
    assert await service.snapshot_now(store)
    newest = channel.pin
    check = StorageCheck(service)
    await finish(check, store)
    if change == "another server":
        content = channel.messages[older][1]
        drive.backend.db.backups.delete_many({"message_id": older})
        channel.pin = channel.store("tgdrive-backup.tgdb", content)
    else:
        channel.pin = older if change == "older one" else None
    await check.step(store)
    assert drive.replica.status()["restore_test"]["ok"], "It asked just before"
    now += storage_check.PIN_CHECK_SECONDS
    await check.step(store)
    assert not drive.replica.status()["restore_test"]["ok"]
    assert service._due(store)
    if change == "another server":
        with pytest.raises(BackupError, match="second installation"):
            await service.snapshot_now(store, scheduled=True)
        assert service.protection_status(store)["pin_conflicts"]
        return
    assert await service.snapshot_now(store, scheduled=True)
    assert channel.pin > newest
    await check.step(store)
    assert drive.replica.status()["restore_test"]["ok"]


@pytest.mark.parametrize(
    "problem", ["nothing", "picture", "damaged", "other drive", "older one"]
)
async def test_unusable_pin_is_reported_and_replaced(drive, channel, problem):
    service, store = drive.service, drive.store
    assert await service.snapshot_now(store)
    older = channel.pin
    if problem == "older one":
        store.create_folder("/", "Only in the newest backup")
        assert await service.snapshot_now(store)
    good = channel.pin
    drive.replica.journal.set("restore_test", None)
    if problem == "nothing":
        channel.pin = None
    elif problem == "picture":
        channel.pin = channel.store("holiday.jpg", b"not a backup")
    elif problem == "older one":
        # Telegram shows this one after somebody unpinned the newest message.
        channel.pin = older
    elif problem == "damaged":
        name, content = channel.messages[good]
        channel.messages[good] = (name, content[:-1] + bytes([content[-1] ^ 1]))
    else:
        drive.backend.db.catalog.update_one({}, {"$set": {"drive_id": "another"}})
    assert not service._due(store)
    check = StorageCheck(service)
    await check.step(store)
    test = drive.replica.status()["restore_test"]
    assert not test["ok"] and test["error"]
    assert service.protection_status(store)["summary"]["needs_attention"]
    assert service._due(store), "A new backup is made at once"
    if problem != "other drive":
        assert await service.snapshot_now(store, scheduled=True)
        assert channel.pin not in (None, good)
        assert not service._due(store)
        await check.step(store)
        assert drive.replica.status()["restore_test"]["ok"]


async def test_failed_download_is_not_reported_as_a_bad_backup(drive, channel):
    assert await drive.service.snapshot_now(drive.store)
    drive.replica.journal.set("restore_test", None)

    async def offline(*_args, **_kwargs):
        raise OSError("Synthetic outage")

    channel.get_messages = offline
    with pytest.raises(OSError):
        await StorageCheck(drive.service).step(drive.store)
    assert drive.replica.status()["restore_test"] is None
