"""Recovery inspection, channel rebuild, control races, and activation completion."""

from __future__ import annotations

import asyncio

import pytest

from tests.replication._replica_helpers import (
    BACKUP,
    REPLACEMENT,
    TOKEN,
    Transport,
    dispose,
    enable_staged_capture,
    journal_record,
    setup,
)
from tests.replication._replica_helpers import replica_backend as replica_backend
from tgdrive.recovery.recovery_file import (
    decode_recovery_file as decode_bundle,
)
from tgdrive.replication.replica import ChannelReplica
from tgdrive.replication.replica_state import parts_in
from tgdrive.replication.replica_transport import ReplicaTransportError

pytestmark = pytest.mark.usefixtures("replica_backend")


@pytest.mark.asyncio
async def test_completed_recovery_commit_survives_cleanup_failure_without_recopy(
    tmp_path, monkeypatch
):
    configured, store, remote, replica, config = setup(tmp_path)
    enable_staged_capture(replica, store)
    monkeypatch.setattr(replica, "start", lambda: None)
    try:
        await replica._sync(config)
        await replica.inspect_file(replica.backup_file(), replica.key(), source=BACKUP)
        await replica.recover_to(REPLACEMENT, "345678:" + "z" * 30, str(REPLACEMENT))
        recovery = replica.journal.get("recovery")
        assert isinstance(recovery, dict)
        previous = replica.journal.get("candidate")
        assert isinstance(previous, dict)
        discard = replica._discard_staged
        failed = []

        def fail_after_commit(value):
            saved = replica.journal.get_many({"candidate": None, "status": {}})
            assert isinstance(saved["candidate"], dict)
            assert isinstance(saved["status"], dict)
            if value == previous and saved["candidate"].get("complete") and not failed:
                assert saved["status"]["phase"] == "ready_to_activate"
                failed.append(True)
                raise OSError("Injected cleanup failure after readiness commit")
            discard(value)

        monkeypatch.setattr(replica, "_discard_staged", fail_after_commit)
        with pytest.raises(OSError, match="after readiness commit") as error:
            await replica._recover_copy(recovery)
        assert failed == [True]
        replica._record_failure(error.value)
        completed = replica.journal.get("candidate")
        assert isinstance(completed, dict)
        assert completed["complete"]
        assert completed["catalog"]["storage_channel_id"] == REPLACEMENT
        assert replica._open_staged(completed).path.exists()
        calls = list(remote.calls)
        await replica.close()
        replica = ChannelReplica(
            configured, replica.runtime, transport_factory=remote.factory
        )
        replica.start = lambda *, after=0.0: None
        await replica.action("retry")
        await replica._recover_copy(recovery)
        assert replica.journal.get("candidate") == completed
        assert replica.status()["phase"] == "ready_to_activate"
        assert remote.calls == calls
        assert not list(configured.resolved_data_dir.glob(".replica-mapping-*"))
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["paused", "disabled"])
async def test_recovery_completion_preserves_control_stop(tmp_path, phase):
    _configured, store, remote, replica, _config = setup(tmp_path)
    recovery = {"target": REPLACEMENT}
    previous = {"complete": False}
    replica.journal.set_many({"candidate": previous, "recovery": recovery})
    replica.update(phase=phase)
    try:
        completed = {"complete": True, "discovered": True}
        assert await replica._complete_recovery(completed, recovery) is False
        assert replica.journal.get("candidate") == previous
        assert journal_record(replica.journal, "status")["phase"] == phase
        assert not remote.calls
        assert replica.journal.get("activation") is None
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
async def test_discovered_completion_with_busy_control_stays_ready_without_deadlock(
    tmp_path, monkeypatch
):
    _configured, store, _remote, replica, _config = setup(tmp_path)
    recovery = {"target": REPLACEMENT}
    completed = {"complete": True, "discovered": True}
    replica.journal.set("recovery", recovery)

    def unexpected_activation():
        raise AssertionError("Busy controls require explicit activation later")

    monkeypatch.setattr(replica, "activate", unexpected_activation)
    try:
        async with replica.control, replica._operation:
            assert await asyncio.wait_for(
                replica._complete_recovery(completed, recovery), timeout=2
            )
        assert replica.journal.get("candidate") == completed
        assert journal_record(replica.journal, "status")["phase"] == "ready_to_activate"
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
async def test_pause_after_readiness_commit_prevents_automatic_activation(
    tmp_path, monkeypatch
):
    import threading

    _configured, store, _remote, replica, _config = setup(tmp_path)
    recovery = {"target": REPLACEMENT}
    completed = {"complete": True, "discovered": True}
    replica.journal.set("recovery", recovery)
    committed, release = threading.Event(), threading.Event()
    save = replica._save_candidate
    operation = None

    def save_then_wait(*args, **kwargs):
        result = save(*args, **kwargs)
        committed.set()
        release.wait()
        return result

    def unexpected_activation():
        raise AssertionError("Pause must win over automatic activation")

    monkeypatch.setattr(replica, "_save_candidate", save_then_wait)
    monkeypatch.setattr(replica, "activate", unexpected_activation)
    try:
        operation = asyncio.create_task(replica._complete_recovery(completed, recovery))
        assert await asyncio.to_thread(committed.wait, 5)
        async with replica.control:
            replica.update(phase="paused")
            release.set()
            assert await asyncio.wait_for(operation, timeout=2)
        assert replica.journal.get("candidate") == completed
        assert journal_record(replica.journal, "status")["phase"] == "paused"
        assert replica.journal.get("activation") is None
    finally:
        release.set()
        if operation is not None:
            await asyncio.gather(operation, return_exceptions=True)
        await dispose(replica, store)


@pytest.mark.asyncio
async def test_v2_file_rebuilds_main_from_surviving_backup_without_changing_live_drive(
    tmp_path,
    monkeypatch,
):
    configured, store, remote, replica, config = setup(tmp_path)
    monkeypatch.setattr(replica, "start", lambda: None)
    before = store.export()
    try:
        await replica._sync(config)
        saved = replica.backup_file()
        assert saved is not None
        protected = {
            key: value for key, value in remote.messages.items() if key[0] == BACKUP
        }
        remote.unavailable.add(configured.storage_channel)
        inspect_channel = Transport.inspect

        async def independent_access(self, channel, **kwargs):
            if self.token in configured.bot_tokens and channel == BACKUP:
                raise ReplicaTransportError(
                    "Main bot cannot access backup", "REPLICA_ACCESS"
                )
            return await inspect_channel(self, channel, **kwargs)

        monkeypatch.setattr(Transport, "inspect", independent_access)
        await replica.inspect_file(saved, replica.key())
        inspected = replica.journal.get("candidate")
        assert isinstance(inspected, dict)
        assert inspected["source_is_backup"]
        assert inspected["catalog"]["storage_channel_id"] == BACKUP
        assert "staged" in inspected and "database" not in inspected
        assert not inspected["complete"]
        target_token = "345678:" + "z" * 30
        await replica.recover_to(REPLACEMENT, target_token, str(REPLACEMENT))
        await replica._recover_copy(replica.journal.get("recovery"))
        recovered = replica.journal.get("candidate")
        assert isinstance(recovered, dict)
        assert recovered["complete"]
        assert recovered["catalog"]["storage_channel_id"] == REPLACEMENT
        assert recovered["backup_config"] == {"channel": BACKUP, "token": TOKEN}
        assert replica.status()["phase"] == "ready_to_activate"
        for key, value in protected.items():
            assert remote.messages[key] == value
        assert store.export() == before
        archive = replica.backup_file()
        assert archive is not None
        updated = decode_bundle(archive.read_bytes(), replica.key())
        assert all(
            updated["catalog"][key] == value
            for key, value in recovered["catalog"].items()
        )
        assert all(
            updated["replica_catalog"][key] == value
            for key, value in inspected["catalog"].items()
        )
        assert updated["credentials"]["bot_tokens"] == [target_token]
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
async def test_v2_import_accepts_fresh_access_when_saved_bot_tokens_are_revoked(
    tmp_path,
    monkeypatch,
):
    from tgdrive.settings.managed_settings import SettingsProblem

    configured, store, _remote, replica, config = setup(tmp_path)
    fresh_token = "456789:" + "q" * 30
    try:
        await replica._sync(config)
        saved = replica.backup_file()
        assert saved is not None
        start = Transport.start

        async def reject_revoked(self):
            if self.token in {TOKEN, *configured.bot_tokens}:
                raise ReplicaTransportError("Token revoked", "REPLICA_CREDENTIALS")
            await start(self)

        monkeypatch.setattr(Transport, "start", reject_revoked)
        with pytest.raises(SettingsProblem) as error:
            await replica.inspect_file(saved, replica.key(), source=BACKUP)
        assert error.value.code == "RECOVERY_ACCESS_REQUIRED"
        assert replica.journal.get("candidate") is None
        assert not list(
            (configured.resolved_data_dir / "recovery-staging").glob("*.sqlite")
        )
        await replica.inspect_file(
            saved, replica.key(), source=BACKUP, token=fresh_token
        )
        candidate = replica.journal.get("candidate")
        assert isinstance(candidate, dict)
        assert candidate["token"] == fresh_token
        assert candidate["catalog"]["storage_channel_id"] == BACKUP
        assert not candidate["complete"]
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
async def test_v2_database_only_restore_reuses_verified_main_bot_without_extra_token(
    tmp_path,
    monkeypatch,
):
    configured, store, remote, replica, config = setup(tmp_path)
    monkeypatch.setattr(replica, "start", lambda: None)
    try:
        await replica._sync(config)
        await replica.inspect_file(
            replica.backup_file(), replica.key(), source=configured.storage_channel
        )
        copies = len([call for call in remote.calls if call[0] == "copy"])
        await replica.recover_to(
            configured.storage_channel,
            "",
            str(configured.storage_channel),
            catalog_only=True,
        )
        await replica._recover_copy(replica.journal.get("recovery"))
        candidate = replica.journal.get("candidate")
        assert isinstance(candidate, dict)
        assert candidate["complete"] and "staged" in candidate
        assert candidate["credentials"]["bot_tokens"] == list(configured.bot_tokens)
        assert candidate["backup_config"] == {"channel": BACKUP, "token": TOKEN}
        assert len([call for call in remote.calls if call[0] == "copy"]) == copies
        assert replica.status()["phase"] == "ready_to_activate"
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["pause", "disable"])
@pytest.mark.parametrize("stage", ["start", "inspect", "close"])
async def test_recovery_probe_does_not_undo_pause_or_disable(
    tmp_path,
    monkeypatch,
    action,
    stage,
):
    _, store, remote, replica, config = setup(tmp_path)
    target_token = "345678:" + "z" * 30
    entered, release = asyncio.Event(), asyncio.Event()
    original = getattr(Transport, stage)
    operation = None

    async def blocked_probe(self, *args, **kwargs):
        if self.token == target_token:
            entered.set()
            await release.wait()
        return await original(self, *args, **kwargs)

    try:
        await replica._sync(config)
        await replica.inspect_recovery(BACKUP, TOKEN, replica.key())
        recovery = {"target": REPLACEMENT, "target_token": target_token}
        replica.journal.set("recovery", recovery)
        replica.update(phase="recovering")
        remote.calls.clear()
        monkeypatch.setattr(Transport, stage, blocked_probe)
        operation = asyncio.create_task(replica._recover_copy(recovery))
        await asyncio.wait_for(entered.wait(), 1)
        await replica.action(action)
        release.set()
        await operation
        assert replica.status()["phase"] == (
            "paused" if action == "pause" else "disabled"
        )
        assert not [call for call in remote.calls if call[0] in {"copy", "publish"}]
        if action == "disable":
            assert replica.journal.get("recovery") is None
            assert replica.journal.get("candidate") is None
        else:
            assert not journal_record(replica.journal, "candidate")["complete"]
    finally:
        release.set()
        if operation is not None and not operation.done():
            operation.cancel()
            await asyncio.gather(operation, return_exceptions=True)
        await dispose(replica, store)


@pytest.mark.asyncio
async def test_inspected_backup_rebuilds_replacement_main_when_original_main_is_lost(
    tmp_path,
):
    configured, store, remote, replica, config = setup(tmp_path, multipart=True)
    try:
        before = store.export()
        await replica._sync(config)
        key = replica.key()
        remote.unavailable.add(configured.storage_channel)
        await replica.inspect_recovery(BACKUP, TOKEN, key)
        candidate = replica.journal.get("candidate")
        assert isinstance(candidate, dict)
        assert candidate["catalog"]["storage_channel_id"] == BACKUP
        assert not candidate["complete"]
        recovery = {
            "target": REPLACEMENT,
            "target_token": "345678:" + "z" * 30,
        }
        replica.journal.set("recovery", recovery)
        replica.update(phase="recovering")
        await replica._recover_copy(recovery)
        restored = replica.journal.get("candidate")
        assert isinstance(restored, dict)
        assert restored["complete"]
        assert restored["catalog"]["storage_channel_id"] == REPLACEMENT
        assert replica.status()["phase"] == "ready_to_activate"
        assert restored["credentials"]["bot_tokens"] == ["345678:" + "z" * 30]
        for node in replica._open_staged(restored).nodes():
            if node["kind"] != "file":
                continue
            for part in parts_in(node):
                assert (REPLACEMENT, part["message_id"]) in remote.messages
        assert (
            decode_bundle(
                remote.messages[REPLACEMENT, remote.pins[REPLACEMENT]], replica.key()
            )["catalog"]["storage_channel_id"]
            == REPLACEMENT
        )
        assert store.export() == before, "Recovery must not activate partial metadata"
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
async def test_database_only_restore_checks_existing_parts_without_payload_copies(
    tmp_path,
):
    configured, store, remote, replica, config = setup(tmp_path, multipart=True)
    try:
        await replica._sync(config)
        await replica.inspect_recovery(
            configured.storage_channel,
            TOKEN,
            replica.key(),
            message_id=journal_record(replica.journal, "restore_point")[
                "source_message_id"
            ],
        )
        before = len([call for call in remote.calls if call[0] == "copy"])
        recovery = {
            "target": configured.storage_channel,
            "target_token": "345678:" + "z" * 30,
            "catalog_only": True,
        }
        replica.journal.set("recovery", recovery)
        replica.update(phase="recovering")
        await replica._recover_copy(recovery)
        assert journal_record(replica.journal, "candidate")["complete"]
        assert len([call for call in remote.calls if call[0] == "copy"]) == before
        checked = [call[2] for call in remote.calls if call[0] == "check"]
        assert checked == [[77, 78]], "Both parts share one Telegram request"
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
async def test_wrong_key_or_foreign_channel_does_not_replace_live_metadata(tmp_path):
    from tgdrive.settings.managed_settings import SettingsProblem

    configured, store, remote, replica, config = setup(tmp_path)
    try:
        before = store.export()
        await replica._sync(config)
        with pytest.raises(SettingsProblem, match="or its file is damaged") as error:
            await replica.inspect_recovery(BACKUP, TOKEN, "c2" * 32)
        assert error.value.code == "BACKUP_KEY_MISMATCH"
        assert error.value.status == 409
        assert replica.journal.get("candidate") is None
        assert store.export() == before
        encrypted = remote.messages[BACKUP, remote.pins[BACKUP]]
        remote.messages[REPLACEMENT, 9000] = encrypted
        remote.pins[REPLACEMENT] = 9000
        with pytest.raises(ValueError, match="selected channel"):
            await replica.inspect_recovery(REPLACEMENT, TOKEN, replica.key())
        assert replica.journal.get("candidate") is None
        assert store.export() == before
        assert configured.storage_channel == store.storage_channel_id
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
@pytest.mark.parametrize("final_pin", [False, True], ids=["between-copies", "commit"])
async def test_disabled_recovery_cannot_publish_after_resume(
    tmp_path, monkeypatch, final_pin
):
    _, store, remote, replica, config = setup(tmp_path)
    monkeypatch.setattr(replica, "start", lambda: None)
    try:
        await replica._sync(config)
        prior = replica.status()["restore_point"]
        archive = replica.backup_file()
        assert archive is not None
        await replica.inspect_recovery(BACKUP, TOKEN, replica.key())
        token = "345678:" + "z" * 30
        await replica.recover_to(REPLACEMENT, token, str(REPLACEMENT))
        original_pin = Transport.pinned_message

        async def abandon_after_publish(self, channel):
            result = await original_pin(self, channel)
            if channel == BACKUP and any(
                call[:2] == ("publish", REPLACEMENT if final_pin else BACKUP)
                for call in remote.calls
            ):
                await replica.action("disable")
                await replica.action("resume")
            return result

        remote.calls.clear()
        monkeypatch.setattr(Transport, "pinned_message", abandon_after_publish)
        async with replica._operation:
            await replica._recover_copy(replica.journal.get("recovery"))

        assert replica.journal.get("recovery") is None
        assert replica.status()["restore_point"] == prior
        assert replica.backup_file() == archive
        assert archive.is_file()
        assert [call[1] for call in remote.calls if call[0] == "publish"] == (
            [BACKUP, REPLACEMENT] if final_pin else [BACKUP]
        )
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "after_durable_read", [False, True], ids=["verification", "authorization"]
)
async def test_disable_before_recovery_pin_preserves_surviving_pin(
    tmp_path, monkeypatch, after_durable_read
):
    from tgdrive.replication import replica as replica_module

    _, store, remote, replica, config = setup(tmp_path)
    monkeypatch.setattr(replica, "start", lambda: None)
    try:
        await replica._sync(config)
        prior = replica.status()["restore_point"]
        surviving_pin = remote.pins[BACKUP]
        await replica.inspect_recovery(BACKUP, TOKEN, replica.key())
        token = "345678:" + "z" * 30
        await replica.recover_to(REPLACEMENT, token, str(REPLACEMENT))

        async def disable_recovery():
            await replica.action("disable")
            await replica.action("resume")

        if after_durable_read:
            worker = replica_module._worker

            async def disable_after_read(method, *args, **kwargs):
                result = await worker(method, *args, **kwargs)
                if method == replica._publication_active and kwargs.get("allow_paused"):
                    assert result is True
                    await disable_recovery()
                return result

            monkeypatch.setattr(replica_module, "_worker", disable_after_read)
        else:
            verify_archive = Transport._verify_archive

            async def disable_after_verify(self, channel, *args):
                await verify_archive(self, channel, *args)
                if channel == BACKUP:
                    await disable_recovery()

            monkeypatch.setattr(Transport, "_verify_archive", disable_after_verify)
        async with replica._operation:
            await replica._recover_copy(replica.journal.get("recovery"))

        assert replica.status()["restore_point"] == prior
        assert remote.pins[BACKUP] == surviving_pin
        assert REPLACEMENT not in remote.pins
        assert replica.journal.get("recovery") is None
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
async def test_recovery_refuses_unrelated_pin_introduced_during_pause(tmp_path):
    _, store, remote, replica, config = setup(tmp_path)
    try:
        await replica._sync(config)
        unrelated = remote.messages[BACKUP, remote.pins[BACKUP]]
        await replica.inspect_recovery(BACKUP, TOKEN, replica.key())
        recovery = {"target": REPLACEMENT, "target_token": "345678:" + "z" * 30}
        replica.journal.set("recovery", recovery)
        replica.update(phase="recovering")
        remote.after_copy = lambda: replica.update(phase="paused")
        await replica._recover_copy(recovery)
        assert not journal_record(replica.journal, "candidate")["complete"]
        foreign_pin = remote.new_message(REPLACEMENT, unrelated)
        remote.pins[REPLACEMENT] = foreign_pin
        publications = len([call for call in remote.calls if call[0] == "publish"])
        replica.update(phase="recovering")
        with pytest.raises(ValueError, match="pin changed"):
            await replica._recover_copy(recovery)
        assert not journal_record(replica.journal, "candidate")["complete"]
        assert remote.pins[REPLACEMENT] == foreign_pin
        assert (
            len([call for call in remote.calls if call[0] == "publish"]) == publications
        )
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
@pytest.mark.parametrize("with_database", [False, True])
async def test_obsolete_v1_inline_candidate_rejected_across_replica_entry_points(
    tmp_path, with_database
):
    from tests.replication.test_replica_activation import NEW, inline_candidate
    from tgdrive.replication.replica_activation import ActivationError

    configured, store, _remote, replica, _config = setup(tmp_path)
    try:
        inline = inline_candidate(store.export())
        inline["catalog"]["storage_channel_id"] = BACKUP
        if with_database:
            inline["database"] = {
                name: [] for name in ("catalog", "nodes", "shares", "settings", "jobs")
            }
        replica.journal.set_many(
            {
                "candidate": inline,
                "status": {
                    "phase": "paused",
                    "error": {"code": "STALE", "detail": "old"},
                },
            }
        )

        status = replica.status()
        assert status["phase"] == "error"
        assert "recovery_candidate" not in status
        assert status["error"]["code"] == "LEGACY_RECOVERY_RECORD"
        assert "V2" in status["error"]["action"]

        with pytest.raises(ActivationError) as rec_err:
            await replica.recover_to(NEW, TOKEN, str(NEW))
        assert rec_err.value.code == "LEGACY_RECOVERY_RECORD"

        replica.journal.set_many(
            {
                "recovery": {"target": NEW, "target_token": TOKEN},
                "status": {"phase": "recovering"},
            }
        )
        with pytest.raises(ActivationError) as copy_err:
            await replica._recover_copy({"target": NEW, "target_token": TOKEN})
        assert copy_err.value.code == "LEGACY_RECOVERY_RECORD"

        with pytest.raises(ActivationError) as act_err:
            replica.activate()
        assert act_err.value.code == "LEGACY_RECOVERY_RECORD"

        assert not (configured.resolved_data_dir / "channel-activation.json").exists()
        assert not replica.journal.get("activation")
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
async def test_read_bundle_rejects_v1_inline_archive_without_fallback(tmp_path):
    from tgdrive.settings.managed_settings import SettingsProblem

    _, store, _remote, replica, _config = setup(tmp_path)
    try:
        v1_path = tmp_path / "legacy-v1.tgdb"
        v1_path.write_bytes(b"v1-inline-archive-without-v2-magic")
        v1_path.chmod(0o600)
        with pytest.raises(SettingsProblem) as error:
            replica._read_bundle(v1_path, replica.key())
        assert error.value.code == "RECOVERY_FILE_INVALID"
        assert error.value.status == 422
    finally:
        await dispose(replica, store)


def test_complete_activation_encapsulates_journal_reset(tmp_path):
    _configured, store, _remote, replica, _config = setup(tmp_path)
    replica.runtime.mongo.db.catalog.update_one(
        {"_id": "catalog"}, {"$set": {"replica_activation_id": "a" * 64}}
    )
    try:
        replica.journal.set_many(
            {
                "activation": {"id": "a" * 64, "replaces": None},
                "recovery": {"target": REPLACEMENT},
                "candidate": {
                    "complete": True,
                    "backup_config": {"channel": BACKUP, "token": TOKEN},
                },
                "job": {"phase": "copying"},
                "restore_point": {"revision": 5},
                "status": {
                    "phase": "restart_required",
                    "protected_revision": 5,
                    "error": {"detail": "old"},
                },
            }
        )
        replica.complete_activation()
        saved = replica.journal.get_many(
            {
                "activation": None,
                "recovery": None,
                "candidate": None,
                "job": None,
                "config": {},
                "status": {},
                "restore_point": None,
            },
            presence=("activation",),
        )
        assert saved["activation"] is False
        assert saved["recovery"] is None
        assert saved["candidate"] is None
        assert saved["job"] is None
        assert saved["config"] == {"channel": BACKUP, "token": TOKEN, "enabled": True}
        assert saved["status"]["phase"] == "idle"
        assert saved["status"]["protected_revision"] == 0
        assert saved["status"]["error"] is None
        assert saved["restore_point"] == {"revision": 5}
    finally:
        store.close()
