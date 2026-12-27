"""Permanent deletion keeps originals and needs no new restore point first."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from pymongo.errors import ConnectionFailure

from tests.replication._replica_helpers import BACKUP, remote_bundle, setup
from tests.replication._replica_helpers import replica_backend as replica_backend
from tests.support.transfer_fixtures import Telegram, manager_for
from tests.support.transfer_fixtures import mongo_backend as mongo_backend
from tgdrive.replication.replica_state import files_in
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
