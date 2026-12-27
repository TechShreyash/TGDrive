"""Stop TGDrive after every saved change of a job and check what a restart does.

Each test records a copy of the database, of Telegram and of the staged file after
every commit and every sent message. A new process then starts from each copy.
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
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
from tgdrive.transfers.background import BackgroundAdmission
from tgdrive.transfers.tasks import (
    UPLOAD_RESTART_ERROR,
    TransferRegistry,
    TransferStatus,
)
from tgdrive.transfers.uploads import ResumableUploads

CONTENT = b"immutable bytes"


@dataclass
class Moment:
    """Everything that survives a power loss."""

    label: str
    rows: dict[str, list[dict]]
    # Telegram remembers which request made which message.
    sent: dict[int, object]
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

    def moment(self, label="now"):
        assert self.telegram is not None and self.staging is not None
        with self._lock:
            return Moment(
                label,
                {
                    name: copy.deepcopy(collection.rows)
                    for name, collection in self.db.collections.items()
                },
                dict(self.telegram.random_ids),
                dict(self.telegram.messages),
                {
                    path.name: path.read_bytes()
                    for path in self.staging.glob("*.part")
                    if path.is_file()
                },
            )

    def record(self, label):
        if self.telegram is not None and self.staging is not None:
            self.moments.append(self.moment(label))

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
        self.pool.background = BackgroundAdmission()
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


async def restart_from(monkeypatch, root, moment, *, backend=None, telegram=None):
    backend = backend or FakeMongoBackend()
    for name, rows in moment.rows.items():
        backend.db[name].rows = copy.deepcopy(rows)
    telegram = telegram or Telegram()
    telegram.random_ids = dict(moment.sent)
    telegram.messages = dict(moment.messages)
    staging = root / "cache" / "receipts"
    staging.mkdir(parents=True)
    for name, content in moment.staged.items():
        (staging / name).write_bytes(content)
    # A restart keeps its folder; each copy here has its own.
    for row in backend.db.jobs.rows:
        lifecycle = row.get("data", {}).get("lifecycle", {})
        if path := lifecycle.get("local_path"):
            lifecycle["local_path"] = str(staging / Path(path).name)
    process = Process(monkeypatch, root, backend, telegram)
    if isinstance(backend, RecordingBackend):
        backend.telegram, backend.staging = telegram, staging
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
            record = process.manager.registry.get(item["id"])
            if record.task is not None:
                await record.task
            files = process.files()
            assert record.terminal, moment.label
            # The report always matches the drive.
            assert len(files) == (record.status is TransferStatus.COMPLETED)
            assert len(process.telegram.messages) == len(files)
            if record.status is TransferStatus.ERROR:
                assert record.requires_new_upload
                assert "Start a new upload" in (record.error or "")
            # Nothing is removed from Telegram, and no staged byte stays behind.
            assert process.telegram.deleted == []
            assert not list(process.staging.glob("*.part")), moment.label
            assert process.uploads.reservations() == []
            # The user can upload another file right away.
            again = await process.uploads.create_async("two.bin", "/", len(CONTENT))
            await process.uploads.append(again["id"], 0, CONTENT)
            second = await process.uploads.complete(again["id"])
            await second.task
            assert second.status is TransferStatus.COMPLETED
            assert len(process.files()) == len(files) + 1
            outcomes.append((bool(saved), record.status))
        finally:
            await process.close()
    # The file is safe from the moment its job is saved, which is before the
    # browser hears that the upload is complete.
    assert set(outcomes) == {
        (False, TransferStatus.ERROR),
        (True, TransferStatus.COMPLETED),
    }


class PowerLoss(Exception):
    """This job stops here, and nothing after this point is saved."""


STAGES = ("waiting", "dispatched", "second part", "sent", "in catalog")


class StoppingTelegram(Telegram):
    """Keeps the sent bytes, and can stop a file at its stage."""

    def __init__(self, stages=None):
        super().__init__()
        self.stages = stages or {}
        self.order = []
        self.active = self.most_active = 0

    async def send_staged(
        self, _channel, path, *, random_id, file_name, before_dispatch=None, **options
    ):
        name = file_name.split(".tgdrive-part")[0]
        offset, size = options["offset"], options["size"]
        stage = self.stages.get(name)
        self.active += 1
        self.most_active = max(self.most_active, self.active)
        try:
            await asyncio.sleep(0)
            content = path.read_bytes()[offset : offset + size]
            if hashlib.sha256(content).hexdigest() != options["expected_sha256"]:
                raise ValueError("Staged file changed before Telegram publication")
            assert before_dispatch is not None
            await before_dispatch()
            if stage == "dispatched" or (stage == "second part" and offset):
                raise PowerLoss
            self.order.append(name)
            if random_id not in self.random_ids:
                message_id = 101 + len(self.random_ids)
                self.random_ids[random_id] = self.messages[message_id] = (
                    SimpleNamespace(
                        id=message_id,
                        document=SimpleNamespace(file_size=size, content=content),
                    )
                )
            return self.random_ids[random_id]
        finally:
            self.active -= 1

    def content(self, file):
        parts = file.get("parts") or [file]
        return b"".join(
            self.messages[part["message_id"]].document.content for part in parts
        )


@pytest.fixture
async def accepted(tmp_path, monkeypatch):
    """Accept files in one run of TGDrive and stop each of them at its stage."""

    async def accept(stages):
        backend = RecordingBackend()
        names = [f"{index:02}.bin" for index in range(len(stages))]
        telegram = StoppingTelegram(dict(zip(names, stages, strict=True)))
        process = Process(
            monkeypatch,
            tmp_path / "accepted",
            backend,
            telegram,
            store=new_store(backend=backend),
        )
        await process.start()
        backend.telegram, backend.staging = telegram, process.staging
        manager = process.manager
        # Files above 10 bytes need two messages.
        cast(SimpleNamespace, manager.settings).bot_upload_limit = 10
        upload, add_file = manager._upload_path, manager.store.add_file
        save_failure = manager.registry._save_failure

        async def upload_path(record, path, destination, name, size):
            if telegram.stages[name] != "waiting":
                await upload(record, path, destination, name, size)

        def add(destination, name, *args, **kwargs):
            if telegram.stages[name] == "sent":
                raise PowerLoss
            add_file(destination, name, *args, **kwargs)
            raise PowerLoss

        async def save(record, exc, **options):
            if not isinstance(exc, PowerLoss):
                await save_failure(record, exc, **options)

        monkeypatch.setattr(manager, "_upload_path", upload_path)
        monkeypatch.setattr(manager.store, "add_file", add)
        monkeypatch.setattr(manager.registry, "_save_failure", save)
        contents = {}
        for name, stage in zip(names, stages, strict=True):
            content = f"{name}:{stage}"[:20].encode().ljust(20, b".")
            content = content if stage == "second part" else content[:9]
            contents[name] = content
            item = await process.uploads.create_async(name, "/", len(content))
            await process.uploads.append(item["id"], 0, content)
            job = await process.uploads.complete(item["id"])
            await job.task
            assert not job.terminal
        moment = backend.moment()
        backend.telegram = None
        await process.close()
        return moment, contents

    return accept


def assert_exact(process, contents):
    """Every accepted file is in the drive once, with the accepted bytes."""
    names = [file["name"] for file in process.files()]
    assert sorted(names) == sorted(contents)
    files = [row for row in process.backend.db.nodes.rows if row["kind"] == "file"]
    assert len(files) == len(names)
    for file in files:
        assert process.telegram.content(file) == contents[file["name"]]
    used = [
        part["message_id"] for file in files for part in file.get("parts") or [file]
    ]
    assert sorted(used) == sorted(process.telegram.messages)
    assert process.telegram.deleted == []


async def finish(process):
    tasks = [job.task for job in process.manager.registry.list() if job.task]
    await asyncio.gather(*tasks)


async def test_restart_stores_every_accepted_file_once(accepted, tmp_path, monkeypatch):
    stages = [STAGES[index % len(STAGES)] for index in range(30)]
    moment, contents = await accepted(stages)
    assert len(moment.staged) == 30 and len(moment.messages) == 18
    commits_before = len(moment.rows["operations"])
    assert commits_before == 6

    telegram = StoppingTelegram()
    process = await restart_from(
        monkeypatch, tmp_path / "next", moment, telegram=telegram
    )
    try:
        jobs = process.manager.registry.list()
        # The browser sees accepted uploads continue, not fail.
        assert {job.status for job in jobs} <= {
            TransferStatus.QUEUED,
            TransferStatus.RUNNING,
            TransferStatus.COMPLETED,
        }
        waiting = next(job for job in jobs if job.context["name"] == "25.bin")
        assert (await process.uploads.inspect(waiting.id))["state"] == "queued"
        await finish(process)
        assert {job.status for job in jobs} == {TransferStatus.COMPLETED}
        assert_exact(process, contents)
        # They took turns in the order in which they had been accepted.
        assert telegram.most_active == 1
        assert telegram.order == sorted(telegram.order)
        assert process.uploads.reservations() == []
        assert not list(process.staging.glob("*"))
        states = {row["data"]["state"] for row in process.backend.db.receipts.rows}
        assert states == {"finished"}
    finally:
        await process.close()


async def test_second_stop_during_recovery_still_stores_each_file_once(
    accepted, tmp_path, monkeypatch
):
    moment, contents = await accepted([*STAGES, "waiting"])
    backend = RecordingBackend()
    process = await restart_from(
        monkeypatch,
        tmp_path / "second",
        moment,
        backend=backend,
        telegram=StoppingTelegram(),
    )
    await finish(process)
    assert_exact(process, contents)
    backend.telegram = None
    await process.close()

    assert len(backend.moments) > 12
    for index, stopped in enumerate(backend.moments):
        process = await restart_from(
            monkeypatch, tmp_path / str(index), stopped, telegram=StoppingTelegram()
        )
        try:
            await finish(process)
            assert_exact(process, contents)
        finally:
            await process.close()


async def test_missing_or_damaged_staged_file_fails_alone(
    accepted, tmp_path, monkeypatch
):
    moment, contents = await accepted(["waiting"] * 4 + ["dispatched"] * 2)
    jobs = {row["data"]["lifecycle"]["name"]: row["_id"] for row in moment.rows["jobs"]}
    del moment.staged[jobs["00.bin"] + ".part"]
    for name in ("01.bin", "04.bin"):
        moment.staged[jobs[name] + ".part"] = b"*" * len(contents[name])
    lost = {"00.bin", "01.bin", "04.bin"}
    kept = {name: content for name, content in contents.items() if name not in lost}
    for attempt in ("first", "second"):
        backend = RecordingBackend()
        process = await restart_from(
            monkeypatch,
            tmp_path / attempt,
            moment,
            backend=backend,
            telegram=StoppingTelegram(),
        )
        try:
            await finish(process)
            assert_exact(process, kept)
            for name in lost:
                job = process.manager.registry.get(jobs[name])
                assert job.status is TransferStatus.ERROR
                assert job.requires_new_upload
                assert job.error == UPLOAD_RESTART_ERROR
                with pytest.raises(ValueError, match="Start a new upload"):
                    await process.manager.retry_job(job.id)
                assert process.uploads.get_unchecked(job.id)["state"] == "failed"
            assert process.uploads.reservations() == []
            assert not list(process.staging.glob("*"))
            # The same answer after one more restart.
            moment = backend.moment()
        finally:
            backend.telegram = None
            await process.close()


async def test_failed_upload_keeps_its_bytes_and_retry_after_a_restart(
    accepted, tmp_path, monkeypatch
):
    moment, contents = await accepted(["waiting", "waiting"])
    for row, retryable in zip(moment.rows["jobs"], (False, True), strict=True):
        row["data"].update(status="error", error="Telegram refused this message")
        row["data"]["lifecycle"]["restart_retryable"] = retryable
    process = await restart_from(
        monkeypatch, tmp_path / "next", moment, telegram=StoppingTelegram()
    )
    try:
        await finish(process)
        # Only a lost connection is tried again without being asked.
        assert_exact(process, {"01.bin": contents["01.bin"]})
        [failed] = [
            job
            for job in process.manager.registry.list()
            if job.status is TransferStatus.ERROR
        ]
        assert failed.error == "Telegram refused this message"
        await process.manager.retry_job(failed.id)
        await finish(process)
        assert_exact(process, contents)
    finally:
        await process.close()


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
