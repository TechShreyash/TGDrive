"""Permanent deletion keeps originals and needs no new restore point first."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from pymongo.errors import ConnectionFailure

from tests.replication._replica_helpers import BACKUP, remote_bundle, setup
from tests.replication._replica_helpers import replica_backend as replica_backend
from tests.support.transfer_fixtures import Telegram, manager_for
from tests.support.transfer_fixtures import mongo_backend as mongo_backend
from tgdrive.replication.replica_state import files_in
from tgdrive.settings.managed_settings import SettingsProblem
from tgdrive.telegram.client_pool import ClientPool
from tgdrive.transfers.tasks import TransferStatus

pytestmark = pytest.mark.usefixtures("mongo_backend", "replica_backend")


async def cleanup(manager, pool, replica=None):
    await manager.close()
    manager.registry.close()
    if replica is not None:
        await replica.close()
    manager.store.close()
    await pool.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("backup", ["confirmed", "paused", "database-outage"])
async def test_delete_finishes_without_a_backup_cycle_and_the_next_one_records_it(
    tmp_path, monkeypatch, backup
):
    configured, store, remote, replica, config = setup(tmp_path)
    telegram = Telegram()
    telegram.messages[77] = SimpleNamespace(id=77)
    pool = ClientPool([telegram])
    await pool.start()
    manager = manager_for(tmp_path, pool, store=store)
    manager.settings.storage_channel = configured.storage_channel
    manager._ensure_replica = AsyncMock(wraps=replica.before_mutation)
    settings_rows = replica.runtime.mongo.db.settings
    try:
        path = store.resolve_id(next(files_in(store.export()))["id"])
        store.set_trashed(path, True)
        await replica._sync(config)
        point = replica.journal.get("restore_point")
        messages = dict(remote.messages)
        with monkeypatch.context() as scoped:
            if backup == "paused":
                await replica.action("pause")
            elif backup == "database-outage":
                scoped.setattr(
                    settings_rows,
                    "find_one",
                    Mock(side_effect=ConnectionFailure("settings outage")),
                )
            job = await manager.start_deletion(path)
            assert job.task is not None
            await job.task
        assert job.status is TransferStatus.COMPLETED
        assert store.pending_deletions() == [] and store.list_trash() == {}
        # No cycle ran, and the last restore point still brings the file back.
        assert remote.messages == messages
        assert replica.journal.get("restore_point") == point
        saved = next(files_in(remote_bundle(remote, replica)["replica_catalog"]))
        assert remote.messages[BACKUP, saved["message_id"]] == b"abc"
        assert telegram.deleted == [] and 77 in telegram.messages

        replica.update(phase="idle")
        await replica._sync(config)
        assert replica.status()["protected_revision"] == store.revision
        assert not list(files_in(remote_bundle(remote, replica)["catalog"]))
        assert all(remote.messages[key] == body for key, body in messages.items())
    finally:
        await cleanup(manager, pool, replica)


@pytest.mark.asyncio
async def test_unavailable_backup_blocks_delete_without_erasing_main_or_its_refs(
    tmp_path,
):
    _, store, _, replica, _ = setup(tmp_path)
    telegram = Telegram()
    telegram.messages[77] = SimpleNamespace(id=77)
    pool = ClientPool([telegram])
    await pool.start()
    manager = manager_for(tmp_path, pool, store=store)
    path = store.resolve_id(next(files_in(store.export()))["id"])
    store.set_trashed(path, True)
    manager._ensure_replica = AsyncMock(
        side_effect=SettingsProblem("Independent copy is not confirmed.", status=503)
    )
    try:
        job = await manager.start_deletion(path)
        assert job.task is not None
        await job.task
        assert job.status is TransferStatus.ERROR
        manager._ensure_replica.assert_awaited_once()
        assert job.phase == "checking_backup"
        assert not telegram.deleted
        assert store.pending_deletions()[0]["pending_message_ids"] == [77]
        assert manager.store.message_ids(path, include_trashed=True) == [77]
    finally:
        await cleanup(manager, pool, replica)


@pytest.mark.asyncio
async def test_background_backup_does_not_block_normal_upload_completion(tmp_path):
    telegram = Telegram()
    pool = ClientPool([telegram])
    await pool.start()
    manager = manager_for(tmp_path, pool)
    manager._ensure_replica = AsyncMock(
        side_effect=SettingsProblem("Backup is paused.", status=409)
    )
    source = tmp_path / "payload.part"
    source.write_bytes(b"normal foreground upload")
    try:
        job = await manager.enqueue_upload(
            source, "/", "new.bin", source.stat().st_size
        )
        assert job.task is not None
        await job.task
        assert job.status is TransferStatus.COMPLETED
        manager._ensure_replica.assert_not_called()
        assert len(manager.store.list_directory("/")) == 1
        assert len(telegram.messages) == 1
    finally:
        await cleanup(manager, pool)
