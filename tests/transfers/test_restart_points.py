"""Stop TGDrive after every saved change of a job and check what a restart does.

Each test records a copy of the database, of Telegram and of the staged file after
every commit and every sent message. A new process then starts from each copy.
"""

from __future__ import annotations

import asyncio
import copy
import threading
import time
import traceback
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest

from tests.support.mongo_fixtures import (
    Database,
    FakeMongoBackend,
    new_store,
    register_test_backend,
)
from tests.support.transfer_fixtures import Telegram, manager_for
from tgdrive.core.config import Settings
from tgdrive.storage.mongo_store import MongoStore
from tgdrive.telegram.client_pool import ClientPool
from tgdrive.transfers.tasks import TransferRegistry, TransferStatus
from tgdrive.transfers.uploads import ResumableUploads

CONTENT = b"immutable bytes"


@dataclass
class Moment:
    """Everything that survives a power loss."""

    label: str
    rows: dict[str, list[dict]]
    messages: dict[int, object]
    staged: dict[str, bytes]


class LoopGuard:
    """The database lock of the fixture; it reports calls made on the event loop."""

    def __init__(self):
        self._lock = threading.RLock()
        self.armed = False
        self.on_loop: list[str] = []

    def __enter__(self):
        if self.armed:
            with suppress(RuntimeError):
                asyncio.get_running_loop()
                self.on_loop.append("".join(traceback.format_stack(limit=8)))
        self._lock.acquire()

    def __exit__(self, *_error):
        self._lock.release()


class RecordingBackend(FakeMongoBackend):
    def __init__(self):
        super().__init__()
        self._lock = self.guard = LoopGuard()
        self.db = Database(self.guard)
        self.moments: list[Moment] = []
        self.commits = 0
        self.telegram: Telegram | None = None
        self.staging: Path | None = None

    def record(self, label):
        if self.telegram is None or self.staging is None:
            return
        self.moments.append(
            Moment(
                label,
                {
                    name: copy.deepcopy(collection.rows)
                    for name, collection in self.db.collections.items()
                },
                dict(self.telegram.messages),
                {
                    path.name: path.read_bytes()
                    for path in self.staging.glob("*.part")
                    if path.is_file()
                },
            )
        )

    def write(self, collection, method, *args, **kwargs):
        result = super().write(collection, method, *args, **kwargs)
        self.commits += 1
        self.record(f"write {self.commits}")
        return result

    @contextmanager
    def session_transaction(self):
        with super().session_transaction() as session:
            yield session
        self.commits += 1
        self.record(f"commit {self.commits}")


class Process:
    """One run of TGDrive over a database, a channel and a staging folder."""

    def __init__(self, monkeypatch, root, backend, telegram, *, store=None):
        self.backend, self.telegram = backend, telegram
        self.pool = ClientPool([telegram])
        self.staging = root / "cache" / "receipts"
        register_test_backend(monkeypatch, root / "data", backend)
        self.manager = manager_for(
            root,
            self.pool,
            store=store or MongoStore(backend),
            registry=TransferRegistry(mongo=backend.db.jobs, mongo_backend=backend),
        )
        settings = SimpleNamespace(
            mongodb_uri=SimpleNamespace(get_secret_value=lambda: "mongodb://x.invalid"),
            mongodb_database="tgdrive",
            resolved_cache_dir=root / "cache",
            resolved_data_dir=root / "data",
            max_concurrent_transfers=1,
            upload_limit=1024,
            staging_budget_bytes=4096,
            min_free_bytes=0,
            upload_session_ttl_seconds=60,
        )
        self.uploads = ResumableUploads(settings, self.manager)
        self.manager.uploads = self.uploads
        self.manager.settings = cast(
            Settings, SimpleNamespace(**vars(self.manager.settings) | vars(settings))
        )

    async def start(self):
        await self.pool.start()
        await self.manager.recover()

    async def close(self):
        await self.manager.close()
        await self.pool.stop()

    def files(self):
        return list(self.manager.store.list_directory("/").values())


async def restart_from(monkeypatch, root, moment):
    backend = FakeMongoBackend()
    for name, rows in moment.rows.items():
        backend.db[name].rows = copy.deepcopy(rows)
    telegram = Telegram()
    telegram.messages = dict(moment.messages)
    staging = root / "cache" / "receipts"
    staging.mkdir(parents=True)
    for name, content in moment.staged.items():
        (staging / name).write_bytes(content)
    process = Process(monkeypatch, root, backend, telegram)
    await process.start()
    return process


@pytest.fixture
async def original(tmp_path, monkeypatch):
    backend, telegram = RecordingBackend(), Telegram()
    process = Process(
        monkeypatch,
        tmp_path / "original",
        backend,
        telegram,
        store=new_store(backend=backend),
    )
    await process.start()
    backend.telegram, backend.staging = telegram, process.staging
    yield process
    backend.telegram = None
    await process.close()


async def test_upload_is_whole_or_reported_at_every_restart_point(
    original, tmp_path, monkeypatch
):
    backend, telegram = original.backend, original.telegram
    send = telegram.send_staged

    async def recorded_send(*args, **kwargs):
        message = await send(*args, **kwargs)
        backend.record("sent")
        return message

    monkeypatch.setattr(telegram, "send_staged", recorded_send)
    item = await original.uploads.create_async("one.bin", "/", len(CONTENT))
    await original.uploads.append(item["id"], 0, CONTENT)
    backend.record("received")
    job = await original.uploads.complete(item["id"])
    await job.task
    assert job.status is TransferStatus.COMPLETED
    assert not list(original.staging.glob("*.part"))

    outcomes = []
    for index, moment in enumerate(backend.moments):
        saved = [row["data"] for row in moment.rows["jobs"] if "data" in row]
        if moment.messages:
            # A message can only exist after the identity that finds it was saved.
            [data] = saved
            assert data["lifecycle"]["send_started"], moment.label
            [part] = data["lifecycle"]["multipart_plan"]["parts"]
            assert part["random_id"] and part["sender"] == telegram.name
        process = await restart_from(monkeypatch, tmp_path / str(index), moment)
        try:
            files = process.files()
            record = process.manager.registry.get(item["id"])
            assert record.task is None, moment.label
            assert record.terminal, moment.label
            # The report always matches the drive.
            assert len(files) == (record.status is TransferStatus.COMPLETED)
            if record.status is TransferStatus.ERROR:
                assert record.requires_new_upload
                assert "Start a new upload" in (record.error or "")
            # Nothing is sent again or removed, and no staged byte stays behind.
            assert process.telegram.calls == [] and process.telegram.deleted == []
            assert not list(process.staging.glob("*.part")), moment.label
            assert process.uploads.reservations() == []
            # The user can upload the file again right away.
            again = await process.uploads.create_async("two.bin", "/", len(CONTENT))
            await process.uploads.append(again["id"], 0, CONTENT)
            second = await process.uploads.complete(again["id"])
            await second.task
            assert second.status is TransferStatus.COMPLETED
            assert len(process.files()) == len(files) + 1
            outcomes.append(record.status)
        finally:
            await process.close()
    # The file is safe from the moment its catalog change is saved.
    first = outcomes.index(TransferStatus.COMPLETED)
    assert set(outcomes[:first]) == {TransferStatus.ERROR}
    assert set(outcomes[first:]) == {TransferStatus.COMPLETED}
    assert backend.moments[first - 1].messages


async def test_small_upload_saves_only_what_a_restart_needs(original):
    item = await original.uploads.create_async("one.bin", "/", len(CONTENT))
    await original.uploads.append(item["id"], 0, CONTENT)
    job = await original.uploads.complete(item["id"])
    await job.task
    assert job.status is TransferStatus.COMPLETED
    # Receipt opened, job created, message about to be sent, file added, job
    # finished, receipt closed.
    assert len(original.backend.moments) == 6


async def test_permanent_delete_finishes_at_every_restart_point(
    original, tmp_path, monkeypatch
):
    store = original.manager.store
    folder = store.create_folder("/", "Old")
    path = "/" + folder["id"]
    for message_id in (77, 78, 79):
        original.telegram.messages[message_id] = SimpleNamespace(id=message_id)
        store.add_file(path, f"{message_id}.bin", message_id, 1)
    store.add_file("/", "kept.bin", 80, 1)
    store.set_trashed(path, True)
    original.backend.moments.clear()
    [job] = await original.manager.start_deletions([path])
    await job.task
    assert job.status is TransferStatus.COMPLETED

    assert len(original.backend.moments) >= 4
    for index, moment in enumerate(original.backend.moments):
        process = await restart_from(monkeypatch, tmp_path / str(index), moment)
        try:
            record = process.manager.registry.get(job.id)
            if record.task is not None:
                await record.task
            assert record.status is TransferStatus.COMPLETED, moment.label
            assert process.manager.store.pending_deletions() == []
            assert process.manager.store.list_trash() == {}
            assert [file["name"] for file in process.files()] == ["kept.bin"]
            statistics = process.manager.store.statistics()
            assert statistics["trashed_files"] == 0
            # Permanent deletion never removes the messages themselves.
            assert set(process.telegram.messages) == {77, 78, 79}
            assert process.telegram.delete_calls == 0
        finally:
            await process.close()


async def test_uploads_cancellation_and_deletion_never_block_the_event_loop(original):
    manager, uploads = original.manager, original.uploads
    guard = original.backend.guard
    folder = await asyncio.to_thread(manager.store.create_folder, "/", "Folder")
    path = "/" + folder["id"]
    guard.armed = True

    async def upload(name, parent):
        item = await uploads.create_async(name, parent, len(CONTENT))
        await uploads.append(item["id"], 0, CONTENT)
        return await uploads.complete(item["id"])

    first = await upload("one.bin", path)
    await first.task
    original.telegram.block = True
    original.telegram.started.clear()
    stuck = await upload("two.bin", path)
    await original.telegram.started.wait()
    await uploads.inspect(stuck.id)
    manager.registry._cancel_grace = 0.0
    await uploads.cancel(stuck.id)
    await asyncio.gather(stuck.task, return_exceptions=True)
    original.telegram.block = False
    assert (await manager.cancel_job(first.id)).status is TransferStatus.COMPLETED
    await manager.cancel_job(stuck.id)
    await stuck.task
    assert stuck.status is TransferStatus.CANCELLED

    await asyncio.to_thread(manager.store.set_trashed, path, True)
    [deletion] = await manager.start_deletions([path])
    await deletion.task
    assert deletion.status is TransferStatus.COMPLETED
    await manager.registry.prune(now=time.time() + 7200)
    guard.armed = False
    assert not guard.on_loop, guard.on_loop[0]
