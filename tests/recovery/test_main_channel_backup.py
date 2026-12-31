"""The main channel's own backup: when it runs, what it pins, when it gives up."""

from __future__ import annotations

import asyncio
import errno
import time
from contextlib import asynccontextmanager, nullcontext
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from tests.support.mongo_fixtures import FakeMongoBackend
from tests.support.recovery_fixtures import settings as recovery_settings
from tgdrive.core import encryption
from tgdrive.recovery import mongo_backup, recovery_file
from tgdrive.recovery.backup import BackupError
from tgdrive.recovery.mongo_backup import MongoProtection
from tgdrive.recovery.schedule import (
    LOOK_INTERVAL_SECONDS,
    MINIMUM_INTERVAL_SECONDS,
    QUIET_START_SECONDS,
    SETTLE_SECONDS,
)
from tgdrive.replication.replica import ChannelReplica
from tgdrive.settings.managed_settings import SettingsProblem
from tgdrive.storage.mongo import DatabaseUnavailable, MongoBackend
from tgdrive.storage.mongo_store import MongoStore
from tgdrive.telegram.connection_errors import removed_sender

CHANNEL = -1001234567890
DAY = 24 * 60 * 60


class Killed(BaseException):
    """The process stops here; nothing after this line runs."""


class Channel:
    """The storage channel with its messages, its pin and the bots that work."""

    def __init__(self):
        self.messages: dict[int, tuple[str, bytes]] = {}
        self.next_id = 100
        self.pin: int | None = None
        self.bots = ["first-bot", "second-bot"]
        self.leases: list[str] = []
        self.stop_at: str | None = None
        self.failing = False

    def _step(self, name):
        if self.stop_at == name:
            raise Killed

    @asynccontextmanager
    async def lease(self, *, client_name=None):
        if client_name is not None and client_name not in self.bots:
            raise removed_sender(client_name)
        self.leases.append(client_name or self.bots[0])
        yield SimpleNamespace(
            name=client_name or self.bots[0],
            send_document=self.send_document,
            get_messages=self.get_messages,
            stream_media=self.stream_media,
            pin_message=self.pin_message,
            get_pinned_message_id=self.get_pinned_message_id,
        )

    async def defer_channel(self, _deadline):
        pass

    def store(self, name, content):
        identity = self.next_id
        self.next_id += 1
        self.messages[identity] = (name, content)
        return identity

    async def send_document(self, _channel, path, *, file_name, **_kwargs):
        self._step("send")
        if self.failing:
            raise OSError("Synthetic Telegram outage")
        identity = self.store(file_name, Path(path).read_bytes())
        self._step("sent")
        return SimpleNamespace(id=identity)

    async def get_messages(self, _channel, *, message_ids) -> Any:
        if message_ids not in self.messages:
            return None
        name, content = self.messages[message_ids]
        return SimpleNamespace(
            id=message_ids,
            document=SimpleNamespace(file_name=name, file_size=len(content)),
        )

    async def stream_media(self, message, **_kwargs):
        self._step("read")
        yield self.messages[message.id][1]

    async def pin_message(self, _channel, identity):
        self._step("pin")
        if identity not in self.messages:
            raise RuntimeError("MESSAGE_ID_INVALID")
        # Telegram shows the pinned message that was sent last.
        self.pin = max(identity, self.pin or 0)
        self._step("pinned")

    async def get_pinned_message_id(self, _channel):
        return self.pin


def installation(directory, channel, backend=None):
    configured = recovery_settings(directory)
    configured.resolved_data_dir.mkdir(parents=True, exist_ok=True)
    if backend is None:
        backend = FakeMongoBackend()
        cast(Any, backend).client = SimpleNamespace(
            start_session=lambda **_kwargs: nullcontext(object())
        )
        MongoStore.create(
            cast(MongoBackend, backend),
            storage_channel=CHANNEL,
            initial_settings=[encryption.key_record(configured.encryption_key)],
        ).close()
    store = MongoStore(cast(MongoBackend, backend))
    service = MongoProtection(configured, channel, backend)
    runtime = SimpleNamespace(store=store, mongo=backend, backup=service)
    service.replica = ChannelReplica(configured, runtime)
    return SimpleNamespace(
        store=store, service=service, backend=backend, replica=service.replica
    )


@pytest.fixture
def channel():
    return Channel()


@pytest.fixture
def drive(tmp_path, channel):
    encryption.configure(recovery_settings(tmp_path).encryption_key)
    result = installation(tmp_path / "one", channel)
    yield result
    result.store.close()


@pytest.fixture
def clock(monkeypatch):
    """Move both clocks that decide when a backup is due."""
    now = SimpleNamespace(value=time.time())
    clocks = SimpleNamespace(time=lambda: now.value, monotonic=lambda: now.value)
    monkeypatch.setattr(mongo_backup, "time", clocks)
    return now


def use_clock(service, clock):
    service._schedule._clock = lambda: clock.value


def set_channel_backup(replica, *, age, now, **status):
    success = datetime.fromtimestamp(now - age, UTC).isoformat()
    replica.journal.set("config", {"channel": -100222, "enabled": True})
    replica.journal.set("status", {"last_success_at": success, **status})


async def test_changes_are_saved_ten_minutes_after_they_stop(drive, clock):
    service, store = drive.service, drive.store
    use_clock(service, clock)
    assert await service.snapshot_now(store)
    clock.value = time.time() + MINIMUM_INTERVAL_SECONDS
    assert not service._due(store)

    store.create_folder("/", "New")
    assert not service._due(store)
    clock.value += SETTLE_SECONDS - 1
    assert not service._due(store)
    clock.value += 1
    assert service._due(store)
    assert await service.snapshot_now(store, scheduled=True)
    assert service.confirmed_revision() == store.revision
    assert not service._due(store)


async def test_busy_drive_is_saved_about_every_fifteen_minutes(drive, clock):
    service, store = drive.service, drive.store
    use_clock(service, clock)
    assert await service.snapshot_now(store)
    started = clock.value = float(int(time.time()) + 1)
    saved = []
    for minute in range(180):
        clock.value = started + minute * 60
        store.create_folder("/", f"Folder {minute}")
        if service._due(store):
            saved.append(minute)
            row = service._latest_backup | {"revision": store.revision}
            moment = datetime.fromtimestamp(clock.value, UTC).isoformat()
            service._observe_backup(row | {"created_at": moment})
    assert {after - before for before, after in pairwise(saved)} == {15}
    assert len(saved) == 11


@pytest.mark.parametrize("work,limit", [(1.0, 21), (30.0, 66), (257.0, 100)])
async def test_a_stuck_backup_channel_adds_only_minutes(drive, clock, work, limit):
    """Its cycle always seems to run, and the drive changes every minute."""
    service, store = drive.service, drive.store
    use_clock(service, clock)
    started = clock.value = float(int(time.time()) + 1)
    set_channel_backup(
        drive.replica,
        age=0,
        now=started,
        phase="syncing",
        protected_revision=store.revision,
        work_seconds=work,
    )
    longest, saved_at = 0.0, started
    for minute in range(6 * 60):
        clock.value = started + minute * 60
        store.create_folder("/", f"Folder {minute}")
        longest = max(longest, clock.value - saved_at)
        if service._due(store):
            saved_at = clock.value
            moment = datetime.fromtimestamp(saved_at, UTC).isoformat()
            row = {
                "id": str(minute),
                "status": "confirmed",
                "created_at": moment,
                "pin_verified_at": moment,
                "format": "tgdrive-backup-v2",
                "revision": store.revision,
                "work_seconds": work,
            }
            service._observe_backup(row, newest=True)
    assert 0 < longest <= limit * 60


async def test_backups_of_a_large_drive_use_a_small_part_of_the_processor(
    drive, clock, monkeypatch
):
    """The pause follows the work of the last backup, but a day is the limit."""
    service, store = drive.service, drive.store
    use_clock(service, clock)
    work = 15 * 60.0

    def timed(function, *args, **kwargs):
        return function(*args, **kwargs), work

    monkeypatch.setattr(mongo_backup, "timed", timed)
    assert await service.snapshot_now(store)
    # Saving can take seconds on a busy machine, and the pause starts at its date.
    started = service.last_restore_point()
    for restarted in (False, True):
        clock.value = started
        if restarted:
            service = MongoProtection(service.settings, service.pool, drive.backend)
            use_clock(service, clock)
            await service.restore()
        store.create_folder("/", f"New {restarted}")
        assert not service._due(store)
        clock.value = started + 20 * work - 1
        assert not service._due(store)
        clock.value += 2
        assert service._due(store)

    service._last_work_seconds = 10.0 * DAY
    clock.value = started + DAY - 1
    assert not service._due(store)
    clock.value += 2
    assert service._due(store)
    # The owner never waits for the pause.
    clock.value = started
    assert await service.snapshot_now(store)


async def test_nothing_is_saved_right_after_a_start(drive, monkeypatch):
    waits, wait_for = [], asyncio.wait_for
    monkeypatch.setattr(drive.service, "_due", lambda _store: False)

    async def waited(work, timeout):
        waits.append(timeout)
        if len(waits) == 2:
            drive.service.request_stop()
        return await wait_for(work, 0.01)

    monkeypatch.setattr(mongo_backup.asyncio, "wait_for", waited)
    await drive.service._loop(drive.store)
    assert waits[0] == QUIET_START_SECONDS >= 120
    assert waits[1] == LOOK_INTERVAL_SECONDS


async def test_unchanged_drive_is_saved_again_after_the_interval(drive, clock):
    """Settings and reading positions do not change the catalog revision."""
    service, store = drive.service, drive.store
    use_clock(service, clock)
    assert await service.snapshot_now(store)
    clock.value += DAY - 60
    assert not service._due(store)
    clock.value += 120
    assert service._due(store)


async def test_clock_set_back_does_not_repeat_backups(drive, clock):
    service, store = drive.service, drive.store
    use_clock(service, clock)
    assert await service.snapshot_now(store)
    clock.value -= 30 * DAY
    assert not service._due(store)


@pytest.mark.parametrize("phase", ["protected", "syncing", "paused", "error"])
async def test_main_channel_is_saved_while_the_backup_channel_cannot(
    drive, clock, phase
):
    """A broken or very slow backup channel must not stop every backup."""
    service, store = drive.service, drive.store
    use_clock(service, clock)
    set_channel_backup(
        drive.replica,
        age=2 * DAY,
        now=clock.value,
        phase=phase,
        protected_revision=store.revision - 1,
    )
    if phase in {"protected", "syncing"}:
        assert not service._due(store), "It gets some time to do it itself"
        clock.value += mongo_backup.CHANNEL_GRACE_SECONDS
    assert service._due(store)
    assert await service.snapshot_now(store, scheduled=True)
    # Turning the channel off needs no restart and no wait of up to a day.
    drive.replica.journal.set("config", {"enabled": False})
    store.create_folder("/", "Later")
    service._due(store)
    clock.value += MINIMUM_INTERVAL_SECONDS + SETTLE_SECONDS
    assert service._due(store)


@pytest.mark.parametrize("wait", [60, 60 * 60])
async def test_long_wait_of_the_backup_channel_does_not_delay_the_main_channel(
    drive, channel, clock, monkeypatch, wait
):
    """After a start, with an old restore point and changes from before it."""
    service, store = drive.service, drive.store
    use_clock(service, clock)
    for index in range(3):
        store.create_folder("/", f"Folder {index}")
    set_channel_backup(
        drive.replica,
        age=4 * 60 * 60,
        now=clock.value,
        phase="waiting",
        protected_revision=store.revision - 3,
        error={
            "code": "REPLICA_FLOOD_WAIT",
            "detail": "Telegram asked to wait.",
            "retry_at": clock.value + wait,
        },
    )
    summary = service.protection_status(store)["summary"]
    assert summary["unprotected_changes"] == 3 and summary["needs_attention"]
    # The first look comes a few minutes after the start.
    monkeypatch.setattr(mongo_backup, "FIRST_LOOK_SECONDS", 0)
    if wait == 60:
        assert not service._due(store), "It can soon do it itself"
        clock.value += mongo_backup.CHANNEL_GRACE_SECONDS
        assert service._due(store)
        return
    task = asyncio.create_task(service._loop(store))
    for _ in range(500):
        if channel.pin:
            break
        await asyncio.sleep(0.01)
    await service.stop(store)
    await asyncio.wait_for(task, 5)
    status = service.protection_status(store)
    summary = status["summary"]
    assert summary["restore_point_revision"] == store.revision
    assert summary["restore_point_at"] == status["last_success_at"][:19] + "+00:00"
    assert not summary["unprotected_changes"] and not summary["late"]
    # The channel tries again on its own, so there is nothing to do.
    assert not summary["needs_attention"] and status["backup_error"] is None
    assert status["independent_backup"]["error"]["retry_at"] > clock.value
    assert not service._due(store)
    # It must not stay behind for days without a word.
    clock.value += 3 * DAY
    assert service.protection_status(store)["summary"]["needs_attention"]


async def test_backup_channel_that_works_leaves_nothing_to_do(drive, clock):
    service, store = drive.service, drive.store
    use_clock(service, clock)
    set_channel_backup(
        drive.replica,
        age=60,
        now=clock.value,
        phase="protected",
        protected_revision=store.revision,
    )
    assert not service._due(store)
    assert await service.snapshot_now(store, scheduled=True) is False


async def test_older_waiting_backup_never_replaces_a_newer_pin(drive, channel):
    service, store = drive.service, drive.store
    channel.failing = True
    with pytest.raises(OSError):
        await service.snapshot_now(store)
    channel.failing = False
    store.create_folder("/", "Newer")
    channel.pin = channel.store("tgdrive-backup.tgdb", b"newer point of the channel")
    set_channel_backup(
        drive.replica,
        age=-5,
        now=time.time(),
        phase="protected",
        protected_revision=store.revision,
    )
    pinned = channel.pin
    assert await service.snapshot_now(store, scheduled=True) is False
    assert channel.pin == pinned
    assert drive.backend.db.backups.find_one({})["status"] == "superseded"


@pytest.mark.parametrize("stop", ["send", "sent", "read", "pin", "pinned"])
async def test_update_killed_during_its_first_backup_keeps_the_last_one(
    tmp_path, drive, channel, stop
):
    """The previous version's confirmed backup stays usable at every step."""
    service, store = drive.service, drive.store
    assert await service.snapshot_now(store)
    [confirmed] = drive.backend.db.backups.find({"status": "confirmed"})
    old_pin, old_file = channel.pin, Path(confirmed["local_path"])
    store.create_folder("/", "After the update")

    updated = installation(tmp_path / "one", channel, drive.backend)
    channel.stop_at = stop
    try:
        (await updated.service.restore()).close()
        with pytest.raises(Killed):
            await updated.service.snapshot_now(updated.store)
        assert drive.backend.db.backups.find_one({"_id": confirmed["_id"]}) == confirmed
        assert old_file.is_file() and old_pin in channel.messages
        assert channel.pin == old_pin if stop != "pinned" else channel.pin is not None
        # Whatever is pinned opens and holds a whole drive.
        pinned = tmp_path / "pinned.tgdb"
        pinned.write_bytes(channel.messages[channel.pin][1])
        bundle = updated.replica._read_bundle(pinned, encryption.backup_key())
        assert bundle["catalog"]["drive_id"] == store.drive_id

        # The next start finishes the same backup.
        channel.stop_at = None
        again = installation(tmp_path / "one", channel, drive.backend)
        (await again.service.restore()).close()
        assert again.service._due(again.store)
        assert await again.service.snapshot_now(again.store, scheduled=True)
        assert again.service.confirmed_revision() == again.store.revision
        again.store.close()
    finally:
        updated.store.close()


async def test_any_bot_can_pin_a_stored_backup_when_its_sender_is_gone(drive, channel):
    service, store = drive.service, drive.store
    channel.stop_at = "pin"
    with pytest.raises(Killed):
        await service.snapshot_now(store)
    channel.stop_at = None
    channel.bots.remove("first-bot")
    assert await service.snapshot_now(store)
    assert channel.leases[-1] == "second-bot"
    assert len(channel.messages) == 1, "The stored file is not sent twice"


@pytest.mark.parametrize("problem", ["sender", "checksum", "channel", "failures"])
async def test_backup_that_can_never_finish_makes_way_for_a_new_one(
    drive, channel, problem
):
    service, store = drive.service, drive.store
    channel.failing = True
    with pytest.raises(OSError):
        await service.snapshot_now(store)
    [stuck] = drive.backend.db.backups.find({})
    if problem == "failures":
        for _ in range(mongo_backup.MAX_SEND_FAILURES - 1):
            assert drive.backend.db.backups.find_one({})["status"] == "pending"
            with pytest.raises(OSError):
                await service.snapshot_now(store)
    channel.failing = False
    if problem == "sender":
        channel.bots.remove("first-bot")
    elif problem == "checksum":
        Path(stuck["local_path"]).write_bytes(b"damaged")
    elif problem == "channel":
        drive.backend.db.backups.update_one({}, {"$set": {"channel_id": -100999}})
    if problem != "failures":
        with pytest.raises((BackupError, RuntimeError)):
            await service.snapshot_now(store)
    row = drive.backend.db.backups.find_one({"_id": stuck["_id"]})
    assert row["status"] == "interrupted"
    assert not Path(stuck["local_path"]).exists(), "It is never sent again"
    assert service._due(store), "The next look makes the new one"
    assert await service.snapshot_now(store, scheduled=True)
    assert service.confirmed_revision() == store.revision
    assert channel.pin in channel.messages


async def test_backup_deleted_in_telegram_before_its_pin_is_made_again(drive, channel):
    """Nobody can pin a message that is gone, so trying again would never end."""
    service, store = drive.service, drive.store
    channel.stop_at = "pin"
    with pytest.raises(Killed):
        await service.snapshot_now(store)
    channel.stop_at = None
    channel.messages.clear()
    with pytest.raises(BackupError, match="deleted in Telegram"):
        await service.snapshot_now(store)
    shown = service.protection_status(store)["backup_error"]
    assert "deleted in Telegram" in shown
    assert service._due(store), "The next look makes the new one"
    assert await service.snapshot_now(store, scheduled=True)
    assert channel.pin in channel.messages


async def test_file_that_telegram_changed_is_never_pinned(drive, channel):
    service, store = drive.service, drive.store
    assert await service.snapshot_now(store)
    good = channel.pin
    store.create_folder("/", "New")
    keep = channel.store

    def damaged(name, content):
        return keep(name, content[:-1] + bytes([content[-1] ^ 1]))

    channel.store = damaged
    with pytest.raises(BackupError, match="verification failed"):
        await service.snapshot_now(store)
    assert channel.pin == good
    summary = service.protection_status(store)["summary"]
    assert summary["unprotected_changes"] == 1 and summary["needs_attention"]


async def test_database_without_room_for_a_row_does_not_fill_the_disk(
    drive, monkeypatch
):
    service, store = drive.service, drive.store
    write = drive.backend.write

    def full(collection, operation, *args, **kwargs):
        if operation == "insert_one":
            raise DatabaseUnavailable("Synthetic quota")
        return write(collection, operation, *args, **kwargs)

    folder = service.settings.resolved_cache_dir / "mongo-backups"
    with monkeypatch.context() as patch:
        patch.setattr(drive.backend, "write", full)
        for _ in range(3):
            with pytest.raises(DatabaseUnavailable):
                await service.snapshot_now(store)
            assert len(list(folder.iterdir())) == 1
    assert await service.snapshot_now(store)
    assert len(list(folder.iterdir())) == 1


async def test_backup_that_was_sent_late_does_not_look_new(drive, channel, clock):
    """Telegram was away for three days, and the drive changed meanwhile."""
    service, store = drive.service, drive.store
    use_clock(service, clock)
    # It is stored, but not pinned.
    channel.stop_at = "pin"
    with pytest.raises(Killed):
        await service.snapshot_now(store, scheduled=True)
    three_days_ago = (datetime.now(UTC) - timedelta(days=3)).isoformat()
    drive.backend.db.backups.update_one({}, {"$set": {"created_at": three_days_ago}})
    store.create_folder("/", "Made during the outage")
    channel.stop_at = None
    assert await service.snapshot_now(store, scheduled=True)
    summary = service.protection_status(store)["summary"]
    assert summary["restore_point_at"][:19] == three_days_ago[:19]
    assert summary["unprotected_changes"] == 1 and summary["late"]
    assert service._due(store), "The missing changes do not wait another hour"
    assert await service.snapshot_now(store, scheduled=True)
    assert not service.protection_status(store)["summary"]["needs_attention"]


@pytest.mark.parametrize("hours", [0, 3])
async def test_backup_that_was_never_sent_is_made_again_after_an_outage(
    drive, channel, clock, hours
):
    service, store = drive.service, drive.store
    use_clock(service, clock)
    channel.failing = True
    with pytest.raises(OSError):
        await service.snapshot_now(store, scheduled=True)
    before = store.revision
    store.create_folder("/", "Made during the outage")
    channel.failing = False
    clock.value = time.time() + hours * 60 * 60
    assert await service.snapshot_now(store, scheduled=True)
    assert len(channel.messages) == 1
    assert service.confirmed_revision() == (store.revision if hours else before)


async def test_backup_below_a_later_pin_is_made_again(drive, channel):
    """Pinning a message that was sent earlier does not make a restore find it."""
    service, store = drive.service, drive.store
    channel.stop_at = "pin"
    with pytest.raises(Killed):
        await service.snapshot_now(store)
    channel.stop_at = None
    [hidden] = channel.messages
    channel.pin = channel.store("holiday.jpg", b"pinned by hand")
    assert await service.snapshot_now(store)
    assert channel.pin == max(channel.messages) > hidden
    assert service.confirmed_revision() == store.revision
    assert service.protection_status(store)["backup_error"] is None


@pytest.mark.parametrize("channel_waits", [False, True])
async def test_wait_saved_by_a_wrong_clock_does_not_stop_backups(
    drive, channel, clock, monkeypatch, channel_waits
):
    """The clock was a year ahead when Telegram asked for a pause."""
    service, store = drive.service, drive.store
    use_clock(service, clock)
    if channel_waits:
        error = {"code": "REPLICA_FLOOD_WAIT", "retry_at": clock.value + 365 * DAY}
        set_channel_backup(
            drive.replica, age=DAY, now=clock.value, phase="waiting", error=error
        )
        assert drive.replica._due()
        monkeypatch.setattr(drive.replica, "start", lambda: None)
        await drive.replica.action("retry")
        assert drive.replica.status()["phase"] == "idle"
        await drive.replica.close()
        return
    channel.failing = True
    with pytest.raises(OSError):
        await service.snapshot_now(store)
    channel.failing = False
    retry_at = {"retry_at": clock.value + 365 * DAY}
    drive.backend.db.backups.update_one({}, {"$set": retry_at})
    assert await service.snapshot_now(store)


async def test_drive_that_needs_a_larger_file_says_so(drive, monkeypatch):
    monkeypatch.setattr(recovery_file, "MAX_STAGED_RECOVERY_BYTES", 100)
    with pytest.raises(BackupError, match="larger than its byte limit"):
        await drive.service.snapshot_now(drive.store)
    detail = drive.service.protection_status(drive.store)["backup_error"]
    assert "larger than its byte limit" in detail


async def test_second_installation_cannot_hide_the_newest_backup(
    tmp_path, drive, channel
):
    """An old copy of the database wakes up on the same channel."""
    service, store = drive.service, drive.store
    assert await service.snapshot_now(store)
    copy = FakeMongoBackend()
    copy.client = drive.backend.client
    for name, collection in drive.backend.db.collections.items():
        if not name.startswith("replica_"):
            copy.db[name].rows = [dict(row) for row in collection.rows]
    store.create_folder("/", "Only in the real drive")
    assert await service.snapshot_now(store)
    newest = channel.pin

    old = installation(tmp_path / "two", channel, copy)
    try:
        (await old.service.restore()).close()
        with pytest.raises(BackupError, match="second installation"):
            await old.service.snapshot_now(old.store)
        assert channel.pin == newest
        assert old.service.protection_status(old.store)["summary"]["needs_attention"]
        assert not list((tmp_path / "two" / "data").glob(".pinned-*"))
        [conflict] = old.service.protection_status(old.store)["pin_conflicts"]
        assert conflict["message_id"] == newest and conflict["same_drive"]
        assert conflict["files"] == 0 and conflict["created_at"]
        with pytest.raises(SettingsProblem, match="changed in the meantime"):
            await old.service.use_this_drive([newest - 1])
        # The owner decides in TGDrive. Nothing is deleted, and nothing restarts.
        kept = set(channel.messages)
        await old.service.use_this_drive([newest])
        assert old.service._due(old.store)
        assert await old.service.snapshot_now(old.store, scheduled=True)
        assert channel.pin > newest and kept <= set(channel.messages)
        status = old.service.protection_status(old.store)
        assert not status["pin_conflicts"]
        assert not status["summary"]["unprotected_changes"], "Not an outdated one"
        taken = channel.pin
    finally:
        old.store.close()
    # The other server is told, although it is newer. They never take turns.
    store.create_folder("/", "Later")
    with pytest.raises(BackupError, match="second installation"):
        await service.snapshot_now(store)
    assert channel.pin == taken


@pytest.mark.parametrize("pinned", ["picture", "older backup", "newer backup"])
async def test_first_backup_after_a_restore_follows_the_file_it_came_from(
    tmp_path, drive, channel, pinned
):
    service, store = drive.service, drive.store
    if pinned == "picture":
        channel.pin = channel.store("holiday.jpg", b"not a backup")
    elif pinned == "older backup":
        sample = Path(__file__).parents[1] / "fixtures" / "recovery"
        content = (sample / "v2.2-main-channel.tgdb").read_bytes()
        channel.pin = channel.store("tgdrive-backup.tgdb", content)
    else:
        # The owner opens an older restore point than the pinned one.
        assert await service.snapshot_now(store)
        store.create_folder("/", "Left behind on purpose")
        assert await service.snapshot_now(store)
        db = drive.backend.db
        db.backups.delete_many({"message_id": channel.pin})
        db.catalog.update_one({}, {"$inc": {"revision": -1}})
        db.catalog.update_one({}, {"$set": {"replica_activation_id": "restore"}})
    before = channel.pin
    restored = installation(tmp_path / "one", channel, drive.backend)
    try:
        assert await restored.service.snapshot_now(restored.store)
        assert channel.pin != before
    finally:
        restored.store.close()


async def test_waiting_backup_from_before_a_restore_is_not_pinned(
    tmp_path, drive, channel
):
    """The restored rows describe the drive as it was when it was saved."""
    channel.stop_at = "pin"
    with pytest.raises(Killed):
        await drive.service.snapshot_now(drive.store)
    channel.stop_at = None
    [waiting] = drive.backend.db.backups.find({"status": "pending"})
    drive.store.create_folder("/", "Newer")
    drive.backend.db.catalog.update_one({}, {"$set": {"replica_activation_id": "new"}})
    restored = installation(tmp_path / "one", channel, drive.backend)
    try:
        assert await restored.service.snapshot_now(restored.store)
        assert channel.pin not in (None, waiting["message_id"])
        assert restored.service.confirmed_revision() == restored.store.revision
    finally:
        restored.store.close()


async def test_status_says_what_could_be_restored_now(drive, channel, clock):
    service, store = drive.service, drive.store
    use_clock(service, clock)

    def summary():
        return service.protection_status(store)["summary"]

    assert summary()["restore_point_at"] is None
    assert not summary()["needs_attention"], "A new drive has a moment to start"
    clock.value += 3 * DAY
    assert summary()["late"] and summary()["needs_attention"]

    clock.value = time.time()
    assert await service.snapshot_now(store)
    assert summary() == {
        "restore_point_at": service._last_success_at[:19] + "+00:00",
        "restore_point_revision": store.revision,
        "unprotected_changes": 0,
        "error": None,
        "late": False,
        "restore_test": None,
        "needs_attention": False,
    }
    store.create_folder("/", "New")
    assert summary()["unprotected_changes"] == 1
    assert not summary()["needs_attention"]
    clock.value += 3 * DAY
    # The database is fine, which "state" says, but Telegram is days behind.
    status = service.protection_status(store)
    assert status["state"] == "protected" and status["summary"]["late"]

    channel.failing = True
    service._retry_at = 0.0
    task = asyncio.create_task(service._loop(store))
    try:
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(mongo_backup, "FIRST_LOOK_SECONDS", 0)
            for _ in range(200):
                await asyncio.sleep(0.01)
                if service._failures:
                    break
        assert summary()["error"] and summary()["needs_attention"]
        assert service._retry_at > clock.value
    finally:
        await service.stop(store)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.parametrize(
    "error,shown",
    [
        (OSError(errno.ENOSPC, "private/path"), "Not enough free disk space"),
        (removed_sender("first-bot"), "no longer configured"),
        (RuntimeError("private provider text"), "will retry automatically"),
        (ValueError("private row"), "did not pass its own check"),
    ],
)
async def test_failed_backup_shows_its_real_reason(drive, monkeypatch, error, shown):
    service, store = drive.service, drive.store
    monkeypatch.setattr(mongo_backup, "FIRST_LOOK_SECONDS", 0)
    failed = asyncio.Event()

    async def fail(_store, *, scheduled):
        failed.set()
        raise error

    monkeypatch.setattr(service, "snapshot_now", fail)
    task = asyncio.create_task(service._loop(store))
    await asyncio.wait_for(failed.wait(), 5)
    await service.stop(store)
    await asyncio.wait_for(task, 5)
    detail = service.protection_status(store)["backup_error"]
    assert shown in detail and "private" not in detail


async def test_requested_backup_also_saves_what_an_older_one_lacks(drive, channel):
    """A snapshot that still waits to be sent is finished first."""
    service, store = drive.service, drive.store
    channel.failing = True
    with pytest.raises(OSError):
        await service.snapshot_now(store)
    channel.failing = False
    store.create_folder("/", "Later")
    assert await service.snapshot_now(store)
    assert service.confirmed_revision() == store.revision
    assert [row["status"] for row in service.history()] == ["confirmed"] * 2


async def test_shutdown_ends_a_backup_that_outlived_its_request(drive):
    waiting = asyncio.Event()

    async def requested():
        await waiting.wait()

    drive.service.running = task = asyncio.create_task(requested())
    await drive.service.stop(drive.store)
    assert task.cancelled() and drive.service.running is None


async def test_full_disk_stops_the_look_at_a_foreign_pin(drive, channel, monkeypatch):
    service, store = drive.service, drive.store
    assert await service.snapshot_now(store)
    drive.replica.journal.set("restore_test", None)

    def full(*_args, **_kwargs):
        raise OSError(errno.ENOSPC, "synthetic full disk")

    monkeypatch.setattr(mongo_backup, "require_headroom", full)
    with pytest.raises(OSError):
        await service.read_current_pin()
    assert not list(drive.replica.directory.glob(".pinned-*"))


async def test_list_of_local_files_is_read_from_the_database_once(drive):
    service, store = drive.service, drive.store
    assert await service.snapshot_now(store)
    reads = 0
    find = drive.backend.db.backups.find

    def counted(*args, **kwargs):
        nonlocal reads
        reads += 1
        return find(*args, **kwargs)

    drive.backend.db.backups.find = counted
    first = service.local_archives()
    assert service.local_archives() == first and reads == 1
    drive.backend.db.backups.find = find
    store.create_folder("/", "New")
    assert await service.snapshot_now(store)
    assert service.local_archives()[0]["id"] != first[0]["id"]


async def test_old_history_rows_are_removed_but_never_the_latest(drive, monkeypatch):
    service, store = drive.service, drive.store
    monkeypatch.setattr(mongo_backup, "HISTORY_ROWS_KEPT", 3)
    for number in range(5):
        store.create_folder("/", f"Folder {number}")
        assert await service.snapshot_now(store)
    rows = list(drive.backend.db.backups.find({}))
    assert len(rows) == 3
    assert max(row["revision"] for row in rows) == store.revision


def test_logs_hear_of_a_failing_backup_only_while_nothing_else_protects(
    drive, monkeypatch
):
    service = drive.service
    config, status = {"enabled": True}, {}
    monkeypatch.setattr(service, "_channel_state", lambda: (config, status))
    saved = datetime(2026, 12, 1, tzinfo=UTC)
    service._last_success_at = saved.isoformat()
    service._last_success_trigger = "manual"

    status["error"] = {"code": "REPLICA_CHANNEL", "detail": "No access"}
    # The main channel makes the backups while the backup channel cannot.
    assert service.health() == (saved.timestamp(), True, False)
    service._failing = True
    assert service.health()[2] is True
    status["error"]["code"] = "REPLICA_FLOOD_WAIT"
    assert service.health()[2] is False
    service._failing = False
    status.update(phase="error", error={"code": "REPLICA_CHANNEL"})
    assert service.health()[2] is True

    status.clear()
    status["last_success_at"] = datetime(2026, 12, 2, tzinfo=UTC).isoformat()
    assert service.health() == (saved.timestamp() + DAY, False, False)
    config["enabled"] = False
    service._last_error = "Telegram refused the backup."
    assert service.health() == (saved.timestamp(), True, True)
