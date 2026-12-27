"""Folder identity remains stable across receipt, queue, send and restart boundaries."""

from __future__ import annotations

import asyncio
import hashlib
import threading
from contextvars import ContextVar
from unittest.mock import AsyncMock, Mock

import pytest

import tgdrive.transfers.uploads as upload_module
from tests.support.mongo_fixtures import (
    commit_unseen_change,
    new_store,
    register_test_backend,
)
from tests.transfers.test_multipart_transfers import (
    dispose,
    manager_for,
    staged,
)
from tests.transfers.test_resumable_uploads import make
from tgdrive.core.errors import (
    DriveError,
    NotFoundError,
    PersistenceError,
    TrashedItemError,
)
from tgdrive.transfers.tasks import TransferStatus
from tgdrive.transfers.uploads import UploadError


@pytest.fixture(autouse=True)
def mongo_backend(tmp_path, monkeypatch):
    backend = register_test_backend(monkeypatch, tmp_path)
    return register_test_backend(monkeypatch, tmp_path / "data", backend)


def folder(store, name, parent="/"):
    node = store.create_folder(parent, name)
    return store.resolve_id(node["id"])


@pytest.fixture
def receipt(tmp_path):
    uploads, manager = make(tmp_path)
    try:
        yield uploads, manager
    finally:
        uploads.close()
        manager.registry.close()
        manager.store.close()


async def test_receipt_follows_moved_ancestor_and_rejects_new_stale_requests(receipt):
    uploads, manager = receipt
    parent = folder(manager.store, "Original")
    target = folder(manager.store, "資料", parent)
    receiving = uploads.create("file.bin", target, 3)
    identity = receiving["parent_node_id"]
    outer = folder(manager.store, "Other")
    manager.store.move(parent, outer)
    current = manager.store.resolve_id(identity)
    assert current != target
    with pytest.raises(NotFoundError):
        uploads.create("forged.bin", target, 3)
    with pytest.raises(NotFoundError):
        uploads.create("forged.bin", "/wrong/" + identity, 3)
    await uploads.append(receiving["id"], 0, b"one")
    job = await uploads.complete(receiving["id"])
    assert job.context["destination"] == current
    assert uploads.get(receiving["id"])["parent_id"] == current


async def test_inspection_of_moved_receipt_cannot_rewind_concurrent_append(
    receipt, monkeypatch
):
    uploads, manager = receipt
    monkeypatch.setattr("tgdrive.transfers.uploads.CHUNK_SIZE", 4)
    parent = folder(manager.store, "Original")
    target = folder(manager.store, "Target", parent)
    receiving = uploads.create("file.bin", target, 8)
    manager.store.move(parent, folder(manager.store, "Other"))
    current = manager.store.resolve_id(receiving["parent_node_id"])
    entered = asyncio.Event()
    release = threading.Event()
    loop = asyncio.get_running_loop()
    destination = uploads._destination
    first = True

    def hold_inspection(item):
        nonlocal first
        result = destination(item)
        if first:
            first = False
            loop.call_soon_threadsafe(entered.set)
            assert release.wait(2), "Inspection worker was not released"
        return result

    monkeypatch.setattr(uploads, "_destination", hold_inspection)
    inspection = asyncio.create_task(uploads.inspect(receiving["id"]))
    append = None
    try:
        await asyncio.wait_for(entered.wait(), 2)
        assert uploads.get_unchecked(receiving["id"])["parent_id"] == target
        append = asyncio.create_task(uploads.append(receiving["id"], 0, b"abcd"))
        await asyncio.sleep(0)
        assert not append.done()
        release.set()
        snapshot = await inspection
        assert snapshot["parent_id"] == current
        assert snapshot["offset"] == 0
        await append
        committed = uploads.get_unchecked(receiving["id"])
        assert committed["offset"] == 4
        assert committed["checksums"] == [
            {"offset": 0, "size": 4, "sha256": hashlib.sha256(b"abcd").hexdigest()}
        ]
        assert uploads.path(receiving["id"]).read_bytes() == b"abcd"
    finally:
        release.set()
        await asyncio.gather(
            inspection,
            *([append] if append is not None else []),
            return_exceptions=True,
        )


async def test_move_during_receipt_verification_uses_latest_path(receipt, monkeypatch):
    uploads, manager = receipt
    target = folder(manager.store, "Target")
    receiving = uploads.create("file.bin", target, 3)
    await uploads.append(receiving["id"], 0, b"one")
    entered = asyncio.Event()
    release = threading.Event()
    loop = asyncio.get_running_loop()
    original = uploads._verify

    def verify(*args):
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(2)
        original(*args)

    monkeypatch.setattr(uploads, "_verify", verify)
    work = asyncio.create_task(uploads.complete(receiving["id"]))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        manager.store.move(target, folder(manager.store, "Other"))
        expected = manager.store.resolve_id(receiving["parent_node_id"])
        release.set()
        assert (await work).context["destination"] == expected
    finally:
        release.set()
        await asyncio.gather(work, return_exceptions=True)


async def test_prepared_receipt_rebinds_after_a_move_during_handoff(
    tmp_path, monkeypatch
):
    manager, ledger = await manager_for(tmp_path)
    ledger.hold = True
    uploads, _ = make(tmp_path, manager=manager)
    manager.uploads = uploads
    store = manager.store
    destination = folder(store, "Destination")
    outer = folder(store, "Moved here")
    request_id = "folder-handoff-move"
    tree = store.prepare_folder_tree(destination, "Photos", [["Nested"]], request_id)
    receipt = uploads.create(
        "file.bin",
        tree["folders"]["Nested"],
        3,
        folder_upload={
            "id": request_id,
            "name": "Photos",
            "root_path": tree["folders"][""],
            "created_at": 0.0,
        },
    )
    await uploads.append(receipt["id"], 0, b"one")
    entered, release = threading.Event(), threading.Event()

    def check_allowed():
        entered.set()
        assert release.wait(2), "Enqueue was not released"

    monkeypatch.setattr(manager, "_check_upload_allowed", check_allowed)
    work = asyncio.create_task(uploads.complete(receipt["id"]))
    try:
        assert await asyncio.to_thread(entered.wait, 1)
        store.move(destination, outer)
        release.set()
        job = await work
        expected_parent = outer + tree["folders"]["Nested"]
        expected_root = outer + tree["folders"][""]
        assert job.context["destination"] == expected_parent
        assert job.context["folder_upload"]["root_path"] == expected_root
        accepted = uploads.get_unchecked(receipt["id"])
        assert accepted["parent_id"] == expected_parent
        assert accepted["folder_upload"]["root_path"] == expected_root
    finally:
        release.set()
        ledger.release.set()
        await asyncio.gather(work, return_exceptions=True)
        await dispose(manager)


async def test_receipt_in_trashed_folder_can_be_restored_or_cancelled(receipt):
    uploads, manager = receipt
    target = folder(manager.store, "Target")
    receiving = uploads.create("file.bin", target, 3)
    manager.store.set_trashed(target, True)
    assert uploads.get(receiving["id"])["offset"] == 0
    # Bytes may still arrive, but nothing is added to a folder in Trash.
    await uploads.append(receiving["id"], 0, b"one")
    with pytest.raises(UploadError, match="destination folder"):
        await uploads.complete(receiving["id"])
    assert uploads.get_unchecked(receiving["id"])["state"] == "receiving"
    assert uploads.path(receiving["id"]).read_bytes() == b"one"
    manager.store.set_trashed(target, False)
    accepted = uploads.create("other.bin", target, 3)
    await uploads.append(accepted["id"], 0, b"two")
    await uploads.complete(accepted["id"])
    manager.store.set_trashed(target, True)
    manager.store.delete(target)
    assert (await uploads.cancel(receiving["id"]))["state"] == "cancelled"
    assert not (uploads.root / (receiving["id"] + ".part")).exists()
    assert manager.enqueued == 1


async def test_receipt_rejects_destination_with_pending_permanent_deletion(receipt):
    uploads, manager = receipt
    target = folder(manager.store, "Target")
    receiving = uploads.create("file.bin", target, 3)
    manager.store.set_trashed(target, True)
    manager.store.begin_deletion(target)
    await uploads.append(receiving["id"], 0, b"one")
    with pytest.raises(UploadError, match="destination folder"):
        await uploads.complete(receiving["id"])
    with pytest.raises(DriveError):
        uploads.create("new.bin", target, 3)


async def test_live_queued_upload_follows_uuid_after_destination_move(tmp_path):
    manager, _ = await manager_for(tmp_path)
    target = folder(manager.store, "Target")
    source = staged(manager, b"abcdefghij")
    manager._semaphore.set_limit(1)
    await manager._semaphore.acquire()
    record = await manager.enqueue_upload(source, target, "ten.bin", 10)
    try:
        manager.store.move(target, folder(manager.store, "Other"))
        expected = manager.store.resolve_id(target[1:])
        manager._semaphore.release()
        assert record.task is not None
        await record.task
        assert record.status == TransferStatus.COMPLETED
        assert record.context["destination"] == expected
        assert record.context["destination_id"] == target[1:]
        [item] = manager.store.list_directory(expected)
        assert manager.store.get_file(expected + "/" + item)["size"] == 10
    finally:
        await dispose(manager)


async def test_move_during_remote_send_commits_in_same_current_shared_folder(tmp_path):
    manager, ledger = await manager_for(tmp_path)
    ledger.hold = True
    target = folder(manager.store, "Target")
    shared = folder(manager.store, "Shared")
    token = manager.store.create_share(shared)
    record = await manager.enqueue_upload(
        staged(manager, b"abcdefghij"), target, "ten.bin", 10
    )
    try:
        await asyncio.wait_for(ledger.dispatched.wait(), 2)
        manager.store.move(target, shared)
        expected = manager.store.resolve_id(record.context["destination_id"])
        ledger.release.set()
        assert record.task is not None
        await record.task
        assert record.status == TransferStatus.COMPLETED
        items = manager.store.list_directory(expected)
        path = expected + "/" + next(iter(items))
        assert manager.store.authorize_file(path, token)
        assert record.context["destination"] == expected
    finally:
        ledger.release.set()
        await dispose(manager)


async def test_trashed_destination_during_send_reconciles_and_cleans_own_parts(
    tmp_path,
):
    manager, ledger = await manager_for(tmp_path)
    ledger.hold = True
    target = folder(manager.store, "Target")
    source = staged(manager, b"abcdefghij")
    record = await manager.enqueue_upload(source, target, "ten.bin", 10)
    try:
        await asyncio.wait_for(ledger.dispatched.wait(), 2)
        manager.store.set_trashed(target, True)
        ledger.release.set()
        assert record.task is not None
        await record.task
        assert record.status == TransferStatus.CANCELLED
        assert not ledger.messages and not source.exists()
        assert not manager.store.has_file_operation(record.id)
    finally:
        ledger.release.set()
        await dispose(manager)


async def test_delete_worker_matches_moved_destination_uuid_before_cleanup(tmp_path):
    manager, ledger = await manager_for(tmp_path)
    ledger.hold = True
    target = folder(manager.store, "Target")
    record = await manager.enqueue_upload(
        staged(manager, b"abcdefghij"), target, "ten.bin", 10
    )
    try:
        await asyncio.wait_for(ledger.dispatched.wait(), 2)
        manager.store.move(target, folder(manager.store, "Other"))
        current = manager.store.resolve_id(record.context["destination_id"])
        assert record.context["destination"] == target
        manager.store.set_trashed(current, True)
        deletion = await manager.start_deletion(current)
        await asyncio.wait_for(record.cancel_event.wait(), 2)
        ledger.release.set()
        assert deletion.task is not None
        await asyncio.wait_for(deletion.task, 2)
        assert record.status == TransferStatus.CANCELLED
        assert deletion.status == TransferStatus.COMPLETED
        assert not ledger.messages
        with pytest.raises(NotFoundError):
            manager.store.resolve_id(target[1:])
    finally:
        ledger.release.set()
        await dispose(manager)


def test_store_destination_binding_requires_a_folder_and_honors_live_ancestry():
    store = new_store()
    try:
        parent = folder(store, "Parent")
        target = folder(store, "Target", parent)
        file = store.add_file("/", "file.bin", 5, 1)
        with pytest.raises(DriveError):
            store.upload_destination("/", directory_id=file["id"])
        store.set_trashed(parent, True)
        with pytest.raises(TrashedItemError):
            store.upload_destination(target, directory_id=target.rsplit("/", 1)[1])
        assert store.upload_destination("/") == {"id": "root", "path": "/"}
        assert store.upload_destination(target, directory_id="root") == {
            "id": "root",
            "path": "/",
        }
    finally:
        store.close()


def test_store_destination_binding_uses_one_ancestry_read_during_move(monkeypatch):
    store = new_store()
    try:
        parent = folder(store, "Parent")
        target = folder(store, "Target", parent)
        identity = target.rsplit("/", 1)[1]
        other = folder(store, "Moved here")
        aggregate = store.db.nodes.aggregate
        moved = False

        def move_after_read(*args, **kwargs):
            nonlocal moved
            rows = list(aggregate(*args, **kwargs))
            if not moved:
                moved = True
                store.move(parent, other)
            return rows

        commit_unseen_change(store)  # Otherwise the folder is remembered.
        monkeypatch.setattr(store.db.nodes, "aggregate", move_after_read)
        assert store.upload_destination(target, directory_id=identity) == {
            "id": identity,
            "path": target,
        }
        assert store.upload_destination(target, directory_id=identity) == {
            "id": identity,
            "path": other + target,
        }
    finally:
        store.close()


async def test_catalog_outage_does_not_turn_destination_validation_into_cancellation(
    tmp_path, monkeypatch
):
    manager, ledger = await manager_for(tmp_path)
    ledger.hold = True
    target = folder(manager.store, "Target")
    source = staged(manager, b"abcdefgh")
    record = await manager.enqueue_upload(source, target, "eight.bin", 8)
    original = manager.store.add_file

    def unavailable(*_args, **_kwargs):
        raise PersistenceError("synthetic catalog outage")

    try:
        await asyncio.wait_for(ledger.dispatched.wait(), 2)
        monkeypatch.setattr(manager.store, "add_file", unavailable)
        ledger.release.set()
        assert record.task is not None
        await record.task
        assert record.status == TransferStatus.ERROR
        assert not record.context.get("cancel_requested")
        assert source.exists() and ledger.messages
        sent = len(ledger.requests)
        monkeypatch.setattr(manager.store, "add_file", original)
        retried = await manager.retry_job(record.id)
        assert retried.task is not None
        await retried.task
        assert retried.status == TransferStatus.COMPLETED
        assert len(ledger.requests) == sent
    finally:
        ledger.release.set()
        await dispose(manager)


@pytest.mark.parametrize("outcome", ["file", "folder", "budget"])
async def test_receipt_binding_yields_and_preserves_loop_admission(
    receipt, monkeypatch, outcome
):
    uploads, manager = receipt
    destination, metadata = "/", None
    if outcome == "folder":
        destination = folder(manager.store, "Incoming")
        metadata = {
            "id": "responsiveness-folder",
            "name": "Incoming",
            "root_path": destination,
            "created_at": 1.0,
        }
    entered, release = threading.Event(), threading.Event()
    loop_thread = threading.get_ident()
    marker = ContextVar("receipt_request_scope", default=False)
    token = marker.set(True)
    resolve = manager.store._tree.upload_destination
    reserve = upload_module.reserve_staging

    def lookup(*args, **kwargs):
        entered.set()
        assert threading.get_ident() != loop_thread
        assert marker.get()
        assert release.wait(2), "Independent loop work could not release the lookup"
        return resolve(*args, **kwargs)

    def admit(*args, **kwargs):
        assert threading.get_ident() == loop_thread
        return reserve(*args, **kwargs)

    monkeypatch.setattr(manager.store._tree, "upload_destination", lookup)
    monkeypatch.setattr(upload_module, "reserve_staging", admit)
    task = asyncio.create_task(
        uploads.create_async("one.bin", destination, 3, folder_upload=metadata)
    )
    try:
        assert await asyncio.to_thread(entered.wait, 1)
        ready = asyncio.get_running_loop().create_future()
        asyncio.get_running_loop().call_soon(ready.set_result, True)
        assert await asyncio.wait_for(ready, 1)
        assert not task.done()
        if outcome == "budget":
            uploads.settings.staging_budget_bytes = 2
        release.set()
        if outcome == "budget":
            with pytest.raises(UploadError) as error:
                await task
            assert error.value.status == 507
            assert uploads._all() == []
        else:
            item = await task
            assert item["parent_id"] == destination
            assert item.get("folder_upload") == metadata
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)
        marker.reset(token)


@pytest.mark.parametrize("cancel", [False, True])
@pytest.mark.parametrize("helper", ["enqueue", "resolve", "bot"])
async def test_transfer_binding_yields_and_drains_cancellation(
    tmp_path, monkeypatch, cancel, helper
):
    manager, _ = await manager_for(tmp_path)
    source = staged(manager, b"one")
    entered, release = threading.Event(), threading.Event()
    loop_thread = threading.get_ident()
    marker = ContextVar("enqueue_request_scope", default=False)
    token = marker.set(True)
    resolve = manager.store.upload_destination

    def lookup(*args, **kwargs):
        entered.set()
        assert threading.get_ident() != loop_thread
        assert marker.get()
        assert release.wait(2), "Independent loop work could not release the lookup"
        return resolve(*args, **kwargs)

    monkeypatch.setattr(manager.store, "upload_destination", lookup)
    spawn = Mock()
    monkeypatch.setattr(manager.registry, "spawn", spawn)
    if helper == "resolve":
        record = await manager.registry.create(
            "queued", context={"destination_id": "root", "destination": "/"}
        )
        operation = manager._resolve_upload_destination(record, "/")
    elif helper == "bot":
        operation = manager.receive_telegram_file(
            AsyncMock(), source, "/", "one.bin", 3, transfer_id="b" * 32
        )
    else:
        operation = manager.enqueue_upload(source, "/", "one.bin", 3)
    task = asyncio.create_task(operation)
    try:
        assert await asyncio.to_thread(entered.wait, 1)
        ready = asyncio.get_running_loop().create_future()
        asyncio.get_running_loop().call_soon(ready.set_result, True)
        assert await asyncio.wait_for(ready, 1)
        assert not task.done()
        if cancel:
            task.cancel()
            await asyncio.sleep(0)
            assert not task.done()
        release.set()
        if cancel:
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            result = await task
            if helper == "resolve":
                assert result == "/"
        records = manager.registry.list()
        if helper == "bot" and cancel:
            # Lookup cancellation precedes bot admission and owns no claim yet.
            assert records == []
            spawn.assert_not_called()
        else:
            assert len(records) == 1
            assert records[0].context["destination_id"] == "root"
            if helper in {"enqueue", "bot"}:
                spawn.assert_called_once()
            else:
                spawn.assert_not_called()
        assert source.read_bytes() == b"one"
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)
        marker.reset(token)
        await dispose(manager)
