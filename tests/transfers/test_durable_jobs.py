from __future__ import annotations

import asyncio
import gc
import threading
import weakref
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock, Mock

import pytest
from pymongo.errors import ConnectionFailure

import tgdrive.transfers.tasks as tasks_module
from tests.support.mongo_fixtures import reopen_store
from tests.support.transfer_fixtures import Telegram, manager_for, registry_for
from tests.support.transfer_fixtures import mongo_backend as mongo_backend
from tgdrive.core.errors import NotFoundError, ValidationError
from tgdrive.storage import catalog_common, catalog_deletions
from tgdrive.storage.mongo import DatabaseUnavailable
from tgdrive.telegram.client_pool import ClientPool
from tgdrive.transfers.manager import PartialDeletionError, TransferError
from tgdrive.transfers.tasks import (
    TransferCapacityError,
    TransferNotFound,
    TransferStatus,
)

pytestmark = pytest.mark.usefixtures("mongo_backend")


async def test_lost_send_response_retries_same_sender_and_random_id(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(tasks_module, "UPLOAD_RETRY_DELAYS", (0.0, 0.0, 0.0))
    telegram = Telegram()
    pool = ClientPool([telegram])
    await pool.start()
    manager = manager_for(tmp_path, pool)
    source = tmp_path / "receipt.part"
    source.write_bytes(b"immutable payload")
    telegram.lose_response = True
    job = await manager.enqueue_upload(source, "/", "one.bin", source.stat().st_size)
    assert job.task is not None
    await job.task
    assert job.status == TransferStatus.COMPLETED
    assert not source.exists()
    assert len(telegram.messages) == 1
    sender, random_id = job.context["sender"], job.context["random_id"]
    assert telegram.calls == [random_id, random_id]
    assert len(manager.store.list_directory("/")) == len(telegram.messages) == 1
    assert sender is not None
    assert "retry_at" not in job.context
    await pool.stop()


@pytest.mark.parametrize("interrupted", [False, True])
async def test_retry_after_metadata_commit_does_not_duplicate_visible_file(
    tmp_path, monkeypatch, interrupted
):
    telegram = Telegram()
    pool = ClientPool([telegram])
    await pool.start()
    manager = manager_for(tmp_path, pool)
    source = tmp_path / "receipt.part"
    source.write_bytes(b"bytes")
    original = manager.store.add_file

    def commit_then_lose_response(*args, **kwargs):
        original(*args, **kwargs)
        raise RuntimeError("process stopped after metadata committed")

    monkeypatch.setattr(manager.store, "add_file", commit_then_lose_response)
    job = await manager.enqueue_upload(source, "/", "one.bin", 5)
    assert job.task is not None
    await job.task
    assert job.status == TransferStatus.ERROR
    assert len(manager.store.list_directory("/")) == 1
    if interrupted:
        # Model a crash after catalog commit and loss of local staging.
        source.unlink()
        job.status = TransferStatus.RUNNING
        job.phase = "finalizing"
        await manager.registry.persist(job)
    recovered = manager_for(
        tmp_path,
        pool,
        store=reopen_store(tmp_path / "drive"),
        registry=registry_for(tmp_path / "jobs"),
    )
    if interrupted:
        await recovered.recover()
        row = recovered.registry.get(job.id)
        assert row.status == TransferStatus.COMPLETED
        assert row.current == row.total == 5
        assert "interrupted_upload_recovery" not in row.as_dict()
        assert telegram.delete_calls == 0
    else:
        retry = await recovered.retry_job(job.id)
        assert retry.task is not None
        await retry.task
        assert retry.status == TransferStatus.COMPLETED
    assert len(recovered.store.list_directory("/")) == 1
    assert len(telegram.calls) == 1
    assert not source.exists()
    await pool.stop()


async def test_failed_upload_cleanup_is_reclaimed_without_another_restart(
    tmp_path, monkeypatch
):
    pool = ClientPool([Telegram()])
    manager = manager_for(tmp_path, pool)
    source = manager.cache_dir / "receipt.part"
    source.write_bytes(b"bytes")
    job = await manager.registry.create(
        "queued",
        total=5,
        context={"kind": "upload", "local_path": str(source), "name": "one.bin"},
    )
    await manager.registry.shutdown()

    recovered = manager_for(
        tmp_path,
        pool,
        store=reopen_store(tmp_path / "drive"),
        registry=registry_for(tmp_path / "jobs"),
    )
    with monkeypatch.context() as patch:
        patch.setattr(
            "tgdrive.transfers.multipart_transfer.discard_upload_stage",
            Mock(side_effect=PermissionError("Synthetic staging failure")),
        )
        await recovered.recover()
    assert recovered.registry.get(job.id).requires_new_upload
    assert source.exists()

    await recovered.reclaim_interrupted_upload_staging()
    assert not source.exists()
    assert recovered.registry.get(job.id).status is TransferStatus.ERROR


@pytest.mark.parametrize("interruption", ["shutdown", "crash"])
@pytest.mark.parametrize("in_flight", [False, True])
async def test_restart_continues_accepted_uploads(tmp_path, interruption, in_flight):
    telegram = Telegram()
    pool = ClientPool([telegram])
    await pool.start()
    manager = manager_for(tmp_path, pool)
    earlier = tmp_path / "earlier.part"
    earlier.write_bytes(b"done")
    completed = await manager.enqueue_upload(earlier, "/", "earlier.bin", 4)
    assert completed.task is not None
    await completed.task
    completed_snapshot = completed.as_dict()

    source = manager.cache_dir / "receipt.part"
    source.write_bytes(b"bytes")
    sidecar = source.with_name(source.name + ".thumb.jpg")
    sidecar.write_bytes(b"staged thumbnail")
    if in_flight:
        telegram.started.clear()
        telegram.block = True
        job = await manager.enqueue_upload(source, "/", "one.bin", 5)
        await telegram.started.wait()
    else:
        job = await manager.registry.create(
            "queued",
            total=5,
            context=dict(
                kind="upload",
                local_path=str(source),
                name="one.bin",
                destination="/",
                size=5,
            ),
        )
    expected_calls = list(telegram.calls)
    durable = registry_for(tmp_path / "jobs") if interruption == "crash" else None
    await manager.registry.shutdown()
    assert source.exists()
    telegram.block = False

    recovered = manager_for(
        tmp_path,
        pool,
        store=reopen_store(tmp_path / "drive"),
        registry=durable or registry_for(tmp_path / "jobs"),
    )
    await recovered.recover()
    resumed = recovered.registry.get(job.id)
    assert resumed.task is not None
    await resumed.task
    assert resumed.status is TransferStatus.COMPLETED
    assert not source.exists()
    assert not sidecar.exists()
    assert recovered.registry.get(completed.id).as_dict() == completed_snapshot
    # A message that Telegram may have stored is asked for again by the same identity.
    assert telegram.calls == [*expected_calls, resumed.context["random_id"]]
    assert len(set(telegram.calls)) == len(telegram.messages) == 2
    assert telegram.delete_calls == 0
    assert len(recovered.store.list_directory("/")) == 2
    await pool.stop()


async def test_restart_keeps_ambiguous_cancel_local(
    tmp_path,
):
    telegram = Telegram()
    telegram.block = True
    pool = ClientPool([telegram])
    await pool.start()
    registry = registry_for(tmp_path / "jobs", cancel_grace_seconds=0.001)
    manager = manager_for(tmp_path, pool, registry=registry)
    source = manager.cache_dir / "receipt.part"
    source.write_bytes(b"bytes")
    job = await manager.enqueue_upload(source, "/", "one.bin", 5)
    await telegram.started.wait()
    (await registry.cancel(job.id))
    with pytest.raises(asyncio.CancelledError):
        assert job.task is not None
        await job.task
    assert job.status == TransferStatus.QUEUED
    assert job.phase == "cleanup_pending"
    assert source.exists() and telegram.messages
    telegram.block = False
    recovered = manager_for(
        tmp_path,
        pool,
        store=reopen_store(tmp_path / "drive"),
        registry=registry_for(tmp_path / "jobs"),
    )
    assert recovered.registry.get(job.id).cancel_event.is_set()
    await recovered.recover()
    failed = recovered.registry.get(job.id)
    assert failed.task is None
    assert failed.status == TransferStatus.ERROR
    assert telegram.messages and telegram.deleted == []
    assert not source.exists()
    assert recovered.store.list_directory("/") == {}
    await pool.stop()


@pytest.mark.parametrize("confirmed", [0, 100])
async def test_failed_delete_retries_as_catalog_removal_after_restart(
    tmp_path, confirmed, monkeypatch
):
    telegram = Telegram()
    pool = ClientPool([telegram])
    await pool.start()
    manager = manager_for(tmp_path, pool)
    folder = manager.store.create_folder("/", "Delete")
    path = "/" + folder["id"]
    for message_id in range(1, 106):
        manager.store.add_file(path, f"{message_id}.bin", message_id, 1)
        telegram.messages[message_id] = SimpleNamespace(id=message_id)
    manager.store.set_trashed(path, True)
    # Preserve a failed deletion intent and its confirmed partial progress.
    intent = manager.store.begin_deletion(path, channel_id=-100123)
    manager.store.confirm_deletion_messages(intent["id"], list(range(1, confirmed + 1)))
    manager.store.fail_deletion(intent["id"], "MessageDeleteForbiddenError")
    finish = manager.store.finish_deletion

    def database_unavailable(_intent_id, **_options):
        raise RuntimeError("database write failed")

    monkeypatch.setattr(manager.store, "finish_deletion", database_unavailable)
    job = await manager.start_deletion(path)
    assert job.task is not None
    await job.task
    assert job.status is TransferStatus.ERROR
    assert manager.store.message_ids(path, include_trashed=True) == list(range(1, 106))
    assert telegram.deleted == [] and len(telegram.messages) == 105
    monkeypatch.setattr(manager.store, "finish_deletion", finish)
    await manager.close()
    manager.registry.close()
    manager.store.close()
    recovered = manager_for(
        tmp_path,
        pool,
        store=reopen_store(tmp_path / "drive"),
        registry=registry_for(tmp_path / "jobs"),
    )
    retried = await recovered.retry_job(job.id)
    assert retried.task is not None
    await retried.task
    assert retried.status == TransferStatus.COMPLETED
    assert telegram.deleted == [] and len(telegram.messages) == 105
    assert recovered.store.pending_deletions() == []
    assert recovered.store.list_directory("/") == {}
    assert recovered.store.export()["deletions"][0]["message_ids"] == []
    await recovered.close()
    recovered.registry.close()
    recovered.store.close()
    await pool.stop()


async def test_a_large_deletion_shows_progress_and_stops_with_the_server(
    tmp_path, monkeypatch
):
    """Shutdown waits for one batch only; the next start removes the rest."""
    monkeypatch.setattr(catalog_common, "BATCH_SIZE", 2)
    monkeypatch.setattr(catalog_deletions, "LISTED_AT_ONCE", 2)
    pool = ClientPool([Telegram()])
    manager = manager_for(tmp_path, pool)
    folder = "/" + manager.store.create_folder("/", "Large")["id"]
    for number in range(1, 10):
        manager.store.add_file(folder, f"{number}.bin", number, 1)
    small = "/" + manager.store.create_folder("/", "Small")["id"]
    manager.store.set_trashed_many([folder, small], True)
    finish = manager.store.finish_deletion
    reached, released = threading.Event(), threading.Event()

    def finishing(intent_id, *, report, **options):
        def reporting(removed, items):
            report(removed, items)
            if removed == 4:
                reached.set()
                assert released.wait(5)

        return finish(intent_id, report=reporting, **options)

    monkeypatch.setattr(manager.store, "finish_deletion", finishing)
    [large] = await manager.start_deletions([folder])
    assert await asyncio.to_thread(reached.wait, 5)
    row = large.as_dict()
    assert (row["current"], row["total"]) == (4, 9)
    assert row["percentage"] == pytest.approx(100 * 4 / 9)
    # Small items do not wait for the large folder.
    [quick] = await manager.start_deletions([small])
    assert quick.task is not None
    await asyncio.wait_for(asyncio.shield(quick.task), 5)
    assert quick.status is TransferStatus.COMPLETED

    closing = asyncio.create_task(manager.close())
    await asyncio.sleep(0.05)
    assert not closing.done()
    released.set()
    await closing
    assert manager.store.db.nodes.count_documents({"kind": "file"}) == 3
    assert manager.store.list_trash() == {}
    manager.registry.close()
    manager.store.close()

    recovered = manager_for(
        tmp_path,
        pool,
        store=reopen_store(tmp_path / "drive"),
        registry=registry_for(tmp_path / "jobs"),
    )
    await recovered.recover()
    resumed = recovered.registry.get(large.id)
    assert resumed.task is not None
    await resumed.task
    assert resumed.status is TransferStatus.COMPLETED
    assert recovered.store.db.nodes.count_documents({}) == 1
    assert recovered.store.statistics()["trashed_files"] == 0
    await recovered.close()
    recovered.registry.close()
    recovered.store.close()


@pytest.mark.parametrize("legacy_interrupted_error", [False, True])
async def test_accepted_delete_recovers_existing_job_after_restart(
    tmp_path, legacy_interrupted_error
):
    telegram = Telegram()
    telegram.messages[77] = SimpleNamespace(id=77)
    pool = ClientPool([telegram])
    manager = manager_for(tmp_path, pool)
    item = manager.store.add_file("/", "protected.bin", 77, 1)
    path = "/" + item["id"]
    manager.store.set_trashed(path, True)
    checking_channel = asyncio.Event()

    async def stall(record=None):
        checking_channel.set()
        await asyncio.Future()

    manager._verify_lineage = stall
    job = await manager.start_deletion(path)
    await asyncio.wait_for(checking_channel.wait(), 1)
    await manager.close()
    if legacy_interrupted_error:
        await manager.registry.update(
            job.id, status=TransferStatus.ERROR, phase="interrupted"
        )
    manager.registry.close()
    manager.store.close()

    recovered = manager_for(
        tmp_path,
        pool,
        store=reopen_store(tmp_path / "drive"),
        registry=registry_for(tmp_path / "jobs"),
    )
    try:
        assert recovered.store.list_trash() == {}
        with pytest.raises(ValidationError, match="pending permanent deletion"):
            recovered.store.set_trashed(path, False)
        with pytest.raises(ValueError, match="cannot be cancelled"):
            await recovered.cancel_job(job.id)

        await recovered.recover()
        resumed = recovered.registry.get(job.id)
        assert resumed.task is not None
        await resumed.task
        assert resumed.status is TransferStatus.COMPLETED
        assert resumed.current == resumed.total == 1
        assert recovered.store.pending_deletions() == []
        assert recovered.store.list_trash() == {}
        assert set(telegram.messages) == {77}
        assert telegram.delete_calls == 0
    finally:
        await recovered.close()
        recovered.registry.close()
        recovered.store.close()


async def test_accepted_delete_recovers_missing_job_even_at_capacity(tmp_path):
    telegram = Telegram()
    telegram.messages[77] = SimpleNamespace(id=77)
    registry = registry_for(tmp_path / "jobs", max_entries=1)
    manager = manager_for(tmp_path, ClientPool([telegram]), registry=registry)
    await registry.create("receiving")
    item = manager.store.add_file("/", "accepted.bin", 77, 1)
    path = "/" + item["id"]
    manager.store.set_trashed(path, True)
    # Stop at the acceptance boundary before the auxiliary transfer row exists.
    intent = manager.store.begin_deletion(path, channel_id=-100123)
    assert manager.store.list_trash() == {}
    try:
        await manager.recover()
        resumed = registry.get(intent["id"])
        assert resumed.task is not None
        await resumed.task
        assert resumed.status is TransferStatus.COMPLETED
        assert resumed.context["name"] == "accepted.bin"
        assert manager.store.pending_deletions() == []
        assert set(telegram.messages) == {77}
        assert telegram.delete_calls == 0
    finally:
        await manager.close()
        registry.close()
        manager.store.close()


async def test_restart_reports_persisted_failure_until_owner_retries(tmp_path):
    telegram = Telegram()
    telegram.messages[77] = SimpleNamespace(id=77)
    pool = ClientPool([telegram])
    manager = manager_for(tmp_path, pool)
    item = manager.store.add_file("/", "blocked.bin", 77, 1)
    path = "/" + item["id"]
    manager.store.set_trashed(path, True)
    checking_channel = asyncio.Event()

    async def stall(record=None):
        checking_channel.set()
        await asyncio.Future()

    manager._verify_lineage = stall
    job = await manager.start_deletion(path)
    await asyncio.wait_for(checking_channel.wait(), 1)
    reason = "The storage channel is unavailable. Check Connections and retry."
    # Stop after the catalog outcome commits, before the transfer outcome does.
    manager.store.fail_deletion(job.id, reason)
    await manager.close()
    manager.registry.close()
    manager.store.close()

    recovered = manager_for(
        tmp_path,
        pool,
        store=reopen_store(tmp_path / "drive"),
        registry=registry_for(tmp_path / "jobs"),
    )
    try:
        await recovered.recover()
        failed = recovered.registry.get(job.id)
        assert failed.status is TransferStatus.ERROR
        assert failed.error == reason
        assert failed.task is None
        assert set(recovered.store.list_trash()) == {item["id"]}

        retry = await recovered.retry_job(job.id)
        assert retry.task is not None
        await retry.task
        assert retry.status is TransferStatus.COMPLETED
        assert recovered.store.list_trash() == {}
        assert set(telegram.messages) == {77}
        assert telegram.delete_calls == 0
    finally:
        await recovered.close()
        recovered.registry.close()
        recovered.store.close()


@pytest.mark.parametrize("catalog_committed", [False, True])
async def test_catalog_cleanup_error_reconciles_after_restart(
    tmp_path, monkeypatch, catalog_committed
):

    telegram = Telegram()
    telegram.messages[77] = SimpleNamespace(id=77)
    pool = ClientPool([telegram])
    manager = manager_for(tmp_path, pool)
    item = manager.store.add_file("/", "accepted.bin", 77, 1)
    path = "/" + item["id"]
    manager.store.set_trashed(path, True)
    finish = manager.store.finish_deletion

    def failed_ack(intent_id, **kwargs):
        if catalog_committed:
            finish(intent_id, **kwargs)
        raise ConnectionError("catalogue cleanup lost its connection")

    monkeypatch.setattr(manager.store, "finish_deletion", failed_ack)
    job = await manager.start_deletion(path)
    assert job.task is not None
    await job.task
    assert job.status is TransferStatus.ERROR
    assert manager.store.list_trash() == {}
    if not catalog_committed:
        assert manager.store.pending_deletions()[0]["state"] == "pending"
        with pytest.raises(ValidationError, match="pending permanent deletion"):
            manager.store.set_trashed(path, False)
    await manager.close()
    manager.registry.close()
    manager.store.close()

    recovered = manager_for(
        tmp_path,
        pool,
        store=reopen_store(tmp_path / "drive"),
        registry=registry_for(tmp_path / "jobs"),
    )
    try:
        cleanup = recovered.store.finish_deletion
        if not catalog_committed:
            monkeypatch.setattr(
                recovered.store,
                "finish_deletion",
                Mock(side_effect=ConnectionError("still offline")),
            )
        await recovered.recover()
        resumed = recovered.registry.get(job.id)
        if not catalog_committed:
            assert resumed.task is not None
            await resumed.task
            assert recovered.store.list_trash() == {}
            assert recovered.store.pending_deletions()[0]["state"] == "pending"
            monkeypatch.setattr(recovered.store, "finish_deletion", cleanup)
            await recovered.recover()
            assert resumed.task is not None
            await resumed.task
        assert resumed.status is TransferStatus.COMPLETED
        assert resumed.current == resumed.total == 1
        assert resumed.error is None
        assert recovered.store.pending_deletions() == []
        assert set(telegram.messages) == {77}
        assert telegram.delete_calls == 0
    finally:
        await recovered.close()
        recovered.registry.close()
        recovered.store.close()


async def test_repeating_delete_retries_the_original_job_after_a_failure(tmp_path):
    from tgdrive.settings.managed_settings import SettingsProblem

    manager = manager_for(tmp_path, ClientPool([Telegram()]))
    item = manager.store.add_file("/", "blocked.bin", 77, 1)
    path = "/" + item["id"]
    manager.store.set_trashed(path, True)
    manager._verify_lineage = check = AsyncMock(
        side_effect=SettingsProblem("The storage channel is unavailable.")
    )
    try:
        initial = await manager.start_deletion(path)
        assert initial.task is not None
        await initial.task
        assert initial.status is TransferStatus.ERROR
        assert set(manager.store.list_trash()) == {item["id"]}

        check.side_effect = None
        [retry] = await manager.start_deletions([path])
        assert retry.id == initial.id
        assert retry.task is not None
        await retry.task
        assert retry.status is TransferStatus.COMPLETED
        assert check.await_count == 2
        assert manager.store.list_trash() == {}
        assert manager.store.pending_deletions() == []
    finally:
        await manager.close()
        manager.registry.close()
        manager.store.close()


async def test_permanent_delete_needs_no_telegram_client_and_revokes_shares(tmp_path):
    pool = ClientPool([Telegram()])  # Deliberately not started.
    manager = manager_for(tmp_path, pool)
    file = manager.store.add_file("/", "old.bin", 77, 1)
    path = "/" + file["id"]
    token = manager.store.create_share(path)
    manager.store.set_trashed(path, True)
    try:
        job = await manager.start_deletion(path)
        assert job.task is not None
        await job.task
        assert job.status is TransferStatus.COMPLETED
        assert manager.store.list_trash() == {}
        assert manager.store.list_shares() == []
        with pytest.raises(NotFoundError):
            manager.store.authorize_file(path, token)
        assert manager.store.pending_deletions() == []
    finally:
        await manager.close()
        manager.registry.close()
        manager.store.close()


async def test_permanent_delete_keeps_the_telegram_messages(tmp_path):
    telegram = Telegram()
    manager = manager_for(tmp_path, ClientPool([telegram]))
    paths = []
    for message_id in range(77, 80):
        telegram.messages[message_id] = SimpleNamespace(id=message_id)
        item = manager.store.add_file("/", f"{message_id}.bin", message_id, 1)
        paths.append("/" + item["id"])
        manager.store.set_trashed(paths[-1], True)
    try:
        jobs = await manager.start_deletions(paths)
        await asyncio.gather(*(cast(asyncio.Task[None], job.task) for job in jobs))
        assert all(job.status is TransferStatus.COMPLETED for job in jobs)
        assert manager.store.pending_deletions() == []
        assert manager.store.list_trash() == {}
        # The messages stay, so an older restore point can still open the files.
        assert set(telegram.messages) == {77, 78, 79}
    finally:
        await manager.close()
        manager.registry.close()
        manager.store.close()


async def test_bulk_failure_preserves_each_item_and_retry_hides_it(
    tmp_path, monkeypatch
):
    manager = manager_for(tmp_path, ClientPool([Telegram()]))
    release = asyncio.Event()
    paths = []
    for message_id in (77, 78):
        item = manager.store.add_file("/", f"{message_id}.bin", message_id, 1)
        paths.append("/" + item["id"])
        manager.store.set_trashed(paths[-1], True)
    manager._verify_lineage = check = AsyncMock(
        side_effect=TransferError("The storage channel is unavailable.")
    )
    try:
        jobs = await manager.start_deletions(paths)
        assert all(job.task is not None for job in jobs)
        await asyncio.gather(*(cast(asyncio.Task[None], job.task) for job in jobs))
        assert check.await_count == 2
        assert all(job.status is TransferStatus.ERROR for job in jobs)
        assert len(manager.store.list_trash()) == 2
        assert all(
            row["state"] == "failed" for row in manager.store.pending_deletions()
        )

        async def check_retry(_record=None):
            intent = next(
                row
                for row in manager.store.pending_deletions()
                if row["id"] == jobs[0].id
            )
            assert intent["state"] == "pending"
            assert set(manager.store.list_trash()) == {paths[1].rsplit("/", 1)[-1]}

        check.side_effect = check_retry
        spawn = manager.registry.spawn

        def delay_worker(transfer_id, work):
            async def delayed(record):
                await release.wait()
                await work(record)

            return spawn(transfer_id, delayed)

        monkeypatch.setattr(manager.registry, "spawn", delay_worker)
        retry = await manager.retry_job(jobs[0].id)
        assert (
            next(
                row
                for row in manager.store.pending_deletions()
                if row["id"] == retry.id
            )["state"]
            == "pending"
        )
        assert set(manager.store.list_trash()) == {paths[1].rsplit("/", 1)[-1]}
        assert check.await_count == 2
        release.set()
        assert retry.task is not None
        await retry.task
        assert retry.status is TransferStatus.COMPLETED
        assert check.await_count == 3
        assert jobs[1].status is TransferStatus.ERROR
    finally:
        release.set()
        await manager.close()
        manager.registry.close()
        manager.store.close()


def trashed_files(store, *names: str) -> list[str]:
    paths = [
        "/" + store.add_file("/", name, message, 1)["id"]
        for message, name in enumerate(names, start=77)
    ]
    store.set_trashed_many(paths, True)
    return paths


async def test_bulk_acceptance_failure_keeps_accepted_deletions_running(
    tmp_path, monkeypatch
):
    manager = manager_for(tmp_path, ClientPool([Telegram()]))
    store = manager.store
    paths = trashed_files(store, "accepted.bin", "second.bin", "third.bin")
    register = manager._register_deletion

    async def fail_later(intent, **kwargs):
        if manager.registry.list():
            raise RuntimeError("job write unavailable")
        return await register(intent, **kwargs)

    monkeypatch.setattr(manager, "_register_deletion", fail_later)
    try:
        with pytest.raises(
            PartialDeletionError, match="job write unavailable"
        ) as raised:
            await manager.start_deletions(paths)
        job = manager.registry.list()[0]
        assert raised.value.accepted == [job]
        assert job.task is not None
        await job.task
        assert job.status is TransferStatus.COMPLETED
        # The failed one can be retried; the last one was never started at all.
        assert {row["path"]: row["state"] for row in store.pending_deletions()} == {
            paths[1]: "failed"
        }
        assert {"/" + identity for identity in store.list_trash()} == set(paths[1:])
        store.set_trashed(paths[2], False)
        store.set_trashed(paths[2], True)
        monkeypatch.undo()
        for retry in await manager.start_deletions(paths[1:]):
            assert retry.task is not None
            await retry.task
            assert retry.status is TransferStatus.COMPLETED
        assert store.pending_deletions() == [] and store.list_trash() == {}
    finally:
        await manager.close()
        manager.registry.close()
        manager.store.close()


async def test_bulk_deletion_records_all_of_a_selection_or_nothing(tmp_path):
    manager = manager_for(tmp_path, ClientPool([Telegram()]))
    (path,) = trashed_files(manager.store, "first.bin")
    visible = "/" + manager.store.add_file("/", "visible.bin", 99, 1)["id"]
    try:
        for other in ("/missing", visible):
            with pytest.raises(PartialDeletionError) as raised:
                await manager.start_deletions([path, other])
            assert raised.value.accepted == []
        assert manager.store.pending_deletions() == []
        assert manager.registry.list() == []
        assert set(manager.store.list_trash()) == {path[1:]}
    finally:
        await manager.close()
        manager.registry.close()
        manager.store.close()


async def test_bulk_deletion_reports_no_accepted_items_on_first_failure(tmp_path):
    registry = registry_for(tmp_path / "jobs", max_entries=1)
    manager = manager_for(tmp_path, ClientPool([Telegram()]), registry=registry)
    await registry.create("queued")
    paths = trashed_files(manager.store, "first.bin", "second.bin")
    try:
        with pytest.raises(
            PartialDeletionError, match="too many active transfers"
        ) as err:
            await manager.start_deletions(paths)
        assert err.value.accepted == []
        assert {row["path"] for row in manager.store.pending_deletions()} == {paths[0]}
        assert set(manager.store.list_trash()) == {path[1:] for path in paths}
    finally:
        await manager.close()
        manager.registry.close()
        manager.store.close()


async def test_deletion_job_capacity_failure_restores_item_to_trash(tmp_path):
    registry = registry_for(tmp_path / "jobs", max_entries=1)
    manager = manager_for(tmp_path, ClientPool([Telegram()]), registry=registry)
    await registry.create("queued")
    item = manager.store.add_file("/", "retained.bin", 77, 1)
    path = "/" + item["id"]
    manager.store.set_trashed(path, True)
    try:
        with pytest.raises(RuntimeError, match="too many active transfers"):
            await manager.start_deletion(path)
        intent = manager.store.pending_deletions()[0]
        assert intent["state"] == "failed"
        assert set(manager.store.list_trash()) == {item["id"]}
        assert manager.store.message_ids(path, include_trashed=True) == [77]
        assert len(registry.list()) == 1
    finally:
        await manager.close()
        manager.registry.close()
        manager.store.close()


async def test_capacity_eviction_and_ttl_pruning_are_persistent(tmp_path):
    path = tmp_path / "jobs"
    registry = registry_for(path, max_entries=1, ttl_seconds=1)
    first = await registry.create("upload")
    (await registry.update(first.id, status=TransferStatus.COMPLETED))
    second = await registry.create("upload")
    recovered = registry_for(path)
    assert [record.id for record in recovered.list()] == [second.id]
    with pytest.raises(TransferNotFound):
        recovered.get(first.id)
    (await registry.update(second.id, status=TransferStatus.COMPLETED))
    (await registry.prune(now=second.updated_at + 2))
    assert registry_for(path).list() == []


async def test_failed_jobs_survive_ttl_and_never_block_new_work(tmp_path):
    source = tmp_path / "receipt.part"
    source.write_bytes(b"needed for reconciliation")
    path = tmp_path / "jobs"
    registry = registry_for(path, max_entries=1)
    record = await registry.create("upload")
    record.context.update(kind="upload", local_path=str(source), send_started=True)
    (await registry.update(record.id, status=TransferStatus.ERROR))
    (await registry.prune(now=record.updated_at + 1_000_000))
    assert registry.get(record.id).id == record.id
    unfinished = await registry.create("other")
    assert registry.list() == [unfinished, record]
    with pytest.raises(TransferCapacityError, match="too many active transfers"):
        await registry.create("one more")
    assert registry_for(path).get(record.id).context["send_started"]


async def test_persistence_failure_rolls_back_reported_job_state(
    tmp_path, mongo_backend, monkeypatch
):
    path = tmp_path / "jobs"
    registry = registry_for(path)
    record = await registry.create("upload")
    original = mongo_backend.db.jobs.replace_one

    def unavailable(*_args, **_kwargs):
        raise ConnectionFailure("synthetic database outage")

    monkeypatch.setattr(mongo_backend.db.jobs, "replace_one", unavailable)
    with pytest.raises(DatabaseUnavailable, match="could not be saved to MongoDB"):
        (await registry.update(record.id, status=TransferStatus.COMPLETED, current=100))
    assert record.status == TransferStatus.QUEUED and record.current == 0
    monkeypatch.setattr(mongo_backend.db.jobs, "replace_one", original)
    assert registry_for(path).get(record.id).status == TransferStatus.QUEUED


async def test_permanent_delete_cannot_be_cancelled(tmp_path):
    registry = registry_for(tmp_path / "jobs")
    record = await registry.create("deleting")
    record.context.update(kind="delete", deletion_id="intent")
    (await registry.persist(record))
    with pytest.raises(ValueError, match="cannot be cancelled"):
        (await registry.cancel(record.id))


async def test_corrupt_persisted_job_identity_fails_loading_without_reset(
    tmp_path, mongo_backend
):
    path = tmp_path / "jobs"
    registry = registry_for(path)
    record = await registry.create("queued")
    stored = mongo_backend.db.jobs.find_one({"_id": record.id})
    stored["data"]["id"] = "different-id"
    mongo_backend.db.jobs.replace_one({"_id": record.id}, stored)
    with pytest.raises(ValueError, match="job identity"):
        registry_for(path)
    assert mongo_backend.db.jobs.count_documents({}) == 1


async def test_abandoned_registry_leaves_shared_mongo_connection_and_records_available(
    tmp_path,
):
    path = tmp_path / "jobs"
    registry = registry_for(path)
    record = await registry.create("queued")
    reference = weakref.ref(registry)
    del registry
    gc.collect()
    assert reference() is None
    restored = registry_for(path)
    assert restored.get(record.id).id == record.id
    restored.close()
    restored.close()


async def test_restart_repeats_an_unanswered_send_with_the_same_identity(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(tasks_module, "UPLOAD_RETRY_DELAYS", (0.0, 0.0, 0.0))
    telegram = Telegram()
    original_send = telegram.send_staged

    async def lose_every_response(*args, **kwargs):
        telegram.lose_response = True
        return await original_send(*args, **kwargs)

    monkeypatch.setattr(telegram, "send_staged", lose_every_response)
    pool = ClientPool([telegram])
    await pool.start()
    manager = manager_for(tmp_path, pool)
    source = manager.cache_dir / "receipt.part"
    source.write_bytes(b"immutable payload")
    job = await manager.enqueue_upload(source, "/", "one.bin", source.stat().st_size)
    assert job.task is not None
    await job.task
    assert job.status is TransferStatus.ERROR
    assert job.context["restart_retryable"] is True
    assert job.error is not None
    assert "retry this transfer" in job.error
    random_id = job.context["random_id"]
    assert set(telegram.calls) == {random_id}
    assert len(telegram.calls) == 4
    await manager.close()
    manager.registry.close()
    manager.store.close()
    monkeypatch.setattr(telegram, "send_staged", original_send)
    recovered = manager_for(tmp_path, pool, store=reopen_store(tmp_path / "drive"))
    try:
        await recovered.recover()
        resumed = recovered.registry.get(job.id)
        assert resumed.task is not None
        await resumed.task
        assert resumed.status == TransferStatus.COMPLETED
        assert telegram.calls == [random_id] * 5
        assert len(telegram.messages) == 1
        assert telegram.deleted == []
        assert len(recovered.store.list_directory("/")) == 1
        assert not source.exists()
    finally:
        await recovered.close()
        recovered.registry.close()
        recovered.store.close()
        await pool.stop()


async def test_restart_does_not_retry_nontransient_transfer_failure(tmp_path):
    telegram = Telegram()
    telegram.send_staged = AsyncMock(side_effect=PermissionError("channel access lost"))
    pool = ClientPool([telegram])
    await pool.start()
    manager = manager_for(tmp_path, pool)
    source = tmp_path / "receipt.part"
    source.write_bytes(b"bytes")
    job = await manager.enqueue_upload(source, "/", "one.bin", 5)
    assert job.task is not None
    await job.task
    assert job.status is TransferStatus.ERROR
    assert not job.context.get("restart_retryable")
    await manager.close()
    manager.registry.close()
    manager.store.close()
    recovered = manager_for(tmp_path, pool, store=reopen_store(tmp_path / "drive"))
    try:
        await recovered.recover()
        resumed = recovered.registry.get(job.id)
        assert resumed.status is TransferStatus.ERROR
        assert resumed.task is None
        assert telegram.send_staged.await_count == 1
        assert source.exists()
    finally:
        await recovered.close()
        recovered.registry.close()
        recovered.store.close()
        await pool.stop()


async def test_recovery_retries_a_finished_task_without_process_restart(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(tasks_module, "UPLOAD_RETRY_DELAYS", (0.0, 0.0, 0.0))
    telegram = Telegram()
    original_send = telegram.send_staged
    attempts = 0

    async def fail_four_times(*args, **kwargs):
        nonlocal attempts
        attempts += 1
        if attempts <= 4:
            raise TimeoutError("transient transport drop")
        return await original_send(*args, **kwargs)

    monkeypatch.setattr(telegram, "send_staged", fail_four_times)
    pool = ClientPool([telegram])
    await pool.start()
    manager = manager_for(tmp_path, pool)
    source = tmp_path / "receipt.part"
    source.write_bytes(b"retained payload")
    try:
        job = await manager.enqueue_upload(
            source, "/", "one.bin", source.stat().st_size
        )
        failed_task = job.task
        assert failed_task is not None
        await failed_task
        assert job.status is TransferStatus.ERROR
        assert job.context["restart_retryable"] is True
        assert attempts == 4
        await manager.recover()
        assert job.task is not failed_task
        assert job.task is not None
        await job.task
        assert job.status is TransferStatus.COMPLETED
        assert attempts == 5
        assert len(telegram.messages) == 1
        assert len(manager.store.list_directory("/")) == 1
        assert "retry_at" not in job.context
    finally:
        await manager.close()
        manager.registry.close()
        manager.store.close()
        await pool.stop()


@pytest.mark.parametrize("resumed", [False, True])
async def test_live_channel_check_blocks_upload_before_any_telegram_send(
    tmp_path, resumed
):
    from tgdrive.settings.managed_settings import SettingsProblem

    telegram = Telegram()
    pool = ClientPool([telegram])
    await pool.start()
    manager = manager_for(tmp_path, pool)
    manager._check_upload_allowed = lambda: None
    manager._ensure_channel = AsyncMock(
        side_effect=SettingsProblem("Turn storage channel auto-delete off.")
    )
    source = tmp_path / "receipt.part"
    source.write_bytes(b"retained payload")
    try:
        if resumed:
            from tgdrive.transfers.multipart_transfer import fingerprint

            checksum, parts = fingerprint(
                source, source.stat().st_size, source.stat().st_size
            )
            parts[0].update(random_id=123, sender=telegram.name, send_started=True)
            job = await manager.registry.create(
                "interrupted", total=source.stat().st_size
            )
            job.context.update(
                kind="upload",
                local_path=str(source),
                destination="/",
                destination_id="root",
                random_id=123,
                name="one.bin",
                size=source.stat().st_size,
                send_started=True,
                sender=telegram.name,
                sha256=checksum,
                multipart_plan=dict(version=1, kind="bot", parts=parts),
            )
            (await manager._resume(job))
        else:
            job = await manager.enqueue_upload(
                source, "/", "one.bin", source.stat().st_size
            )
        assert job.task is not None
        await job.task
        assert job.status is TransferStatus.ERROR
        assert job.error is not None
        assert "auto-delete" in job.error
        assert telegram.calls == []
        assert telegram.messages == {}
        assert manager.store.list_directory("/") == {}
        assert source.exists()
        manager._ensure_channel.assert_awaited_once()
    finally:
        await manager.close()
        manager.registry.close()
        manager.store.close()
        await pool.stop()


@pytest.mark.parametrize("effect", ["send_started", "remote_message_id"])
async def test_dispatched_upload_without_part_journal_preserves_staging(
    tmp_path, effect
):
    telegram = Telegram()
    pool = ClientPool([telegram])
    await pool.start()
    manager = manager_for(tmp_path, pool)
    source = tmp_path / "receipt.part"
    source.write_bytes(b"retained payload")
    job = await manager.registry.create("interrupted", total=source.stat().st_size)
    job.context.update(
        kind="upload",
        local_path=str(source),
        destination="/",
        destination_id="root",
        name="one.bin",
        size=source.stat().st_size,
        **{effect: True if effect == "send_started" else 101},
    )
    (await manager.registry.persist(job))
    try:
        (await manager._resume(job))
        assert job.task is not None
        await job.task
        assert job.status is TransferStatus.ERROR
        assert job.error is not None
        assert "missing its part journal" in job.error
        assert source.read_bytes() == b"retained payload"
        assert telegram.calls == []
        assert telegram.deleted == []
        assert manager.store.list_directory("/") == {}
    finally:
        await manager.close()
        manager.registry.close()
        manager.store.close()
        await pool.stop()


async def test_cancel_keeps_messages_that_a_restore_point_may_list(
    tmp_path, monkeypatch
):
    telegram = Telegram()
    pool = ClientPool([telegram])
    await pool.start()
    manager = manager_for(tmp_path, pool)
    source = manager.cache_dir / "receipt.part"
    source.write_bytes(b"bytes")
    add_file = manager.store.add_file

    def add_then_fail(*args, **kwargs):
        add_file(*args, **kwargs)
        raise RuntimeError("the answer was lost")

    monkeypatch.setattr(manager.store, "add_file", add_then_fail)
    job = await manager.enqueue_upload(source, "/", "one.bin", 5)
    assert job.task is not None
    await job.task
    assert job.status is TransferStatus.ERROR
    [identity] = manager.store.list_directory("/")
    # A backup can list the file from here on. Then it is deleted for good, and the
    # catalog's record of this upload expires.
    manager.store.set_trashed("/" + identity, True)
    deletion = await manager.start_deletion("/" + identity)
    assert deletion.task is not None
    await deletion.task
    backend = manager.store._catalog_session.backend
    backend.db.operations.delete_many({})
    assert not manager.store.has_file_operation(job.id)

    await manager.cancel_job(job.id)
    await job.task
    assert job.status is TransferStatus.CANCELLED
    assert len(telegram.messages) == 1 and telegram.deleted == []
    assert not source.exists()
    await pool.stop()
