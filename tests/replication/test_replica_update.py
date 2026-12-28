"""Updating TGDrive, or going back, never costs a backup or a file."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tests.replication._replica_helpers import (
    BACKUP,
    REPLACEMENT,
    TOKEN,
    dispose,
    new_server,
    open_store,
    setup,
    wait_for_phase,
)
from tests.replication._replica_helpers import replica_backend as replica_backend
from tgdrive.core import encryption
from tgdrive.recovery.snapshot_stream import decrypt_snapshot
from tgdrive.replication.replica import ChannelReplica
from tgdrive.replication.replica_state import files_in

pytestmark = pytest.mark.usefixtures("replica_backend")

SAMPLES = Path(__file__).parents[1] / "fixtures" / "recovery"


class Killed(BaseException):
    """The process is gone; no handler of the running code may tidy up."""


@pytest.mark.asyncio
@pytest.mark.parametrize("stop", ["copy", "publish", "pinned", "second publish"])
async def test_update_keeps_the_last_restore_point_until_a_new_one_is_confirmed(
    tmp_path, stop
):
    """Kill the new version at each step of the first backup it makes."""
    configured, store, remote, replica, config = setup(tmp_path)
    next_version = None
    try:
        await replica._sync(config)
        point = replica.status()["restore_point"]
        pins, sent = dict(remote.pins), dict(remote.messages)
        saved = replica.backup_file()
        assert saved is not None
        original = saved.read_bytes()
        await replica.close()
        # 2.3.0 did not save these values, which this version adds.
        status: Any = replica.journal.get("status")
        for name in ("protected_connections", "failures"):
            status.pop(name, None)
        replica.journal.set("status", status)
        replica.journal.set("uncopied_files", None)
        added = store.add_file("/", "after update.txt", 88, 4)
        remote.messages[configured.storage_channel, 88] = b"next"

        next_version = ChannelReplica(
            configured, replica.runtime, transport_factory=remote.factory
        )
        next_version.startup_recovery_evidence()
        next_version.complete_activation()
        assert next_version.status()["restore_point"] == point
        published = 0
        transport = type(remote.factory(configured, TOKEN))

        async def killed_publish(self, channel, path, **values):
            nonlocal published
            published += 1
            if stop == "publish" or (stop == "second publish" and published == 2):
                raise Killed
            result = await original_publish(self, channel, path, **values)
            if stop == "pinned":
                raise Killed
            return result

        async def killed_copy(self, *args, **values):
            if stop == "copy":
                raise Killed
            return await original_copy(self, *args, **values)

        original_publish = transport.publish
        original_copy = transport.copy_many
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(transport, "publish", killed_publish)
            patch.setattr(transport, "copy_many", killed_copy)
            with pytest.raises(Killed):
                await next_version._sync(config)

        # The confirmed point, its messages and its local file are all there.
        assert next_version.status()["restore_point"] == point
        assert saved.read_bytes() == original
        for key, content in sent.items():
            assert remote.messages[key] == content
        for channel, message in remote.pins.items():
            # A pin moves only to a complete new backup, never to nothing.
            if message != pins[channel]:
                downloaded = tmp_path / f"pin{channel}.tgdb"
                downloaded.write_bytes(remote.messages[channel, message])
                bundle = next_version._read_bundle(downloaded, next_version.key())
                assert bundle["file_count"] == 2

        await next_version._sync(config)
        assert next_version.status()["restore_point"]["revision"] == store.revision
        assert next_version.status()["phase"] == "protected"
        assert store.get_file("/" + added["id"])["message_id"] == 88
    finally:
        if next_version is not None:
            await next_version.close()
        await dispose(replica, store)


@pytest.mark.asyncio
@pytest.mark.parametrize("way", ["file", "channel"])
async def test_owner_restores_a_2_1_backup_with_its_original_key(tmp_path, way):
    configured, store, remote, replica, _ = setup(tmp_path, empty=True)
    server = new_server(replica, remote, keep_database=False)
    sample = json.loads((SAMPLES / "samples.json").read_text())["v2.1"]
    key = sample["backup_channel_key"]
    channel = configured.storage_channel
    try:
        for message, content in ((77, b"abc"), (78, b"defg"), (79, b"draft")):
            remote.messages[channel, message] = content
        archive = SAMPLES / "v2.1-backup-channel.tgdb"
        if way == "file":
            await server.inspect_file(archive, key, channel)
        else:
            remote.pins[channel] = remote.new_message(channel, archive.read_bytes())
            token = configured.bot_tokens[0]
            await server.inspect_recovery(channel, token, key)
        candidate: Any = server.journal.get("candidate")
        # Nothing keeps the older key; new backups use the current one.
        assert candidate["key"] == encryption.backup_key() != key
        await server.recover_to(channel, "", str(channel), catalog_only=True)
        await wait_for_phase(server, "ready_to_activate")
        server.activate()
        server._wake.set()
        await wait_for_phase(server, "restart_required")
        assert server.status()["missing_files"]["count"] == 0
        restored = open_store(server)
        try:
            assert restored.drive_id == sample["drive_id"]
            assert {row["name"] for row in files_in(restored.export())} == {
                "split.bin",
                "old draft.txt",
            }
        finally:
            restored.close()
    finally:
        await server.close()
        await dispose(replica, store)


@pytest.mark.asyncio
@pytest.mark.parametrize("target", ["same channel", "new channel"])
async def test_restore_keeps_the_entry_of_every_missing_file(tmp_path, target):
    """A file without its document stays in the drive and is named to the owner."""
    configured, store, remote, replica, config = setup(tmp_path)
    channel = configured.storage_channel
    for number in range(5):
        store.add_file("/", f"file {number}.bin", 200 + number, 3)
        remote.messages[channel, 200 + number] = b"abc"
    expected = {(row["id"], row["name"]) for row in files_in(store.export())}
    lost = {"file 1.bin", "file 3.bin"}
    server = None
    try:
        if target == "new channel":
            # Telegram lost them before the backup channel had a copy.
            del remote.messages[channel, 201], remote.messages[channel, 203]
        await replica._sync(config)
        if target == "same channel":
            del remote.messages[channel, 201], remote.messages[channel, 203]
        server = new_server(replica, remote, keep_database=False)
        if target == "same channel":
            assert await server.discover_backup()
            await server.restore_discovered()
        else:
            await server.inspect_recovery(BACKUP, TOKEN, server.key())
            await server.recover_to(
                REPLACEMENT, configured.bot_tokens[0], str(REPLACEMENT)
            )
            await wait_for_phase(server, "ready_to_activate")
            assert server.status()["missing_files"]["count"] == 2
            server.activate()
            server._wake.set()
        await wait_for_phase(server, "restart_required")
        shown = server.status()["missing_files"]
        assert shown["count"] == 2
        assert {row["name"] for row in shown["files"]} == lost

        server.runtime.store = restored = open_store(server)
        try:
            server.runtime.recovery_only = False
            server.complete_activation()
            assert {
                (row["id"], row["name"]) for row in files_in(restored.export())
            } == expected
            # The list is still there after the restart, not only during it.
            assert server.status()["missing_files"]["count"] == 2
            home = restored.storage_channel_id
            for row in files_in(restored.export()):
                found = (home, row["message_id"]) in remote.messages
                assert found == (row["name"] not in lost), row["name"]
        finally:
            restored.close()
    finally:
        if server is not None:
            await server.close()
        await dispose(replica, store)


@pytest.mark.asyncio
async def test_restore_keeps_every_stored_field(tmp_path):
    """A field that a restore forgets would be lost without any message."""
    configured, store, remote, replica, config = setup(tmp_path, multipart=True)
    channel = configured.storage_channel
    db = replica.runtime.mongo.db
    added = store.add_file(
        "/",
        "movie.mkv",
        300,
        3,
        sha256="d" * 64,
        modified_at="2020-03-13T12:00:00Z",
        checksums={"md5": "a" * 32, "sha1": "b" * 40},
    )
    remote.messages[channel, 300] = b"abc"
    for offset, kind in enumerate(("poster", "thumbnail"), 301):
        remote.messages[channel, offset] = b"jpeg"
        sidecar = {"message_id": offset, "size": 4, "sha256": "e" * 64}
        db.nodes.update_one({"_id": added["id"]}, {"$set": {kind: sidecar}})
    failures = {"storyboard": "Too short"}
    db.nodes.update_one({"_id": added["id"]}, {"$set": {"preview_failures": failures}})
    store.mark_opened(added["id"])
    trashed = store.add_file("/", "old.txt", 310, 3)
    remote.messages[channel, 310] = b"abc"
    store.set_trashed("/" + trashed["id"], True)
    store.create_share("/" + added["id"], label="Research")
    db.bot_folders.insert_one({"_id": "chat:5", "folder": "/"})

    def rows():
        return {
            name: {
                row["_id"]: {key: value for key, value in row.items() if key != "id"}
                for row in db[name].find({})
            }
            for name in ("nodes", "shares", "bot_folders")
        }

    server = None
    try:
        before = rows()
        assert before["nodes"][added["id"]]["active_at"]
        await replica._sync(config)
        server = new_server(replica, remote, keep_database=False)
        assert await server.discover_backup()
        await server.restore_discovered()
        await wait_for_phase(server, "restart_required")
        after = rows()
        for name, documents in before.items():
            assert after[name].keys() == documents.keys()
            for identity, document in documents.items():
                assert after[name][identity].items() >= document.items(), name
    finally:
        if server is not None:
            await server.close()
        await dispose(replica, store)


@pytest.mark.asyncio
async def test_complete_backup_stays_readable_for_the_previous_version(tmp_path):
    """2.3.0 refuses a file with this field, so only an incomplete one has it."""
    configured, store, remote, replica, config = setup(tmp_path)

    def pinned(name):
        path, plain = tmp_path / f"{name}.tgdb", tmp_path / f"{name}.json"
        path.write_bytes(remote.messages[BACKUP, remote.pins[BACKUP]])
        decrypt_snapshot(path, plain, replica.key(), configured)
        return json.loads(plain.read_bytes())

    try:
        await replica._sync(config)
        assert "missing" not in pinned("complete")["replica"]
        store.add_file("/", "gone.bin", 400, 3)
        await replica._sync(config)
        assert pinned("incomplete")["replica"]["missing"] == [400]
    finally:
        await dispose(replica, store)
