from __future__ import annotations

import asyncio
import copy
import gc
import hashlib
import logging
import os
import threading
import weakref
from collections.abc import Awaitable, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import FastAPI, Request
from pydantic import SecretStr
from pymongo.errors import ConnectionFailure

import tgdrive.transfers.uploads as module
from tests.support.mongo_fixtures import new_store, register_test_backend
from tgdrive.storage.mongo import DatabaseUnavailable, for_directory
from tgdrive.storage.store import folder_upload_at_destination
from tgdrive.transfers.tasks import (
    TransferCapacityError,
    TransferRecord,
    TransferRegistry,
    TransferStatus,
)
from tgdrive.transfers.uploads import CHUNK_SIZE, ResumableUploads, UploadError

pytestmark = pytest.mark.usefixtures("mongo_backend")


@pytest.fixture
def mongo_backend(tmp_path, monkeypatch):
    return register_test_backend(monkeypatch, tmp_path / "data")


class Manager:
    uploads: ResumableUploads
    cancel_job: Callable[[str], Awaitable[TransferRecord]]

    def __init__(self, tmp_path: Path, *, backend=None):
        self.store = new_store()
        if backend is None:
            backend = for_directory(tmp_path / "data")
        assert backend is not None
        self.registry = TransferRegistry(mongo=backend.db.jobs, mongo_backend=backend)
        self.enqueued = 0

    async def enqueue_upload(
        self,
        source,
        destination,
        name,
        size,
        *,
        transfer_id,
        destination_id=None,
        folder_upload=None,
        sha256=None,
        checksums=None,
        modified_at=None,
    ):
        binding = self.store.upload_destination(
            destination, directory_id=destination_id
        )
        self.enqueued += 1
        job = await self.registry.create("queued", transfer_id=transfer_id, total=size)
        job.context.update(
            kind="upload",
            local_path=str(source),
            destination=binding["path"],
            destination_id=binding["id"],
            name=name,
            size=size,
            sha256=sha256,
        )
        if folder_upload is not None:
            job.context["folder_upload"] = folder_upload_at_destination(
                folder_upload, binding["path"]
            )
        (await self.registry.persist(job))
        return job


def make(tmp_path: Path, *, manager=None, **overrides):
    config = dict(
        mongodb_uri=SecretStr("mongodb://synthetic.invalid"),
        mongodb_database="tgdrive",
        resolved_cache_dir=tmp_path / "cache",
        resolved_data_dir=tmp_path / "data",
        max_concurrent_transfers=2,
        upload_limit=CHUNK_SIZE * 3,
        staging_budget_bytes=CHUNK_SIZE * 6,
        min_free_bytes=0,
        upload_session_ttl_seconds=60,
    )
    config.update(overrides)
    manager = manager or Manager(tmp_path)
    return ResumableUploads(SimpleNamespace(**config), manager), manager


async def lose_staged_bytes(uploads, upload_id):
    """Stop as planned, then return with fewer bytes than were saved."""
    await uploads.save_progress()
    os.truncate(uploads.path(upload_id), uploads.get(upload_id)["offset"] - 1)
    uploads.close()


async def test_restart_fails_receipt_without_its_bytes_and_reclaims_its_reservation(
    tmp_path,
):
    uploads, manager = make(tmp_path, staging_budget_bytes=CHUNK_SIZE + 4)
    item = uploads.create("example.bin", "/", CHUNK_SIZE + 4)
    await uploads.append(item["id"], 0, b"a" * CHUNK_SIZE)
    await lose_staged_bytes(uploads, item["id"])
    active = await manager.registry.create("queued", context={"kind": "remote"})
    manager.registry.close()
    backend = for_directory(tmp_path / "data")
    assert backend is not None
    restarted, manager = make(tmp_path, staging_budget_bytes=CHUNK_SIZE + 4)
    manager.registry.close()
    manager.registry = TransferRegistry(
        max_entries=1, mongo=backend.db.jobs, mongo_backend=backend
    )
    with pytest.raises(RuntimeError, match="too many active transfers"):
        await manager.registry.create("queued")

    await restarted.settle_interrupted()
    assert manager.registry.get(active.id).status is TransferStatus.QUEUED
    failed = manager.registry.get(item["id"])
    assert failed.status is TransferStatus.ERROR
    assert failed.current == CHUNK_SIZE
    assert failed.context["name"] == "example.bin"
    assert restarted.get_unchecked(item["id"])["state"] == "failed"
    assert not restarted.path(item["id"]).exists()
    assert restarted.reservations() == []

    with pytest.raises(UploadError, match="Start a new upload") as problem:
        await restarted.append(item["id"], CHUNK_SIZE, b"last")
    assert problem.value.status == 410
    with pytest.raises(UploadError, match="Start a new upload"):
        await restarted.complete(item["id"])
    await manager.registry.update(active.id, status=TransferStatus.COMPLETED)
    replacement = await restarted.create_async("example.bin", "/", CHUNK_SIZE + 4)
    assert replacement["id"] != item["id"]
    assert replacement["offset"] == 0
    assert manager.enqueued == 0


async def test_failed_receipt_cleanup_retries_without_restoring_expired_history(
    tmp_path, monkeypatch
):
    uploads, manager = make(tmp_path, staging_budget_bytes=CHUNK_SIZE + 4)
    item = uploads.create("stuck.bin", "/", CHUNK_SIZE + 4)
    await uploads.append(item["id"], 0, b"a" * CHUNK_SIZE)
    await lose_staged_bytes(uploads, item["id"])
    manager.registry.close()
    restarted, manager = make(tmp_path, staging_budget_bytes=CHUNK_SIZE + 4)

    with monkeypatch.context() as patch:
        patch.setattr(
            "tgdrive.transfers.multipart_transfer.discard_upload_stage",
            Mock(side_effect=PermissionError("Synthetic staging failure")),
        )
        await restarted.settle_interrupted()
        # The bytes are still on disk, so their reservation must stay counted.
        assert manager.registry.get(item["id"]).status is TransferStatus.ERROR
        assert [row["id"] for row in restarted.reservations()] == [item["id"]]
        with pytest.raises(UploadError, match="reserved by other transfers"):
            await restarted.create_async("next.bin", "/", CHUNK_SIZE + 4)

    del manager.registry._records[item["id"]]
    await restarted.settle_interrupted(report_failures=False)
    assert item["id"] not in manager.registry._records
    assert restarted.get_unchecked(item["id"])["state"] == "failed"
    assert not restarted.path(item["id"]).exists()
    assert restarted.reservations() == []
    replacement = await restarted.create_async("next.bin", "/", CHUNK_SIZE + 4)
    assert replacement["offset"] == 0


async def test_complete_is_idempotent_after_worker_removed_staging(tmp_path):
    uploads, manager = make(tmp_path)
    item = uploads.create("one.bin", "/", 3)
    await uploads.append(item["id"], 0, b"one")
    first = await uploads.complete(item["id"])
    (await manager.registry.update(first.id, status=TransferStatus.COMPLETED))
    uploads.path(item["id"]).unlink()
    uploads.release(item["id"])
    second = await uploads.complete(item["id"])
    assert first.id == second.id
    assert manager.enqueued == 1


@pytest.mark.parametrize("state", ["finished", "cancelled"])
async def test_terminal_receipt_cache_uses_persisted_expiry_after_restart(
    tmp_path, mongo_backend, monkeypatch, state
):
    uploads, manager = make(tmp_path)
    item = uploads.create("one.bin", "/", 3)
    if state == "cancelled":
        await uploads.cancel(item["id"])
    else:
        await uploads.append(item["id"], 0, b"one")
        job = await uploads.complete(item["id"])
        (await manager.registry.update(job.id, status=TransferStatus.COMPLETED))
        uploads.path(item["id"]).unlink()
        uploads.release(item["id"])
    saved = mongo_backend.db.receipts.find_one({"_id": item["id"]})
    deadline = saved["purge_at"].timestamp()
    assert deadline > item["expires_at"]

    monkeypatch.setattr(module.time, "time", lambda: item["expires_at"] + 1)
    assert uploads.get_unchecked(item["id"])["state"] == state
    restarted, _ = make(tmp_path, manager=manager)
    assert restarted.get_unchecked(item["id"])["state"] == state

    monkeypatch.setattr(module.time, "time", lambda: deadline + 1)
    replacement = restarted.create("replacement.bin", "/", 3)
    assert [row["id"] for row in restarted._all()] == [replacement["id"]]
    assert item["id"] not in restarted._items
    assert item["id"] not in restarted._terminal_expiry
    assert mongo_backend.db.receipts.find_one({"_id": item["id"]}) == saved
    restored, _ = make(tmp_path, manager=manager)
    with pytest.raises(UploadError) as expired:
        restored.get_unchecked(item["id"])
    assert expired.value.status == 404


@pytest.mark.parametrize("status", [TransferStatus.QUEUED, TransferStatus.ERROR])
async def test_receipt_cache_expiry_retains_unfinished_job(
    tmp_path, mongo_backend, monkeypatch, status
):
    uploads, manager = make(tmp_path)
    item = uploads.create("retry.bin", "/", 3)
    job = await manager.registry.create("uploading", transfer_id=item["id"], total=3)
    job.context.update(kind="upload", send_started=True)
    (await manager.registry.update(job.id, status=status))
    item["state"] = "finished"
    uploads._save(item)
    deadline = mongo_backend.db.receipts.find_one({"_id": item["id"]})[
        "purge_at"
    ].timestamp()
    monkeypatch.setattr(module.time, "time", lambda: deadline + 1)

    assert uploads.get_unchecked(item["id"])["state"] == "finished"
    assert [row["id"] for row in uploads._all()] == [item["id"]]
    assert uploads.path(item["id"]).is_file()
    assert manager.registry.get(job.id).context["send_started"] is True


async def test_receipt_lock_waiters_keep_expired_cache_owned(
    tmp_path, mongo_backend, monkeypatch
):
    uploads, _ = make(tmp_path)
    item = uploads.create("cancelled.bin", "/", 3)
    await uploads.cancel(item["id"])
    deadline = mongo_backend.db.receipts.find_one({"_id": item["id"]})[
        "purge_at"
    ].timestamp()
    lock = uploads.locks.setdefault(item["id"], asyncio.Lock())
    reference = weakref.ref(lock)
    await lock.acquire()
    waiting = asyncio.create_task(uploads.cancel(item["id"]))
    try:
        await asyncio.sleep(0)
        assert not waiting.done()
        monkeypatch.setattr(module.time, "time", lambda: deadline + 1)
        assert [row["id"] for row in uploads._all()] == [item["id"]]

        lock.release()
        lock = None
        # The awakened waiter owns the old lock before it resumes execution.
        assert reference() is uploads.locks[item["id"]]
        assert [row["id"] for row in uploads._all()] == [item["id"]]
        assert (await waiting)["state"] == "cancelled"
        gc.collect()
        assert reference() is None
        assert item["id"] not in uploads.locks
        assert uploads._all() == []
    finally:
        if lock is not None:
            lock.release()
        waiting.cancel()
        await asyncio.gather(waiting, return_exceptions=True)


async def test_idle_receipt_locks_are_released_after_failed_lookups(tmp_path):
    uploads, _ = make(tmp_path)
    for index in range(20):
        with pytest.raises(UploadError) as missing:
            await uploads.cancel(f"{index:032x}")
        assert missing.value.status == 404
        del missing
    gc.collect()
    assert not uploads.locks


async def test_receipt_logs_acceptance_once_without_chunk_or_private_data(
    tmp_path, caplog
):
    caplog.set_level(logging.INFO, logger="tgdrive.transfers.uploads")
    uploads, manager = make(tmp_path)
    item = uploads.create("private-name.bin", "/", 3)
    await uploads.append(item["id"], 0, b"one")
    assert not caplog.records
    await uploads.complete(item["id"])
    await uploads.complete(item["id"])

    assert len(caplog.records) == 1
    assert (
        f"Device upload accepted id={item['id']} job_id={item['id']} bytes=3"
        in caplog.text
    )
    assert "verify_seconds=" in caplog.text and "handoff_seconds=" in caplog.text
    assert "private-name" not in caplog.text
    assert "one" not in caplog.text
    uploads.close()
    manager.registry.close()


async def test_corrupted_receipt_logs_failed_verification_without_acceptance(
    tmp_path, caplog
):
    caplog.set_level(logging.INFO, logger="tgdrive.transfers.uploads")
    uploads, manager = make(tmp_path)
    item = uploads.create("private-name.bin", "/", 3)
    await uploads.append(item["id"], 0, b"one")
    uploads.path(item["id"]).write_bytes(b"two")
    with pytest.raises(UploadError, match="checksum"):
        await uploads.complete(item["id"])
    assert "Device upload verification failed" in caplog.text
    assert "cancel this receipt and upload the original file again" in caplog.text
    assert "Device upload accepted" not in caplog.text
    assert "private-name" not in caplog.text
    uploads.close()
    manager.registry.close()


async def test_complete_rejects_corrupted_and_missing_staging(tmp_path):
    uploads, manager = make(tmp_path)
    item = uploads.create("one.bin", "/", 3)
    await uploads.append(item["id"], 0, b"one")
    uploads.path(item["id"]).write_bytes(b"two")
    with pytest.raises(UploadError, match="checksum"):
        await uploads.complete(item["id"])
    uploads.path(item["id"]).unlink()
    with pytest.raises(UploadError, match="missing"):
        await uploads.complete(item["id"])
    assert manager.enqueued == 0


async def test_wrong_offset_and_short_nonfinal_chunks_do_not_advance(tmp_path):
    uploads, _ = make(tmp_path)
    item = uploads.create("big.bin", "/", CHUNK_SIZE + 1)
    with pytest.raises(UploadError, match="offset") as conflict:
        await uploads.append(item["id"], 1, b"wrong")
    assert conflict.value.status == 409
    assert conflict.value.code == "UPLOAD_OFFSET_CHANGED"
    with pytest.raises(UploadError, match="last chunk") as invalid:
        await uploads.append(item["id"], 0, b"short")
    assert invalid.value.code == "UPLOAD_ERROR"
    assert uploads.get(item["id"])["offset"] == 0
    assert uploads.path(item["id"]).stat().st_size == 0


async def test_inspection_expires_and_cleans_receipt_under_its_lock(
    tmp_path, monkeypatch
):
    uploads, _ = make(tmp_path)
    item = uploads.create("expired.bin", "/", 3)
    await uploads.append(item["id"], 0, b"one")
    deadline = uploads.get_unchecked(item["id"])["expires_at"]
    monkeypatch.setattr(module.time, "time", lambda: deadline + 1)

    with pytest.raises(UploadError) as expired:
        await uploads.inspect(item["id"])

    assert expired.value.status == 410
    assert uploads.get_unchecked(item["id"])["state"] == "cancelled"
    assert not uploads.path(item["id"]).exists()


async def test_failed_disk_write_leaves_the_offset_for_a_safe_replay(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(module, "CHUNK_SIZE", 3)
    uploads, _ = make(tmp_path)
    item = uploads.create("two.bin", "/", 6)
    await uploads.append(item["id"], 0, b"one")
    sha256 = hashlib.sha256

    def broken(content):
        # The bytes reached the file, but nothing confirmed them.
        assert uploads.path(item["id"]).read_bytes() == b"onetwo"
        raise OSError("synthetic disk failure")

    monkeypatch.setattr(module.hashlib, "sha256", broken)
    with pytest.raises(OSError, match="synthetic disk"):
        await uploads.append(item["id"], 3, b"two")
    monkeypatch.setattr(module.hashlib, "sha256", sha256)
    assert (await uploads.inspect(item["id"]))["offset"] == 3
    await uploads.append(item["id"], 3, b"END")
    assert uploads.path(item["id"]).read_bytes() == b"oneEND"
    with pytest.raises(UploadError) as repeated:
        await uploads.append(item["id"], 3, b"END")
    assert repeated.value.code == "UPLOAD_OFFSET_CHANGED"
    assert [chunk["sha256"] for chunk in uploads.get(item["id"])["checksums"]] == [
        hashlib.sha256(content).hexdigest() for content in (b"one", b"END")
    ]


async def test_chunks_need_no_database_and_save_progress_every_ten_seconds(
    tmp_path, monkeypatch, caplog
):
    monkeypatch.setattr(module, "CHUNK_SIZE", 1)
    monkeypatch.setattr(module, "_SMALL_UPLOAD_BYTES", 9)
    sync = Mock(wraps=os.fsync)
    monkeypatch.setattr(module.os, "fsync", sync)
    uploads, manager = make(tmp_path)
    item = uploads.create("ten.bin", "/", 10)
    backend, reads = uploads._mongo_backend, Mock(side_effect=AssertionError)
    write = Mock(wraps=backend.write)
    monkeypatch.setattr(backend, "write", write)
    monkeypatch.setattr(manager.store, "upload_destination", reads)
    for offset in range(4):
        await uploads.append(item["id"], offset, b"x")
    assert write.call_count == sync.call_count == 0

    clock = module.time.monotonic
    monkeypatch.setattr(module.time, "monotonic", lambda: clock() + 11)
    write.side_effect = ConnectionFailure("synthetic outage")
    # The bytes are safe on disk, so an outage must not refuse them.
    for offset in range(4, 6):
        await uploads.append(item["id"], offset, b"x")
    assert write.call_count == 1
    assert "Could not save upload progress" in caplog.text
    monkeypatch.setattr(module.time, "monotonic", lambda: clock() + 22)
    write.side_effect = None
    for offset in range(6, 10):
        await uploads.append(item["id"], offset, b"x")
    assert write.call_count == sync.call_count == 2
    row = backend.db.receipts.find_one({"_id": item["id"]})
    assert row is not None
    assert row["data"]["offset"] == len(row["data"]["checksums"]) == 7
    assert uploads.get_unchecked(item["id"])["offset"] == 10


async def test_small_uploads_and_last_chunks_cost_no_save_and_no_sync(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(module, "CHUNK_SIZE", 1)
    monkeypatch.setattr(module, "_SAVE_SECONDS", 0.0)
    monkeypatch.setattr(module, "_SMALL_UPLOAD_BYTES", 4)
    sync = Mock(wraps=os.fsync)
    monkeypatch.setattr(module.os, "fsync", sync)
    uploads, _ = make(tmp_path)
    write = Mock(wraps=uploads._mongo_backend.write)
    monkeypatch.setattr(uploads._mongo_backend, "write", write)
    for size, saves in ((4, 0), (5, 4)):
        item = uploads.create("file.bin", "/", size)
        write.reset_mock()
        for offset in range(size):
            await uploads.append(item["id"], offset, b"x")
        assert write.call_count == sync.call_count == saves


async def test_disk_confirms_a_fast_upload_in_steps(tmp_path, monkeypatch):
    monkeypatch.setattr(module, "CHUNK_SIZE", 1)
    monkeypatch.setattr(module, "_SMALL_UPLOAD_BYTES", 4)
    monkeypatch.setattr(module, "_SYNC_BYTES", 3)
    sync = Mock(wraps=os.fsync)
    monkeypatch.setattr(module.os, "fsync", sync)
    uploads, _ = make(tmp_path)
    item = uploads.create("ten.bin", "/", 10)
    write = Mock(wraps=uploads._mongo_backend.write)
    monkeypatch.setattr(uploads._mongo_backend, "write", write)
    calls = []
    for offset in range(10):
        await uploads.append(item["id"], offset, b"x")
        calls.append(sync.call_count)
    # One step holds at most three bytes, and none of them needs the database.
    assert calls == [0, 0, 1, 1, 1, 2, 2, 2, 3, 3]
    assert write.call_count == 0


async def test_parallel_uploads_open_their_receipts_together(tmp_path, monkeypatch):
    uploads, _ = make(tmp_path)
    backend = uploads._mongo_backend
    write, together = backend.write, threading.Barrier(3)

    def meet(*args, **kwargs):
        together.wait(5)
        return write(*args, **kwargs)

    monkeypatch.setattr(backend, "write", meet)
    items = await asyncio.gather(
        *(uploads.create_async(f"{index}.bin", "/", 1) for index in range(3))
    )
    assert len({item["id"] for item in items}) == 3
    assert len(uploads.reservations()) == 3


async def test_receipt_end_is_saved_later_when_the_database_is_unavailable(
    tmp_path, monkeypatch, caplog
):
    uploads, manager = make(tmp_path)
    item = uploads.create("one.bin", "/", 3)
    await uploads.append(item["id"], 0, b"one")
    record = await uploads.complete(item["id"])
    backend = uploads._mongo_backend
    with monkeypatch.context() as offline:
        offline.setattr(
            backend, "write", Mock(side_effect=ConnectionFailure("synthetic outage"))
        )
        # The file is stored already, so this must not turn into a failed upload.
        await asyncio.to_thread(uploads.release, item["id"])
    assert "Could not save the end of an upload receipt" in caplog.text
    assert uploads.get_unchecked(item["id"])["state"] == "finished"
    assert uploads.reservations() == []
    receipts = backend.db.receipts
    row = receipts.find_one({"_id": item["id"]})
    assert row is not None and row["data"]["state"] == "receiving"
    await manager.registry.update(record.id, status=TransferStatus.COMPLETED)

    await uploads.create_async("two.bin", "/", 1)
    row = receipts.find_one({"_id": item["id"]})
    assert row is not None
    assert row["data"]["state"] == "finished" and "purge_at" in row


async def test_full_job_list_is_reported_before_and_after_the_bytes_arrive(tmp_path):
    uploads, manager = make(tmp_path)
    manager.registry._max_entries = 2
    item = await uploads.create_async("one.bin", "/", 3)
    await uploads.append(item["id"], 0, b"one")
    jobs = [await manager.registry.create("queued")]
    # One job and one arriving upload already use both places.
    with pytest.raises(TransferCapacityError, match="too many active transfers"):
        await uploads.create_async("two.bin", "/", 1)
    jobs.append(await manager.registry.create("queued"))
    with pytest.raises(TransferCapacityError):
        await uploads.complete(item["id"])
    assert uploads.get_unchecked(item["id"])["state"] == "receiving"
    await manager.registry.update(jobs[0].id, status=TransferStatus.ERROR, error="x")
    assert (await uploads.complete(item["id"])).id == item["id"]
    assert uploads.get_unchecked(item["id"])["state"] == "queued"


async def test_chunks_and_completion_never_wait_for_uploads_to_telegram(tmp_path):
    from tgdrive.transfers.background import BackgroundAdmission

    uploads, manager = make(tmp_path)
    admission = BackgroundAdmission()
    cast(Any, manager).background_slot = admission.slot
    held = [admission.slot() for _ in range(admission.limit)]
    for slot in held:
        await slot.__aenter__()
    waiting = asyncio.create_task(admission.slot().__aenter__())
    await asyncio.sleep(0)
    try:
        assert not waiting.done()
        async with asyncio.timeout(2):
            item = await uploads.create_async("one.bin", "/", 3)
            await uploads.append(item["id"], 0, b"one")
            assert (await uploads.complete(item["id"])).id == item["id"]
    finally:
        waiting.cancel()
        await asyncio.gather(waiting, return_exceptions=True)


async def test_checking_a_large_file_does_not_hold_up_other_chunks(
    tmp_path, monkeypatch
):
    uploads, _ = make(tmp_path)
    large = [uploads.create(f"{index}.bin", "/", 3) for index in range(3)]
    for item in large:
        await uploads.append(item["id"], 0, b"one")
    other = uploads.create("other.bin", "/", 3)
    release, running, most = threading.Event(), [], []
    verify = uploads._verify

    def slow(item, path):
        running.append(item["id"])
        most.append(len(running))
        assert release.wait(5)
        running.remove(item["id"])
        return verify(item, path)

    monkeypatch.setattr(uploads, "_verify", slow)
    checks = [asyncio.create_task(uploads.complete(item["id"])) for item in large]
    try:
        async with asyncio.timeout(2):
            await uploads.append(other["id"], 0, b"two")
        assert not any(check.done() for check in checks)
    finally:
        release.set()
        await asyncio.gather(*checks)
    assert max(most) == 2


async def test_receipt_cancellation_waits_for_disk_write_then_cannot_resurrect(
    tmp_path, monkeypatch
):
    uploads, _ = make(tmp_path)
    item = uploads.create("one.bin", "/", 3)
    started, release = threading.Event(), threading.Event()
    check = module.check_staging_capacity

    def blocked(*args, **kwargs):
        started.set()
        assert release.wait(3)
        check(*args, **kwargs)

    monkeypatch.setattr(module, "check_staging_capacity", blocked)
    append = asyncio.create_task(uploads.append(item["id"], 0, b"one"))
    try:
        assert await asyncio.to_thread(started.wait, 2)
        cancel = asyncio.create_task(uploads.cancel(item["id"]))
        await asyncio.sleep(0)
        assert not cancel.done()
        release.set()
        await append
        await cancel
    finally:
        release.set()
    assert uploads.get_unchecked(item["id"])["state"] == "cancelled"
    assert not uploads.path(item["id"]).exists()


async def test_request_disconnect_waits_for_thread_and_records_committed_offset(
    tmp_path, monkeypatch
):
    uploads, _ = make(tmp_path)
    item = uploads.create("one.bin", "/", 3)
    started, release = threading.Event(), threading.Event()
    check = module.check_staging_capacity

    def blocked(*args, **kwargs):
        started.set()
        assert release.wait(3)
        check(*args, **kwargs)

    monkeypatch.setattr(module, "check_staging_capacity", blocked)
    append = asyncio.create_task(uploads.append(item["id"], 0, b"one"))
    try:
        assert await asyncio.to_thread(started.wait, 2)
        append.cancel()
        await asyncio.sleep(0)
        append.cancel()
        await asyncio.sleep(0)
        assert not append.done()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await append
    finally:
        release.set()
    assert uploads.get(item["id"])["offset"] == 3
    assert uploads.path(item["id"]).read_bytes() == b"one"


async def test_asgi_chunk_disconnect_keeps_offset_and_releases_receiver_slot(
    tmp_path, monkeypatch, caplog
):
    from tgdrive.transfers.bandwidth import FileBandwidth
    from tgdrive.web.api_v1 import register_routes

    uploads, manager = make(tmp_path, max_concurrent_transfers=1)
    uploads.settings.demo_mode = False
    manager.uploads = uploads
    item = uploads.create("one.bin", "/", 3)
    original_append = uploads.append
    append = AsyncMock(wraps=original_append)
    monkeypatch.setattr(uploads, "append", append)
    app = FastAPI()
    bandwidth = FileBandwidth()
    await bandwidth.configure(None, 1024)
    authorizations = []

    async def authorized(request: Request):
        authorizations.append(request.url.path)

    register_routes(
        app,
        uploads.settings,
        require_admin=authorized,
        is_admin=lambda _: True,
        get_store=lambda _: manager.store,
        get_manager=lambda _: cast(Any, manager),
        get_runtime=lambda _: cast(
            Any, SimpleNamespace(pool=None, bandwidth=bandwidth)
        ),
    )
    path = "/api/v1/uploads/" + item["id"]

    async def request(messages):
        sent = []
        queued = iter(messages)

        async def receive():
            return next(queued, {"type": "http.disconnect"})

        async def send(message):
            sent.append(message)

        await asyncio.wait_for(
            app(
                {
                    "type": "http",
                    "http_version": "1.1",
                    "method": "PATCH",
                    "scheme": "https",
                    "path": path,
                    "raw_path": path.encode(),
                    "query_string": b"",
                    "headers": [
                        (b"host", b"testserver"),
                        (b"upload-offset", b"0"),
                        (b"content-type", b"application/octet-stream"),
                    ],
                    "server": ("testserver", 443),
                    "client": ("test", 123),
                    "asgi": {"version": "3.0", "spec_version": "2.4"},
                },
                receive,
                send,
            ),
            2,
        )
        return next(
            message for message in sent if message["type"] == "http.response.start"
        )

    try:
        with caplog.at_level(logging.DEBUG, logger="tgdrive.web.api_v1"):
            disconnected = await request(
                [
                    {"type": "http.request", "body": b"pa", "more_body": True},
                    {"type": "http.disconnect"},
                ]
            )
        assert disconnected["status"] == 499
        append.assert_not_awaited()
        assert uploads.get(item["id"])["offset"] == 0
        assert uploads.path(item["id"]).read_bytes() == b""
        assert manager.enqueued == 0
        assert all(record.exc_info is None for record in caplog.records)
        assert "Traceback" not in caplog.text
        retried = await request(
            [{"type": "http.request", "body": b"one", "more_body": False}]
        )
        assert retried["status"] == 204
        assert dict(retried["headers"])[b"upload-offset"] == b"3"
        assert uploads.get(item["id"])["offset"] == 3
        assert uploads.path(item["id"]).read_bytes() == b"one"
        append.assert_awaited_once_with(item["id"], 0, bytearray(b"one"))
        assert authorizations == [path, path, path]
    finally:
        uploads.close()
        manager.registry.close()
        manager.store.close()


async def test_request_disconnect_during_verification_still_enqueues_receipt(
    tmp_path, monkeypatch
):
    uploads, manager = make(tmp_path)
    item = uploads.create("one.bin", "/", 3)
    await uploads.append(item["id"], 0, b"one")
    started, release = threading.Event(), threading.Event()
    verify = uploads._verify

    def blocked(state, path):
        started.set()
        assert release.wait(3)
        verify(state, path)

    monkeypatch.setattr(uploads, "_verify", blocked)
    completion = asyncio.create_task(uploads.complete(item["id"]))
    try:
        assert await asyncio.to_thread(started.wait, 2)
        completion.cancel()
        await asyncio.sleep(0)
        completion.cancel()
        await asyncio.sleep(0)
        assert not completion.done()
        assert uploads.locks[item["id"]].locked()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await completion
    finally:
        release.set()
    assert uploads.get(item["id"])["state"] == "queued"
    job = manager.registry.get(item["id"])
    assert job.context["local_path"] == str(uploads.path(item["id"]))
    assert (await uploads.complete(item["id"])).id == job.id
    assert manager.enqueued == 1


async def test_budget_free_space_expiration_and_postrestart_release(
    tmp_path, monkeypatch
):
    uploads, manager = make(tmp_path, staging_budget_bytes=3)
    item = uploads.create("one.bin", "/", 3)
    with pytest.raises(UploadError) as full:
        uploads.create("two.bin", "/", 1)
    assert full.value.status == 507
    await uploads.append(item["id"], 0, b"one")
    record = await uploads.complete(item["id"])
    # Worker finished before receipts were constructed after a restart.
    (await manager.registry.update(record.id, status=TransferStatus.COMPLETED))
    restarted, _ = make(tmp_path, manager=manager, staging_budget_bytes=3)
    assert restarted.get(item["id"])["state"] == "finished"
    assert not restarted.path(item["id"]).exists()
    other = restarted.create("two.bin", "/", 3)
    monkeypatch.setattr(module.time, "time", lambda: other["expires_at"] + 1)
    with pytest.raises(UploadError) as expired:
        restarted.get(other["id"])
    assert expired.value.status == 410
    assert not restarted.path(other["id"]).exists()
    monkeypatch.undo()
    monkeypatch.setattr(
        "tgdrive.storage.capacity.shutil.disk_usage",
        lambda _: SimpleNamespace(total=100, used=100, free=0),
    )
    with pytest.raises(UploadError) as disk:
        restarted.create("three.bin", "/", 1)
    assert disk.value.status == 507


def test_untrusted_receipt_ids_and_database_outage_fail_closed(
    tmp_path, mongo_backend, monkeypatch
):
    uploads, manager = make(tmp_path)
    for invalid in ["../other", "", "0" * 33]:
        with pytest.raises(UploadError) as error:
            uploads.path(invalid)
        assert error.value.status == 404
    uploads.close()

    def unavailable(_query):
        raise ConnectionFailure("synthetic receipt database outage")

    monkeypatch.setattr(mongo_backend.db.receipts, "find", unavailable)
    with pytest.raises(ConnectionFailure):
        make(tmp_path, manager=manager)
    assert not (tmp_path / "data" / "uploads.sqlite3").exists()


async def test_restart_reconciles_a_receipt_from_its_saved_job(tmp_path):
    uploads, manager = make(tmp_path, staging_budget_bytes=3)
    item = uploads.create("one.bin", "/", 3)
    await uploads.append(item["id"], 0, b"one")
    await uploads.complete(item["id"])
    # The saved job proves the handover, so the receipt itself is not saved again.
    row = uploads._mongo.find_one({"_id": item["id"]})
    assert row is not None and row["data"]["state"] == "receiving"
    record = manager.registry.get(item["id"])
    (await manager.registry.update(record.id, status=TransferStatus.COMPLETED))
    restarted, _ = make(tmp_path, manager=manager, staging_budget_bytes=3)
    assert restarted.get(item["id"])["state"] == "finished"
    assert restarted.create("replacement.bin", "/", 3)["offset"] == 0


async def test_expired_receipt_inspection_keeps_bytes_owned_by_admitted_job(
    tmp_path, monkeypatch
):
    uploads, manager = make(tmp_path)
    item = uploads.create("owned.bin", "/", 3)
    await uploads.append(item["id"], 0, b"one")
    await uploads.complete(item["id"])
    uploads._items[item["id"]]["state"] = "receiving"
    deadline = uploads.get_unchecked(item["id"])["expires_at"]
    monkeypatch.setattr(module.time, "time", lambda: deadline + 1)

    snapshot = await uploads.inspect(item["id"])

    assert snapshot["state"] == "queued"
    assert snapshot["offset"] == 3
    assert uploads.path(item["id"]).read_bytes() == b"one"
    assert manager.registry.get(item["id"]).status is TransferStatus.QUEUED


def test_abandoned_upload_service_retains_shared_mongodb_receipts(
    tmp_path, mongo_backend
):
    uploads, manager = make(tmp_path)
    item = uploads.create("committed.bin", "/", 3)
    reference = weakref.ref(uploads)
    del uploads
    gc.collect()
    assert reference() is None
    assert mongo_backend.db.receipts.find_one({"_id": item["id"]}) is not None
    restored, _ = make(tmp_path, manager=manager)
    assert restored.get_unchecked(item["id"])["offset"] == 0
    restored.close()
    restored.close()


def make_cloud(tmp_path, monkeypatch, **overrides):
    rows = {}
    collection = SimpleNamespace(find=lambda _query: list(rows.values()))

    def write(target, method, query, document, *, upsert):
        assert target is collection and method == "replace_one" and upsert
        rows[query["_id"]] = copy.deepcopy(document)

    backend = SimpleNamespace(db=SimpleNamespace(receipts=collection), write=write)
    monkeypatch.setattr("tgdrive.storage.mongo.for_settings", lambda _settings: backend)
    uploads, manager = make(tmp_path, **overrides)
    manager.uploads = uploads
    return uploads, manager, backend, rows


async def test_cloud_creation_reserves_shared_budget_and_drains_after_disconnect(
    tmp_path, monkeypatch
):
    from tgdrive.transfers.staging import StorageUnavailable, check_staging

    uploads, manager, backend, rows = make_cloud(
        tmp_path, monkeypatch, staging_budget_bytes=3
    )
    entered, release = threading.Event(), threading.Event()
    loop_thread = threading.get_ident()
    write = backend.write

    def slow_commit(*args, **kwargs):
        assert threading.get_ident() != loop_thread
        entered.set()
        assert release.wait(3), "The event loop could not release receipt creation"
        return write(*args, **kwargs)

    monkeypatch.setattr(backend, "write", slow_commit)
    creation = asyncio.create_task(uploads.create_async("one.bin", "/", 3))
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        assert not creation.done()
        assert rows == {}
        [pending] = uploads._all()
        assert pending["total_size"] == 3
        # URL/multipart admissions use the same accounting while the first
        # receipt has not received a durable cloud acknowledgement.
        with pytest.raises(StorageUnavailable):
            check_staging(uploads.settings, manager, 1)
        with pytest.raises(UploadError) as unavailable:
            uploads.get_unchecked(pending["id"])
        assert unavailable.value.status == 404
        with pytest.raises(UploadError) as full:
            await uploads.create_async("two.bin", "/", 1)
        assert full.value.status == 507
        creation.cancel()
        await asyncio.sleep(0)
        creation.cancel()
        await asyncio.sleep(0)
        assert not creation.done()
        assert len(uploads._all()) == 1
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await creation
        committed = uploads.get_unchecked(pending["id"])
        assert committed["state"] == "receiving"
        assert committed["offset"] == 0
        assert rows[pending["id"]]["data"] == committed
        assert uploads.path(pending["id"]).is_file()
        assert uploads._pending == {}
        assert len(uploads._all()) == 1
    finally:
        release.set()
        await asyncio.gather(creation, return_exceptions=True)
        uploads.close()
        manager.registry.close()
        manager.store.close()


async def test_cloud_creation_cleans_up_local_failure_before_persistence(
    tmp_path, monkeypatch
):
    uploads, manager, _backend, rows = make_cloud(tmp_path, monkeypatch)

    open_file = module.os.open

    def broken_open(path, *args, **kwargs):
        if str(path).endswith(".part"):
            raise OSError("Synthetic local receipt failure")
        return open_file(path, *args, **kwargs)

    monkeypatch.setattr(module.os, "open", broken_open)
    try:
        with pytest.raises(OSError, match="Synthetic local"):
            await uploads.create_async("one.bin", "/", 3)
        assert uploads._pending == {}
        assert uploads._all() == []
        assert rows == {}
        assert not list(uploads.root.glob("*.part"))
    finally:
        uploads.close()
        manager.registry.close()
        manager.store.close()


@pytest.mark.parametrize("committed", [False, True])
async def test_unknown_cloud_creation_commit_keeps_file_and_reservation(
    tmp_path, monkeypatch, committed
):
    from tgdrive.storage.mongo import DatabaseUnavailable

    uploads, manager, backend, rows = make_cloud(
        tmp_path, monkeypatch, staging_budget_bytes=3
    )
    write = backend.write

    def unknown(*args, **kwargs):
        if committed:
            write(*args, **kwargs)
        raise DatabaseUnavailable("Synthetic unknown receipt commit")

    monkeypatch.setattr(backend, "write", unknown)
    try:
        with pytest.raises(DatabaseUnavailable):
            await uploads.create_async("one.bin", "/", 3)
        assert uploads._pending == {}
        [retained] = uploads._all()
        assert uploads.path(retained["id"]).is_file()
        assert (retained["id"] in rows) is committed
        with pytest.raises(UploadError) as full:
            await uploads.create_async("two.bin", "/", 1)
        assert full.value.status == 507
        monkeypatch.setattr(backend, "write", write)
        monkeypatch.setattr(module.time, "time", lambda: retained["expires_at"] + 1)
        assert uploads._all() == [retained]
        replacement = await uploads.create_async("two.bin", "/", 3)
        assert replacement["state"] == "receiving"
        assert uploads.get_unchecked(retained["id"])["state"] == "cancelled"
        assert not uploads.path(retained["id"]).exists()
    finally:
        uploads.close()
        manager.registry.close()
        manager.store.close()


async def test_cloud_creation_reconciles_jobs_on_loop_and_saves_on_worker(
    tmp_path, monkeypatch
):
    uploads, manager, backend, _rows = make_cloud(
        tmp_path, monkeypatch, staging_budget_bytes=3
    )
    item = uploads.create("finished.bin", "/", 3)
    job = await manager.registry.create("queued", transfer_id=item["id"], total=3)
    (await manager.registry.update(job.id, status=TransferStatus.COMPLETED))
    loop_thread = threading.get_ident()
    write, get = backend.write, manager.registry.get

    def worker_write(*args, **kwargs):
        assert threading.get_ident() != loop_thread
        return write(*args, **kwargs)

    def loop_get(*args, **kwargs):
        assert threading.get_ident() == loop_thread
        return get(*args, **kwargs)

    monkeypatch.setattr(backend, "write", worker_write)
    monkeypatch.setattr(manager.registry, "get", loop_get)
    try:
        replacement = await uploads.create_async("replacement.bin", "/", 3)
        assert replacement["state"] == "receiving"
        assert uploads.get_unchecked(item["id"])["state"] == "finished"
        assert not uploads.path(item["id"]).exists()
    finally:
        uploads.close()
        manager.registry.close()
        manager.store.close()


async def test_explicit_folder_metadata_survives_receipt_and_job_handoff(
    tmp_path,
):
    uploads, manager = make(tmp_path)
    folder = manager.store.create_folder("/", "Photos")
    root_path = "/" + folder["id"]
    metadata = {
        "id": "folder-upload-session-1",
        "name": "Photos",
        "root_path": root_path,
        "created_at": 1234.5,
    }
    original = copy.deepcopy(metadata)
    try:
        item = await uploads.create_async(
            "one.bin", root_path, 3, folder_upload=metadata
        )
        metadata["name"] = "Caller mutation"
        assert item["folder_upload"] == original
        assert uploads.get_unchecked(item["id"])["folder_upload"] == original
        await uploads.append(item["id"], 0, b"one")
        job = await uploads.complete(item["id"])
        assert job.context["folder_upload"] == original
        assert job.as_dict()["folder_upload"] == original
        history = await manager.registry.history()
        assert history["jobs"][0]["folder_upload"] == original
        standalone = uploads.create("standalone.bin", "/", 3)
        assert "folder_upload" not in standalone
        with pytest.raises(UploadError, match="outside"):
            uploads.create("outside.bin", "/", 3, folder_upload=original)
    finally:
        uploads.close()
        manager.registry.close()
        manager.store.close()


@pytest.mark.parametrize("move_ancestor", [False, True])
async def test_new_folder_receipts_follow_moved_root_and_ancestor(
    tmp_path, move_ancestor
):
    uploads, manager = make(tmp_path)
    store = manager.store
    ancestor = store.create_folder("/", "Original parent")
    ancestor_path = "/" + ancestor["id"]
    folder = store.create_folder(ancestor_path, "Photos")
    original_root = ancestor_path + "/" + folder["id"]
    child = store.create_folder(original_root, "Nested")
    original_parent = original_root + "/" + child["id"]
    target = store.create_folder("/", "Moved here")
    target_path = "/" + target["id"]
    metadata = {
        "id": "folder-upload-session-moved",
        "name": "Photos",
        "root_path": original_root,
        "created_at": 1234.5,
    }
    try:
        store.move(ancestor_path if move_ancestor else original_root, target_path)
        current_root = store.resolve_id(folder["id"])
        current_parent = store.resolve_id(child["id"])
        item = await uploads.create_async(
            "later.bin", original_parent, 3, folder_upload=metadata
        )
        assert item["parent_id"] == current_parent
        assert item["parent_node_id"] == child["id"]
        assert item["folder_upload"] == metadata | {"root_path": current_root}
        assert metadata["root_path"] == original_root
        await uploads.append(item["id"], 0, b"one")
        job = await uploads.complete(item["id"])
        assert job.context["destination"] == current_parent
        assert job.context["folder_upload"]["id"] == metadata["id"]
        assert job.context["folder_upload"]["name"] == metadata["name"]
        assert job.context["folder_upload"]["root_path"] == current_root
        with pytest.raises(UploadError, match="outside"):
            await uploads.create_async(
                "unrelated.bin", target_path, 3, folder_upload=metadata
            )
    finally:
        uploads.close()
        manager.registry.close()
        manager.store.close()


async def test_prepared_folder_owns_group_identity_at_receipt_and_handoff(tmp_path):
    uploads, manager = make(tmp_path)
    store = manager.store
    destination = store.create_folder("/", "Destination")
    destination_path = "/" + destination["id"]
    request_id = "prepared-folder-upload"
    tree = store.prepare_folder_tree(
        destination_path, "Photos", [["A"], ["A", "Nested"]], request_id
    )
    original_root = tree["folders"][""]
    original_parent = tree["folders"]["A/Nested"]
    child_id = original_parent.rsplit("/", 1)[1]
    requested = {
        "id": request_id,
        "name": "Stale browser title",
        "root_path": original_root,
        "created_at": 0.0,
    }
    try:
        wrong_root = store.create_folder("/", "Different folder")
        wrong_path = "/" + wrong_root["id"]
        with pytest.raises(UploadError, match="prepared root"):
            await uploads.create_async(
                "wrong.bin",
                wrong_path,
                3,
                folder_upload=requested | {"root_path": wrong_path},
            )

        target = store.create_folder("/", "Moved here")
        target_path = "/" + target["id"]
        store.move(destination_path, target_path)
        current_destination = store.resolve_id(destination["id"])
        store.rename(current_destination, "Renamed destination")
        store.move(target_path + original_parent, target_path + original_root)

        receipt = await uploads.create_async(
            "actual.bin", original_parent, 3, folder_upload=requested
        )
        assert receipt["parent_id"] == target_path + original_root + "/" + child_id
        folder = receipt["folder_upload"]
        assert folder["id"] == request_id
        assert folder["name"] == "Photos"
        assert folder["root_path"] == target_path + original_root
        assert folder["created_at"] > 0
        unprepared = store.create_folder(folder["root_path"], "Other folder")
        with pytest.raises(UploadError, match="outside"):
            await uploads.create_async(
                "unprepared.bin",
                folder["root_path"] + "/" + unprepared["id"],
                3,
                folder_upload=requested,
            )
        await uploads.append(receipt["id"], 0, b"one")

        store.move(folder["root_path"], "/")
        current_root = "/" + tree["root"]["id"]
        current_parent = current_root + "/" + child_id
        store.rename(current_root, "Renamed photos")
        inspected = await uploads.inspect(receipt["id"])
        assert inspected["folder_upload"] == folder | {"root_path": current_root}
        assert inspected["parent_id"] == current_parent
        job = await uploads.complete(receipt["id"])
        assert (await uploads.complete(receipt["id"])).id == job.id
        history = await manager.registry.history()
        assert history["jobs"][0]["folder_upload"] == inspected["folder_upload"]
        assert history["jobs"][0]["destination"] == current_parent
    finally:
        uploads.close()
        manager.registry.close()
        store.close()


async def test_receipt_append_refuses_unavailable_backing_without_losing_staged_bytes(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(module, "CHUNK_SIZE", 3)
    probe = tmp_path / "probe"
    probe.mkdir()
    uploads, _ = make(tmp_path, min_free_bytes=0, cache_backing_capacity_dir=probe)
    item = uploads.create("six.bin", "/", 6)
    await uploads.append(item["id"], 0, b"one")
    (probe / "unexpected").write_bytes(b"x")
    with pytest.raises(UploadError) as unavailable:
        await uploads.append(item["id"], 3, b"two")
    assert unavailable.value.status == 503
    assert uploads.get(item["id"])["offset"] == 3
    assert uploads.path(item["id"]).read_bytes() == b"one"


async def test_completion_ends_when_its_check_is_cancelled(tmp_path, monkeypatch):
    uploads, _ = make(tmp_path)
    item = uploads.create("one.bin", "/", 3)
    await uploads.append(item["id"], 0, b"one")
    waits = []
    shield = asyncio.shield

    def counted(work):
        waits.append(work)
        assert len(waits) < 10, "waits forever for a cancelled check"
        return shield(work)

    # Closing the event loop cancels every task, including the check itself.
    monkeypatch.setattr(
        uploads, "_verify_staged", AsyncMock(side_effect=asyncio.CancelledError)
    )
    monkeypatch.setattr(module.asyncio, "shield", counted)
    with pytest.raises(asyncio.CancelledError):
        await uploads.complete(item["id"])
    assert uploads.get_unchecked(item["id"])["state"] == "receiving"


async def test_repeated_creation_returns_the_same_receipt(tmp_path):
    uploads, _ = make(tmp_path, staging_budget_bytes=3)
    # The budget holds one file, so a second receipt would also be refused.
    first, again = await asyncio.gather(
        uploads.create_async("one.bin", "/", 3, request_key="a" * 64),
        uploads.create_async("one.bin", "/", 3, request_key="a" * 64),
    )
    assert again["id"] == first["id"]

    await uploads.append(first["id"], 0, b"one")
    later = await uploads.create_async("one.bin", "/", 3, request_key="a" * 64)
    assert (later["id"], later["offset"]) == (first["id"], 3)
    assert later["checksums"][0]["sha256"] == hashlib.sha256(b"one").hexdigest()

    for name, parent, size in [
        ("two.bin", "/", 3),
        ("one.bin", "/", 2),
        ("one.bin", "/other", 3),
    ]:
        with pytest.raises(UploadError, match="different upload") as refused:
            await uploads.create_async(name, parent, size, request_key="a" * 64)
        assert refused.value.code == "UPLOAD_REQUEST_CONFLICT"
    assert [row["id"] for row in uploads._all()] == [first["id"]]


async def test_repeated_creation_after_acceptance_stores_the_file_once(tmp_path):
    uploads, manager = make(tmp_path)
    item = await uploads.create_async("one.bin", "/", 3, request_key="a" * 64)
    await uploads.append(item["id"], 0, b"one")
    job = await uploads.complete(item["id"])
    uploads.close()

    # The accepted upload continues after a restart, and so does its request ID.
    restarted, _ = make(tmp_path, manager=manager)
    again = await restarted.create_async("one.bin", "/", 3, request_key="a" * 64)
    assert again["id"] == item["id"]
    assert (await restarted.complete(again["id"])).id == job.id
    assert manager.enqueued == 1


async def test_ended_receipt_is_replaced_when_its_creation_is_repeated(
    tmp_path, monkeypatch
):
    uploads, manager = make(tmp_path)
    cancelled = await uploads.create_async("one.bin", "/", 3, request_key="a" * 64)
    await uploads.cancel(cancelled["id"])
    expired = await uploads.create_async("one.bin", "/", 3, request_key="a" * 64)
    assert expired["id"] != cancelled["id"]
    monkeypatch.setattr(module.time, "time", lambda: expired["expires_at"] + 1)
    interrupted = await uploads.create_async("one.bin", "/", 3, request_key="a" * 64)
    assert interrupted["id"] != expired["id"]
    assert not uploads.path(expired["id"]).exists()
    uploads.close()
    manager.registry.close()

    # A restart without the staged file ends the receipt.
    uploads.path(interrupted["id"]).unlink()
    restarted, manager = make(tmp_path)
    fresh = await restarted.create_async("one.bin", "/", 3, request_key="a" * 64)
    assert fresh["id"] != interrupted["id"]
    await restarted.settle_interrupted()
    assert (await restarted.create_async("one.bin", "/", 3, request_key="a" * 64))[
        "id"
    ] == fresh["id"]
    assert manager.enqueued == 0


async def test_repeated_creation_saves_a_receipt_whose_first_save_failed(
    tmp_path, monkeypatch
):
    from tgdrive.storage.mongo import DatabaseUnavailable

    uploads, manager, backend, rows = make_cloud(tmp_path, monkeypatch)
    write = backend.write
    monkeypatch.setattr(
        backend, "write", Mock(side_effect=DatabaseUnavailable("Synthetic outage"))
    )
    try:
        with pytest.raises(DatabaseUnavailable):
            await uploads.create_async("one.bin", "/", 3, request_key="a" * 64)
        assert rows == {}
        [unsaved] = uploads._all()
        await uploads.append(unsaved["id"], 0, b"one")
        monkeypatch.setattr(backend, "write", write)
        item = await uploads.create_async("one.bin", "/", 3, request_key="a" * 64)
        assert [row["id"] for row in uploads._all()] == [item["id"]]
        assert list(rows) == [item["id"]]
        # The disk has not confirmed the chunk, so a restart must not rely on it.
        assert item["offset"] == 3
        stored = rows[item["id"]]["data"]
        assert stored["offset"] == len(stored["checksums"]) == 0
    finally:
        uploads.close()
        manager.registry.close()
        manager.store.close()


async def test_request_ids_are_forgotten_with_their_receipts(tmp_path, monkeypatch):
    uploads, _ = make(tmp_path)
    item = await uploads.create_async("one.bin", "/", 3, request_key="a" * 64)
    await uploads.cancel(item["id"])
    deadline = uploads._terminal_expiry[item["id"]]
    monkeypatch.setattr(module.time, "time", lambda: deadline + 1)
    assert uploads._all() == []
    assert uploads._requests == {}


async def interrupt(tmp_path, identity, uploads, manager):
    """Stop TGDrive while this receipt still receives bytes, and lose them."""
    uploads.path(identity).unlink()
    uploads.close()
    manager.registry.close()
    restarted, manager = make(tmp_path)
    await restarted.settle_interrupted()
    failed = manager.registry.get(identity)
    assert failed.as_dict()["interrupted_upload_recovery"] == "start_again"
    return restarted, manager


async def test_file_sent_again_replaces_every_earlier_interrupted_try(tmp_path):
    uploads, manager = make(tmp_path)
    first = uploads.create("one.bin", "/", 3)
    uploads, manager = await interrupt(tmp_path, first["id"], uploads, manager)
    second = await uploads.create_async("one.bin", "/", 3, replaces=first["id"])
    uploads, manager = await interrupt(tmp_path, second["id"], uploads, manager)
    third = await uploads.create_async("one.bin", "/", 3, replaces=second["id"])
    await uploads.append(third["id"], 0, b"one")
    # Nothing replaces the failed upload before all bytes have arrived.
    ended = [manager.registry.get(row["id"]) for row in (first, second)]
    assert {job.status for job in ended} == {TransferStatus.ERROR}
    record = await uploads.complete(third["id"])
    for job in ended:
        row = job.as_dict()
        assert (row["status"], row["phase"]) == ("cancelled", "replaced")
        assert row["replaced_by"] == record.id and row["error"] is None
        assert "interrupted_upload_recovery" not in row
        assert not row["is_retryable"]
        with pytest.raises(ValueError, match="Start a new upload"):
            await manager.registry.retry(job.id)
    manager.registry.close()
    reopened = Manager(tmp_path).registry
    assert reopened.get(first["id"]).as_dict()["replaced_by"] == record.id


@pytest.mark.parametrize("difference", ["name", "size", "folder", "completed"])
async def test_only_the_same_interrupted_file_can_be_replaced(tmp_path, difference):
    uploads, manager = make(tmp_path)
    first = uploads.create("one.bin", "/", 3)
    if difference == "completed":
        await uploads.append(first["id"], 0, b"one")
        await uploads.complete(first["id"])
        await manager.registry.update(first["id"], status=TransferStatus.COMPLETED)
    else:
        uploads, manager = await interrupt(tmp_path, first["id"], uploads, manager)
    before = manager.registry.get(first["id"]).as_dict()
    name = "two.bin" if difference == "name" else "one.bin"
    data = b"four" if difference == "size" else b"one"
    folder = (
        "/" + manager.store.create_folder("/", "Other")["id"]
        if difference == "folder"
        else "/"
    )
    item = await uploads.create_async(name, folder, len(data), replaces=first["id"])
    await uploads.append(item["id"], 0, data)
    assert (await uploads.complete(item["id"])).status is TransferStatus.QUEUED
    assert manager.registry.get(first["id"]).as_dict() == before


async def test_a_file_is_accepted_when_its_old_try_cannot_be_marked(tmp_path, caplog):
    uploads, manager = make(tmp_path)
    first = uploads.create("one.bin", "/", 3)
    uploads, manager = await interrupt(tmp_path, first["id"], uploads, manager)
    item = await uploads.create_async("one.bin", "/", 3, replaces=first["id"])
    await uploads.append(item["id"], 0, b"one")
    manager.registry.mark_replaced = AsyncMock(side_effect=DatabaseUnavailable("down"))
    assert (await uploads.complete(item["id"])).id == item["id"]
    assert manager.registry.get(first["id"]).status is TransferStatus.ERROR
    assert "Could not mark an interrupted upload as sent again" in caplog.text


async def test_a_replaced_file_of_a_folder_leaves_the_folder(tmp_path):
    uploads, manager = make(tmp_path)
    root = "/" + manager.store.create_folder("/", "Photos")["id"]
    folder = {
        "id": "folder-session-0001",
        "name": "Photos",
        "root_path": root,
        "created_at": 1.0,
    }
    first = uploads.create("one.bin", root, 3, folder_upload=folder)
    uploads, manager = await interrupt(tmp_path, first["id"], uploads, manager)
    # The test store of a new manager starts empty.
    manager.store.db.nodes.rows.extend(
        [
            {
                "_id": root[1:],
                "parent_id": "root",
                "name": "Photos",
                "kind": "folder",
                "trashed": False,
            }
        ]
    )
    item = await uploads.create_async(
        "one.bin", root, 3, folder_upload=folder, replaces=first["id"]
    )
    await uploads.append(item["id"], 0, b"one")
    record = await uploads.complete(item["id"])
    page = await manager.registry.task_history()
    assert [job["id"] for job in page["jobs"]] == [record.id]
    assert manager.registry.get(first["id"]).history_hidden


async def test_patch_rejects_cancelled_receipt_before_reading_body(tmp_path):
    import json

    from tgdrive.web.api_v1 import register_routes

    uploads, manager = make(tmp_path)
    uploads.settings.demo_mode = False
    manager.uploads = uploads
    item = await uploads.create_async("closed.bin", "/", 4)
    await uploads.cancel(item["id"])

    async def authorized(_request: Request):
        return None

    app = FastAPI()
    register_routes(
        app,
        uploads.settings,
        require_admin=authorized,
        is_admin=lambda _: True,
        get_store=lambda _: manager.store,
        get_manager=lambda _: cast(Any, manager),
        get_runtime=lambda _: cast(Any, SimpleNamespace(pool=None, bandwidth=None)),
    )
    path = "/api/v1/uploads/" + item["id"]
    body_read = False
    sent: list[dict[str, Any]] = []

    async def receive():
        nonlocal body_read
        body_read = True
        return {"type": "http.request", "body": b"abcd", "more_body": False}

    async def send(message):
        sent.append(message)

    try:
        await asyncio.wait_for(
            app(
                {
                    "type": "http",
                    "http_version": "1.1",
                    "method": "PATCH",
                    "scheme": "https",
                    "path": path,
                    "raw_path": path.encode(),
                    "query_string": b"",
                    "headers": [
                        (b"host", b"testserver"),
                        (b"upload-offset", b"0"),
                        (b"content-type", b"application/octet-stream"),
                    ],
                    "server": ("testserver", 443),
                    "client": ("test", 123),
                    "asgi": {"version": "3.0", "spec_version": "2.4"},
                },
                receive,
                send,
            ),
            2,
        )
        start = next(m for m in sent if m["type"] == "http.response.start")
        body = b"".join(
            m.get("body", b"") for m in sent if m["type"] == "http.response.body"
        )
        assert start["status"] == 409
        assert json.loads(body)["code"] == "UPLOAD_CLOSED"
        assert not body_read
    finally:
        uploads.close()
