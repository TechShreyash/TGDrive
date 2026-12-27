"""A restore survives a new container, or is cleared when its files are gone."""

from __future__ import annotations

import asyncio
import shutil
from types import SimpleNamespace
from typing import cast

import pytest

from tests.replication._replica_helpers import (
    BACKUP,
    REPLACEMENT,
    TOKEN,
    DiscoveryTransport,
    dispose,
    setup,
)
from tests.replication._replica_helpers import replica_backend as replica_backend
from tgdrive.recovery.mongo_backup import COLLECTIONS
from tgdrive.replication import replica_activation, restore_switch
from tgdrive.replication.replica import ChannelReplica
from tgdrive.replication.replica_state import files_in
from tgdrive.storage.mongo import MongoBackend, database_is_empty
from tgdrive.storage.mongo_store import MongoStore

pytestmark = pytest.mark.usefixtures("replica_backend")


def new_server(replica, remote, *, keep_database=True):
    """Start again with an empty DATA_DIR, and optionally an empty database."""
    shutil.rmtree(replica.directory)
    if not keep_database:
        for name in (*COLLECTIONS, "replica_state", "replica_chunks", "replica_copies"):
            replica.runtime.mongo.db[name].delete_many({})
    return ChannelReplica(
        replica.settings,
        SimpleNamespace(store=None, mongo=replica.runtime.mongo, recovery_only=True),
        transport_factory=lambda settings, token: DiscoveryTransport(
            remote, settings, token
        ),
    )


async def wait_for_phase(replica, phase):
    for _ in range(500):
        if replica.status()["phase"] == phase:
            return
        await asyncio.sleep(0.01)
    raise AssertionError(replica.status())


def open_store(replica):
    return MongoStore(cast(MongoBackend, replica.runtime.mongo))


@pytest.mark.asyncio
async def test_restore_without_an_open_drive_is_applied_before_the_restart(tmp_path):
    configured, store, remote, replica, config = setup(tmp_path)
    expected = store.export()
    await replica._sync(config)
    remote.messages.pop((configured.storage_channel, 77))
    first = new_server(replica, remote, keep_database=False)
    second = None
    try:
        assert await first.discover_backup() is True
        await first.restore_discovered()
        await wait_for_phase(first, "restart_required")
        assert first.status()["error"] is None
        await first.close()

        # The restart gets an empty DATA_DIR. MongoDB already holds the drive.
        second = new_server(first, remote)
        evidence = second.startup_recovery_evidence()
        assert evidence.pending_recovery
        assert not replica_activation.apply_activation(configured, second.runtime.mongo)
        restored = open_store(second)
        assert restored.export()["root"] == expected["root"]
        second.runtime.store = restored
        second.runtime.recovery_only = False
        second.complete_activation()
        state = second.status()
        assert state["phase"] == "idle" and state["enabled"]
        assert state["backup_channel"] == BACKUP
        assert state["missing_files"]["count"] == 1
        assert not second.blocked
        restored.close()
    finally:
        if second is not None:
            await second.close()
        await dispose(replica, store)


@pytest.mark.asyncio
async def test_restore_lost_before_it_was_applied_is_cleared_and_found_again(tmp_path):
    configured, store, remote, replica, config = setup(tmp_path)
    await replica._sync(config)
    first = new_server(replica, remote, keep_database=False)
    second = None
    try:
        assert await first.discover_backup() is True
        await first.restore_discovered()
        first._recovery.applies_now = lambda: False  # Stop before the switch.
        await wait_for_phase(first, "restart_required")
        assert (first.directory / replica_activation.MANIFEST).exists()
        # The process also stopped while it loaded the restored rows.
        restore_switch.begin_loading(first.runtime.mongo, "b" * 64)
        await first.close()

        second = new_server(first, remote)
        copies = list(second.runtime.mongo.db.replica_copies.find())
        evidence = second.startup_recovery_evidence()
        assert not evidence.pending_recovery
        assert not second.blocked
        assert "prepared restore was lost" in second.status()["report"][-1]["message"]
        assert list(second.runtime.mongo.db.replica_copies.find()) == copies != []

        assert not replica_activation.apply_activation(configured, second.runtime.mongo)
        assert restore_switch.pending_restore(second.runtime.mongo) is None
        assert database_is_empty(cast(MongoBackend, second.runtime.mongo))
        assert await second.discover_backup() is True
        await second.restore_discovered()
        await wait_for_phase(second, "restart_required")
        restored = open_store(second)
        assert [row["name"] for row in files_in(restored.export())] == ["record.bin"]
        restored.close()
    finally:
        if second is not None:
            await second.close()
        await dispose(replica, store)


@pytest.mark.asyncio
async def test_crash_during_the_switch_finishes_from_the_database_alone(tmp_path):
    configured, store, remote, replica, config = setup(tmp_path)
    await replica._sync(config)
    first = new_server(replica, remote, keep_database=False)
    second = None
    finish = restore_switch.finish_switch
    try:
        assert await first.discover_backup() is True
        await first.restore_discovered()

        def power_loss(backend):
            step = restore_switch.pending_restore(backend)
            if step and step["phase"] == "switching":
                raise RuntimeError("synthetic power loss")
            return finish(backend)

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(replica_activation, "finish_switch", power_loss)
            await wait_for_phase(first, "waiting")
            await first.close()

        second = new_server(first, remote)
        assert second.startup_recovery_evidence().pending_recovery
        assert replica_activation.apply_activation(configured, second.runtime.mongo)
        second.complete_activation()
        assert not second.blocked
        restored = open_store(second)
        assert [row["name"] for row in files_in(restored.export())] == ["record.bin"]
        restored.close()
    finally:
        if second is not None:
            await second.close()
        await dispose(replica, store)


@pytest.mark.asyncio
async def test_opened_backup_without_its_index_does_not_block_the_live_drive(tmp_path):
    from tgdrive.settings.managed_settings import SettingsProblem

    _, store, remote, replica, config = setup(tmp_path)
    try:
        await replica._sync(config)
        await replica.inspect_recovery(BACKUP, TOKEN, replica.key())
        replica.journal.set("recovery", {"target": REPLACEMENT, "target_token": "x"})
        assert not replica._recovery.clear_lost_recovery(), "Its files still exist"
        for index in (replica.directory / "recovery-staging").glob("*.sqlite"):
            index.unlink()
        with pytest.raises(SettingsProblem):
            await replica.before_mutation()
        assert not replica.startup_recovery_evidence().pending_recovery
        await replica.before_mutation()
        state = replica.status()
        assert state["enabled"] and state["phase"] == "idle"
        await replica._sync(config)
        assert replica.status()["phase"] == "protected"
        assert not [call for call in remote.calls[1:] if call[0] == "copy"]
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
@pytest.mark.parametrize("applied", [False, True])
async def test_flag_saved_by_an_earlier_release_needs_proof_in_the_catalog(
    tmp_path, applied
):
    configured, store, _, replica, _ = setup(tmp_path)
    try:
        if applied:
            replica.runtime.mongo.db.catalog.update_one(
                {"_id": "catalog"}, {"$set": {"replica_activation_id": "d" * 64}}
            )
        replica.journal.set_many(
            {
                "activation": True,
                "candidate": {
                    "complete": True,
                    "staged": {"path": "recovery-staging/gone.sqlite", "sha256": "0"},
                    "catalog": {
                        "drive_id": store.drive_id,
                        "revision": store.revision,
                        "storage_channel_id": configured.storage_channel,
                    },
                    "backup_config": {"channel": REPLACEMENT, "token": TOKEN},
                },
            }
        )
        replica.startup_recovery_evidence()
        replica.complete_activation()
        assert not replica.blocked
        expected = REPLACEMENT if applied else BACKUP
        assert replica.status()["backup_channel"] == expected
    finally:
        await dispose(replica, store)
