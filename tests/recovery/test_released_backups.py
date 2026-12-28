"""Backups written by released versions must stay restorable.

Each sample was written by that release's own code: 2.0.0, 2.1.0, 2.2.0, the
first 2.3.0 commit and the last commit before backups could list missing files.
Add a pair for each release that changes a backup. ``samples.json`` holds their
synthetic keys. Nothing in them comes from a real drive.
"""

from __future__ import annotations

import json
import shutil
from datetime import datetime
from pathlib import Path
from typing import cast

import pytest

from tests.support.mongo_fixtures import FakeMongoBackend, register_test_backend
from tests.support.recovery_fixtures import settings
from tgdrive.core import encryption
from tgdrive.recovery.recovery_file import LEGACY_MAGICS
from tgdrive.replication.replica_activation import (
    apply_activation,
    prepare_activation,
)
from tgdrive.replication.replica_state import ReplicaJournal
from tgdrive.replication.staged_snapshot_store import StagedSnapshotStore
from tgdrive.settings.managed_settings import SettingsProblem
from tgdrive.storage.mongo import MongoBackend
from tgdrive.storage.mongo_store import MongoStore
from tgdrive.storage.upgrade import upgrade

FOLDER = Path(__file__).parents[1] / "fixtures" / "recovery"
SAMPLES = json.loads((FOLDER / "samples.json").read_text())
KINDS = ("main", "backup")
OLD_KEY = "a" * 64


@pytest.fixture
def server(tmp_path, monkeypatch):
    configured = settings(tmp_path)
    configured.resolved_data_dir.mkdir(parents=True, exist_ok=True)
    encryption.configure(configured.encryption_key)
    backend = cast(MongoBackend, register_test_backend(monkeypatch, configured))
    journal = ReplicaJournal(configured.resolved_data_dir, backend)
    staging = StagedSnapshotStore(
        configured, configured.resolved_data_dir, lambda: journal
    )
    yield configured, backend, staging
    journal.close()


def saved_copy(tmp_path, version, kind):
    archive = tmp_path / "saved.tgdb"
    shutil.copy(FOLDER / f"{version}-{kind}-channel.tgdb", archive)
    return archive, SAMPLES[version][f"{kind}_channel_key"]


def restore(configured, backend, bundle, catalog="catalog"):
    prepare_activation(
        configured,
        {
            "catalog": bundle[catalog],
            "credentials": bundle["credentials"],
            "staged": bundle["staged"],
            "token": "234567:" + "b" * 24,
            "key": encryption.backup_key(),
            "complete": True,
        },
    )
    assert apply_activation(configured, backend)


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("version", SAMPLES)
def test_released_backup_restores_every_record(tmp_path, server, version, kind):
    configured, backend, staging = server
    sample = SAMPLES[version]
    bundle = staging.read_bundle(*saved_copy(tmp_path, version, kind))
    staged = staging.open(bundle)
    assert bundle["file_count"] == 2
    assert {source for source, _ in staged.copied()} == (
        {77, 78, 79} if kind == "backup" else set()
    )
    assert list(staged.missing()) == []

    restore(configured, backend, bundle)
    encryption.check_drive_key(backend, configured.encryption_key)
    assert OLD_KEY not in json.dumps(list(backend.db.settings.find({})), default=str)
    store = MongoStore(backend)
    try:
        assert store.drive_id == sample["drive_id"]
        assert store.storage_channel_id == configured.storage_channel
        [folder] = store.list_directory("/").values()
        [file] = store.list_directory("/" + folder["id"]).values()
        path = f"/{folder['id']}/{file['id']}"
        assert (folder["name"], file["name"], file["size"]) == (
            "Important",
            "split.bin",
            7,
        )
        assert file["id"] == sample["file_id"]
        assert folder["starred"] and file["starred"]
        assert [part["message_id"] for part in store.get_file(path)["parts"]] == [
            77,
            78,
        ]
        [trashed] = store.list_trash().values()
        assert trashed["name"] == "old draft.txt"
        assert store.authorize_file(path, sample["share"])
        [link] = store.list_shares()
        assert (link["label"], link["kind"]) == ("Research team", "share")
        found = store.search_page("SPLIT")["items"]
        assert [row["name"] for row in found] == ["split.bin"]
        # The restored drive is a normal one, not read-only history.
        store.create_folder("/", "New")
    finally:
        store.close()


@pytest.mark.parametrize("version", SAMPLES)
def test_released_backup_restores_onto_its_surviving_backup_channel(
    tmp_path, server, version
):
    configured, backend, staging = server
    bundle = staging.read_bundle(*saved_copy(tmp_path, version, "backup"))
    channel = bundle["replica_catalog"]["storage_channel_id"]
    copies = dict(staging.open(bundle).copied())
    restore(configured, backend, bundle, "replica_catalog")
    store = MongoStore(backend)
    try:
        assert store.storage_channel_id == channel != configured.storage_channel
        [folder] = store.list_directory("/").values()
        [file] = store.list_directory("/" + folder["id"]).values()
        file = store.get_file(f"/{folder['id']}/{file['id']}")
        assert [part["message_id"] for part in file["parts"]] == [
            copies[77],
            copies[78],
        ]
    finally:
        store.close()


@pytest.mark.parametrize("version", ["v2.0", "v2.1", "v2.2"])
def test_restore_matches_the_upgrade_of_the_same_database(tmp_path, server, version):
    """An archive and a surviving database of one old drive give the same drive."""
    configured, backend, staging = server
    bundle = staging.read_bundle(*saved_copy(tmp_path, version, "main"))
    restore(configured, backend, bundle)

    # Rebuild the old database from the archive, without its upgrade.
    old = FakeMongoBackend()
    added = ("tokens", "group", "natural_name", "expire_at")
    for name in ("catalog", "nodes", "shares", "operations"):
        for row in staging.open(bundle).records(name):
            row = {key: value for key, value in row.items() if key not in added}
            if name == "catalog":
                row["schema_version"] = 4
                row.pop("upgraded_from")
            old.db[name].insert_one(row)
    upgrade(old, configured)

    def comparable(source, name):
        return {
            row["_id"]: {
                key: value.replace(microsecond=0)
                if isinstance(value, datetime)
                else value
                for key, value in row.items()
                if key != "id"  # The same as _id, and no longer stored.
            }
            for row in source.db[name].find({})
        }

    restored = comparable(backend, "nodes")
    # Nothing sorts the root by name, so the upgrade does not add this field.
    assert restored["root"].pop("natural_name")
    assert restored == comparable(old, "nodes")
    assert comparable(backend, "shares") == comparable(old, "shares")
    totals = ("files", "folders", "total_bytes", "trashed_files", "trashed_bytes")
    before, after = (
        source.db.catalog.find_one({"_id": "catalog"}) for source in (old, backend)
    )
    assert before is not None and after is not None
    for name in (*totals, "drive_id", "revision", "schema_version"):
        assert before[name] == after[name], name


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("version", ["v2.0", "v2.1", "v2.2"])
def test_older_backup_asks_for_its_own_key(tmp_path, server, version, kind):
    configured, backend, staging = server
    archive, _ = saved_copy(tmp_path, version, kind)
    with pytest.raises(SettingsProblem, match="recovery key") as refused:
        staging.read_bundle(archive, encryption.backup_key())
    assert refused.value.code == (
        "LEGACY_BACKUP_REQUIRES_UPGRADE"
        if archive.read_bytes().startswith(LEGACY_MAGICS)
        else "BACKUP_KEY_MISMATCH"
    )
    assert backend.db.catalog.find_one({}) is None
    assert not list((configured.resolved_data_dir / "recovery-staging").iterdir())


@pytest.mark.parametrize("version", ["v2.0", "v2.1"])
@pytest.mark.parametrize("damage", ["changed", "shortened"])
def test_damaged_older_backup_is_refused(tmp_path, server, version, damage):
    _, backend, staging = server
    archive, key = saved_copy(tmp_path, version, "main")
    content = bytearray(archive.read_bytes())
    if damage == "changed":
        content[100] ^= 1
    else:
        del content[-40:]
    archive.write_bytes(content)
    with pytest.raises(SettingsProblem):
        staging.read_bundle(archive, key)
    assert backend.db.catalog.find_one({}) is None
