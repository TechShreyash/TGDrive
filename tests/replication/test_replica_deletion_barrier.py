"""Catalog removal preserves originals and the independent backup barrier."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from tests.replication._replica_helpers import BACKUP, remote_bundle, setup
from tests.replication._replica_helpers import replica_backend as replica_backend
from tests.support.transfer_fixtures import Telegram, manager_for
from tests.support.transfer_fixtures import mongo_backend as mongo_backend
from tgdrive.replication.replica_state import files_in, parts_in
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
async def test_permanent_delete_keeps_the_messages_a_restore_point_needs(tmp_path):
    configured, store, remote, replica, config = setup(tmp_path)
    telegram = Telegram()
    telegram.messages[77] = SimpleNamespace(id=77)
    pool = ClientPool([telegram])
    await pool.start()
    manager = manager_for(tmp_path, pool, store=store)
    manager.settings.storage_channel = configured.storage_channel
    manager._ensure_replica = AsyncMock(wraps=replica.before_mutation)
    path = store.resolve_id(next(files_in(store.export()))["id"])
    store.set_trashed(path, True)
    try:
        await replica._sync(config)
        point = replica.journal.get("restore_point")
        assert isinstance(point, dict)
        # A paused backup used to hold the deletion until the owner resumed it.
        replica.update(phase="paused")
        job = await manager.start_deletion(path)
        assert job.task is not None
        await job.task
        assert job.status is TransferStatus.COMPLETED
        manager._ensure_replica.assert_not_awaited()
        assert store.list_trash() == {} and store.pending_deletions() == []

        # The older restore point still lists the file, and both copies remain.
        assert replica.journal.get("restore_point") == point
        copied = next(files_in(remote_bundle(remote, replica)["replica_catalog"]))
        assert remote.messages[BACKUP, parts_in(copied)[0]["message_id"]] == b"abc"
        assert remote.messages[configured.storage_channel, 77] == b"abc"
        assert telegram.deleted == [] and 77 in telegram.messages
    finally:
        await cleanup(manager, pool, replica)


@pytest.mark.asyncio
async def test_unconfirmed_backup_stops_the_removal_of_telegram_messages(tmp_path):
    _, store, _, replica, _ = setup(tmp_path)
    telegram = Telegram()
    telegram.messages[77] = SimpleNamespace(id=77)
    pool = ClientPool([telegram])
    await pool.start()
    manager = manager_for(tmp_path, pool, store=store)
    manager._ensure_replica = replica.before_mutation
    replica.update(phase="paused")
    try:
        with pytest.raises(SettingsProblem):
            await manager.delete_telegram_messages([77])
        assert telegram.deleted == [] and 77 in telegram.messages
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
