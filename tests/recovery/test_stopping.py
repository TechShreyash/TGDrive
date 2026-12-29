"""A shutdown or a pause ends long backup work soon and leaves nothing half done."""

from __future__ import annotations

import asyncio
import io
import json
import threading
import time
from contextlib import nullcontext
from datetime import UTC, datetime
from itertools import pairwise
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from bson import Int64, ObjectId, json_util

from tests.recovery.test_main_channel_backup import channel as channel
from tests.recovery.test_main_channel_backup import drive as drive
from tests.replication._replica_helpers import (
    BACKUP,
    dispose,
    setup,
    wait_for_phase,
)
from tests.replication._replica_helpers import replica_backend as replica_backend
from tests.support.mongo_fixtures import FakeMongoBackend
from tests.support.recovery_fixtures import settings as recovery_settings
from tgdrive.recovery import snapshot_stream
from tgdrive.recovery.mongo_backup import file_checksum
from tgdrive.recovery.staged_snapshot import stage_snapshot, validate_snapshot
from tgdrive.recovery.stopping import WorkStopped, check_stop, stop_when, stoppable
from tgdrive.replication import replica_activation
from tgdrive.replication.replica import ChannelReplica
from tgdrive.replication.replica_state import ReplicaJournal
from tgdrive.replication.staged_snapshot_store import CopyMapping, StagedSnapshotStore
from tgdrive.storage.mongo import MongoBackend
from tgdrive.storage.mongo_store import MongoStore
from tgdrive.storage.portable_catalog import PortableCatalog

ROWS = 6000
KEY = "a1" * 32
# The owner waits for this. A slow test machine gets some room.
SECONDS = 1.5


def file_row(index):
    return PortableCatalog.node_document(
        f"{index:022d}",
        "root",
        f"Picture {index}.jpg",
        "file",
        size=3,
        message_id=index,
        upload_date="2026-01-01T00:00:00+00:00",
    )


class Endless:
    """A drive that is still being read when somebody wants to stop."""

    def __init__(self, first):
        self.first = first
        self.reading = threading.Event()
        self.closed = False

    def batch_size(self, _count):
        return self

    def __iter__(self):
        yield from self.first
        index = 1_000_000
        while True:
            self.reading.set()
            index += 1
            yield file_row(index)

    def close(self):
        self.closed = True


def read_forever(monkeypatch, backend):
    source = Endless(list(backend.db.nodes.find({})))
    find = backend.db.nodes.find
    monkeypatch.setattr(
        backend.db.nodes,
        "find",
        # Only the snapshot reads in a session.
        lambda *args, **kwargs: (
            source if kwargs.get("session") else find(*args, **kwargs)
        ),
    )
    return source


def names(directory):
    return sorted(str(path.relative_to(directory)) for path in directory.rglob("*"))


@pytest.fixture(scope="module")
def large(tmp_path_factory):
    """The files that each step of a backup starts from, for many rows."""
    directory = tmp_path_factory.mktemp("large")
    configured = recovery_settings(directory / "server")
    backend = FakeMongoBackend()
    cast(Any, backend).client = SimpleNamespace(
        start_session=lambda **_kwargs: nullcontext(object())
    )
    store = MongoStore.create(
        cast(MongoBackend, backend), storage_channel=configured.storage_channel
    )
    backend.db.nodes.insert_many([file_row(index) for index in range(1, ROWS)])
    plaintext = directory / "source.json"
    with plaintext.open("wb", buffering=0) as target:
        snapshot_stream.write_snapshot_json(backend, target, directory, configured)
    index = directory / "source.sqlite"
    stage_snapshot(plaintext, index)
    encrypted = directory / "source.tgdb"
    snapshot_stream._encrypt_snapshot(plaintext, encrypted, KEY, configured, None)
    yield SimpleNamespace(
        settings=configured,
        backend=backend,
        plaintext=plaintext,
        index=index,
        encrypted=encrypted,
    )
    store.close()


def capture(large, directory):
    path = directory / "capture.json"
    try:
        with path.open("wb", buffering=0) as target:
            snapshot_stream.write_snapshot_json(
                large.backend, target, directory, large.settings
            )
    except WorkStopped:
        path.unlink()  # The caller owns this file.
        raise


def derive(large, directory):
    from tgdrive.recovery.staged_snapshot import StagedSnapshot

    snapshot_stream.write_staged_json(
        StagedSnapshot(large.index), directory / "derived.json", large.settings
    )


def plan(directory):
    mapping = CopyMapping(directory, 0)
    mapping.add([(index, 3, "node", "name", True) for index in range(1, ROWS)])
    return mapping


def load_copies(_large, directory):
    mapping = plan(directory)
    rows = (
        {"_id": f"p:{index}:3", "message_id": index + ROWS, "random_id": index}
        for index in range(1, ROWS)
    )
    try:
        mapping.load("p:", rows)
        mapping.digest()
    finally:
        mapping.close()


PHASES = {
    "read the drive": capture,
    "check the snapshot": lambda large, directory: stage_snapshot(
        large.plaintext, directory / "index.sqlite"
    ),
    "write the backup": derive,
    "compress and encrypt": lambda large, directory: snapshot_stream._encrypt_snapshot(
        large.plaintext, directory / "new.tgdb", KEY, large.settings, None
    ),
    "checksum": lambda large, _directory: file_checksum(large.plaintext),
    "decrypt and unpack": lambda large, directory: snapshot_stream.decrypt_snapshot(
        large.encrypted, directory / "opened.json", KEY, large.settings
    ),
    "whole main channel backup": lambda large, directory: (
        snapshot_stream.write_recovery_snapshot(
            large.backend,
            directory / "main.tgdb",
            bytes.fromhex(KEY),
            large.settings,
            validate_snapshot=validate_snapshot,
        )
    ),
    "saved copies": load_copies,
    "keep the former drive": lambda large, directory: (
        replica_activation._preserve_mongo(large.backend, directory)
    ),
}


@pytest.mark.parametrize("phase", PHASES)
def test_every_phase_asks_often_and_stops_without_leftovers(
    large, tmp_path, monkeypatch, phase
):
    """Measured on a small drive: the time between two looks at the stop flag."""
    # Small pieces, so that these few rows need many of them.
    monkeypatch.setattr(snapshot_stream, "IO_CHUNK_BYTES", 64 * 1024)
    monkeypatch.setattr(snapshot_stream, "ROWS_BYTES", 64 * 1024)
    monkeypatch.setattr("tgdrive.recovery.stopping.READ_BYTES", 64 * 1024)
    monkeypatch.setattr("tgdrive.recovery.stopping._SQLITE_STEPS", 1000)
    monkeypatch.setattr(replica_activation, "_ARCHIVE_CHUNK", 64 * 1024)
    longest: list[float] = []
    looks: list[float] = []
    # A busy test machine can pause any one run. A phase that asks too rarely is
    # slow in every run.
    for attempt in range(3):
        looks = [time.monotonic()]

        def watch(looks=looks):
            looks.append(time.monotonic())
            return False

        done = tmp_path / f"done-{attempt}"
        done.mkdir()
        with stop_when(watch):
            PHASES[phase](large, done)
        looks.append(time.monotonic())
        longest.append(max(after - before for before, after in pairwise(looks)))
        if longest[-1] < 0.5:
            break
    assert min(longest) < 0.5
    assert len(looks) > 4, "Work that never asks takes as long as the drive is large"

    count = len(looks) - 2
    for stop_at in {1, count // 2, count}:
        directory = tmp_path / f"stop-{stop_at}"
        directory.mkdir()
        asked = 0

        def stop(stop_at=stop_at):
            nonlocal asked
            asked += 1
            return asked >= stop_at

        with stop_when(stop), pytest.raises(WorkStopped):
            PHASES[phase](large, directory)
        assert names(directory) == []


async def test_shutdown_during_a_capture_keeps_the_last_restore_point(
    tmp_path, monkeypatch, replica_backend
):
    _, store, remote, replica, config = setup(tmp_path)
    await replica._sync(config)
    point, pins = replica.journal.get("restore_point"), dict(remote.pins)
    store.create_folder("/", "New")
    revision = store.revision
    with monkeypatch.context() as patch:
        source = read_forever(patch, replica.runtime.mongo)
        replica.update(phase="idle")
        replica.start()
        assert await asyncio.to_thread(source.reading.wait, 5)
        started = time.monotonic()
        # Open requests may still take ten seconds before close() is called.
        replica.request_stop()
        task = cast(asyncio.Task, replica._task)
        await asyncio.wait_for(asyncio.shield(task), 5)
        await replica.close()
        assert time.monotonic() - started < SECONDS
        assert source.closed
    assert names(replica.directory / "recovery-staging") == []
    journal = ReplicaJournal(replica.directory, replica.runtime.mongo)
    assert journal.get("job") is None and journal.get("restore_point") == point
    assert not journal.get("status").get("error"), "Stopping is not a failure"
    assert remote.pins == pins

    replica = ChannelReplica(
        replica.settings, replica.runtime, transport_factory=remote.factory
    )
    try:
        replica.start()
        await wait_for_phase(replica, "protected")
        assert replica.status()["protected_revision"] == revision
    finally:
        await dispose(replica, store)


async def test_pause_ends_a_capture_and_resume_begins_again(
    tmp_path, monkeypatch, replica_backend
):
    _, store, remote, replica, _ = setup(tmp_path)
    try:
        with monkeypatch.context() as patch:
            source = read_forever(patch, replica.runtime.mongo)
            replica.start()
            assert await asyncio.to_thread(source.reading.wait, 5)
            started = time.monotonic()
            await replica.action("pause")
            async with replica._operation:
                assert time.monotonic() - started < SECONDS
            status = replica.status()
            assert status["phase"] == "paused" and status["error"] is None
        assert names(replica.directory / "recovery-staging") == []
        assert BACKUP not in remote.pins
        await replica.action("resume")
        await wait_for_phase(replica, "protected")
        assert replica.status()["protected_revision"] == store.revision
    finally:
        await dispose(replica, store)


async def test_shutdown_during_a_main_channel_backup(drive, channel, monkeypatch):
    service, store = drive.service, drive.store
    assert await service.snapshot_now(store)
    folder = service.settings.resolved_cache_dir / "mongo-backups"
    kept, pin = names(folder), channel.pin
    store.create_folder("/", "New")
    source = read_forever(monkeypatch, drive.backend)
    # As "Back Up Now" does. Its request gets an answer, not a crash.
    service.running = asyncio.create_task(service.snapshot_now(store))
    assert await asyncio.to_thread(source.reading.wait, 5)
    started = time.monotonic()
    service.request_stop()
    with pytest.raises(Exception, match="after the next start"):
        await asyncio.wait_for(asyncio.shield(service.running), 5)
    await service.stop(store)
    assert time.monotonic() - started < SECONDS
    assert names(folder) == kept and channel.pin == pin
    assert len(service.history()) == 1


async def test_cancelled_task_stops_its_thread(tmp_path):
    from tgdrive.core.concurrency import owned_worker

    begun, ended = threading.Event(), threading.Event()

    def work():
        try:
            while True:
                begun.set()
                check_stop()
                time.sleep(0.001)
        finally:
            ended.set()

    task = asyncio.create_task(stoppable(owned_worker(work)))
    assert await asyncio.to_thread(begun.wait, 5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, SECONDS)
    assert ended.is_set()
    check_stop()


def test_start_removes_files_of_a_killed_backup_but_none_in_use(
    tmp_path, replica_backend
):
    """A process that is killed cannot remove its own files."""
    configured, store, _, replica, _ = setup(tmp_path)
    try:
        job = replica._capture()
        replica.journal.set("job", job)
        root = configured.resolved_data_dir
        backups = configured.resolved_cache_dir / "mongo-backups"
        index = root / job["staged"]["path"]
        leftovers = [
            root / "recovery-staging" / "killed.json",
            root / "recovery-staging" / "killed.sqlite",
            root / ".replica-mapping-killed",
            root / ".pinned-killed",
            root / "replica-bundles" / ".snapshot-killed" / "index.sqlite",
            backups / ".backup.tgdb-json-killed",
        ]
        kept = [
            index,
            root / "replica-bundles" / ("a" * 64 + ".tgdb"),
            backups / "waiting-to-be-sent.tgdb",
            root / "settings.json",
        ]
        for path in [*leftovers, *kept[1:]]:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"content")
        replica.startup_recovery_evidence()
        assert not any(path.exists() for path in leftovers)
        assert not (root / "replica-bundles" / ".snapshot-killed").exists()
        assert all(path.exists() for path in kept)

        # A restore that waits for its restart needs its index; look at nothing.
        leftovers[0].write_bytes(b"content")
        replica.journal.set("activation", {"id": "a" * 64})
        cast(StagedSnapshotStore, replica._staged_store()).remove_leftovers()
        assert leftovers[0].exists() and index.exists()
    finally:
        store.close()


def test_rows_encoded_together_equal_rows_encoded_one_by_one(tmp_path):
    rows = [
        {"_id": 1, "name": 'Café "x" \\ 界 \U0001f600', "none": None, "yes": True},
        {"_id": Int64(2**40), "part": [{"size": Int64(3)}, {}], "ratio": 0.1},
        {"_id": ObjectId("a" * 24), "at": datetime(2026, 1, 1, tzinfo=UTC)},
        {"_id": b"\x00\xff", "large": "x" * 3_000_000},
        *({"_id": f"row-{index}", "n": index} for index in range(5000)),
    ]
    encoder = json.JSONEncoder(
        default=json_util.default, allow_nan=False, separators=(",", ":")
    )
    target = io.BytesIO()
    writer = snapshot_stream._Writer(target, tmp_path, 0, None)
    assert writer.rows(iter(rows)) == len(rows)
    writer.flush()
    expected = ",".join("".join(encoder.iterencode(row)) for row in rows)
    assert target.getvalue() == expected.encode()
    with pytest.raises(ValueError):
        writer.rows([{"_id": 1, "ratio": float("nan")}])
    assert writer.rows([]) == 0


def test_large_rows_are_not_collected_in_memory(tmp_path, monkeypatch):
    """The number of rows per call follows their size, and grows step by step."""
    sizes = []

    class Encoder:
        def encode(self, rows):
            sizes.append(len(rows))
            return encode(rows)

    encode = snapshot_stream._ENCODER.encode
    monkeypatch.setattr(snapshot_stream, "_ENCODER", Encoder())
    path = Path(tmp_path / "rows")
    with path.open("wb", buffering=0) as target:
        writer = snapshot_stream._Writer(target, tmp_path, 0, None)
        writer.rows({"_id": index, "text": "x" * 200_000} for index in range(40))
        assert max(sizes) == 2
        sizes.clear()
        writer.rows({"_id": index} for index in range(20_000))
        assert max(sizes) == snapshot_stream.ROWS_PER_WRITE
