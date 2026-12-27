from __future__ import annotations

import asyncio
import errno
import logging
import time
from unittest.mock import AsyncMock, Mock

import pytest
from pymongo.errors import ConnectionFailure

import tgdrive.transfers.tasks as tasks_module
from tests.support.mongo_fixtures import FakeMongoBackend
from tgdrive.storage.mongo import DatabaseUnavailable
from tgdrive.transfers.task_history_index import TaskHistoryIndex
from tgdrive.transfers.tasks import (
    TransferNotFound,
    TransferRegistry,
    TransferStatus,
)


async def test_lifecycle_logs_skip_progress_and_unchanged_waits(caplog) -> None:
    caplog.set_level(logging.INFO, logger="tgdrive.transfers.tasks")
    registry = TransferRegistry()
    record = await registry.create("queued", total=100)
    record.context.update(kind="upload", name="private-name", url="private-url")
    (await registry.update(record.id, status=TransferStatus.RUNNING, phase="uploading"))
    for current in range(100):
        (await registry.update(record.id, current=current))
        (await registry.persist(record))
    (await registry.update(record.id, phase="waiting_for_telegram"))
    for _ in range(10):
        (await registry.update(record.id, phase="waiting_for_telegram"))
    record.context["retry_at"] = time.time() + 60
    for _ in range(10):
        (await registry.persist(record))
    (await registry.update(record.id, phase="retry_wait"))
    (
        await registry.update(
            record.id, status=TransferStatus.COMPLETED, phase="completed", current=100
        )
    )
    (await registry.persist(record))

    messages = [row.getMessage() for row in caplog.records]
    assert len(messages) == 4
    assert sum("Transfer started" in message for message in messages) == 1
    assert sum("Transfer finished" in message for message in messages) == 1
    assert sum("Transfer waiting" in message for message in messages) == 1
    assert sum("Transfer retry scheduled" in message for message in messages) == 1
    assert "telegram_cooldown" in caplog.text
    assert "private-name" not in caplog.text and "private-url" not in caplog.text


@pytest.mark.asyncio
async def test_failure_log_has_cause_type_and_action_without_private_detail(caplog):
    caplog.set_level(logging.INFO, logger="tgdrive.transfers.tasks")
    registry = TransferRegistry()
    record = await registry.create("uploading")

    async def fail(_record):
        raise TimeoutError("private-source-url password=secret")

    await registry.spawn(record.id, fail)

    assert "error_type=TimeoutError retryable=True" in caplog.text
    assert "code=TRANSPORT_INTERRUPTED" in caplog.text
    assert "restore the connection and retry" in caplog.text
    assert "private-source-url" not in caplog.text
    assert "secret" not in caplog.text
    assert "Traceback" not in caplog.text


def test_failure_diagnostics_classify_repairs_without_private_messages():
    from tgdrive.storage.mongo import DatabaseUnavailable
    from tgdrive.telegram.connection_errors import TelegramConnectionError
    from tgdrive.transfers.remote import RemoteHTTPError
    from tgdrive.transfers.tasks import _failure_diagnostic

    for error, expected in (
        (DatabaseUnavailable("private database URI"), "DATABASE_UNAVAILABLE"),
        (OSError(errno.ENOSPC, "private path"), "STAGING_FULL"),
        (RemoteHTTPError(403, "https://private-source"), "REMOTE_HTTP_403"),
        (
            TelegramConnectionError("private account", "TELEGRAM_CHANNEL_ACCESS"),
            "TELEGRAM_CHANNEL_ACCESS",
        ),
    ):
        code, action = _failure_diagnostic(error)
        assert code == expected
        assert "private" not in action


async def test_reloaded_transfer_does_not_repeat_existing_lifecycle(caplog, tmp_path):
    caplog.set_level(logging.INFO, logger="tgdrive.transfers.tasks")
    backend = FakeMongoBackend()
    registry = TransferRegistry(mongo=backend.db.jobs, mongo_backend=backend)
    record = await registry.create("uploading", total=10)
    (await registry.update(record.id, status=TransferStatus.RUNNING))
    registry.close()
    caplog.clear()

    resumed = TransferRegistry(mongo=backend.db.jobs, mongo_backend=backend)
    (await resumed.persist(resumed.get(record.id)))
    assert not caplog.records
    resumed.close()


async def test_registry_updates_and_prunes_terminal_records() -> None:
    registry = TransferRegistry(ttl_seconds=60)
    record = await registry.create("saving", total=10)
    (
        await registry.update(
            record.id,
            status=TransferStatus.COMPLETED,
            current=10,
            total=10,
        )
    )
    record.updated_at = 1.0

    (await registry.prune(now=62.0))
    with pytest.raises(TransferNotFound):
        registry.get(record.id)


async def test_registry_cancellation_sets_event() -> None:
    registry = TransferRegistry()
    record = await registry.create("downloading")

    (await registry.cancel(record.id))
    assert record.cancel_event.is_set()
    assert record.status is TransferStatus.CANCELLED
    assert record.phase == "cancelling"
    assert record.error == "Transfer cancelled"


async def test_explicit_error_clear_is_persisted_without_losing_omission_semantics():
    backend = FakeMongoBackend()
    registry = TransferRegistry(mongo=backend.db.jobs, mongo_backend=backend)
    record = await registry.create("uploading", total=10)
    try:
        await registry.update(
            record.id, status=TransferStatus.RUNNING, error="Waiting for Telegram"
        )
        await registry.update(record.id, current=1)
        assert record.error == "Waiting for Telegram"

        await registry.update(record.id, error=None)

        assert record.error is None
        assert backend.db.jobs.find_one({"_id": record.id})["data"]["error"] is None
    finally:
        registry.close()


@pytest.mark.parametrize("error", [None, "x" * 600])
async def test_unchanged_normalized_error_skips_write_but_keeps_other_commits(
    monkeypatch, error
):
    backend = FakeMongoBackend()
    registry = TransferRegistry(mongo=backend.db.jobs, mongo_backend=backend)
    record = await registry.create("uploading", total=10)
    await registry.update(record.id, status=TransferStatus.RUNNING, error=error)
    write = Mock(wraps=backend.write)
    monkeypatch.setattr(backend, "write", write)
    try:
        await registry.update(record.id, current=1, error=error)
        write.assert_not_called()

        record.context["sender"] = "storage-bot"
        await registry.update(record.id, error=error)
        write.assert_called_once()
        saved = backend.db.jobs.find_one({"_id": record.id})["data"]
        assert saved["lifecycle"]["sender"] == "storage-bot"
        assert saved["error"] == (error[:500] if error else None)

        await registry.update(record.id, phase="retry_wait", error=error)
        assert write.call_count == 2
        await registry.update(record.id, status=TransferStatus.QUEUED, error=error)
        assert write.call_count == 3
    finally:
        registry.close()


async def test_late_progress_cannot_mutate_cancelled_snapshot() -> None:
    registry = TransferRegistry()
    record = await registry.create("uploading", total=100)
    (
        await registry.update(
            record.id,
            status=TransferStatus.RUNNING,
            current=40,
        )
    )

    (await registry.cancel(record.id))
    cancelled_snapshot = record.as_dict()
    (
        await registry.update(
            record.id,
            status=TransferStatus.COMPLETED,
            phase="completed",
            current=100,
        )
    )

    assert record.as_dict() == cancelled_snapshot
    assert record.status is TransferStatus.CANCELLED
    assert record.current == 40 and record.total == 100
    assert record.error == "Transfer cancelled"


@pytest.mark.asyncio
async def test_spawn_observes_errors() -> None:
    registry = TransferRegistry()
    record = await registry.create("uploading")

    async def fail(_record: object) -> None:
        raise RuntimeError("network failed")

    task = registry.spawn(record.id, fail)
    await task

    assert record.status is TransferStatus.ERROR
    assert record.error == "network failed"


@pytest.mark.asyncio
async def test_shutdown_cancels_and_drains_tasks() -> None:
    registry = TransferRegistry(ttl_seconds=60)
    record = await registry.create("uploading")
    started = asyncio.Event()

    async def wait_forever(_record: object) -> None:
        started.set()
        await asyncio.Event().wait()

    registry.spawn(record.id, wait_forever)
    await started.wait()
    expired = await registry.create("completed")
    (await registry.update(expired.id, status=TransferStatus.COMPLETED))
    expired.updated_at = time.monotonic() - 61
    await registry.shutdown()

    assert record.cancel_event.is_set()
    assert record.status is TransferStatus.CANCELLED


@pytest.mark.asyncio
async def test_uncooperative_cancel_is_forced_after_grace_period() -> None:
    registry = TransferRegistry(cancel_grace_seconds=0.01)
    record = await registry.create("uploading")
    started = asyncio.Event()

    async def ignore_event(_record: object) -> None:
        started.set()
        await asyncio.Event().wait()

    task = registry.spawn(record.id, ignore_event)
    await started.wait()
    (await registry.cancel(record.id))

    with pytest.raises(asyncio.CancelledError):
        await task

    assert record.status is TransferStatus.CANCELLED
    assert record.cancel_handle is None


@pytest.mark.asyncio
async def test_cancelling_one_transfer_does_not_affect_another() -> None:
    registry = TransferRegistry(cancel_grace_seconds=0.01)
    first = await registry.create("uploading")
    second = await registry.create("uploading")
    first_started = asyncio.Event()
    second_started = asyncio.Event()
    second_release = asyncio.Event()

    async def hold_first(record: object) -> None:
        (await registry.update(first.id, status=TransferStatus.RUNNING))
        first_started.set()
        await asyncio.Event().wait()

    async def finish_second(record: object) -> None:
        (await registry.update(second.id, status=TransferStatus.RUNNING))
        second_started.set()
        await second_release.wait()
        (
            await registry.update(
                second.id,
                status=TransferStatus.COMPLETED,
                phase="completed",
            )
        )

    first_task = registry.spawn(first.id, hold_first)
    second_task = registry.spawn(second.id, finish_second)
    await asyncio.gather(first_started.wait(), second_started.wait())

    (await registry.cancel(first.id))

    assert first.status is TransferStatus.CANCELLING
    assert not second.cancel_event.is_set()
    assert second.status is TransferStatus.RUNNING

    second_release.set()
    await second_task
    with pytest.raises(asyncio.CancelledError):
        await first_task

    assert second.status is TransferStatus.COMPLETED


@pytest.mark.asyncio
async def test_cancelled_running_task_cannot_be_pruned_or_evicted() -> None:
    registry = TransferRegistry(max_entries=1)
    record = await registry.create("uploading")
    started = asyncio.Event()

    async def hold(_record: object) -> None:
        started.set()
        await asyncio.Event().wait()

    registry.spawn(record.id, hold)
    await started.wait()
    (await registry.cancel(record.id))
    record.updated_at = 1
    (await registry.prune(now=10000))

    assert registry.get(record.id) is record
    with pytest.raises(RuntimeError, match="too many active"):
        (await registry.create("uploading"))

    await registry.shutdown()
    with pytest.raises(RuntimeError, match="shutting down"):
        (await registry.create("uploading"))


@pytest.mark.asyncio
async def test_shutdown_retries_cancellation_of_stalled_finalizer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(tasks_module, "_SHUTDOWN_DRAIN_SECONDS", 0.01)
    registry = TransferRegistry()
    record = await registry.create("uploading")
    started = asyncio.Event()

    async def stall_cleanup(_record: object) -> None:
        try:
            started.set()
            await asyncio.Event().wait()
        finally:
            await asyncio.Event().wait()

    task = registry.spawn(record.id, stall_cleanup)
    await started.wait()
    await asyncio.wait_for(registry.shutdown(), timeout=1)

    assert task.done()
    assert task.cancelled()


def test_multipart_progress_distinguishes_sent_bytes_from_channel_publication():
    from tgdrive.transfers.tasks import TransferRecord

    record = TransferRecord(
        id="multipart-counter",
        phase="uploading",
        current=3200,
        total=4500,
        context={
            "multipart_plan": {
                "parts": [
                    {"size": 2000, "confirmed": False, "sender": "private-client"},
                    {"size": 2000, "confirmed": False},
                    {"size": 500, "confirmed": False},
                ]
            }
        },
    )
    snapshot = record.as_dict()
    assert snapshot["current"] == 3200
    assert snapshot["telegram_parts"] == {"total": 3, "stored": 0}
    assert "private-client" not in str(snapshot)
    record.context["multipart_plan"]["parts"][0]["confirmed"] = True
    assert record.as_dict()["telegram_parts"] == {"total": 3, "stored": 1}


@pytest.mark.parametrize(
    ("error", "retryable"),
    [
        (TimeoutError("provider timeout"), True),
        (ConnectionError("connection lost"), True),
        (OSError(errno.ENETUNREACH, "network unreachable"), True),
        (OSError(errno.ENOSPC, "disk full"), False),
        (PermissionError("no permission"), False),
        (ValueError("invalid configuration"), False),
    ],
)
async def test_only_temporary_connection_errors_remain_retryable(
    tmp_path, error, retryable, monkeypatch
):
    monkeypatch.setattr(tasks_module, "UPLOAD_RETRY_DELAYS", (0.0, 0.0, 0.0))
    backend = FakeMongoBackend()
    registry = TransferRegistry(mongo=backend.db.jobs, mongo_backend=backend)
    record = await registry.create("uploading")
    record.context["kind"] = "upload"

    async def fail(_record):
        raise error

    try:
        await registry.spawn(record.id, fail)
        assert record.status is TransferStatus.ERROR
        assert bool(record.context.get("restart_retryable")) is retryable
        if retryable:
            assert record.error is not None
            assert "retry this transfer" in record.error
        (await registry.retry(record.id))
        assert "restart_retryable" not in record.context
    finally:
        registry.close()


def test_upload_retry_delays_default_sequence():
    assert tasks_module.UPLOAD_RETRY_DELAYS == (5.0, 15.0, 45.0)


async def test_ordinary_upload_retries_transient_failure_then_succeeds(monkeypatch):
    monkeypatch.setattr(tasks_module, "UPLOAD_RETRY_DELAYS", (0.0, 0.0, 0.0))
    registry = TransferRegistry()
    record = await registry.create(
        "queued",
        total=5,
        context={"kind": "upload", "name": "file.bin", "size": 5},
    )
    attempts = 0

    async def work(item):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise TimeoutError("transient transport drop")
        assert "retry_at" not in item.context
        assert "retry_attempt" not in item.context
        await registry.update(
            item.id,
            status=TransferStatus.COMPLETED,
            phase="completed",
            current=5,
            total=5,
        )

    try:
        await registry.spawn(record.id, work)
        assert attempts == 2
        assert record.status is TransferStatus.COMPLETED
        assert "retry_at" not in record.context
        assert "retry_attempt" not in record.context
    finally:
        registry.close()


async def test_ordinary_upload_exposes_retry_wait_and_cancels_immediately(monkeypatch):
    monkeypatch.setattr(tasks_module, "UPLOAD_RETRY_DELAYS", (30.0, 0.0, 0.0))
    backend = FakeMongoBackend()
    registry = TransferRegistry(mongo=backend.db.jobs, mongo_backend=backend)
    record = await registry.create(
        "queued",
        total=5,
        context={"kind": "upload", "name": "file.bin", "size": 5},
    )
    retry_wait = asyncio.Event()
    original_update = registry.update

    async def update(transfer_id, **kwargs):
        saved = await original_update(transfer_id, **kwargs)
        if kwargs.get("phase") == "retry_wait":
            retry_wait.set()
        return saved

    monkeypatch.setattr(registry, "update", update)
    attempts = 0

    async def work(_item):
        nonlocal attempts
        attempts += 1
        raise ConnectionError("transient transport drop")

    try:
        task = registry.spawn(record.id, work)
        await asyncio.wait_for(retry_wait.wait(), 1)
        assert record.status is TransferStatus.QUEUED
        snapshot = record.as_dict()
        assert snapshot["wait_reason"] == "retry_backoff"
        assert snapshot["retry_at"] > time.time()
        assert record.context["retry_attempt"] == 1
        saved = backend.db.jobs.find_one({"_id": record.id})["data"]
        assert saved["status"] == "queued"
        assert saved["phase"] == "retry_wait"
        assert saved["lifecycle"]["retry_at"] > time.time()
        assert saved["lifecycle"]["retry_attempt"] == 1

        await registry.cancel(record.id)
        await asyncio.wait_for(task, timeout=1)
        assert attempts == 1
        assert record.status is TransferStatus.CANCELLED
        assert record.phase == "cancelled"
        assert "retry_at" not in record.context
        assert "retry_attempt" not in record.context
        saved = backend.db.jobs.find_one({"_id": record.id})["data"]
        assert "retry_at" not in saved["lifecycle"]
        assert "retry_attempt" not in saved["lifecycle"]
    finally:
        registry.close()


async def test_ordinary_upload_exhausts_three_retries_before_error(monkeypatch):
    monkeypatch.setattr(tasks_module, "UPLOAD_RETRY_DELAYS", (0.0, 0.0, 0.0))
    registry = TransferRegistry()
    record = await registry.create(
        "queued",
        total=5,
        context={"kind": "upload", "name": "file.bin", "size": 5},
    )
    attempts = 0

    async def work(_item):
        nonlocal attempts
        attempts += 1
        raise ConnectionError("persistent transport drop")

    try:
        await registry.spawn(record.id, work)
        assert attempts == 4
        assert record.status is TransferStatus.ERROR
        assert record.error is not None
        assert "interrupted" in record.error and "retry this transfer" in record.error
        assert record.context.get("restart_retryable") is True
        assert "retry_at" not in record.context
        assert "retry_attempt" not in record.context
    finally:
        registry.close()


async def test_ordinary_upload_non_retryable_error_is_not_auto_retried(monkeypatch):
    monkeypatch.setattr(tasks_module, "UPLOAD_RETRY_DELAYS", (0.0, 0.0, 0.0))
    registry = TransferRegistry()
    record = await registry.create(
        "queued",
        total=5,
        context={"kind": "upload", "name": "file.bin", "size": 5},
    )
    attempts = 0

    async def work(_item):
        nonlocal attempts
        attempts += 1
        raise ValueError("invalid upload state")

    try:
        await registry.spawn(record.id, work)
        assert attempts == 1
        assert record.status is TransferStatus.ERROR
        assert "retry_attempt" not in record.context
        assert "restart_retryable" not in record.context
    finally:
        registry.close()


@pytest.mark.parametrize(
    "context",
    [
        {"kind": "remote", "source_kind": "remote", "url": "https://example.com/a"},
        {"kind": "torrent", "source_kind": "torrent", "source": "magnet:?xt=x"},
        {"kind": "archive", "source_kind": "archive", "workspace_kind": "archive"},
        {"kind": "delete", "deletion_id": "del-1"},
    ],
)
async def test_other_durable_jobs_are_not_auto_retried_by_upload_loop(
    monkeypatch, context
):
    monkeypatch.setattr(tasks_module, "UPLOAD_RETRY_DELAYS", (0.0, 0.0, 0.0))
    registry = TransferRegistry()
    record = await registry.create("queued", total=5, context=context)
    attempts = 0

    async def work(_item):
        nonlocal attempts
        attempts += 1
        raise ConnectionError("transient transport drop")

    try:
        await registry.spawn(record.id, work)
        assert attempts == 1
        assert record.status is TransferStatus.ERROR
        assert "retry_at" not in record.context
        assert "retry_attempt" not in record.context
    finally:
        registry.close()


def test_group_insert_is_one_commit_and_never_replaces_a_stored_job(monkeypatch):
    backend = FakeMongoBackend()
    index = TaskHistoryIndex(backend, backend.db.jobs)
    commits = []
    transaction = backend.transaction

    def counted(callback):
        commits.append(True)
        return transaction(callback)

    monkeypatch.setattr(backend, "transaction", counted)
    group = [{"_id": f"job-{number}", "data": {"new": True}} for number in range(3)]
    assert index.save_new_group(group)
    assert len(commits) == 1
    assert len(list(backend.db.jobs.find())) == 3
    again = [{"_id": "job-2", "data": {}}, {"_id": "job-3", "data": {}}]
    assert not index.save_new_group(again)
    assert backend.db.jobs.find_one({"_id": "job-3"}) is None


async def test_group_creation_keeps_jobs_that_already_exist():
    backend = FakeMongoBackend()
    registry = TransferRegistry(mongo=backend.db.jobs, mongo_backend=backend)
    existing = await registry.create(
        "queued", transfer_id="job-1", context={"kind": "upload", "name": "kept"}
    )
    jobs = [(f"job-{index}", 1, {"kind": "upload"}) for index in range(3)]
    await registry.create_group("queued", jobs)
    assert registry.get("job-1") is existing
    assert existing.context["name"] == "kept"
    saved = {row["_id"]: row["data"] for row in backend.db.jobs.find()}
    assert set(saved) == {"job-0", "job-1", "job-2"}
    assert saved["job-2"]["lifecycle"]["kind"] == "upload"
    # A later save replaces the stored row instead of inserting it again.
    await registry.update("job-2", status=TransferStatus.COMPLETED)
    assert backend.db.jobs.find_one({"_id": "job-2"})["data"]["status"] == "completed"


async def test_failed_group_creation_leaves_no_unsaved_jobs(monkeypatch):
    registry = TransferRegistry(mongo=FakeMongoBackend().db.jobs)
    save = AsyncMock(side_effect=ConnectionFailure("offline"))
    monkeypatch.setattr(registry._history_store, "save_new_group", save)
    with pytest.raises(DatabaseUnavailable):
        await registry.create_group("queued", [("job-0", 1, {"kind": "upload"})])
    assert registry.staging_records() == []


async def test_group_creation_makes_what_fits_and_archives_finished_jobs():
    registry = TransferRegistry(max_entries=3)
    done = await registry.create("queued", transfer_id="done")
    await registry.update(done.id, status=TransferStatus.COMPLETED)
    await registry.create("queued", transfer_id="busy", context={"kind": "upload"})
    jobs = [(f"job-{index}", 1, {"kind": "upload"}) for index in range(4)]
    await registry.create_group("queued", jobs)
    assert {row.id for row in registry.list()} == {"busy", "job-0", "job-1"}
    with pytest.raises(RuntimeError, match="too many active transfers"):
        await registry.create_group("queued", jobs[2:])


@pytest.mark.parametrize(
    "context",
    [
        {"kind": "upload", "source_kind": "remote", "local_path": "/a", "size": 5},
        {"kind": "upload", "torrent_parent_id": "parent", "torrent_file_index": 0},
        {"kind": "upload", "archive_parent_id": "parent", "archive_file_index": 0},
        {"kind": "upload", "source_kind": "archive", "archive_ready": True},
    ],
)
async def test_staged_imports_retry_a_temporary_upload_error(monkeypatch, context):
    monkeypatch.setattr(tasks_module, "UPLOAD_RETRY_DELAYS", (0.0, 0.0, 0.0))
    registry = TransferRegistry()
    record = await registry.create("queued", total=5, context=context)
    attempts = 0

    async def work(item):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise ConnectionError("transient transport drop")
        await registry.update(item.id, status=TransferStatus.COMPLETED)

    await registry.spawn(record.id, work)
    assert attempts == 2
    assert record.status is TransferStatus.COMPLETED
