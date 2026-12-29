"""Startup pin discovery and recovery admission error classification."""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import pytest
from pydantic import SecretStr

from tests.replication._replica_helpers import (
    BACKUP,
    TOKEN,
    DiscoveryTransport,
    dispose,
    journal_record,
    setup,
)
from tests.replication._replica_helpers import replica_backend as replica_backend
from tests.support.mongo_fixtures import new_store
from tgdrive.replication import replica_recovery, staged_snapshot_store
from tgdrive.replication.replica import ChannelReplica
from tgdrive.replication.replica_transport import ReplicaTransportError
from tgdrive.settings.managed_settings import SettingsProblem

pytestmark = pytest.mark.usefixtures("replica_backend")


@pytest.mark.asyncio
async def test_startup_discovery_does_not_change_or_bypass_a_saved_wait(tmp_path):
    from tgdrive.settings.managed_settings import SettingsProblem

    _, store, remote, replica, _config = setup(tmp_path)
    try:
        deadline = time.time() + 120
        error = {"code": "REPLICA_FLOOD_WAIT", "retry_at": deadline}
        replica.update(phase="waiting", error=error)
        with pytest.raises(SettingsProblem, match="retry time") as skipped:
            await replica.discover_backup()
        # Startup records inconclusive discovery, including a saved wait.
        replica._record_failure(skipped.value)
        assert replica.status()["error"] == error
        assert remote.instances == []
        assert replica.journal.get("candidate") is None
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
async def test_empty_database_finds_pinned_backup_and_restores_in_one_click(
    tmp_path, monkeypatch
):
    configured, store, remote, replica, config = setup(tmp_path)
    try:
        await replica._sync(config)
        pinned = remote.pins[configured.storage_channel]
        fresh_store = new_store(tmp_path / "fresh")
        runtime = SimpleNamespace(
            store=fresh_store, mongo=replica.runtime.mongo, recovery_only=True
        )
        active_tokens = {}

        class ExclusiveDiscoveryTransport(DiscoveryTransport):
            async def start(self):
                assert self.token not in active_tokens
                active_tokens[self.token] = self

            async def close(self):
                if active_tokens.get(self.token) is self:
                    del active_tokens[self.token]
                await super().close()

        found = ChannelReplica(
            configured,
            runtime,
            transport_factory=lambda settings, token: ExclusiveDiscoveryTransport(
                remote, settings, token
            ),
        )
        monkeypatch.setattr(found, "start", lambda: None)
        found.journal.set("candidate", None)
        assert await found.discover_backup() is True
        candidate = found.status()["recovery_candidate"]
        assert isinstance(candidate, dict)
        assert candidate["discovered"] and not candidate["complete"]
        assert candidate["channel"] == configured.storage_channel
        assert found.status()["recovery_started"] is False
        await found.restore_discovered()
        assert found.status()["recovery_started"] is True
        await found._recover_copy(found.journal.get("recovery"))
        assert journal_record(found.journal, "candidate")["complete"]
        assert found.status()["phase"] == "restart_required"
        assert remote.pins[configured.storage_channel] == pinned
        assert not [c for c in remote.calls if c[0] == "copy" and c[3] != BACKUP]
    finally:
        await dispose(replica, store)


def discovering(replica, remote, monkeypatch):
    """Return a replica that starts like a new server without a drive."""
    found = ChannelReplica(
        replica.settings,
        SimpleNamespace(store=None, mongo=replica.runtime.mongo),
        transport_factory=lambda settings, token: DiscoveryTransport(
            remote, settings, token
        ),
    )
    monkeypatch.setattr(found, "start", lambda: None)
    for name in ("replica_state", "replica_chunks", "replica_copies"):
        replica.runtime.mongo.db[name].delete_many({})
    replica.journal.forget()
    return found


@pytest.mark.asyncio
async def test_two_restores_at_once_make_one_drive(tmp_path, monkeypatch):
    _, store, remote, replica, config = setup(tmp_path)
    try:
        await replica._sync(config)
        found = discovering(replica, remote, monkeypatch)
        assert await found.discover_backup() is True
        answers = await asyncio.gather(
            *(found.restore_discovered() for _ in range(2)), return_exceptions=True
        )
        refused = [answer for answer in answers if isinstance(answer, Exception)]
        assert len(refused) < 2
        assert all(isinstance(answer, SettingsProblem) for answer in refused)
        prepared = found.journal.get("recovery")
        await asyncio.gather(*(found._pass() for _ in range(2)))
        assert found.status()["phase"] == "restart_required"
        candidate = journal_record(found.journal, "candidate")
        assert candidate["complete"]
        assert candidate["catalog"]["revision"] == store.revision
        assert found.journal.get("recovery") in (None, prepared)
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
async def test_restore_lists_missing_files_and_continues_after_a_pause(
    tmp_path, monkeypatch
):
    configured, store, remote, replica, config = setup(tmp_path)
    channel = configured.storage_channel
    for index in range(230):
        store.add_file("/", f"file-{index}.bin", 1000 + index, 1)
        remote.messages[channel, 1000 + index] = b"x"
    await replica._sync(config)
    for lost in (1003, 1200):
        remote.messages.pop((channel, lost))
    found = discovering(replica, remote, monkeypatch)
    pages = staged_snapshot_store.StagedSnapshotStore.documents

    async def small_pages(self, staged, source, sequence=0):
        async for position, _, documents in pages(self, staged, source, sequence):
            for start in range(0, len(documents), 100):
                part = documents[start : start + 100]
                yield position - len(documents) + start + len(part), len(part), part

    monkeypatch.setattr(
        staged_snapshot_store.StagedSnapshotStore, "documents", small_pages
    )
    monkeypatch.setattr(replica_recovery, "PROGRESS_SECONDS", 0)
    original = DiscoveryTransport.unusable_documents
    try:
        assert await found.discover_backup() is True
        await found.restore_discovered()

        async def pause_after_two_groups(self, *args):
            result = await original(self, *args)
            if len([call for call in remote.calls if call[0] == "check"]) == 2:
                await found.action("pause")
            return result

        monkeypatch.setattr(
            DiscoveryTransport, "unusable_documents", pause_after_two_groups
        )
        await found._recover_copy(found.journal.get("recovery"))
        assert found.status()["phase"] == "paused"
        assert not found.journal.get("candidate")["complete"]

        found.update(phase="recovering")
        await found._recover_copy(found.journal.get("recovery"))
        checked = [call[2] for call in remote.calls if call[0] == "check"]
        assert len(checked) == 3, "The two finished groups are not read again"
        assert len({message for group in checked for message in group}) == 231

        state = found.status()
        assert state["recovery_candidate"]["complete"]
        assert state["missing_files"]["count"] == 2
        assert state["missing_files"]["complete"]
        names = {row["name"] for row in state["missing_files"]["files"]}
        assert names == {"file-3.bin", "file-200.bin"}
        assert any(
            row["level"] == "warning" and "file-3.bin" in row["message"]
            for row in state["report"]
        )
    finally:
        await found.close()
        await dispose(replica, store)


@pytest.mark.asyncio
async def test_very_large_restore_leaves_part_of_the_check_for_later(
    tmp_path, monkeypatch
):
    _, store, remote, replica, config = setup(tmp_path)
    await replica._sync(config)
    found = discovering(replica, remote, monkeypatch)
    monkeypatch.setattr(replica_recovery, "RESTORE_CHECK_DOCUMENTS", 0)
    try:
        assert await found.discover_backup() is True
        await found.restore_discovered()
        await found._recover_copy(found.journal.get("recovery"))
        state = found.status()
        assert state["recovery_candidate"]["complete"]
        assert state["missing_files"]["complete"] is False
        assert not [call for call in remote.calls if call[0] == "check"]
        assert any("in the background" in row["message"] for row in state["report"])
    finally:
        await found.close()
        await dispose(replica, store)


@pytest.mark.asyncio
async def test_a_telegram_pause_during_the_file_check_does_not_hold_up_a_restore(
    tmp_path, monkeypatch
):
    _, store, remote, replica, config = setup(tmp_path)
    await replica._sync(config)
    found = discovering(replica, remote, monkeypatch)

    async def paused(self, channel, documents):
        raise ReplicaTransportError(
            "Telegram requested a pause.",
            "REPLICA_FLOOD_WAIT",
            retry_after=30,
            retryable=True,
        )

    monkeypatch.setattr(DiscoveryTransport, "unusable_documents", paused)
    try:
        assert await found.discover_backup() is True
        await found.restore_discovered()
        await found._recover_copy(found.journal.get("recovery"))
        state = found.status()
        assert state["phase"] == "restart_required"
        assert state["recovery_candidate"]["complete"]
        assert state["missing_files"]["complete"] is False
        assert any("in the background" in row["message"] for row in state["report"])
    finally:
        await found.close()
        await dispose(replica, store)


@pytest.mark.asyncio
async def test_a_failed_file_check_continues_where_it_stopped(tmp_path, monkeypatch):
    configured, store, remote, replica, config = setup(tmp_path)
    channel = configured.storage_channel
    for index in range(230):
        store.add_file("/", f"file-{index}.bin", 1000 + index, 1)
        remote.messages[channel, 1000 + index] = b"x"
    await replica._sync(config)
    found = discovering(replica, remote, monkeypatch)
    pages = staged_snapshot_store.StagedSnapshotStore.documents

    async def small_pages(self, staged, source, sequence=0):
        async for position, _, documents in pages(self, staged, source, sequence):
            for start in range(0, len(documents), 100):
                part = documents[start : start + 100]
                yield position - len(documents) + start + len(part), len(part), part

    monkeypatch.setattr(
        staged_snapshot_store.StagedSnapshotStore, "documents", small_pages
    )
    original = DiscoveryTransport.unusable_documents
    calls = []

    async def lose_the_connection_once(self, source, documents):
        calls.append([message for message, _ in documents])
        if len(calls) == 2:
            raise ReplicaTransportError(
                "Telegram did not answer.", "REPLICA_TIMEOUT", retryable=True
            )
        return await original(self, source, documents)

    monkeypatch.setattr(
        DiscoveryTransport, "unusable_documents", lose_the_connection_once
    )
    try:
        assert await found.discover_backup() is True
        await found.restore_discovered()
        with pytest.raises(ReplicaTransportError):
            await found._recover_copy(found.journal.get("recovery"))
        await found._recover_copy(found.journal.get("recovery"))
        assert calls[2] == calls[1], "The finished group is not read again"
        assert len(calls) == 4
        assert found.status()["missing_files"]["complete"]
    finally:
        await found.close()
        await dispose(replica, store)


@pytest.mark.asyncio
@pytest.mark.parametrize("backup_channel", ["reachable", "busy", "gone"])
async def test_one_click_restore_keeps_the_backup_channel_and_other_storage_bots(
    tmp_path, monkeypatch, backup_channel
):
    configured, store, remote, replica, config = setup(tmp_path)
    spare = "345678:" + "z" * 30
    replica.settings = replica._staged.settings = configured.model_copy(
        update={"bot_tokens_csv": SecretStr(f"{configured.bot_tokens[0]},{spare}")}
    )
    await replica._sync(config)
    copies = len([call for call in remote.calls if call[0] == "copy"])
    found = discovering(replica, remote, monkeypatch)
    found.settings = configured
    inspect = DiscoveryTransport.inspect

    async def limited(self, channel, **kwargs):
        if channel == BACKUP and backup_channel == "busy":
            raise ReplicaTransportError(
                "Telegram requested a pause.",
                "REPLICA_FLOOD_WAIT",
                retry_after=60,
                retryable=True,
            )
        return await inspect(self, channel, **kwargs)

    monkeypatch.setattr(DiscoveryTransport, "inspect", limited)
    if backup_channel == "gone":
        remote.unavailable.add(BACKUP)
    try:
        assert await found.discover_backup() is True
        await found.restore_discovered()
        await found._recover_copy(found.journal.get("recovery"))
        candidate = journal_record(found.journal, "candidate")
        assert candidate["credentials"]["bot_tokens"] == [
            configured.bot_tokens[0],
            spare,
        ]
        if backup_channel == "gone":
            assert "backup_config" not in candidate
            assert any(
                "Set up Channel Backup again" in row["message"]
                for row in found.status()["report"]
            )
            return
        assert candidate["backup_config"] == {"channel": BACKUP, "token": TOKEN}
        # The restored drive goes on with the copies that already exist.
        monkeypatch.setattr(DiscoveryTransport, "inspect", inspect)
        store.create_folder("/", "After the restore")
        for key in ("activation", "candidate", "recovery"):
            found.journal.set(key, None)
        found.update(phase="idle")
        found.runtime.store = store
        await found._sync(candidate["backup_config"])
        assert found.status()["protected_revision"] == store.revision
        assert len([call for call in remote.calls if call[0] == "copy"]) == copies
    finally:
        await found.close()
        await dispose(replica, store)


@pytest.mark.asyncio
async def test_discovery_flood_wait_stops_other_bots_and_keeps_retry_time(tmp_path):
    from tgdrive.settings.managed_settings import SettingsProblem

    configured, store, remote, replica, config = setup(tmp_path)
    try:
        await replica._sync(config)
        token = configured.bot_tokens[0]
        spare = "345678:" + "z" * 30
        replica.settings = configured.model_copy(
            update={"bot_tokens_csv": SecretStr(f"{token},{spare}")}
        )
        attempts = []

        class RateLimitedDiscovery(DiscoveryTransport):
            async def download(self, *args, **kwargs):
                attempts.append(self.token)
                if self.token == token:
                    raise ReplicaTransportError(
                        "Telegram requested a pause.",
                        "REPLICA_FLOOD_WAIT",
                        retry_after=120,
                    )
                return await super().download(*args, **kwargs)

        replica.factory = lambda settings, access: RateLimitedDiscovery(
            remote, settings, access
        )
        with pytest.raises(ReplicaTransportError, match="requested a pause") as paused:
            await replica.discover_backup()
        # The caller records it, as at startup.
        replica._record_failure(paused.value, startup_discovery=True)

        error = replica.status()["error"]
        assert error["code"] == "REPLICA_FLOOD_WAIT"
        assert error["retry_at"] > time.time()
        with pytest.raises(SettingsProblem, match="retry time") as skipped:
            await replica.discover_backup()
        replica._record_failure(skipped.value, startup_discovery=True)

        assert replica.status()["error"] == error
        assert replica.journal.get("candidate") is None
        assert attempts == [token]
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
async def test_discovery_keeps_observed_pin_when_another_bot_reports_no_pin(tmp_path):
    from pydantic import SecretStr

    configured, store, remote, replica, _ = setup(tmp_path)
    primary = configured.bot_tokens[0]
    spare = "345678:" + "z" * 30
    replica.settings = configured.model_copy(
        update={"bot_tokens_csv": SecretStr(f"{primary},{spare}")}
    )

    class ContradictoryProbe(DiscoveryTransport):
        async def pinned_message(self, channel, **kwargs):
            return 901 if self.token == primary else None

        async def download(self, *args, **kwargs):
            raise ReplicaTransportError(
                "The observed pin is unavailable.", "REPLICA_MESSAGE_MISSING"
            )

    replica.factory = lambda settings, token: ContradictoryProbe(
        remote, settings, token
    )
    try:
        with pytest.raises(ReplicaTransportError) as caught:
            await replica.discover_backup()
        assert caught.value.code == "REPLICA_MESSAGE_MISSING"
        assert replica.journal.get("candidate") is None
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
async def test_clean_startup_only_clears_errors_from_discovery(tmp_path):
    _, store, _, replica, _ = setup(tmp_path)
    failure = ReplicaTransportError("Channel access was lost.", "REPLICA_ACCESS")
    try:
        replica._record_failure(failure, startup_discovery=True)
        replica.clear_startup_discovery_failure()

        status = replica.status()
        assert status["phase"] == "disabled"
        assert status["error"] is None
        assert status["report"][-1]["message"] == "Channel access was lost."

        replica._record_failure(failure)
        current = replica.status()["error"]
        replica.clear_startup_discovery_failure()
        assert replica.status()["error"] == current
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
async def test_discovery_without_a_pin_starts_a_new_drive(tmp_path):
    _, store, remote, replica, _ = setup(tmp_path)
    replica.factory = lambda settings, token: DiscoveryTransport(
        remote, settings, token
    )
    try:
        assert await replica.discover_backup() is False
        assert replica.journal.get("candidate") is None
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
async def test_discovery_without_a_pin_requires_write_permissions(tmp_path):
    _, store, remote, replica, _ = setup(tmp_path)

    class ReadOnlyChannel(DiscoveryTransport):
        async def inspect(self, channel, *, writable=True):
            if writable:
                raise ReplicaTransportError(
                    "The bot cannot write to the storage channel.",
                    "REPLICA_PERMISSIONS",
                )
            return await super().inspect(channel, writable=False)

    replica.factory = lambda settings, token: ReadOnlyChannel(remote, settings, token)
    try:
        with pytest.raises(ReplicaTransportError) as caught:
            await replica.discover_backup()
        assert caught.value.code == "REPLICA_PERMISSIONS"
        assert replica.journal.get("candidate") is None
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
async def test_discovery_refuses_an_authenticated_backup_for_another_channel(tmp_path):
    from tgdrive.settings.managed_settings import SettingsProblem

    configured, store, remote, replica, config = setup(tmp_path)
    try:
        await replica._sync(config)
        source = configured.storage_channel
        unrelated = -1009999999999
        archive = remote.messages[source, remote.pins[source]]
        remote.pins[unrelated] = remote.new_message(unrelated, archive)
        replica.settings = configured.model_copy(update={"storage_channel": unrelated})
        replica.factory = lambda settings, token: DiscoveryTransport(
            remote, settings, token
        )

        with pytest.raises(SettingsProblem) as caught:
            await replica.discover_backup()
        assert caught.value.code == "REPLICA_SOURCE_MISMATCH"
        assert replica.journal.get("candidate") is None
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
async def test_discovery_refuses_to_initialize_with_an_unrecognized_pin(tmp_path):
    configured, store, remote, replica, _ = setup(tmp_path)
    channel = configured.storage_channel
    remote.pins[channel] = remote.new_message(channel, b"ordinary pinned document")

    class UnrecognizedPin(DiscoveryTransport):
        async def download(self, channel, message_id, destination, **kwargs):
            raise ReplicaTransportError(
                "The pinned message is not a TGDrive recovery checkpoint.",
                "REPLICA_DOCUMENT_TYPE",
            )

    replica.factory = lambda settings, token: UnrecognizedPin(remote, settings, token)
    before = dict(remote.messages)
    try:
        with pytest.raises(ReplicaTransportError) as caught:
            await replica.discover_backup()
        assert caught.value.code == "REPLICA_DOCUMENT_TYPE"
        assert replica.journal.get("candidate") is None
        assert remote.messages == before
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
async def test_discovery_refuses_a_backup_the_key_cannot_open(tmp_path):
    from tgdrive.settings.managed_settings import SettingsProblem

    configured, store, remote, replica, _ = setup(tmp_path)
    channel = configured.storage_channel
    remote.pins[channel] = remote.new_message(
        channel, b"TGDRIVE-BACKUP-2\n" + b"x" * 64
    )
    replica.factory = lambda settings, token: DiscoveryTransport(
        remote, settings, token
    )
    try:
        with pytest.raises(SettingsProblem) as caught:
            await replica.discover_backup()
        assert caught.value.code == "BACKUP_KEY_MISMATCH"
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
async def test_discovery_stops_at_real_legacy_drive_json_marker(tmp_path):
    from telethon import types

    from tgdrive.replication.replica_transport import ReplicaTransport

    configured, store, remote, replica, _config = setup(tmp_path)

    class LegacyPinned(DiscoveryTransport):
        async def download(
            self, channel, message_id, destination, *, outstanding_bytes=0
        ):
            ReplicaTransport._capsule(
                SimpleNamespace(
                    size=123,
                    attributes=[types.DocumentAttributeFilename("drive.json")],
                )
            )

    replica.factory = lambda settings, token: LegacyPinned(remote, settings, token)
    remote.pins[configured.storage_channel] = 901
    before = dict(remote.messages)
    try:
        with pytest.raises(ReplicaTransportError) as error:
            await replica.discover_backup()
        assert error.value.code == "LEGACY_BACKUP_REQUIRES_UPGRADE"
        replica._record_failure(error.value, startup_discovery=True)
        assert replica.status()["error"]["code"] == error.value.code
        assert replica.backup_search_pause() is None, "Only the owner can help"
        assert replica.journal.get("candidate") is None
        assert remote.messages == before
        assert not list(configured.resolved_data_dir.glob(".replica-discover-*"))
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
@pytest.mark.parametrize("entrypoint", ["file", "remote", "discovery"])
@pytest.mark.parametrize(
    ("failure", "code", "status"),
    [
        ("resource", "ACTIVATION_RESOURCE_LIMIT", 409),
        ("malformed", "RECOVERY_FILE_INVALID", 422),
        ("newer", "RECOVERY_FILE_NEWER", 409),
        ("truncated", "RECOVERY_FILE_INVALID", 422),
        ("wrong_key", "BACKUP_KEY_MISMATCH", 409),
    ],
)
async def test_recovery_admission_keeps_authenticated_resource_and_key_errors_distinct(
    tmp_path, monkeypatch, entrypoint, failure, code, status
):
    import secrets
    import zlib

    from bson import json_util
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    from tgdrive.recovery.recovery_file import MAGIC
    from tgdrive.recovery.snapshot_stream import decrypt_snapshot
    from tgdrive.replication.replica_state import atomic_private
    from tgdrive.settings.managed_settings import SettingsProblem

    configured, store, remote, replica, config = setup(tmp_path)
    try:
        await replica._sync(config)
        before = store.export()
        confirmed = replica.journal.get("restore_point")
        assert isinstance(confirmed, dict)
        plaintext = tmp_path / "fixture.json"
        decrypt_snapshot(
            replica.backup_file(),
            plaintext,
            replica.key(),
            configured,
            max_expanded_bytes=None,
        )
        payload = json_util.loads(plaintext.read_text())
        if failure == "resource":
            monkeypatch.setattr(
                "tgdrive.recovery.staged_snapshot.MAX_VALUE_ITEMS", 65_536
            )
            payload["database"]["identities"] = [
                {"_id": "too-many-items", "values": [{}] * 65_537}
            ]
        elif failure == "malformed":
            payload["complete"] = False
        elif failure == "newer":
            payload["version"] = 99
        nonce = secrets.token_bytes(12)
        key = bytes.fromhex("f" * 64 if failure == "wrong_key" else replica.key())
        content = (
            MAGIC
            + nonce
            + AESGCM(key).encrypt(
                nonce, zlib.compress(json_util.dumps(payload).encode()), MAGIC
            )
        )
        if failure == "truncated":
            content = MAGIC + b"incomplete"
        archive = tmp_path / "refused.tgdb"
        atomic_private(archive, content)
        instances = len(remote.instances)
        with pytest.raises(SettingsProblem) as error:
            if entrypoint == "file":
                await replica.inspect_file(archive, replica.key())
            elif entrypoint == "remote":
                remote.messages[BACKUP, remote.pins[BACKUP]] = content
                await replica.inspect_recovery(BACKUP, TOKEN, replica.key())
            else:
                remote.messages[
                    configured.storage_channel, remote.pins[configured.storage_channel]
                ] = content
                replica.factory = lambda settings, token: DiscoveryTransport(
                    remote, settings, token
                )
                await replica.discover_backup()
        assert error.value.code == code
        assert error.value.status == status
        if entrypoint == "file":
            assert len(remote.instances) == instances
        replica._record_failure(error.value)
        assert replica.status()["error"]["code"] == code
        assert replica.journal.get("restore_point") == confirmed
        assert replica.journal.get("candidate") is None
        assert store.export() == before
        assert archive.read_bytes() == content
        staging = configured.resolved_data_dir / "recovery-staging"
        assert not list(staging.glob("*"))
    finally:
        await dispose(replica, store)
