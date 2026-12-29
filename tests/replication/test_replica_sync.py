"""Backup sync, copying, batching, publication, and local archive retention."""

from __future__ import annotations

import asyncio
import hashlib
import threading
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from pydantic import SecretStr

from tests.replication._replica_helpers import (
    BACKUP,
    REPLACEMENT,
    TOKEN,
    Transport,
    dispose,
    journal_record,
    remote_bundle,
    setup,
    wait_for_phase,
)
from tests.replication._replica_helpers import replica_backend as replica_backend
from tgdrive.recovery.channel_pins import open_conflicts
from tgdrive.recovery.recovery_file import (
    decode_recovery_file as decode_bundle,
)
from tgdrive.recovery.schedule import QUIET_START_SECONDS
from tgdrive.recovery.staged_snapshot import is_missing_message
from tgdrive.replication import replica as replica_module
from tgdrive.replication.replica import ChannelReplica
from tgdrive.replication.replica_state import files_in, parts_in
from tgdrive.replication.replica_transport import ReplicaTransportError
from tgdrive.settings.managed_settings import SettingsProblem
from tgdrive.storage.mongo import for_directory
from tgdrive.storage.mongo_store import MongoStore

pytestmark = pytest.mark.usefixtures("replica_backend")


def test_local_archive_selection_keeps_unverified_and_older_retained_files(tmp_path):
    configured, store, _remote, replica, _ = setup(tmp_path)
    directory = configured.resolved_cache_dir / "mongo-backups"
    directory.mkdir(parents=True)
    path = directory / "retained.tgdb"
    path.write_bytes(b"retained encrypted archive")
    path.chmod(0o600)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    rows = [
        {"id": "pending", "status": "pending", "created_at": "2026-11-07T12:00:00Z"},
        {"id": "missing", "status": "confirmed", "created_at": "2026-11-07T11:00:00Z"},
        {
            "id": "retained",
            "status": "unverified",
            "created_at": "2026-11-07T10:00:00Z",
            "sha256": digest,
        },
    ]
    replica.runtime.backup = SimpleNamespace(
        latest_history=lambda: rows[:1], local_archives=lambda: iter(rows)
    )
    try:
        assert replica.backup_file() == path
        assert replica.status()["backup_file_available"]
        assert replica.recovery_file() == path
        path.write_bytes(b"changed archive")
        from tgdrive.settings.managed_settings import SettingsProblem

        with pytest.raises(SettingsProblem, match="changed") as error:
            replica.recovery_file()
        assert error.value.status == 409
        path.unlink()
        assert replica.backup_file() is None
        assert not replica.status()["backup_file_available"]
    finally:
        store.close()


@pytest.mark.parametrize(
    "kind", ["missing", "permissions", "symlink", "directory", "fifo"]
)
def test_local_archive_open_failures_are_structured(tmp_path, monkeypatch, kind):
    from tgdrive.settings.managed_settings import SettingsProblem

    _configured, store, _remote, replica, _ = setup(tmp_path)
    path = tmp_path / "saved.tgdb"
    path.write_bytes(b"saved archive")
    path.chmod(0o600)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    if kind == "permissions":
        path.chmod(0o644)
    elif kind == "symlink":
        target = tmp_path / "target.tgdb"
        path.rename(target)
        path.symlink_to(target)
    elif kind == "directory":
        path.unlink()
        path.mkdir()
    elif kind == "fifo":
        import os

        path.unlink()
        os.mkfifo(path)

    def selection():
        if kind == "missing":
            path.unlink()
        return path, digest

    monkeypatch.setattr(replica, "_backup_selection", selection)
    try:
        with pytest.raises(SettingsProblem) as error:
            replica.recovery_file()
        assert error.value.status == (404 if kind == "missing" else 409)
    finally:
        store.close()


def test_verified_archive_descriptor_survives_retention_unlink(tmp_path, monkeypatch):
    _configured, store, _remote, replica, _ = setup(tmp_path)
    path = tmp_path / "retained.tgdb"
    path.write_bytes(b"verified encrypted archive")
    path.chmod(0o600)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    monkeypatch.setattr(replica, "_backup_selection", lambda: (path, digest))
    try:
        selected, source = replica.open_recovery_file()
        try:
            assert selected == path and source.tell() == 0
            path.unlink()
            assert source.read() == b"verified encrypted archive"
        finally:
            source.close()
        assert source.closed
    finally:
        store.close()


@pytest.mark.asyncio
async def test_v2_restore_point_publishes_one_self_contained_file_per_channel(
    tmp_path,
    monkeypatch,
):
    from tgdrive.recovery.recovery_file import snapshot_catalog

    configured, store, remote, replica, config = setup(tmp_path)
    before = store.export()
    try:
        await replica._sync(config)
        published = [call for call in remote.calls if call[0] == "publish"]
        assert len(published) == 2
        assert {call[1] for call in published} == {configured.storage_channel, BACKUP}
        point = replica.journal.get("restore_point")
        assert isinstance(point, dict)
        assert point["format_version"] == 2
        original = remote.messages[
            configured.storage_channel, point["source_message_id"]
        ]
        assert original == remote.messages[BACKUP, point["backup_message_id"]]
        decoded = decode_bundle(original, replica.key())
        assert decoded["version"] == 2
        assert snapshot_catalog(decoded["database"]) == (
            before | {"backed_up_revision": before["revision"]}
        )
        assert decoded["recovery_token"] == TOKEN
        archive = replica.backup_file()
        assert archive is not None and archive.read_bytes() == original
        assert store.export() == before
        assert replica.status()["phase"] == "protected"
        store.create_folder("/", "Next restore point")
        await replica._sync(config)
        assert len([call for call in remote.calls if call[0] == "publish"]) == 4
        assert len([call for call in remote.calls if call[0] == "copy"]) == 1
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
async def test_v2_local_retention_waits_for_confirmation_and_preserves_pending_files(
    tmp_path,
    monkeypatch,
):
    from tgdrive.replication.replica_state import atomic_private

    configured, store, remote, replica, config = setup(tmp_path)
    try:
        await replica._sync(config)
        previous = replica.backup_file()
        assert previous is not None
        point = replica.journal.get("restore_point")
        assert isinstance(point, dict)
        remote_content = remote.messages[BACKUP, point["backup_message_id"]]
        pending = previous.parent / (("f" * 64) + ".tgdb")
        atomic_private(pending, b"unconfirmed recovery bytes")
        store.create_folder("/", "Next generation")
        remote.publish_error_channel = configured.storage_channel
        with pytest.raises(ReplicaTransportError):
            await replica._sync(config)
        assert previous.is_file()
        assert replica.backup_file() == previous
        assert pending.read_bytes() == b"unconfirmed recovery bytes"
        remote.publish_error_channel = None
        await replica._sync(config)
        assert replica.backup_file() != previous
        archive = replica.backup_file()
        assert archive is not None and archive.is_file()
        assert not previous.exists()
        assert pending.read_bytes() == b"unconfirmed recovery bytes"
        assert remote.messages[BACKUP, point["backup_message_id"]] == remote_content
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "empty,multipart", [(True, False), (False, False), (False, True)]
)
async def test_existing_or_empty_catalog_gets_independent_complete_recovery_bundle(
    tmp_path, empty, multipart
):
    configured, store, remote, replica, config = setup(
        tmp_path, empty=empty, multipart=multipart
    )
    before = store.export()
    try:
        await replica._sync(config)
        assert replica.status()["protected_revision"] == store.revision
        bundle = remote_bundle(remote, replica)
        assert bundle["catalog"] == before | {"backed_up_revision": before["revision"]}
        restored = bundle["replica_catalog"]
        assert restored["storage_channel_id"] == BACKUP
        assert restored["drive_id"] == store.drive_id
        assert restored["shares"] == before["shares"]
        assert restored["operations"] == restored["deletions"] == []
        old_files, new_files = list(files_in(before)), list(files_in(restored))
        assert len(old_files) == len(new_files)
        for old, new in zip(old_files, new_files, strict=True):
            assert old["id"] == new["id"] and old["starred"] == new["starred"]
            for original, copied in zip(parts_in(old), parts_in(new), strict=True):
                assert original["message_id"] != copied["message_id"]
                assert (
                    remote.messages[configured.storage_channel, original["message_id"]]
                    == remote.messages[BACKUP, copied["message_id"]]
                )
        assert store.export() == before, (
            "Replication cannot mutate live source metadata"
        )
        assert all(instance.closed for instance in remote.instances)
        # The same encrypted backup is pinned in main, so restore needs only env.
        main = configured.storage_channel
        assert (
            remote.messages[main, remote.pins[main]]
            == remote.messages[BACKUP, remote.pins[BACKUP]]
        )
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
async def test_response_loss_preserves_intent_and_reuses_operation_after_restart(
    tmp_path,
):
    configured, store, remote, replica, config = setup(tmp_path)
    try:
        remote.lose_response = True
        with pytest.raises(ReplicaTransportError):
            await replica._sync(config)
        original = next(call for call in remote.calls if call[0] == "copy")
        assert replica.journal.get("job")
        assert not remote.pins
        await replica.close()
        replica = ChannelReplica(
            configured,
            SimpleNamespace(
                store=store, mongo=for_directory(configured.resolved_data_dir)
            ),
            transport_factory=remote.factory,
        )
        await replica._sync(config)
        attempts = [call for call in remote.calls if call[0] == "copy"]
        assert attempts == [original, original]
        assert (
            len([key for key in remote.messages if key[0] == BACKUP]) == 2
        )  # payload + capsule
        assert replica.status()["protected_revision"] == store.revision
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
async def test_pause_mid_copy_resumes_confirmed_parts_without_resending(tmp_path):
    configured, store, remote, replica, config = setup(tmp_path, multipart=True)
    try:
        remote.after_copy = lambda: replica.update(phase="paused")
        await replica._sync(config)
        assert replica.status()["phase"] == "paused"
        assert replica.status()["done_parts"] == 1 and not remote.pins
        await replica.close()
        replica = ChannelReplica(
            configured,
            SimpleNamespace(
                store=store, mongo=for_directory(configured.resolved_data_dir)
            ),
            transport_factory=remote.factory,
        )
        assert replica.status()["phase"] == "paused"
        replica.update(phase="idle")  # Explicitly resume the saved paused job.
        await replica._sync(config)
        assert [call[2] for call in remote.calls if call[0] == "copy"] == [77, 78]
        assert replica.status()["done_parts"] == 2
        assert remote_bundle(remote, replica)["complete"]
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
async def test_missing_source_part_is_listed_and_every_other_file_is_protected(
    tmp_path,
):
    configured, store, remote, replica, config = setup(tmp_path, multipart=True)
    try:
        store.add_file("/", "good.bin", 90, 4)
        remote.messages[configured.storage_channel, 90] = b"good"
        remote.messages.pop((configured.storage_channel, 78))
        await replica._sync(config)

        state = replica.status()
        assert state["phase"] == "protected"
        assert state["protected_revision"] == store.revision
        assert state["uncopied_files"]["count"] == 1
        [lost] = state["uncopied_files"]["files"]
        assert (lost["name"], lost["reason"]) == ("split.bin", "missing")
        assert state["report"][-1]["level"] == "warning"
        assert "1 file is missing" in state["report"][-1]["message"]

        archive = replica.backup_file()
        assert archive is not None
        bundle = replica._read_bundle(archive, replica.key())
        staged = replica._open_staged(bundle)
        assert list(staged.missing()) == [78]
        assert {source for source, _ in staged.copied()} == {77, 90}
        rows = {row["name"]: row for row in staged.nodes(BACKUP)}
        assert remote.messages[BACKUP, rows["good.bin"]["message_id"]] == b"good"
        parts = [part["message_id"] for part in rows["split.bin"]["parts"]]
        assert remote.messages[BACKUP, parts[0]] == b"abc"
        assert is_missing_message(parts[1])

        # The next cycle neither fails nor sends the good parts again.
        remote.calls.clear()
        store.create_folder("/", "Next revision")
        await replica._sync(config)
        assert not [call for call in remote.calls if call[0] == "copy"]
        assert replica.status()["protected_revision"] == store.revision
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
async def test_missing_preview_is_left_out_without_listing_its_file(tmp_path):
    _, store, remote, replica, config = setup(tmp_path)
    try:
        path = store.resolve_id(next(files_in(store.export()))["id"])
        store.set_file_previews(
            path, thumbnail={"message_id": 80, "size": 5, "sha256": "d" * 64}
        )
        await replica._sync(config)
        assert replica.status()["uncopied_files"] is None
        archive = replica.backup_file()
        assert archive is not None
        staged = replica._open_staged(replica._read_bundle(archive, replica.key()))
        assert list(staged.missing()) == [80]
        [row] = [row for row in staged.nodes(BACKUP) if row["kind"] == "file"]
        assert "thumbnail" not in row
        assert remote.messages[BACKUP, row["message_id"]] == b"abc"
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
@pytest.mark.parametrize("lost_unverified_part", [False, True])
async def test_interrupted_group_resumes_without_sending_known_copies_again(
    tmp_path, lost_unverified_part
):
    _, store, remote, replica, config = setup(tmp_path, empty=True)
    for index in range(35):
        identity = 77 + index
        store.add_file("/", f"file-{index}.bin", identity, 1)
        remote.messages[replica.settings.storage_channel, identity] = b"x"

    async def stop_after_29():
        if len(remote.receipts) == 29:
            remote.copy_error = ReplicaTransportError(
                "Wait for Telegram.",
                "REPLICA_FLOOD_WAIT",
                retry_after=20,
                retryable=True,
            )
        else:
            remote.after_copy = stop_after_29

    remote.after_copy = stop_after_29
    try:
        with pytest.raises(ReplicaTransportError):
            await replica._sync(config)
        assert replica.status()["done_parts"] == 25, "Only checked copies count"
        assert not remote.pins
        if lost_unverified_part:
            message = list(remote.receipts.values())[27]
            remote.messages.pop((BACKUP, message))
        remote.copy_error = None
        remote.calls.clear()
        await replica._sync(config)
        copies = [call for call in remote.calls if call[0] == "copy"]
        assert len(copies) == (7 if lost_unverified_part else 6)
        assert replica.status()["phase"] == "protected"
        assert replica.status()["done_files"] == 35
        archive = replica.backup_file()
        assert archive is not None
        staged = replica._open_staged(replica._read_bundle(archive, replica.key()))
        assert all(
            remote.messages[BACKUP, destination] == b"x"
            for _, destination in staged.copied()
        )
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
async def test_later_cycles_read_the_journal_once_and_trust_confirmed_copies(
    tmp_path, monkeypatch
):
    _, store, remote, replica, config = setup(tmp_path, empty=True)
    for index in range(60):
        identity = 77 + index
        store.add_file("/", f"file-{index}.bin", identity, 1)
        remote.messages[replica.settings.storage_channel, identity] = b"x"
    try:
        await replica._sync(config)
        store.create_folder("/", "Next snapshot")
        remote.calls.clear()
        copies = replica.runtime.mongo.db.replica_copies
        find, reads = copies.find, []

        def counted(query=None, *args, **kwargs):
            reads.append(query)
            return find(query, *args, **kwargs)

        monkeypatch.setattr(copies, "find", counted)
        await replica._sync(config)
        # Besides this one read, only the two published files look up their send ID.
        assert len([row for row in reads if isinstance(row["_id"], dict)]) == 1
        assert {
            row["_id"].partition(":")[0] for row in reads if isinstance(row["_id"], str)
        } == {"bundle"}
        assert not [call for call in remote.calls if call[0] in {"copy", "check"}]
        assert replica.status()["phase"] == "protected"
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
async def test_send_id_that_stays_in_flight_is_replaced_after_several_tries(tmp_path):
    from telethon.errors import RandomIdDuplicateError

    from tgdrive.replication.replica_transport import _provider_error
    from tgdrive.replication.staged_snapshot_store import MAX_DUPLICATE_TRIES

    _, store, remote, replica, config = setup(tmp_path)
    original = Transport.copy_many
    stuck: list[int] = []

    async def copy_many(self, source, destination, requests, outcome, **kwargs):
        if not stuck or requests[0].random_id == stuck[0]:
            stuck.append(requests[0].random_id)
            outcome.in_flight.add(requests[0].message_id)
            raise _provider_error(RandomIdDuplicateError(request=None))
        await original(self, source, destination, requests, outcome, **kwargs)

    try:
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(Transport, "copy_many", copy_many)
            for _ in range(MAX_DUPLICATE_TRIES):
                with pytest.raises(ReplicaTransportError) as error:
                    await replica._sync(config)
                assert error.value.code == "REPLICA_IN_FLIGHT"
            await replica._sync(config)
        assert len(set(stuck)) == 1 and len(stuck) == MAX_DUPLICATE_TRIES
        assert replica.status()["phase"] == "protected"
        assert remote.pins[BACKUP]
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
async def test_catalog_change_during_copy_reports_pending_revision_and_catches_up(
    tmp_path,
):
    _, store, remote, replica, config = setup(tmp_path)
    try:
        revision = store.revision
        remote.after_copy = lambda: store.create_folder("/", "Created during backup")
        await replica._sync(config)
        assert replica.status()["protected_revision"] == revision
        assert replica.status()["pending_revision"] == 1
        first = remote_bundle(remote, replica)
        assert first["catalog"]["revision"] == revision
        await replica._sync(config)
        assert replica.status()["protected_revision"] == store.revision
        assert replica.status()["pending_revision"] == 0
        assert len([call for call in remote.calls if call[0] == "copy"]) == 1
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
async def test_primary_lost_at_second_publish_retains_recoverable_backup_and_old_status(
    tmp_path,
):
    configured, store, remote, replica, config = setup(tmp_path)
    try:
        await replica._sync(config)
        old = replica.journal.get("restore_point")
        assert isinstance(old, dict)
        store.create_folder("/", "After previous restore point")
        remote.publish_error_channel = configured.storage_channel
        with pytest.raises(ReplicaTransportError):
            await replica._sync(config)
        assert replica.journal.get("restore_point") == old
        assert replica.status()["protected_revision"] == old["revision"]
        assert remote_bundle(remote, replica)["catalog"]["revision"] == store.revision
        assert remote_bundle(remote, replica)["complete"]
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
async def test_replacement_target_uses_new_intent_and_retains_old_backup(tmp_path):
    _, store, remote, replica, config = setup(tmp_path)
    try:
        await replica._sync(config)
        old_pin = remote.pins[BACKUP]
        config = dict(config, channel=REPLACEMENT)
        replica.journal.set("config", config)
        replica.journal.set("job", None)
        replica.update(protected_revision=0)
        await replica._sync(config)
        assert remote.pins[BACKUP] == old_pin
        assert REPLACEMENT in remote.pins
        attempts = [call for call in remote.calls if call[0] == "copy"]
        assert [call[3] for call in attempts] == [BACKUP, REPLACEMENT]
        assert attempts[0][4] != attempts[1][4]
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
async def test_pause_during_final_part_does_not_publish_or_claim_protection(tmp_path):
    _, store, remote, replica, config = setup(tmp_path)
    try:
        remote.after_copy = lambda: replica.update(phase="paused")
        await replica._sync(config)
        assert replica.status()["phase"] == "paused"
        assert not remote.pins
        assert replica.status()["protected_revision"] == 0
        replica.update(phase="idle")
        await replica._sync(config)
        assert replica.status()["protected_revision"] == store.revision
        assert len([call for call in remote.calls if call[0] == "copy"]) == 1
    finally:
        await dispose(replica, store)


def forget_backup_channel(replica):
    """The drive lost its backup settings, for example by an older restore."""
    for name in ("config", "restore_point", "status", "backup_file"):
        replica.journal.set(name, None if name == "backup_file" else {})
    replica.runtime.mongo.db.replica_copies.delete_many({})


@pytest.mark.asyncio
@pytest.mark.parametrize("where", ["main", "backup"])
@pytest.mark.parametrize(
    "pinned", ["newer", "other drive", "other server", "older", "picture"]
)
async def test_backup_cycle_never_hides_a_backup_it_did_not_make(
    tmp_path, monkeypatch, where, pinned
):
    """A second installation, or an old copy of the database, uses the channels."""
    configured, store, remote, replica, config = setup(tmp_path)
    channel = configured.storage_channel if where == "main" else BACKUP
    db = replica.runtime.mongo.db
    try:
        await replica._sync(config)
        content = remote.messages[BACKUP, remote.pins[BACKUP]]
        other = b"{picture" if pinned == "picture" else content
        remote.pins[channel] = foreign = remote.new_message(channel, other)
        change = {"newer": -5, "older": 5, "other drive": 5}.get(pinned, 1)
        db.catalog.update_one({}, {"$inc": {"revision": change}})
        if pinned == "other server":
            # Older than this drive, but sent after its newest backup.
            db.replica_copies.delete_many({})
        if pinned == "other drive":
            db.catalog.update_one({}, {"$set": {"drive_id": "another-drive"}})
        store.close()
        replica.runtime.store = store = MongoStore(replica.runtime.mongo)
        if pinned in {"older", "picture"}:
            await replica._sync(config)
            assert remote.pins[channel] != foreign
            assert replica.status()["protected_revision"] == store.revision
            return
        point = replica.status()["restore_point"]
        with pytest.raises(SettingsProblem, match="second installation") as error:
            await replica._sync(config)
        replica._record_failure(error.value)
        assert replica.status()["phase"] == "error", "Only the owner can decide"
        assert remote.pins[channel] == foreign
        assert replica.status()["restore_point"] == point
        assert not list(replica.directory.glob(".replica-own-*"))
        [conflict] = open_conflicts(replica.journal.get("pin_conflicts"))
        assert conflict["message_id"] == foreign and conflict["channel"] == where
        assert conflict["same_drive"] == (pinned != "other drive")
        assert conflict["files"] == 1 and conflict["created_at"]
        assert not replica.pins.approve([foreign + 1]), "Not what the owner saw"
        assert replica.pins.approve([foreign])
        monkeypatch.setattr(replica, "start", lambda: None)
        await replica.action("retry")
        await replica._pass()
        assert replica.status()["phase"] == "protected"
        assert remote.pins[channel] > foreign
        assert not replica.journal.get("pin_conflicts")
        assert (channel, foreign) in remote.messages, "Nothing is deleted"
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "code",
    [
        "LEGACY_BACKUP_REQUIRES_UPGRADE",
        "REPLICA_DOCUMENT_MISSING",
        "REPLICA_MESSAGE_MISSING",
        "REPLICA_UNAVAILABLE",
    ],
)
async def test_pin_that_is_no_backup_does_not_block_the_cycle(
    tmp_path, monkeypatch, code
):
    _, store, remote, replica, config = setup(tmp_path)
    foreign = remote.new_message(BACKUP, b"text")
    remote.pins[BACKUP] = foreign

    async def download(*_args, **_kwargs):
        raise ReplicaTransportError("Synthetic", code, retryable=code[-4:] == "ABLE")

    monkeypatch.setattr(Transport, "download", download)
    try:
        if code == "REPLICA_UNAVAILABLE":
            with pytest.raises(ReplicaTransportError):
                await replica._sync(config)
            assert remote.pins[BACKUP] == foreign
        else:
            await replica._sync(config)
            assert remote.pins[BACKUP] != foreign
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
async def test_pause_between_backups_follows_their_work(tmp_path, monkeypatch):
    _, store, remote, replica, config = setup(tmp_path)
    tick = 0.0
    replica._schedule._clock = lambda: tick

    def timed(function, *args, **kwargs):
        return function(*args, **kwargs), 1.0

    monkeypatch.setattr(replica_module, "timed", timed)
    try:
        await replica._sync(config)
        assert replica.status()["work_seconds"] >= 2
        replica.update(work_seconds=1000.0)

        def saved(hours):
            moment = datetime.fromtimestamp(time.time() - hours * 3600, UTC)
            replica.update(last_success_at=moment.isoformat())

        store.create_folder("/", "New")
        saved(5)
        assert not replica._backup_due()
        tick += 2 * 60 * 60
        assert not replica._backup_due()

        # The hourly check of the last restore point must not make a new one.
        replica.update(checked_at=0)
        assert replica._due()
        remote.calls.clear()
        await replica._pass()
        status = replica.status()
        assert status["phase"] == "protected" and status["pending_revision"] == 1
        assert [call[0] for call in remote.calls] == ["verify"]
        assert not replica._due()

        saved(6)
        assert replica._backup_due()
        replica.update(work_seconds=1_000_000.0)
        assert not replica._backup_due()
        saved(25)
        assert replica._backup_due(), "A day is the longest pause"
        saved(1)
        assert not replica._backup_due()
        assert await replica.back_up_now()
        assert replica.status()["pending_revision"] == 0
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
async def test_requested_backup_that_failed_is_repeated_without_a_pause(
    tmp_path, monkeypatch
):
    _, store, _, replica, config = setup(tmp_path)
    try:
        await replica._sync(config)
        store.create_folder("/", "New")
        assert not replica._backup_due()
        with monkeypatch.context() as patch:
            patch.setattr(replica, "_capture", Mock(side_effect=OSError("synthetic")))
            assert not await replica.back_up_now()
        assert replica.status()["error"]
        assert replica._backup_due()
        replica.update(error=None)
        await replica._pass()
        assert replica.status()["pending_revision"] == 0
        assert not replica._backup_due()
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
async def test_requested_backup_holds_changes_made_during_an_earlier_one(
    tmp_path, monkeypatch
):
    """The answer also does not wait for the slow check of older copies."""
    _, store, _, replica, config = setup(tmp_path)
    capture = replica._capture
    captured, release = threading.Event(), threading.Event()
    looking = asyncio.Event()

    def slow_capture(**options):
        job = capture(**options)
        captured.set()
        assert release.wait(5)
        return job

    async def check_older_copies(*_args):
        if replica._answered == 2:
            looking.set()
            await asyncio.Event().wait()

    try:
        await replica._sync(config)
        monkeypatch.setattr(replica, "_capture", slow_capture)
        monkeypatch.setattr(replica, "_check_saved_copies", check_older_copies)
        first = asyncio.create_task(replica.back_up_now())
        assert await asyncio.to_thread(captured.wait, 5)
        store.create_folder("/", "Too late for the first snapshot")
        second = asyncio.create_task(replica.back_up_now())
        await asyncio.sleep(0.05)
        release.set()
        assert await asyncio.wait_for(first, 5)
        assert await asyncio.wait_for(second, 5)
        assert replica.status()["pending_revision"] == 0
        await asyncio.wait_for(looking.wait(), 5)
    finally:
        release.set()
        await dispose(replica, store)


@pytest.mark.asyncio
async def test_requested_backup_does_not_ask_telegram_during_a_wait(tmp_path):
    _, store, remote, replica, config = setup(tmp_path)
    try:
        await replica._sync(config)
        remote.calls.clear()
        opened = len(remote.instances)
        replica.update(
            phase="waiting",
            error={"code": "REPLICA_FLOOD_WAIT", "retry_at": time.time() + 3600},
        )
        assert not await replica.back_up_now()
        await replica._pass()
        assert not remote.calls and len(remote.instances) == opened
        # The channel makes the restore point that was asked for once it may.
        replica.update(error={"retry_at": time.time() - 1})
        await replica._pass()
        assert replica.status()["phase"] == "protected"
        assert not replica._backup_due()
        assert remote.calls
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
@pytest.mark.parametrize("wake", ["sync", "resume", "restore"])
async def test_start_stays_quiet_unless_the_owner_asks(tmp_path, wake):
    _, store, remote, replica, _ = setup(tmp_path)
    try:
        assert replica._due()
        replica.start(after=QUIET_START_SECONDS)
        await asyncio.sleep(0.05)
        assert not replica._due() and not remote.instances
        if wake == "restore":
            with replica.journal.lock:
                replica.journal.set("recovery", {"target": -1, "target_token": "x"})
                assert replica._due(), "A restore that was started goes on at once"
                replica.journal.set("recovery", None)
        else:
            await replica.action(wake)
            await wait_for_phase(replica, "protected")
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
async def test_copy_that_disappeared_later_is_found_and_copied_again(
    tmp_path, monkeypatch
):
    """Backups trust confirmed copies, so a slow check looks at them again."""
    _, store, remote, replica, config = setup(tmp_path, multipart=True)
    monkeypatch.setattr(replica_module, "COPIES_PER_CHECK", 1)
    try:
        await replica._sync(config)
        saved = journal_record(replica.journal, "copy_check")
        copies = [row["message_id"] for row in replica.journal.copies(saved["prefix"])]
        replica.journal.set("copy_check", {"prefix": saved["prefix"]})
        lost = max(copies)
        del remote.messages[BACKUP, lost]
        remote.calls.clear()
        # The first hourly check looks at one copy, the next one at the other.
        for found in (False, True):
            replica.update(checked_at=0)
            await replica._sync(config)
            assert replica.status()["recopy"] is found
        status = replica.status()
        assert status["recopy"] and "gone from the backup" in str(status["report"])
        assert not [call for call in remote.calls if call[0] == "copy"]

        assert replica._due()
        await replica._sync(config)
        assert len([call for call in remote.calls if call[0] == "copy"]) == 1
        bundle = remote_bundle(remote, replica)
        for node in files_in(bundle["replica_catalog"]):
            for part in parts_in(node):
                assert (BACKUP, part["message_id"]) in remote.messages
        assert not replica.status()["recopy"]
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
async def test_finished_check_of_copies_rests_for_a_week(tmp_path, monkeypatch):
    _, store, remote, replica, config = setup(tmp_path)
    try:
        # The first copies were all confirmed, so the first round starts later.
        await replica._sync(config)
        replica.update(checked_at=0)
        await replica._sync(config)
        assert not [call for call in remote.calls if call[0] == "check"]
        saved = journal_record(replica.journal, "copy_check")
        replica.journal.set("copy_check", saved | {"finished_at": 1.0})
        replica.update(checked_at=0)
        await replica._sync(config)
        assert [call for call in remote.calls if call[0] == "check"]
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
async def test_own_backup_channel_is_connected_again_without_new_copies(
    tmp_path, monkeypatch
):
    configured, store, remote, replica, config = setup(tmp_path, multipart=True)
    monkeypatch.setattr(replica, "start", lambda: None)
    try:
        await replica._sync(config)
        forget_backup_channel(replica)
        store.add_file("/", "newer.txt", 88, 4)
        remote.messages[configured.storage_channel, 88] = b"next"
        remote.calls.clear()

        status = await replica.configure(BACKUP, TOKEN, True)
        assert status["enabled"] and "used again" in status["report"][-1]["message"]
        assert not list(replica.directory.glob(".replica-own-*"))
        assert not list((replica.directory / "recovery-staging").glob("*"))
        await replica._sync(replica.journal.get("config"))
        copied = [call[2] for call in remote.calls if call[0] == "copy"]
        assert copied == [88]
        assert replica.status()["restore_point"]["revision"] == store.revision
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
@pytest.mark.parametrize("pinned", ["newer", "other drive", "other key", "picture"])
async def test_backup_channel_with_something_else_pinned_is_refused(
    tmp_path, monkeypatch, pinned
):
    _, store, remote, replica, config = setup(tmp_path)
    monkeypatch.setattr(replica, "start", lambda: None)
    try:
        await replica._sync(config)
        forget_backup_channel(replica)
        catalog = replica.runtime.mongo.db.catalog
        if pinned == "newer":
            catalog.update_one({}, {"$inc": {"revision": -1}})
            store.close()
            replica.runtime.store = store = MongoStore(replica.runtime.mongo)
        elif pinned == "other drive":
            catalog.update_one({}, {"$set": {"drive_id": "another-drive"}})
            store.close()
            replica.runtime.store = store = MongoStore(replica.runtime.mongo)
        elif pinned == "other key":
            monkeypatch.setattr(replica, "key", lambda: "c2" * 32)
        else:
            remote.messages[BACKUP, remote.pins[BACKUP]] = b"{picture"
        before = dict(remote.pins)
        with pytest.raises(SettingsProblem, match="already has a pinned message"):
            await replica.configure(BACKUP, TOKEN, True)
        assert replica.journal.get("config") == {} and remote.pins == before
        assert not list(replica.directory.glob(".replica-own-*"))
        assert not list((replica.directory / "recovery-staging").glob("*"))
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
async def test_configure_refuses_destination_with_foreign_pinned_checkpoint(tmp_path):
    _, store, remote, replica, _config = setup(tmp_path)
    try:
        remote.pins[BACKUP] = 700
        before = replica.journal.get("config")
        with pytest.raises(SettingsProblem):
            await replica.configure(BACKUP, TOKEN, True)
        assert replica.journal.get("config") == before
        assert remote.pins[BACKUP] == 700
        assert not [call for call in remote.calls if call[0] in {"copy", "publish"}]
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
async def test_the_main_bot_is_refused_as_the_backup_bot(tmp_path):
    from tgdrive.settings.managed_settings import SettingsProblem

    settings, store, remote, replica, _config = setup(tmp_path)
    try:
        settings.main_bot_token = SecretStr(TOKEN)
        remote.calls.clear()
        with pytest.raises(SettingsProblem, match="Main Bot") as refused:
            await replica.configure(BACKUP, TOKEN.split(":")[0] + ":" + "n" * 30, True)
        assert refused.value.code == "REPLICA_SAME_BOT"
        assert remote.calls == []
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
@pytest.mark.parametrize("lost_stage", [False, True])
async def test_capsule_publication_response_loss_recovers_after_process_restart(
    tmp_path, lost_stage
):
    configured, store, remote, replica, config = setup(tmp_path)
    try:
        remote.lose_publish_response_channel = BACKUP
        with pytest.raises(ReplicaTransportError):
            await replica._sync(config)
        original_pin = remote.pins[BACKUP]
        assert replica.status()["protected_revision"] == 0
        assert replica.journal.get("restore_point") is None
        first_random_id = next(call[2] for call in remote.calls if call[0] == "publish")
        if lost_stage:
            # Disk loss after Telegram accepted a capsule must get a fresh
            # ciphertext intent, never reuse an ID for different AES-GCM bytes.
            for path in (configured.resolved_data_dir / "replica-bundles").glob(
                "*.tgdb"
            ):
                path.unlink()
        await replica.close()
        replica = ChannelReplica(
            configured,
            SimpleNamespace(
                store=store, mongo=for_directory(configured.resolved_data_dir)
            ),
            transport_factory=remote.factory,
        )
        await replica._sync(config)
        second_random_id = [
            call[2] for call in remote.calls if call[:2] == ("publish", BACKUP)
        ][-1]
        assert (second_random_id == first_random_id) is not lost_stage
        assert (remote.pins[BACKUP] == original_pin) is not lost_stage
        assert replica.status()["protected_revision"] == store.revision
        assert (
            journal_record(replica.journal, "restore_point")["backup_message_id"]
            == remote.pins[BACKUP]
        )
        assert remote_bundle(remote, replica)["catalog"] == (
            store.export() | {"backed_up_revision": store.revision}
        )
        assert len([call for call in remote.calls if call[0] == "copy"]) == 1
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
async def test_resumed_backup_reverifies_acknowledged_recovery_file(tmp_path):
    configured, store, remote, replica, config = setup(tmp_path)
    try:
        await replica._sync(config)
        confirmed = replica.status()["restore_point"]
        confirmed_file = replica.backup_file()
        assert confirmed_file is not None

        store.create_folder("/", "Added since the last confirmed backup")
        remote.publish_error_channel = configured.storage_channel
        with pytest.raises(ReplicaTransportError, match="Primary unavailable"):
            await replica._sync(config)
        new_message = remote.pins[BACKUP]
        assert new_message != confirmed["backup_message_id"]
        assert replica.status()["restore_point"] == confirmed
        assert replica.backup_file() == confirmed_file

        new_file = remote.messages[BACKUP, new_message]
        remote.messages[BACKUP, new_message] = bytes([new_file[0] ^ 1]) + new_file[1:]
        remote.publish_error_channel = None
        publications = [call for call in remote.calls if call[0] == "publish"]

        with pytest.raises(ReplicaTransportError, match="checksum"):
            await replica._sync(config)

        assert replica.status()["restore_point"] == confirmed
        assert replica.status()["protected_revision"] == confirmed["revision"]
        assert replica.backup_file() == confirmed_file
        assert [call for call in remote.calls if call[0] == "publish"] == publications
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
@pytest.mark.parametrize("hours", [0, 3])
async def test_old_unfinished_snapshot_gives_way_to_a_new_one(
    tmp_path, monkeypatch, hours
):
    _, store, remote, replica, config = setup(tmp_path)
    try:
        with monkeypatch.context() as patch:
            down = ReplicaTransportError("Telegram is away.", retryable=True)
            patch.setattr(replica, "_publish", AsyncMock(side_effect=down))
            with pytest.raises(ReplicaTransportError):
                await replica._sync(config)
        job = replica.journal.get("job")
        began = datetime.now(UTC) - timedelta(hours=hours)
        replica.journal.set("job", job | {"created_at": began.isoformat()})
        copies = len([call for call in remote.calls if call[0] == "copy"])
        store.create_folder("/", "Made during the outage")
        await replica._sync(config)
        saved = remote_bundle(remote, replica)["catalog"]["revision"]
        assert saved == (store.revision if hours else job["catalog"]["revision"])
        assert len([call for call in remote.calls if call[0] == "copy"]) == copies
        assert len(list((replica.directory / "recovery-staging").glob("*"))) == 0
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["deleted", "own main backup", "unpinned"])
async def test_stopped_cycle_finishes_after_its_files_or_pins_changed(tmp_path, change):
    """Without a repair, every later try would find the same message or pin."""
    configured, store, remote, replica, config = setup(tmp_path)
    main = configured.storage_channel
    try:
        with pytest.MonkeyPatch.context() as patch:

            def killed(*_args):
                raise ReplicaTransportError("Stopped here.", retryable=True)

            patch.setattr(replica, "_confirm_publication", killed)
            with pytest.raises(ReplicaTransportError):
                await replica._sync(config)
        sent = dict(remote.pins)
        began = replica.journal.get("job")["created_at"]
        if change == "deleted":
            del remote.messages[BACKUP, sent[BACKUP]]
            del remote.pins[BACKUP]
        elif change == "unpinned":
            remote.pins.clear()
        else:
            # The daily backup of the main channel, with the same catalog revision.
            remote.pins[main] = remote.new_message(main, b"own")
            own = {"_id": "own", "channel_id": main, "message_id": remote.pins[main]}
            replica.runtime.mongo.db.backups.insert_one(own)
        await replica._sync(config)
        assert replica.status()["phase"] == "protected"
        assert replica.status()["last_success_at"] == began
        # Telegram shows the pinned message that was sent last.
        assert remote.pins[main] >= sent[main]
        assert (remote.pins[BACKUP] == sent[BACKUP]) == (change == "own main backup")
        assert remote_bundle(remote, replica)["catalog"]["revision"] == store.revision
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
async def test_pause_after_final_publication_reuses_both_acknowledgements(
    tmp_path, monkeypatch
):
    configured, store, remote, replica, config = setup(tmp_path)
    try:
        await replica._sync(config)
        confirmed = replica.status()["restore_point"]
        store.create_folder("/", "The next revision")
        original_publish = Transport.publish

        async def pause_on_source(self, channel, path, **kwargs):
            message = await original_publish(self, channel, path, **kwargs)
            if channel == configured.storage_channel:
                await replica.action("pause")
            return message

        monkeypatch.setattr(Transport, "publish", pause_on_source)
        await replica._sync(config)
        new_pins = dict(remote.pins)
        assert new_pins[BACKUP] != confirmed["backup_message_id"]
        assert replica.status()["phase"] == "paused"
        assert replica.status()["restore_point"] == confirmed
        assert replica.status()["protected_revision"] == confirmed["revision"]
        publications = [call for call in remote.calls if call[0] == "publish"]

        replica.update(phase="idle")
        await replica._sync(config)
        assert remote.pins == new_pins
        assert [call for call in remote.calls if call[0] == "publish"] == publications
        assert (
            replica.status()["restore_point"]["backup_message_id"] == new_pins[BACKUP]
        )
        assert replica.status()["protected_revision"] == store.revision
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
async def test_backup_rechecks_the_first_pin_after_final_publication(
    tmp_path, monkeypatch
):
    from tgdrive.settings.managed_settings import SettingsProblem

    configured, store, remote, replica, config = setup(tmp_path)
    try:
        await replica._sync(config)
        confirmed = replica.status()["restore_point"]
        store.create_folder("/", "The next revision")
        original_publish = Transport.publish

        async def replace_first_pin(self, channel, path, **kwargs):
            message = await original_publish(self, channel, path, **kwargs)
            if channel == configured.storage_channel:
                remote.pins[BACKUP] = confirmed["backup_message_id"]
            return message

        monkeypatch.setattr(Transport, "publish", replace_first_pin)
        with pytest.raises(SettingsProblem) as error:
            await replica._sync(config)

        assert error.value.code == "REPLICA_PIN_CHANGED"
        assert replica.status()["restore_point"] == confirmed
        assert replica.status()["protected_revision"] == confirmed["revision"]
        assert remote.pins[BACKUP] == confirmed["backup_message_id"]
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
async def test_provider_inflight_reply_preserves_deadline_and_identity_after_restart(
    tmp_path,
):
    from telethon.errors import RandomIdDuplicateError

    from tgdrive.recovery.backup import BackupError
    from tgdrive.replication.replica_transport import _provider_error

    configured, store, remote, replica, config = setup(tmp_path)

    def still_inflight():
        raise _provider_error(RandomIdDuplicateError(request=TOKEN))

    try:
        remote.after_copy = still_inflight
        with pytest.raises(ReplicaTransportError) as error:
            await replica._sync(config)
        assert error.value.code == "REPLICA_IN_FLIGHT"
        replica._record_failure(error.value)
        state = replica.status()
        assert state["phase"] == "waiting"
        assert state["error"]["retry_at"] > time.time()
        assert TOKEN not in state["error"]["detail"]
        assert len(remote.receipts) == 1
        first_id = next(call[-1] for call in remote.calls if call[0] == "copy")
        await replica.close()
        replica = ChannelReplica(
            configured,
            SimpleNamespace(
                store=store, mongo=for_directory(configured.resolved_data_dir)
            ),
            transport_factory=remote.factory,
        )
        calls = list(remote.calls)
        with pytest.raises(BackupError):
            await replica._sync(config)
        assert remote.calls == calls, "Restart cannot bypass the durable wait"
        replica.update(error=state["error"] | {"retry_at": 0})
        await replica._sync(config)
        ids = [call[-1] for call in remote.calls if call[0] == "copy"]
        assert ids == [first_id, first_id]
        assert replica.status()["protected_revision"] == store.revision
        assert len([row for row in remote.messages if row[0] == BACKUP]) == 2
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
async def test_copy_progress_coalesces_without_coalescing_durable_receipts(
    tmp_path, monkeypatch
):
    from tgdrive.replication import replica as replica_module

    _, store, remote, replica, config = setup(tmp_path, empty=True)
    for index in range(60):
        store.add_file("/", f"file-{index}.bin", 77 + index, 1)
        remote.messages[replica.settings.storage_channel, 77 + index] = b"x"
    copies = replica.runtime.mongo.db.replica_copies
    saved, updates = [], []
    bulk_write, update = copies.bulk_write, replica.update

    def recorded(rows, **kwargs):
        saved.append(len(rows))
        return bulk_write(rows, **kwargs)

    def counted(**values):
        if "done_parts" in values:
            updates.append(values)
        update(**values)

    monkeypatch.setattr(copies, "bulk_write", recorded)
    monkeypatch.setattr(replica, "update", counted)
    monkeypatch.setattr(
        replica_module, "time", SimpleNamespace(monotonic=lambda: 0, time=time.time)
    )
    try:
        await replica._sync(config)
        assert saved == [25, 25, 10], "Every group is saved at once"
        assert [row["done_parts"] for row in updates] == [0, 60]
        assert updates[-1]["done_bytes"] == updates[-1]["total_bytes"] == 60
    finally:
        await dispose(replica, store)
