"""Database outages cannot discard confirmed or in-flight independent backups."""

from __future__ import annotations

import asyncio
import errno
import json
import time
from types import SimpleNamespace

import pytest
from pydantic import ValidationError
from pymongo.errors import (
    ConfigurationError,
    ConnectionFailure,
    ExecutionTimeout,
    OperationFailure,
)

import tgdrive.replication.replica as replica_module
from tests.replication._replica_helpers import BACKUP, dispose, setup
from tests.replication._replica_helpers import replica_backend as replica_backend
from tgdrive.recovery.backup import BackupError
from tgdrive.replication.replica import ChannelReplica
from tgdrive.replication.replica_transport import ReplicaTransportError
from tgdrive.settings.managed_settings import SettingsProblem
from tgdrive.settings.performance_preferences import PerformancePreferences
from tgdrive.storage.mongo import DatabaseUnavailable

pytestmark = pytest.mark.usefixtures("replica_backend")
PRIVATE_ERROR = (
    "mongodb://owner:private-password@synthetic.invalid/?token=private-token"
)


@pytest.mark.asyncio
async def test_saved_publication_wait_keeps_deadline_without_retryable_attribute(
    tmp_path,
):
    _, store, _, replica, _ = setup(tmp_path)
    error = BackupError("The drive could not be read in time.", retry_after=120)
    try:
        assert replica._record_failure(error) is error
        state = replica.status()
        assert state["phase"] == "waiting"
        assert state["error"]["retry_at"] >= time.time() + 119
        assert state["error"]["detail"].startswith("The drive could not be read")
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
@pytest.mark.parametrize("pending", [False, True], ids=["idle", "pending-copy"])
@pytest.mark.parametrize(
    "error",
    [ConnectionFailure(PRIVATE_ERROR), ExecutionTimeout(PRIVATE_ERROR, code=50)],
    ids=["connection", "timeout"],
)
async def test_database_outage_retries_same_backup_after_restart(
    tmp_path, monkeypatch, caplog, pending, error
):
    configured, store, remote, replica, config = setup(tmp_path)
    runtime = replica.runtime
    collection = runtime.mongo.db.settings
    find_one = collection.find_one
    failed = asyncio.Event()
    report = replica.report

    def record_failure(level, message):
        report(level, message)
        if level == "error":
            failed.set()

    def unavailable(*_args, **_kwargs):
        raise error

    try:
        await replica._sync(config)
        point = replica.journal.get("restore_point")
        assert isinstance(point, dict)
        kit = replica.key()
        originals = dict(remote.messages)
        if pending:
            store.add_file("/", "next.bin", 88, 4)
            remote.messages[configured.storage_channel, 88] = b"next"
            remote.lose_response = True
            with pytest.raises(ReplicaTransportError):
                await replica._sync(config)
        job = replica.journal.get("job")
        assert replica.journal.backend is not None
        intents = list(replica.journal.backend.db.replica_copies.find())
        receipts = dict(remote.receipts)
        monkeypatch.setattr(collection, "find_one", unavailable)
        monkeypatch.setattr(replica, "report", record_failure)
        replica.update(checked_at=0)
        replica.start()
        await asyncio.wait_for(failed.wait(), 2)
        state = replica.status()
        assert state["phase"] == "waiting"
        assert state["error"]["code"] == "REPLICA_MONGODB_UNAVAILABLE"
        assert "MongoDB" in state["error"]["detail"]
        assert "Telegram" not in state["error"]["action"]
        assert PRIVATE_ERROR not in json.dumps(state) + caplog.text
        assert type(error).__name__ in caplog.text
        assert state["protected_revision"] == point["revision"]
        assert replica.journal.get("restore_point") == point
        assert replica.key() == kit
        assert replica.journal.get("job") == job
        assert list(replica.journal.backend.db.replica_copies.find()) == intents
        assert remote.receipts == receipts
        deadline = state["error"]["retry_at"]
        assert deadline > time.time()
        await replica.close()

        replica = ChannelReplica(configured, runtime, transport_factory=remote.factory)
        assert replica.status()["error"]["retry_at"] == deadline
        assert replica.journal.get("job") == job
        assert replica.key() == kit
        calls = list(remote.calls)
        replica.start()
        await asyncio.sleep(0.02)
        assert remote.calls == calls
        assert replica.status()["error"]["retry_at"] == deadline
        monkeypatch.setattr(collection, "find_one", find_one)
        clock = time.time
        monkeypatch.setattr(
            replica_module,
            "time",
            SimpleNamespace(time=lambda: clock() + 31, monotonic=time.monotonic),
        )
        replica._wake.set()
        for _ in range(200):
            if replica.status()["phase"] == "protected":
                break
            await asyncio.sleep(0.01)
        # Protection is published before the same cycle retires its redundant job.
        async with asyncio.timeout(2), replica._operation:
            pass
        assert replica.status()["phase"] == "protected"
        assert replica.status()["error"] is None
        assert replica.status()["protected_revision"] == store.revision
        assert replica.journal.get("job") is None
        assert replica.key() == kit
        assert all(
            remote.messages[identity] == body for identity, body in originals.items()
        )
        assert all(
            remote.receipts[identity] == receipt
            for identity, receipt in receipts.items()
        )
        assert remote.pins[BACKUP]
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error,code",
    [
        (OperationFailure(PRIVATE_ERROR, code=13), "REPLICA_MONGODB_FAILED"),
        (ConfigurationError(PRIVATE_ERROR), "REPLICA_MONGODB_FAILED"),
        (DatabaseUnavailable(PRIVATE_ERROR), "REPLICA_MONGODB_FAILED"),
        (RuntimeError(PRIVATE_ERROR), "REPLICA_FAILED"),
    ],
    ids=["permissions", "configuration", "ownership", "unexpected"],
)
async def test_unexpected_errors_retry_later_without_leaking_or_replacing_backup(
    tmp_path, monkeypatch, caplog, error, code
):
    _, store, remote, replica, config = setup(tmp_path)
    failed = asyncio.Event()
    report = replica.report
    attempts = 0

    def unavailable(*_args, **_kwargs):
        nonlocal attempts
        attempts += 1
        raise error

    def record_failure(level, message):
        report(level, message)
        if level == "error":
            failed.set()

    try:
        await replica._sync(config)
        point, kit = replica.journal.get("restore_point"), replica.key()
        assert isinstance(point, dict)
        originals = dict(remote.messages)
        monkeypatch.setattr(replica.runtime.mongo.db.settings, "find_one", unavailable)
        monkeypatch.setattr(replica, "report", record_failure)
        replica.update(checked_at=0)
        replica.start()
        await asyncio.wait_for(failed.wait(), 2)
        state = replica.status()
        assert state["phase"] == "waiting"
        assert state["error"]["code"] == code
        assert 0 < state["error"]["retry_at"] - time.time() <= 30
        assert PRIVATE_ERROR not in json.dumps(state) + caplog.text
        assert type(error).__name__ in caplog.text
        assert replica.journal.get("restore_point") == point
        assert state["protected_revision"] == point["revision"]
        assert replica.key() == kit
        assert remote.messages == originals
        first = attempts
        replica._wake.set()
        await asyncio.sleep(0.02)
        assert attempts == first, "Nothing is tried again before the deadline"

        failed.clear()
        clock = time.time
        monkeypatch.setattr(
            replica_module,
            "time",
            SimpleNamespace(time=lambda: clock() + 31, monotonic=time.monotonic),
        )
        replica._wake.set()
        await asyncio.wait_for(failed.wait(), 2)
        assert attempts > first
        wait = replica.status()["error"]["retry_at"] - clock() - 31
        assert 30 < wait <= 60, "Each failure in a row waits longer"
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error", "code", "text"),
    [
        (
            ReplicaTransportError("No permission.", "REPLICA_PERMISSIONS"),
            "REPLICA_PERMISSIONS",
            "No permission.",
        ),
        (
            SettingsProblem("The pin changed.", code="REPLICA_PIN_CHANGED", status=409),
            "REPLICA_PIN_CHANGED",
            "The pin changed.",
        ),
    ],
)
async def test_problems_only_the_owner_can_fix_stop_with_their_reason(
    tmp_path, error, code, text
):
    _, store, _, replica, _ = setup(tmp_path)
    try:
        replica._record_failure(error)
        state = replica.status()
        assert state["phase"] == "error"
        assert state["error"]["code"] == code
        assert state["error"]["detail"] == text
        assert state["error"]["retry_at"] == 0
        # After a restart the saved problem is tried once more, then it stops.
        assert replica._due()
        replica._retry_saved_error = False
        assert not replica._due()
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
async def test_full_disk_and_rejected_values_are_named_without_private_text(tmp_path):
    _, store, _, replica, _ = setup(tmp_path)
    try:
        replica._record_failure(OSError(errno.ENOSPC, PRIVATE_ERROR))
        state = replica.status()
        assert state["phase"] == "waiting"
        assert "Not enough free disk space" in state["error"]["detail"]
        assert "disk space" in state["error"]["action"]

        with pytest.raises(ValidationError) as rejected:
            PerformancePreferences.model_validate({"timezone": PRIVATE_ERROR})
        replica._record_failure(rejected.value)
        assert PRIVATE_ERROR not in json.dumps(replica.status())
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
async def test_loop_survives_an_unavailable_journal_and_reports_it(
    tmp_path, monkeypatch
):
    """MongoDB cannot even store the failure; the loop must still go on."""
    _, store, _, replica, _ = setup(tmp_path)
    journal = replica.journal
    calls = 0
    recovered = asyncio.Event()
    get_many = journal.get_many

    def unavailable(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls <= 2:
            raise DatabaseUnavailable(PRIVATE_ERROR)
        recovered.set()
        return get_many(*args, **kwargs)

    monkeypatch.setattr(replica_module, "retry_seconds", lambda _attempts: 0.01)
    monkeypatch.setattr(journal, "get_many", unavailable)
    try:
        replica.start()
        await asyncio.wait_for(recovered.wait(), 2)
        assert replica._task is not None and not replica._task.done()
        monkeypatch.setattr(journal, "get_many", get_many)
        replica._loop_problem = {"code": "REPLICA_STATE_UNAVAILABLE", "detail": "x"}
        state = replica.status()
        assert state["phase"] == "waiting"
        assert state["error"]["code"] == "REPLICA_STATE_UNAVAILABLE"
        replica._wake.set()
        for _ in range(200):
            if replica.status()["phase"] == "protected":
                break
            await asyncio.sleep(0.01)
        assert replica.status()["phase"] == "protected"
        assert replica.status()["error"] is None
    finally:
        await dispose(replica, store)
