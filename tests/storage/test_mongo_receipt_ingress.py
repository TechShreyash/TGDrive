"""Upload receipts in a real MongoDB.

Offsets live in memory while TGDrive runs. A receipt is saved when it opens, every
ten seconds while a long upload arrives, at a planned stop, and when it ends. These
tests hold or break those saves and check that no acknowledged byte is lost or
counted twice.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import threading
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from tests.storage.test_mongodb import backend as backend_fixture
from tests.transfers.test_resumable_uploads import Manager
from tgdrive.storage.mongo import DatabaseUnavailable
from tgdrive.transfers import uploads as uploads_module
from tgdrive.transfers.tasks import TransferStatus
from tgdrive.transfers.uploads import CHUNK_SIZE, ResumableUploads, UploadError

backend = backend_fixture
pytestmark = pytest.mark.skipif(
    os.environ.get("TGDRIVE_MONGO_TESTS") != "1",
    reason="Set TGDRIVE_MONGO_TESTS=1 for isolated MongoDB receipt checks",
)


@pytest.fixture(autouse=True)
def save_every_size(monkeypatch):
    monkeypatch.setattr(uploads_module, "_SMALL_UPLOAD_BYTES", 0)


def receipt_for(backend, tmp_path):
    settings = SimpleNamespace(
        resolved_cache_dir=tmp_path / "cache",
        resolved_data_dir=tmp_path / "data",
        max_concurrent_transfers=2,
        upload_limit=3 * CHUNK_SIZE,
        staging_budget_bytes=4 * CHUNK_SIZE,
        min_free_bytes=0,
        upload_session_ttl_seconds=3600,
    )
    manager = Manager(tmp_path, backend=backend)
    with patch("tgdrive.storage.mongo.for_settings", return_value=backend):
        uploads = ResumableUploads(settings, manager)
    return uploads, manager


def saved_receipt(backend, item):
    return backend.db.receipts.find_one({"_id": item["id"]})["data"]


async def test_receipt_save_runs_beside_the_event_loop_and_drains_on_disconnect(
    backend, tmp_path, monkeypatch
):
    uploads, manager = receipt_for(backend, tmp_path)
    monkeypatch.setattr(uploads_module, "_SAVE_SECONDS", 0.0)
    payload = b"r" * CHUNK_SIZE
    item = uploads.create("receipt.bin", "/", len(payload) + 1)
    entered, release = threading.Event(), threading.Event()
    original = backend.write
    loop_thread = threading.get_ident()

    def slow_commit(*args, **kwargs):
        entered.set()
        assert threading.get_ident() != loop_thread, (
            "A synchronous MongoDB receipt commit must not block the HTTP event loop"
        )
        assert release.wait(3), "The event loop could not release the slow commit"
        return original(*args, **kwargs)

    monkeypatch.setattr(backend, "write", slow_commit)
    task = asyncio.create_task(uploads.append(item["id"], 0, payload))
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        # This coroutine runs while the actual MongoDB commit is deliberately held.
        # The staged bytes count already; only the saved copy is behind.
        assert not task.done()
        assert uploads.path(item["id"]).read_bytes() == payload
        assert uploads.get_unchecked(item["id"])["offset"] == len(payload)
        assert saved_receipt(backend, item)["offset"] == 0
        task.cancel()
        await asyncio.sleep(0)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()  # Disconnect cannot abandon a commit in progress.
        assert uploads.locks[item["id"]].locked()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        committed = uploads.get_unchecked(item["id"])
        assert committed["offset"] == len(payload)
        assert committed["checksums"] == [
            {
                "offset": 0,
                "size": len(payload),
                "sha256": hashlib.sha256(payload).hexdigest(),
            }
        ]
        assert saved_receipt(backend, item) == committed
        idle = uploads.locks.get(item["id"])
        assert idle is None or not idle.locked()
        # The browser missed the answer. It reads the offset instead of sending the
        # same bytes again.
        assert (await uploads.inspect(item["id"]))["offset"] == len(payload)
        with pytest.raises(UploadError) as repeated:
            await uploads.append(item["id"], 0, payload)
        assert repeated.value.code == "UPLOAD_OFFSET_CHANGED"
    finally:
        release.set()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        uploads.close()
        manager.registry.close()


async def test_failed_receipt_saves_lose_no_byte_and_are_made_up_once(
    backend, tmp_path, monkeypatch
):
    uploads, manager = receipt_for(backend, tmp_path)
    monkeypatch.setattr(uploads_module, "_SAVE_SECONDS", 0.0)
    chunks = [b"a" * CHUNK_SIZE, b"b" * CHUNK_SIZE, b"durable retry"]
    size = sum(map(len, chunks))
    original = backend.write
    down, saves = True, []

    def write(collection, method, query, *args, **kwargs):
        if collection is uploads._mongo:
            if down:
                raise DatabaseUnavailable("Synthetic receipt transaction failure")
            saves.append(query["_id"])
        return original(collection, method, query, *args, **kwargs)

    monkeypatch.setattr(backend, "write", write)
    try:
        # A receipt that could not be saved is not handed out.
        with pytest.raises(DatabaseUnavailable):
            await uploads.create_async("refused.bin", "/", 1)
        assert backend.db.receipts.count_documents({}) == 0
        down = False
        item = await uploads.create_async("retry.bin", "/", size)
        assert saves == [item["id"]]

        # The bytes are staged and acknowledged although their save fails.
        down = True
        first = await uploads.append(item["id"], 0, chunks[0])
        assert first["offset"] == CHUNK_SIZE
        assert (await uploads.inspect(item["id"]))["offset"] == CHUNK_SIZE
        assert saved_receipt(backend, item)["offset"] == 0
        with pytest.raises(UploadError) as repeated:
            await uploads.append(item["id"], 0, chunks[0])
        assert repeated.value.code == "UPLOAD_OFFSET_CHANGED"

        # One later save makes up for it, with every chunk listed once.
        down = False
        saved = await uploads.append(item["id"], CHUNK_SIZE, chunks[1])
        assert saves == [item["id"]] * 2
        assert saved_receipt(backend, item) == saved
        assert saved["offset"] == 2 * CHUNK_SIZE
        # Completion follows the last chunk at once, so that needs no save.
        committed = await uploads.append(item["id"], 2 * CHUNK_SIZE, chunks[2])
        assert saves == [item["id"]] * 2
        assert committed["offset"] == size
        assert [chunk["sha256"] for chunk in committed["checksums"]] == [
            hashlib.sha256(chunk).hexdigest() for chunk in chunks
        ]
        assert uploads.path(item["id"]).read_bytes() == b"".join(chunks)

        # The job ends while MongoDB is away. The next new upload saves that end.
        job = await uploads.complete(item["id"])
        assert job.context["sha256"] == hashlib.sha256(b"".join(chunks)).hexdigest()
        await manager.registry.update(job.id, status=TransferStatus.COMPLETED)
        down = True
        await asyncio.to_thread(uploads.release, item["id"])
        assert uploads.get_unchecked(item["id"])["state"] == "finished"
        assert saved_receipt(backend, item)["state"] == "receiving"
        down = False
        following = await uploads.create_async("next.bin", "/", 1)
        assert saves == [item["id"]] * 3 + [following["id"]]
        assert saved_receipt(backend, item)["state"] == "finished"
        await uploads.create_async("later.bin", "/", 1)
        assert saves.count(item["id"]) == 3
    finally:
        uploads.close()
        manager.registry.close()


CHUNKS = [b"a" * CHUNK_SIZE, b"b" * CHUNK_SIZE, b"c"]


async def receive_two_chunks(uploads, monkeypatch, *, saved):
    """Return a receipt whose saved offset is behind the acknowledged one."""
    item = await uploads.create_async("continued.bin", "/", 2 * CHUNK_SIZE + 1)
    monkeypatch.setattr(uploads_module, "_SAVE_SECONDS", 0.0 if saved else 3600.0)
    await uploads.append(item["id"], 0, CHUNKS[0])
    monkeypatch.setattr(uploads_module, "_SAVE_SECONDS", 3600.0)
    await uploads.append(item["id"], CHUNK_SIZE, CHUNKS[1])
    assert uploads.get_unchecked(item["id"])["offset"] == 2 * CHUNK_SIZE
    return item


@pytest.mark.parametrize("end", ["crash at open", "crash later", "planned stop"])
async def test_receiving_upload_continues_when_mongodb_reopens(
    backend, tmp_path, monkeypatch, end
):
    uploads, manager = receipt_for(backend, tmp_path)
    saved = 0 if end == "crash at open" else CHUNK_SIZE
    item = await receive_two_chunks(uploads, monkeypatch, saved=saved)
    assert saved_receipt(backend, item)["offset"] == saved
    if end == "planned stop":
        await uploads.save_progress()
        saved = 2 * CHUNK_SIZE
        assert saved_receipt(backend, item) == uploads.get_unchecked(item["id"])
    manager.registry.close()

    for _ in range(2):  # Stopping again before the browser returns changes nothing.
        uploads, manager = receipt_for(backend, tmp_path)
        await uploads.settle_interrupted()
        assert [row["offset"] for row in uploads.reservations()] == [saved]
        position = await uploads.inspect(item["id"])
        assert position == saved_receipt(backend, item)
        assert position["offset"] == saved
        assert uploads.path(item["id"]).stat().st_size == saved
        manager.registry.close()

    uploads, manager = receipt_for(backend, tmp_path)
    try:
        for offset in range(0, 3 * CHUNK_SIZE, CHUNK_SIZE):
            chunk = CHUNKS[offset // CHUNK_SIZE]
            if offset < saved:
                # A browser that starts too early hears where to continue.
                with pytest.raises(UploadError) as conflict:
                    await uploads.append(item["id"], offset, chunk)
                assert conflict.value.code == "UPLOAD_OFFSET_CHANGED"
            else:
                await uploads.append(item["id"], offset, chunk)
        job = await uploads.complete(item["id"])
        whole = b"".join(CHUNKS)
        assert job.context["sha256"] == hashlib.sha256(whole).hexdigest()
        assert uploads.path(item["id"]).read_bytes() == whole
        assert manager.enqueued == 1
    finally:
        manager.registry.close()


async def test_receipt_without_its_bytes_stays_failed_when_mongodb_reopens(
    backend, tmp_path, monkeypatch
):
    uploads, manager = receipt_for(backend, tmp_path)
    item = await receive_two_chunks(uploads, monkeypatch, saved=True)
    os.truncate(uploads.path(item["id"]), CHUNK_SIZE - 1)
    manager.registry.close()

    for _ in range(2):
        uploads, manager = receipt_for(backend, tmp_path)
        await uploads.settle_interrupted()
        failed = manager.registry.get(item["id"])
        assert failed.status is TransferStatus.ERROR
        assert failed.current == CHUNK_SIZE  # The last saved position.
        assert failed.finished_at is not None
        assert not uploads.path(item["id"]).exists()
        assert uploads.reservations() == []
        manager.registry.close()

    uploads, manager = receipt_for(backend, tmp_path)
    try:
        # No offset continues it: not the saved one, nor the acknowledged one.
        for offset in (0, CHUNK_SIZE, 2 * CHUNK_SIZE):
            with pytest.raises(UploadError, match="Start a new upload") as error:
                await uploads.append(item["id"], offset, b"c")
            assert error.value.status == 410
        for refused in (uploads.inspect, uploads.complete):
            with pytest.raises(UploadError, match="Start a new upload") as error:
                await refused(item["id"])
            assert error.value.status == 410
        assert manager.enqueued == 0
        replacement = await uploads.create_async("again.bin", "/", CHUNK_SIZE + 1)
        assert replacement["id"] != item["id"]
        assert replacement["offset"] == 0
    finally:
        manager.registry.close()


async def test_accepted_receipt_belongs_to_its_job_when_mongodb_reopens(
    backend, tmp_path
):
    uploads, manager = receipt_for(backend, tmp_path)
    item = await uploads.create_async("accepted.bin", "/", 5)
    await uploads.append(item["id"], 0, b"bytes")
    job = await uploads.complete(item["id"])
    # The saved receipt still says that nothing arrived. The saved job knows better.
    assert saved_receipt(backend, item)["offset"] == 0
    uploads.close()
    manager.registry.close()

    restarted, manager = receipt_for(backend, tmp_path)
    try:
        await restarted.settle_interrupted()
        kept = manager.registry.get(item["id"])
        assert kept.status is TransferStatus.QUEUED
        assert kept.accepted_upload
        assert kept.context["sha256"] == hashlib.sha256(b"bytes").hexdigest()
        assert restarted.path(item["id"]).read_bytes() == b"bytes"
        assert (await restarted.inspect(item["id"]))["state"] == "queued"
        with pytest.raises(UploadError, match="no longer accepts chunks"):
            await restarted.append(item["id"], 0, b"bytes")
        assert (await restarted.complete(item["id"])).id == job.id
        assert manager.enqueued == 0
    finally:
        restarted.close()
        manager.registry.close()
