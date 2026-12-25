from __future__ import annotations

import asyncio
import copy
import gc
import hashlib
import logging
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
from tgdrive.storage.mongo import for_directory
from tgdrive.transfers.tasks import TransferRecord, TransferRegistry, TransferStatus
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
    ):
        self.enqueued += 1
        job = await self.registry.create("queued", transfer_id=transfer_id, total=size)
        job.context.update(
            kind="upload",
            local_path=str(source),
            destination=destination,
            destination_id=destination_id,
            name=name,
            size=size,
        )
        if folder_upload is not None:
            job.context["folder_upload"] = copy.deepcopy(folder_upload)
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


async def test_restart_fails_incomplete_receipt_and_reclaims_its_reservation(tmp_path):
    uploads, manager = make(tmp_path, staging_budget_bytes=CHUNK_SIZE + 4)
    item = uploads.create("example.bin", "/", CHUNK_SIZE + 4)
    await uploads.append(item["id"], 0, b"a" * CHUNK_SIZE)
    # The process can stop after writing bytes but before acknowledging them.
    with uploads.path(item["id"]).open("ab") as handle:
        handle.write(b"uncommitted tail")
    uploads.close()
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
    uploads.close()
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


@pytest.mark.parametrize("committed", [False, True])
async def test_failed_offset_commit_replays_written_bytes_safely(
    tmp_path, monkeypatch, committed
):
    uploads, _ = make(tmp_path)
    item = uploads.create("one.bin", "/", 3)
    backend = uploads._mongo_backend
    write = backend.write

    def fail(collection, method, *args, **kwargs):
        if method != "update_one":
            return write(collection, method, *args, **kwargs)
        if committed:
            write(collection, method, *args, **kwargs)
        raise ConnectionFailure("unknown chunk commit")

    monkeypatch.setattr(backend, "write", fail)
    with pytest.raises(ConnectionFailure, match="unknown chunk"):
        await uploads.append(item["id"], 0, b"one")
    assert (await uploads.inspect(item["id"]))["offset"] == (3 if committed else 0)
    monkeypatch.setattr(backend, "write", write)
    if committed:
        with pytest.raises(UploadError) as old_offset:
            await uploads.append(item["id"], 0, b"two")
        assert old_offset.value.code == "UPLOAD_OFFSET_CHANGED"
    else:
        await uploads.append(item["id"], 0, b"two")
    expected = b"one" if committed else b"two"
    assert uploads.path(item["id"]).read_bytes() == expected
    data = uploads.get(item["id"])
    assert data["offset"] == 3
    assert [chunk["sha256"] for chunk in data["checksums"]] == [
        hashlib.sha256(expected).hexdigest()
    ]


async def test_unknown_chunk_commit_recovers_refreshed_folder_path(
    tmp_path, monkeypatch
):
    uploads, manager = make(tmp_path)
    store = manager.store
    tree = store.prepare_folder_tree("/", "Photos", [], "prepared-chunk-recovery")
    root_path = tree["folders"][""]
    item = uploads.create(
        "one.bin",
        root_path,
        3,
        folder_upload={
            "id": "prepared-chunk-recovery",
            "name": "Photos",
            "root_path": root_path,
            "created_at": 0.0,
        },
    )
    target = store.create_folder("/", "Moved here")
    target_path = "/" + target["id"]
    store.move(root_path, target_path)
    current_root = target_path + root_path
    write = uploads._mongo_backend.write

    def lose_ack(collection, method, *args, **kwargs):
        result = write(collection, method, *args, **kwargs)
        if method == "update_one":
            raise ConnectionFailure("unknown chunk commit")
        return result

    monkeypatch.setattr(uploads._mongo_backend, "write", lose_ack)
    with pytest.raises(ConnectionFailure, match="unknown chunk commit"):
        await uploads.append(item["id"], 0, b"one")
    store.set_trashed(current_root, True)
    recovered = await uploads.inspect(item["id"])
    assert recovered["offset"] == 3
    assert recovered["parent_id"] == current_root
    assert recovered["folder_upload"]["root_path"] == current_root


async def test_receipt_cancellation_waits_for_disk_write_then_cannot_resurrect(
    tmp_path, monkeypatch
):
    uploads, _ = make(tmp_path)
    item = uploads.create("one.bin", "/", 3)
    started, release = threading.Event(), threading.Event()
    fsync = module.os.fsync

    def blocked(descriptor):
        started.set()
        assert release.wait(3)
        fsync(descriptor)

    monkeypatch.setattr(module.os, "fsync", blocked)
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
    fsync = module.os.fsync

    def blocked(descriptor):
        started.set()
        assert release.wait(3)
        fsync(descriptor)

    monkeypatch.setattr(module.os, "fsync", blocked)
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


async def test_restart_reconciles_job_committed_before_receipt_queue_commit(
    tmp_path, monkeypatch
):
    uploads, manager = make(tmp_path, staging_budget_bytes=3)
    item = uploads.create("one.bin", "/", 3)
    await uploads.append(item["id"], 0, b"one")
    save = uploads._save

    def fail_queued(state):
        if state["state"] == "queued":
            raise ConnectionFailure("receipt commit failed")
        save(state)

    monkeypatch.setattr(uploads, "_save", fail_queued)
    with pytest.raises(ConnectionFailure):
        await uploads.complete(item["id"])
    assert uploads.get(item["id"])["state"] == "receiving"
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
    save = uploads._save

    def fail_queued(state):
        if state["state"] == "queued":
            raise ConnectionFailure("receipt commit failed after job admission")
        save(state)

    monkeypatch.setattr(uploads, "_save", fail_queued)
    with pytest.raises(ConnectionFailure):
        await uploads.complete(item["id"])
    assert uploads.get_unchecked(item["id"])["state"] == "receiving"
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
    fsync, write = module.os.fsync, backend.write

    def worker_fsync(descriptor):
        assert threading.get_ident() != loop_thread
        return fsync(descriptor)

    def slow_commit(*args, **kwargs):
        assert threading.get_ident() != loop_thread
        entered.set()
        assert release.wait(3), "The event loop could not release receipt creation"
        return write(*args, **kwargs)

    monkeypatch.setattr(module.os, "fsync", worker_fsync)
    monkeypatch.setattr(backend, "write", slow_commit)
    creation = asyncio.create_task(uploads.create_async("one.bin", "/", 3))
    second = None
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
        second = asyncio.create_task(uploads.create_async("two.bin", "/", 1))
        await asyncio.sleep(0)
        assert not second.done()
        creation.cancel()
        await asyncio.sleep(0)
        creation.cancel()
        await asyncio.sleep(0)
        assert not creation.done()
        assert uploads._creation_lock.locked()
        assert len(uploads._all()) == 1
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await creation
        with pytest.raises(UploadError) as full:
            await second
        assert full.value.status == 507
        committed = uploads.get_unchecked(pending["id"])
        assert committed["state"] == "receiving"
        assert committed["offset"] == 0
        assert rows[pending["id"]]["data"] == committed
        assert uploads.path(pending["id"]).is_file()
        assert uploads._pending == {}
        assert len(uploads._all()) == 1
    finally:
        release.set()
        await asyncio.gather(
            creation, *([second] if second is not None else []), return_exceptions=True
        )
        uploads.close()
        manager.registry.close()
        manager.store.close()


async def test_cloud_creation_cleans_up_local_failure_before_persistence(
    tmp_path, monkeypatch
):
    uploads, manager, _backend, rows = make_cloud(tmp_path, monkeypatch)

    def broken_fsync(_descriptor):
        raise OSError("Synthetic local receipt failure")

    monkeypatch.setattr(module.os, "fsync", broken_fsync)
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
