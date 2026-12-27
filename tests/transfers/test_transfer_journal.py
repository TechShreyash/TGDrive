"""How the job journal saves: per job, in groups, and through database outages."""

from __future__ import annotations

import asyncio
import threading
import time
from unittest.mock import Mock

import pytest
from pymongo.errors import AutoReconnect

import tgdrive.transfers.tasks as tasks_module
from tests.support.mongo_fixtures import FakeMongoBackend
from tgdrive.storage.mongo import DatabaseUnavailable
from tgdrive.transfers.tasks import (
    TransferCapacityError,
    TransferNotFound,
    TransferRegistry,
    TransferStatus,
)


def registry_for(backend, **options):
    return TransferRegistry(mongo=backend.db.jobs, mongo_backend=backend, **options)


async def eventually(condition):
    async with asyncio.timeout(5):
        for _ in range(5000):
            if condition():
                return
            await asyncio.sleep(0.001)
    raise AssertionError("The expected state was not reached")


def saved(backend, record):
    return backend.db.jobs.find_one({"_id": record.id})["data"]


def hold_saves(monkeypatch, backend, identity=None):
    """Stop job saves in their worker until released; count the ones that start."""
    entered, release = threading.Event(), threading.Event()
    write, started = backend.write, []

    def held(collection, method, query, *args, **kwargs):
        if isinstance(query, dict) and identity in (None, query.get("_id")):
            started.append(query["_id"])
            entered.set()
            assert release.wait(5), "The held save was not released"
        return write(collection, method, query, *args, **kwargs)

    monkeypatch.setattr(backend, "write", held)
    return entered, release, started


async def test_one_slow_save_does_not_delay_other_jobs_or_any_progress(monkeypatch):
    backend = FakeMongoBackend()
    registry = registry_for(backend)
    slow = await registry.create("queued", total=100, context={"kind": "upload"})
    other = await registry.create("queued", total=100, context={"kind": "upload"})
    for record in (slow, other):
        await registry.update(
            record.id, status=TransferStatus.RUNNING, phase="uploading", current=0
        )
    entered, release, _ = hold_saves(monkeypatch, backend, slow.id)
    slow.context["send_started"] = True
    save = asyncio.create_task(registry.persist(slow))
    try:
        assert await asyncio.to_thread(entered.wait, 5)
        async with asyncio.timeout(1):
            await registry.update(slow.id, current=40, save=False)
            await registry.update(other.id, current=50)
            other.context["send_started"] = True
            await registry.persist(other)
            await registry.update(other.id, status=TransferStatus.COMPLETED)
        # Readers see the last confirmed state of the job, with live byte counts.
        assert slow.as_dict()["current"] == 40
        assert slow.as_dict()["phase"] == "uploading"
        assert "send_started" not in slow.committed.context
        assert saved(backend, other)["status"] == "completed"
        assert not save.done()
    finally:
        release.set()
        await save
    assert saved(backend, slow)["lifecycle"]["send_started"] is True
    assert slow.current == 40


async def test_saves_of_one_job_that_wait_together_share_one_write(monkeypatch):
    backend = FakeMongoBackend()
    registry = registry_for(backend)
    record = await registry.create("uploading", context={"kind": "upload", "parts": []})
    entered, release, started = hold_saves(monkeypatch, backend)
    record.context["parts"].append(0)
    first = asyncio.create_task(registry.persist(record))
    assert await asyncio.to_thread(entered.wait, 5)
    waiting = []
    for part in range(1, 6):
        record.context["parts"].append(part)
        waiting.append(asyncio.create_task(registry.persist(record)))
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    release.set()
    await asyncio.gather(first, *waiting)
    assert len(started) == 2
    assert saved(backend, record)["lifecycle"]["parts"] == list(range(6))


async def test_change_made_during_a_save_is_still_saved_afterwards(monkeypatch):
    backend = FakeMongoBackend()
    registry = registry_for(backend)
    record = await registry.create("uploading", context={"kind": "upload"})
    entered, release, _ = hold_saves(monkeypatch, backend)
    record.context["sender"] = "bot-one"
    first = asyncio.create_task(registry.persist(record))
    assert await asyncio.to_thread(entered.wait, 5)
    record.context["random_id"] = 7
    release.set()
    await first
    assert "random_id" not in saved(backend, record)["lifecycle"]
    await registry.update(record.id, current=1)
    assert saved(backend, record)["lifecycle"]["random_id"] == 7


async def test_unsaved_stage_is_shown_and_travels_with_the_next_save():
    backend = FakeMongoBackend()
    registry = registry_for(backend)
    record = await registry.create("queued", total=10, context={"kind": "upload"})
    backend.write = Mock(wraps=backend.write)
    await registry.update(
        record.id, status=TransferStatus.RUNNING, phase="verifying", save=False
    )
    assert record.as_dict()["phase"] == "verifying"
    assert record.as_dict()["started_at"] is not None
    assert backend.write.call_count == 0
    assert saved(backend, record)["phase"] == "queued"
    record.context["send_started"] = True
    await registry.persist(record)
    assert saved(backend, record)["phase"] == "verifying"
    assert saved(backend, record)["started_at"] == record.started_at


async def test_failed_save_restores_saved_data_but_keeps_shown_progress(monkeypatch):
    backend = FakeMongoBackend()
    registry = registry_for(backend)
    record = await registry.create("queued", total=10, context={"kind": "upload"})
    await registry.update(
        record.id,
        status=TransferStatus.RUNNING,
        phase="uploading",
        current=4,
        save=False,
    )
    monkeypatch.setattr(
        backend, "write", Mock(side_effect=AutoReconnect("synthetic outage"))
    )
    record.context["send_started"] = True
    with pytest.raises(DatabaseUnavailable):
        await registry.persist(record)
    assert "send_started" not in record.context
    assert (record.status, record.phase, record.current) == ("running", "uploading", 4)


async def test_shown_stage_never_hides_a_cancellation():
    backend = FakeMongoBackend()
    registry = registry_for(backend)
    record = await registry.create("queued", total=10, context={"kind": "upload"})
    started = asyncio.Event()

    async def work(_record):
        started.set()
        await asyncio.Event().wait()

    task = registry.spawn(record.id, work)
    await started.wait()
    await registry.cancel(record.id)
    await registry.update(
        record.id,
        status=TransferStatus.RUNNING,
        phase="uploading",
        current=5,
        save=False,
    )
    assert record.as_dict()["status"] == "cancelling"
    assert record.as_dict()["current"] == 5
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert record.status is TransferStatus.CANCELLED


async def test_expired_jobs_are_archived_together_without_delaying_new_work(
    monkeypatch,
):
    backend = FakeMongoBackend()
    registry = registry_for(backend, ttl_seconds=60)
    old = []
    for index in range(150):
        record = await registry.create("queued", context={"name": f"{index}.bin"})
        await registry.update(record.id, status=TransferStatus.COMPLETED)
        old.append(record)
    for record in old:
        record.updated_at = time.time() - 120
    write, release, groups = backend.write, threading.Event(), []

    def held(collection, method, *args, **kwargs):
        if method == "bulk_write":
            assert release.wait(5)
            groups.append(len(args[0]))
        return write(collection, method, *args, **kwargs)

    monkeypatch.setattr(backend, "write", held)
    async with asyncio.timeout(1):
        fresh = await registry.create("queued", context={"name": "new.bin"})
        await registry.update(fresh.id, status=TransferStatus.RUNNING)
    assert len(registry.list()) == 151
    release.set()
    await eventually(lambda: len(registry.list()) == 1)
    assert groups == [100, 50]
    assert backend.db.jobs.count_documents({"archived": True}) == 150
    with pytest.raises(TransferNotFound):
        registry.get(old[0].id)
    await registry.shutdown()
    assert [row.id for row in registry_for(backend).list()] == [fresh.id]


async def test_finished_jobs_leave_without_waiting_for_another_transfer(monkeypatch):
    monkeypatch.setattr(tasks_module, "_PRUNE_INTERVAL_SECONDS", 0.0)
    backend = FakeMongoBackend()
    registry = registry_for(backend, ttl_seconds=0.01)
    record = await registry.create("queued", context={"name": "one.bin"})
    await registry.update(record.id, status=TransferStatus.COMPLETED)
    await eventually(lambda: not registry.list())
    assert backend.db.jobs.find_one({"_id": record.id})["archived"] is True


async def test_job_retried_while_its_group_waits_is_not_archived(monkeypatch):
    backend = FakeMongoBackend()
    registry = registry_for(backend, ttl_seconds=1)
    record = await registry.create("failed", context={"kind": "receiving"})
    await registry.update(record.id, status=TransferStatus.ERROR, error="offline")
    entered, release, _ = hold_saves(monkeypatch, backend, record.id)
    retry = asyncio.create_task(registry.retry(record.id))
    assert await asyncio.to_thread(entered.wait, 5)
    prune = asyncio.create_task(registry.prune(now=time.time() + 10))
    await asyncio.sleep(0)
    release.set()
    await asyncio.gather(retry, prune)
    assert registry.get(record.id).status is TransferStatus.QUEUED
    assert saved(backend, record)["status"] == "queued"


async def test_failed_jobs_leave_room_while_unfinished_jobs_use_it_up():
    backend = FakeMongoBackend()
    registry = registry_for(backend, max_entries=3)
    for _ in range(5):
        record = await registry.create("queued", context={"kind": "upload"})
        await registry.update(record.id, status=TransferStatus.ERROR, error="offline")
    for _ in range(3):
        registry.require_room()
        await registry.create("queued", context={"kind": "upload"})
    with pytest.raises(TransferCapacityError, match="too many active transfers"):
        await registry.create("queued", context={"kind": "upload"})
    with pytest.raises(TransferCapacityError):
        registry.require_room()
    assert len(registry.list()) == 8


async def test_long_file_list_is_not_sent_again_with_every_finished_file():
    backend = FakeMongoBackend()
    registry = registry_for(backend)
    manifest = {
        "files": [{"path": f"{index}.bin", "size": 1} for index in range(500)],
    }
    parent = await registry.create(
        "torrent_uploading",
        total=500,
        context={
            "kind": "torrent",
            "source_kind": "torrent",
            "torrent_manifest": manifest,
            "torrent_completed": [],
            "staging_size": 500,
        },
    )
    backend.write = write = Mock(wraps=backend.write)
    parent.context["torrent_completed"].append(0)
    parent.context.pop("staging_size")
    await registry.update(parent.id, current=1)
    (_, method, _, change), _ = write.call_args
    assert method == "update_one"
    assert change["$set"]["data.lifecycle.torrent_completed"] == [0]
    assert not any("manifest" in key for key in change["$set"])
    reopened = registry_for(backend).get(parent.id)
    assert reopened.context == parent.context
    assert reopened.current == 1


async def test_job_saved_by_an_older_version_is_replaced_before_partial_saves():
    backend = FakeMongoBackend()
    manifest = {"files": [{"path": "a.bin", "size": 1}]}
    backend.db.jobs.insert_one(
        {
            "_id": "legacy",
            "data": {
                "id": "legacy",
                "phase": "torrent_uploading",
                "status": "running",
                "current": 0,
                "total": 1,
                "error": None,
                "created_at": 1.0,
                "updated_at": 1.0,
                "context": {
                    "kind": "torrent",
                    "source_kind": "torrent",
                    "torrent_manifest": manifest,
                },
            },
        }
    )
    registry = registry_for(backend)
    record = registry.get("legacy")
    for index in range(2):
        record.context["torrent_completed"] = list(range(index + 1))
        await registry.persist(record)
    stored = saved(backend, record)
    assert "context" not in stored
    assert stored["lifecycle"]["lifecycle_type"] == "workspace_job"
    assert registry_for(backend).get("legacy").context["torrent_completed"] == [0, 1]


async def test_database_outage_is_retried_and_never_strands_a_running_job(
    monkeypatch,
):
    monkeypatch.setattr(tasks_module, "UPLOAD_RETRY_DELAYS", (0.0, 0.0, 0.0))
    monkeypatch.setattr(tasks_module, "_SETTLE_RETRY_SECONDS", 0.005)
    backend = FakeMongoBackend()
    registry = registry_for(backend)
    record = await registry.create("queued", total=1, context={"kind": "upload"})
    write, offline, attempts = backend.write, True, 0

    def unreliable(*args, **kwargs):
        if offline:
            raise AutoReconnect("synthetic outage")
        return write(*args, **kwargs)

    monkeypatch.setattr(backend, "write", unreliable)

    async def work(item):
        nonlocal attempts
        attempts += 1
        item.context["confirmed"] = attempts
        await registry.persist(item)

    task = registry.spawn(record.id, work)
    await asyncio.gather(task, return_exceptions=True)
    assert attempts == 4
    assert not record.terminal
    assert record.as_dict()["error"].startswith("The result of this transfer")
    await asyncio.sleep(0.02)
    assert not record.terminal

    offline = False
    await eventually(lambda: record.terminal)
    assert record.status is TransferStatus.ERROR
    assert record.error is not None and "database connection" in record.error
    assert saved(backend, record)["status"] == "error"
    assert (await registry.retry(record.id)).status is TransferStatus.QUEUED


async def test_short_database_outage_does_not_end_an_upload(monkeypatch):
    monkeypatch.setattr(tasks_module, "UPLOAD_RETRY_DELAYS", (0.0, 0.0, 0.0))
    backend = FakeMongoBackend()
    registry = registry_for(backend)
    record = await registry.create("queued", total=1, context={"kind": "upload"})
    failures = [AutoReconnect("primary changed"), DatabaseUnavailable("no commit")]

    async def work(item):
        # Facts learned from Telegram stay in memory through the outage.
        assert item.context.setdefault("remote_message_id", 7) == 7
        if failures:
            raise failures.pop()
        await registry.update(item.id, status=TransferStatus.COMPLETED)

    await registry.spawn(record.id, work)
    assert record.status is TransferStatus.COMPLETED
    assert record.context["remote_message_id"] == 7


async def test_forced_cancellation_resumes_its_telegram_cleanup(monkeypatch):
    monkeypatch.setattr(tasks_module, "_SETTLE_RETRY_SECONDS", 0.005)
    registry = registry_for(FakeMongoBackend(), cancel_grace_seconds=0.005)
    record = await registry.create(
        "uploading", context={"kind": "upload", "send_started": True}
    )
    resumed = asyncio.Event()

    async def cleanup(item):
        assert item is record and item.phase == "cleanup_pending"
        resumed.set()

    registry.resume_cleanup = cleanup

    async def provider_wait(_record):
        await asyncio.sleep(60)

    task = registry.spawn(record.id, provider_wait)
    await asyncio.sleep(0)
    await registry.cancel(record.id)
    await asyncio.gather(task, return_exceptions=True)
    assert record.phase == "cleanup_pending"
    await asyncio.wait_for(resumed.wait(), 5)
    await registry.shutdown()


async def test_group_of_child_jobs_fits_the_room_that_is_left():
    backend = FakeMongoBackend()
    registry = registry_for(backend, max_entries=4)
    done = await registry.create("queued", transfer_id="done")
    await registry.update(done.id, status=TransferStatus.COMPLETED)
    kept = await registry.create("queued", transfer_id="job-0")
    jobs = [
        (f"job-{index}", 1, {"kind": "upload", "name": f"{index}.bin"})
        for index in range(6)
    ]
    await registry.create_group("queued", jobs)
    assert registry.get("job-0") is kept
    assert {row.id for row in registry.list()} == {f"job-{i}" for i in range(4)}
    assert saved(backend, registry.get("job-3"))["lifecycle"]["name"] == "3.bin"
    with pytest.raises(TransferCapacityError):
        await registry.create_group("queued", jobs[4:])
    await registry.shutdown()
    assert len(registry_for(backend).list()) == 4
