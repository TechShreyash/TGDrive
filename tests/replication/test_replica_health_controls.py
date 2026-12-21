"""Health checks, persisted waits, control races, and deletion barrier checks."""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import pytest

from tests.replication._replica_helpers import (
    BACKUP,
    REPLACEMENT,
    TOKEN,
    Transport,
    dispose,
    setup,
)
from tests.replication._replica_helpers import replica_backend as replica_backend
from tgdrive.replication.replica import ChannelReplica
from tgdrive.replication.replica_transport import ReplicaTransportError
from tgdrive.storage.mongo import for_directory

pytestmark = pytest.mark.usefixtures("replica_backend")


@pytest.mark.asyncio
async def test_file_inspection_keeps_saved_provider_wait_before_new_requests(tmp_path):
    from tgdrive.settings.managed_settings import SettingsProblem

    _, store, remote, replica, _ = setup(tmp_path)
    deadline = time.time() + 120
    replica.update(phase="waiting", error={"retry_at": deadline})
    try:
        with pytest.raises(SettingsProblem, match="retry time"):
            await replica.inspect_file(tmp_path / "not-read.tgdb", "a1" * 32)
        assert not remote.instances
        assert replica.status()["error"]["retry_at"] == deadline
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["inspect_channel", "prepare_recovery"])
async def test_manual_channel_recovery_respects_saved_provider_deadline(
    tmp_path, monkeypatch, action
):
    from tgdrive.settings.managed_settings import SettingsProblem

    configured, store, remote, replica, config = setup(tmp_path)

    async def limited_download(*args, **kwargs):
        raise ReplicaTransportError(
            "Telegram requested a pause.",
            "REPLICA_FLOOD_WAIT",
            retry_after=120,
        )

    try:
        await replica._sync(config)
        key = replica.key()
        await replica.inspect_recovery(BACKUP, TOKEN, key)
        candidate = replica.status()["recovery_candidate"]
        with monkeypatch.context() as context:
            context.setattr(Transport, "download", limited_download)
            with pytest.raises(
                ReplicaTransportError, match="Telegram requested a pause"
            ):
                await replica.inspect_recovery(BACKUP, TOKEN, key)
        deadline = replica.status()["error"]["retry_at"]
        assert deadline > time.time()
        runtime = replica.runtime
        await replica.close()
        replica = ChannelReplica(configured, runtime, transport_factory=remote.factory)
        previous_instances = list(remote.instances)
        previous_calls = list(remote.calls)

        with pytest.raises(SettingsProblem, match="retry time") as error:
            if action == "inspect_channel":
                await replica.inspect_recovery(BACKUP, TOKEN, key)
            else:
                await replica.recover_to(BACKUP, "", str(BACKUP), catalog_only=True)

        assert error.value.status == 409
        assert replica.status()["error"]["retry_at"] == deadline
        assert replica.status()["recovery_candidate"] == candidate
        assert replica.journal.get("recovery") is None
        assert remote.instances == previous_instances
        assert remote.calls == previous_calls
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
@pytest.mark.parametrize("activated", [False, True])
async def test_replacement_inspection_wait_keeps_prepared_recovery(
    tmp_path, monkeypatch, activated
):
    _, store, _remote, replica, config = setup(tmp_path)
    monkeypatch.setattr(replica, "start", lambda: None)
    try:
        await replica._sync(config)
        await replica.inspect_recovery(BACKUP, TOKEN, replica.key())
        token = "345678:" + "z" * 30
        await replica.recover_to(REPLACEMENT, token, str(REPLACEMENT))
        await replica._recover_copy(replica.journal.get("recovery"))
        if activated:
            replica.activate()
        prior = replica.status()
        expected_phase = "restart_required" if activated else "ready_to_activate"
        assert prior["phase"] == expected_phase
        assert prior["recovery_candidate"]["complete"]

        async def rate_limited(self, channel, **kwargs):
            raise ReplicaTransportError(
                "Telegram requested a pause.", "REPLICA_FLOOD_WAIT", retry_after=120
            )

        monkeypatch.setattr(Transport, "inspect", rate_limited)
        with pytest.raises(ReplicaTransportError, match="Telegram requested a pause"):
            await replica.inspect_recovery(BACKUP, TOKEN, replica.key())

        after = replica.status()
        assert after["phase"] == expected_phase
        assert after["recovery_candidate"] == prior["recovery_candidate"]
        assert after["error"]["retry_at"] > time.time()
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
async def test_flood_wait_error_and_retry_deadline_survive_service_restart(tmp_path):
    configured, store, remote, replica, _config = setup(tmp_path)
    try:
        remote.copy_error = ReplicaTransportError(
            "Telegram requested a wait.",
            "REPLICA_FLOOD_WAIT",
            retry_after=120,
            retryable=True,
        )
        remote.copy_error.operation = "messages.sendMedia"
        replica.start()
        for _ in range(100):
            if replica.status().get("error"):
                break
            await asyncio.sleep(0.01)
        result = replica.status()
        assert result["phase"] == "waiting"
        assert result["error"]["retry_at"] > 0
        assert "messages.sendMedia" in result["error"]["detail"]
        assert "Retry in 120 seconds" in result["report"][-1]["message"]
        assert "channel permissions do not need changing" in result["error"]["action"]
        deadline = result["error"]["retry_at"]
        await replica.close()
        replica = ChannelReplica(
            configured,
            SimpleNamespace(
                store=store, mongo=for_directory(configured.resolved_data_dir)
            ),
            transport_factory=remote.factory,
        )
        assert replica.status()["error"]["retry_at"] == deadline
        count = len(remote.calls)
        replica.start()
        await asyncio.sleep(0.05)
        assert len(remote.calls) == count, "Restart must honor Telegram's wait"
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
async def test_expired_health_check_detects_lost_channel_even_without_catalog_changes(
    tmp_path,
):
    _, store, remote, replica, config = setup(tmp_path)
    try:
        await replica._sync(config)
        replica.update(checked_at=0)
        remote.unavailable.add(BACKUP)
        with pytest.raises(ReplicaTransportError):
            await replica._sync(config)
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
async def test_unchanged_backup_stays_idle_between_hourly_health_checks(tmp_path):
    from tgdrive.replication.replica import HEALTH_CHECK_INTERVAL_SECONDS

    _, store, remote, replica, config = setup(tmp_path)
    try:
        await replica._sync(config)
        point = replica.journal.get("restore_point")
        assert isinstance(point, dict)
        remote.calls.clear()
        connections = len(remote.instances)
        replica.update(checked_at=time.time() - HEALTH_CHECK_INTERVAL_SECONDS + 60)
        await replica._sync(config)
        await replica._sync(config)
        assert len(remote.instances) == connections
        assert remote.calls == []
        assert replica.status()["phase"] == "protected"
        assert replica.journal.get("job") is None
        assert replica.journal.get("restore_point") == point
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
async def test_hourly_health_check_does_not_start_a_copy_job_or_republish(
    tmp_path,
    monkeypatch,
):
    _, store, remote, replica, config = setup(tmp_path)
    try:
        await replica._sync(config)
        point = replica.journal.get("restore_point")
        assert isinstance(point, dict)
        success = replica.status()["last_success_at"]
        remote.calls.clear()
        phases = []
        start = Transport.start

        async def record_start(self):
            phases.append(replica.status()["phase"])
            assert replica.journal.get("job") is None
            await start(self)

        monkeypatch.setattr(Transport, "start", record_start)
        replica.update(checked_at=0)
        await replica._sync(config)
        assert phases == ["protected"]
        assert [call[0] for call in remote.calls] == ["verify"]
        assert replica.journal.get("restore_point") == point
        assert replica.status()["last_success_at"] == success
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
async def test_new_catalog_revision_is_not_delayed_until_the_next_health_check(
    tmp_path,
):
    _, store, remote, replica, config = setup(tmp_path)
    try:
        await replica._sync(config)
        previous = replica.status()["protected_revision"]
        connections = len(remote.instances)
        store.create_folder("/", "New metadata")
        await replica._sync(config)
        assert len(remote.instances) == connections + 1
        assert replica.status()["protected_revision"] > previous
        assert replica.status()["protected_revision"] == store.revision
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
async def test_manual_sync_forces_health_check_but_resume_reuses_recent_confirmation(
    tmp_path,
    monkeypatch,
):
    _, store, remote, replica, config = setup(tmp_path)
    monkeypatch.setattr(replica, "start", lambda: None)
    try:
        await replica._sync(config)
        connections = len(remote.instances)
        await replica.action("pause")
        await replica.action("resume")
        await replica._sync(config)
        assert len(remote.instances) == connections
        assert replica.status()["phase"] == "protected"
        await replica.action("sync")
        await replica._sync(config)
        assert len(remote.instances) == connections + 1
        assert replica.status()["phase"] == "protected"
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
async def test_idle_health_wait_reports_context_and_retries_after_saved_deadline(
    tmp_path,
    monkeypatch,
):
    _, store, remote, replica, config = setup(tmp_path)
    original_start = Transport.start

    async def limited_start(self):
        error = ReplicaTransportError(
            "Telegram requested a pause. Backup will resume after the wait.",
            "REPLICA_FLOOD_WAIT",
            retry_after=120,
            retryable=True,
        )
        error.operation = "sign_in"
        raise error

    try:
        await replica._sync(config)
        replica.update(checked_at=0)
        monkeypatch.setattr(Transport, "start", limited_start)
        replica.start()
        for _ in range(100):
            if replica.status().get("error"):
                break
            await asyncio.sleep(0.01)
        failure = replica.status()["error"]
        assert "Routine backup health check delayed" in failure["detail"]
        assert "sign_in" in failure["detail"]
        assert "Retry in 120 seconds" in failure["detail"]
        assert replica.journal.get("job") is None
        assert replica.journal.get("restore_point") is not None
        assert replica._task is not None
        replica._task.cancel()
        await asyncio.gather(replica._task, return_exceptions=True)
        monkeypatch.setattr(Transport, "start", original_start)
        connections = len(remote.instances)
        await replica.action("sync")
        assert replica._task is not None
        replica._task.cancel()
        await asyncio.gather(replica._task, return_exceptions=True)
        assert replica.status()["error"]["retry_at"] == failure["retry_at"]
        assert len(remote.instances) == connections
        replica.update(error=failure | {"retry_at": 0}, checked_at=time.time())
        await replica._sync(config)
        assert len(remote.instances) == connections + 1
        assert replica.status()["phase"] == "protected"
        assert replica.status()["error"] is None
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["retry", "resume"])
async def test_expired_health_wait_is_checked_on_manual_retry(
    tmp_path, monkeypatch, action
):
    _, store, remote, replica, config = setup(tmp_path)
    monkeypatch.setattr(replica, "start", lambda: None)
    try:
        await replica._sync(config)
        connections = len(remote.instances)
        replica.update(
            phase="waiting",
            checked_at=time.time(),
            error={"code": "REPLICA_FLOOD_WAIT", "retry_at": time.time() - 1},
        )
        await replica.action(action)
        await replica._sync(config)
        assert len(remote.instances) == connections + 1
        assert replica.status()["phase"] == "protected"
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["access", "pin", "document"])
async def test_deletion_barrier_rechecks_recent_checkpoint_before_mutation(
    tmp_path, failure
):
    from tgdrive.settings.managed_settings import SettingsProblem

    _, store, remote, replica, config = setup(tmp_path)
    try:
        await replica._sync(config)
        point = replica.journal.get("restore_point")
        assert isinstance(point, dict)
        if failure == "access":
            remote.unavailable.add(BACKUP)
        elif failure == "pin":
            remote.pins[BACKUP] += 1
        else:
            remote.messages.pop((BACKUP, point["backup_message_id"]))
        connections = len(remote.instances)
        with pytest.raises((SettingsProblem, ReplicaTransportError)):
            await replica.before_mutation()
        assert len(remote.instances) == connections + 1
        assert replica.journal.get("restore_point") == point
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
async def test_pause_during_health_check_stays_paused(tmp_path, monkeypatch):
    _, store, _remote, replica, config = setup(tmp_path)
    try:
        await replica._sync(config)
        replica.update(checked_at=0)
        original_pin = Transport.pinned_message

        async def pause_after_pin(self, channel):
            result = await original_pin(self, channel)
            replica.update(phase="paused")
            return result

        monkeypatch.setattr(Transport, "pinned_message", pause_after_pin)
        await replica._sync(config)
        assert replica.status()["phase"] == "paused"
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
@pytest.mark.parametrize("caller", ["worker", "mutation"])
@pytest.mark.parametrize("action", ["pause", "disable"])
@pytest.mark.parametrize("code", ["REPLICA_FLOOD_WAIT", "REPLICA_UNAVAILABLE"])
async def test_stop_during_failed_request_preserves_control_and_saved_wait(
    tmp_path,
    monkeypatch,
    caller,
    action,
    code,
):
    _, store, remote, replica, config = setup(tmp_path)
    entered, release, recorded = asyncio.Event(), asyncio.Event(), asyncio.Event()
    mutation = None
    report = replica.report

    async def failed_start(self):
        entered.set()
        await release.wait()
        error = ReplicaTransportError(
            "Provider requested a wait.",
            code,
            retry_after=120 if code == "REPLICA_FLOOD_WAIT" else None,
            retryable=True,
        )
        error.operation = "sign_in"
        raise error

    def record_error(level, message):
        report(level, message)
        if level == "error":
            recorded.set()

    try:
        await replica._sync(config)
        replica.update(checked_at=0)
        monkeypatch.setattr(Transport, "start", failed_start)
        monkeypatch.setattr(replica, "report", record_error)
        if caller == "worker":
            replica.start()
        else:
            mutation = asyncio.create_task(replica.before_mutation())
        await asyncio.wait_for(entered.wait(), 1)
        await replica.action(action)
        release.set()
        if mutation is not None:
            with pytest.raises(ReplicaTransportError):
                await mutation
        else:
            await asyncio.wait_for(recorded.wait(), 1)
        expected_phase = "paused" if action == "pause" else "disabled"
        state = replica.status()
        assert state["phase"] == expected_phase
        assert state["error"]["retry_at"] > time.time()
        assert state["enabled"] is (action == "pause")
        deadline = state["error"]["retry_at"]
        connections = len(remote.instances)
        await replica.action("resume")
        await asyncio.sleep(0)
        assert replica.status()["phase"] == "waiting"
        assert replica.status()["error"]["retry_at"] == deadline
        assert len(remote.instances) == connections
    finally:
        release.set()
        if mutation is not None and not mutation.done():
            mutation.cancel()
            await asyncio.gather(mutation, return_exceptions=True)
        await dispose(replica, store)


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["pause", "disable"])
async def test_deletion_barrier_rechecks_control_after_waiting_for_operation_lock(
    tmp_path,
    action,
):
    from tgdrive.settings.managed_settings import SettingsProblem

    _, store, remote, replica, config = setup(tmp_path)
    mutation = None
    try:
        await replica._sync(config)
        connections = len(remote.instances)
        async with replica._operation:
            mutation = asyncio.create_task(replica.before_mutation())
            await asyncio.sleep(0)
            assert not mutation.done()
            await replica.action(action)
        if action == "pause":
            with pytest.raises(SettingsProblem, match="Resume independent backup"):
                await mutation
        else:
            await mutation  # Explicitly disabling protection permits the mutation.
        assert len(remote.instances) == connections
        assert replica.status()["phase"] == (
            "paused" if action == "pause" else "disabled"
        )
    finally:
        if mutation is not None and not mutation.done():
            mutation.cancel()
            await asyncio.gather(mutation, return_exceptions=True)
        await dispose(replica, store)


@pytest.mark.asyncio
async def test_deletion_barrier_rechecks_pause_after_successful_remote_check(
    tmp_path,
    monkeypatch,
):
    from tgdrive.settings.managed_settings import SettingsProblem

    _, store, _remote, replica, config = setup(tmp_path)
    try:
        await replica._sync(config)
        original_pin = Transport.pinned_message

        async def pause_after_pin(self, channel):
            result = await original_pin(self, channel)
            await replica.action("pause")
            return result

        monkeypatch.setattr(Transport, "pinned_message", pause_after_pin)
        with pytest.raises(SettingsProblem, match="Resume independent backup"):
            await replica.before_mutation()
        assert replica.status()["phase"] == "paused"
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["credentials", "catalog"])
async def test_pause_during_local_snapshot_does_not_restart_telegram_work(
    tmp_path,
    monkeypatch,
    stage,
):
    _, store, remote, replica, config = setup(tmp_path)
    entered, release = asyncio.Event(), asyncio.Event()
    original_thread = asyncio.to_thread
    from tgdrive.replication import replica as replica_module

    original_worker = replica_module._worker
    selected = replica._credentials if stage == "credentials" else replica._capture

    async def blocked_snapshot(function, *args, **kwargs):
        if function == selected:
            entered.set()
            await release.wait()
        return await original_thread(function, *args, **kwargs)

    monkeypatch.setattr(
        "tgdrive.replication.replica.asyncio.to_thread", blocked_snapshot
    )

    async def blocked_worker(function, *args, **kwargs):
        if function == selected:
            entered.set()
            await release.wait()
        return await original_worker(function, *args, **kwargs)

    monkeypatch.setattr(replica_module, "_worker", blocked_worker)
    operation = asyncio.create_task(replica._sync(config))
    try:
        await asyncio.wait_for(entered.wait(), 1)
        await replica.action("pause")
        release.set()
        await operation
        assert replica.status()["phase"] == "paused"
        assert replica.journal.get("job") is None
        assert not remote.instances
    finally:
        release.set()
        if not operation.done():
            operation.cancel()
            await asyncio.gather(operation, return_exceptions=True)
        await dispose(replica, store)


@pytest.mark.asyncio
async def test_worker_rechecks_pause_after_waiting_for_operation_lock(tmp_path):
    _, store, remote, replica, _config = setup(tmp_path)
    try:
        async with replica._operation:
            replica.start()
            await asyncio.sleep(0)
            await replica.action("pause")
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert replica.status()["phase"] == "paused"
        assert not remote.instances
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
async def test_deletion_poll_does_not_extend_a_short_saved_telegram_wait(
    tmp_path,
    monkeypatch,
):
    from tgdrive.recovery.backup import BackupError

    _, store, remote, replica, config = setup(tmp_path)
    try:
        await replica._sync(config)
        timestamp = [1000.0]
        monkeypatch.setattr(
            "tgdrive.replication.replica.time.time", lambda: timestamp[0]
        )
        error = {
            "code": "REPLICA_FLOOD_WAIT",
            "detail": "Saved provider cooldown",
            "retry_at": 1003.0,
        }
        replica.update(phase="waiting", error=error)
        connections = len(remote.instances)
        for current in (1000.0, 1001.0, 1002.9):
            timestamp[0] = current
            with pytest.raises(BackupError):
                await replica.before_mutation()
            assert replica.status()["error"] == error
            assert len(remote.instances) == connections
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
async def test_deletion_barrier_rejects_saved_wait_at_expiry_boundary(
    tmp_path,
    monkeypatch,
):
    from tgdrive.recovery.backup import BackupError

    _, store, remote, replica, config = setup(tmp_path)
    try:
        await replica._sync(config)
        error = {"code": "REPLICA_FLOOD_WAIT", "retry_at": 1003.0}
        replica.update(phase="waiting", error=error)
        connections = len(remote.instances)
        timestamps = iter([1002.999999])
        monkeypatch.setattr(
            "tgdrive.replication.replica.time.time", lambda: next(timestamps, 1003.0)
        )
        with pytest.raises(BackupError):
            await replica.before_mutation()
        assert replica.status()["error"] == error
        assert len(remote.instances) == connections
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
async def test_manual_retry_and_mutations_do_not_bypass_persisted_provider_wait(
    tmp_path,
):
    from tgdrive.recovery.backup import BackupError
    from tgdrive.settings.managed_settings import SettingsProblem

    _, store, remote, replica, _config = setup(tmp_path)
    try:
        deadline = time.time() + 120
        replica.update(
            phase="waiting",
            error={
                "code": "REPLICA_FLOOD_WAIT",
                "detail": "Wait for Telegram",
                "retry_at": deadline,
            },
        )
        await replica.action("retry")
        assert replica.status()["error"]["retry_at"] == deadline
        with pytest.raises((BackupError, SettingsProblem, ReplicaTransportError)):
            await replica.before_mutation()
        assert not [call for call in remote.calls if call[0] == "copy"]
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
@pytest.mark.parametrize("replacement", [None, 9000])
async def test_health_check_detects_changed_pin_without_overwriting_it(
    tmp_path, replacement
):
    from tgdrive.settings.managed_settings import SettingsProblem

    _, store, remote, replica, config = setup(tmp_path)
    try:
        await replica._sync(config)
        point = replica.journal.get("restore_point")
        assert isinstance(point, dict)
        count = len([call for call in remote.calls if call[0] == "publish"])
        replica.update(checked_at=0)
        if replacement is None:
            remote.pins.pop(BACKUP)
        else:
            remote.pins[BACKUP] = replacement
        with pytest.raises(SettingsProblem) as error:
            await replica._sync(config)
        assert error.value.code == "REPLICA_PIN_CHANGED"
        assert replica.journal.get("restore_point") == point
        assert remote.pins.get(BACKUP) == replacement
        assert len([call for call in remote.calls if call[0] == "publish"]) == count
        assert remote.messages[BACKUP, point["backup_message_id"]]
    finally:
        await dispose(replica, store)
