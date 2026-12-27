"""Activation checks on an opt-in, disposable real MongoDB replica set."""

from __future__ import annotations

import copy
import hashlib
import json
import os
import secrets
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from pydantic import SecretStr

from tgdrive.core.config import Settings
from tgdrive.core.encryption import key_record
from tgdrive.replication import replica_activation
from tgdrive.replication.replica_activation import (
    MANIFEST,
    ActivationError,
    apply_activation,
    effective_settings,
    prepare_activation,
)
from tgdrive.replication.replica_settings import collect_credentials
from tgdrive.replication.replica_state import read_private
from tgdrive.replication.restore_switch import COLLECTIONS, MARKER, begin_loading
from tgdrive.settings.managed_settings import (
    ManagedClient,
    ManagedDocument,
    read_document,
    save_document,
)
from tgdrive.settings.performance_preferences import PerformancePreferences
from tgdrive.storage.mongo import configure
from tgdrive.storage.mongo_store import MongoStore
from tgdrive.web.share_links import token_factory

pytestmark = pytest.mark.skipif(
    os.environ.get("TGDRIVE_MONGO_TESTS") != "1",
    reason="Set TGDRIVE_MONGO_TESTS=1 for isolated live MongoDB checks",
)

OLD = -100111222
NEW = -100333444
OLD_BOT = "12345:" + "a" * 24
NEW_BOT = "54321:" + "b" * 24
BACKUP_BOT = "67890:" + "c" * 24


def leftovers(backend):
    """Return what an unfinished restore still holds."""
    return [
        name
        for name in backend.db.list_collection_names()
        if name.startswith("restore_")
    ] + list(backend.db.runtime.find({"_id": MARKER}))


def node_path(row):
    return row["path"].rstrip("/") + "/" + row["id"]


@pytest.fixture
def deployment(tmp_path):
    uri = os.environ.get("TGDRIVE_TEST_MONGODB_URI")
    if not uri:
        raise pytest.UsageError(
            "Set TGDRIVE_TEST_MONGODB_URI to an isolated replica set"
        )
    name = "tgdrive_test_activation_" + secrets.token_hex(6)
    directory = tmp_path / "private-data"
    backend = configure(directory, uri, name)
    backend.acquire()
    try:
        settings = Settings(
            _env_file=None,
            MONGODB_URI=uri,
            MONGODB_DATABASE=name,
            DATA_DIR=directory,
            CACHE_DIR=tmp_path / "cache",
            API_ID=12345,
            API_HASH="a" * 32,
            BOT_TOKENS=OLD_BOT,
            STORAGE_CHANNEL=OLD,
            ADMIN_PASSWORD="synthetic recovery owner password",
            SESSION_SECRET="s" * 40,
            ENCRYPTION_KEY="e" * 64,
        )
        store = MongoStore.create(
            backend, initial_settings=[key_record(settings.encryption_key)]
        )
        store.bind_storage_channel(OLD)
        folder = store.create_folder("/", "Projects")
        parts = [
            {
                "index": 0,
                "offset": 0,
                "size": 3,
                "message_id": 101,
                "sha256": hashlib.sha256(b"abc").hexdigest(),
            },
            {
                "index": 1,
                "offset": 3,
                "size": 3,
                "message_id": 102,
                "sha256": hashlib.sha256(b"def").hexdigest(),
            },
        ]
        item = store.add_file(
            node_path(folder),
            "split.bin",
            101,
            6,
            parts=parts,
            sha256=hashlib.sha256(b"abcdef").hexdigest(),
            operation_id="source-receipt",
        )
        store.set_starred(node_path(item), True)
        store.set_starred(node_path(folder), True)
        tokens = [
            store.create_share(
                node_path(item), label=label, token_factory=token_factory(settings)
            )
            for label in ("Review", "External")
        ]
        old = store.export()
        store.close()
        document = ManagedDocument(
            revision=1,
            api_id=12345,
            api_hash=SecretStr("a" * 32),
            clients=[
                ManagedClient(
                    id="original-bot",
                    label="Original bot",
                    kind="bot",
                    credential=SecretStr(OLD_BOT),
                )
            ],
        )
        save_document(directory, document, 0)
        backend.write(
            backend.db.settings,
            "replace_one",
            {"_id": "bootstrap"},
            {
                "_id": "bootstrap",
                "document": {"STORAGE_CHANNEL": OLD, "SESSION_SECRET": "s" * 40},
            },
            upsert=True,
        )
        for identity, value in (
            (
                "performance-preferences",
                PerformancePreferences(timezone="UTC").model_dump(),
            ),
        ):
            backend.write(
                backend.db.settings,
                "replace_one",
                {"_id": identity},
                {"_id": identity, "document": value},
                upsert=True,
            )
        from tgdrive.recovery.recovery_file import capture_database
        from tgdrive.recovery.staged_snapshot import stage_snapshot

        database = capture_database(backend)
        backend.write(
            backend.db.jobs,
            "insert_one",
            {"_id": "old-running-job", "status": "running", "message_id": 101},
        )
        backend.write(
            backend.db.receipts,
            "insert_one",
            {"_id": "old-receipt", "message_ids": [101, 102]},
        )
        backend.write(
            backend.db.backups,
            "insert_one",
            {"_id": "old-checkpoint", "channel_id": OLD, "revision": old["revision"]},
        )
        credentials = collect_credentials(settings, SimpleNamespace(mongo=backend))
        credentials["bot_tokens"] = [NEW_BOT]
        from bson import json_util

        envelope = {
            "format": "tgdrive-backup",
            "version": 2,
            "complete": True,
            "created_at": "2026-10-28T10:00:00Z",
            "database": database,
            "replica": {"channel": NEW, "messages": {"101": 1101, "102": 1102}},
            "credentials": credentials,
        }
        staging = settings.resolved_data_dir / "recovery-staging" / "deployment"
        staging.mkdir(parents=True, exist_ok=True, mode=0o700)
        source_json = staging / "snapshot.json"
        source_json.write_text(json_util.dumps(envelope), encoding="utf-8")
        index = stage_snapshot(source_json, staging / "snapshot.sqlite")
        candidate = {
            "catalog": {
                "schema_version": old["schema_version"],
                "drive_id": old["drive_id"],
                "revision": old["revision"],
                "backed_up_revision": old["backed_up_revision"],
                "storage_channel_id": NEW,
            },
            "staged": {
                "path": index.path.relative_to(settings.resolved_data_dir).as_posix(),
                "sha256": index.digest,
            },
            "credentials": credentials,
            "complete": True,
            "token": BACKUP_BOT,
            "key": "f" * 64,
        }
        yield SimpleNamespace(
            settings=settings,
            backend=backend,
            original=old,
            candidate=candidate,
            item=item,
            tokens=tokens,
        )
    finally:
        backend.release()
        assert backend.db.name == name and name.startswith("tgdrive_test_activation_")
        backend.client.drop_database(name)
        backend.client.close()


def test_live_mongo_catalog_preferences_and_credentials_commit_together(deployment):
    from tgdrive.transfers.task_history_index import HISTORY_INDEX

    row = deployment
    runtime = row.backend.db.runtime
    runtime.insert_one({"_id": HISTORY_INDEX, "generation": "replaced", "ready": True})
    identity = prepare_activation(row.settings, row.candidate)
    pending = effective_settings(row.settings)
    assert pending.storage_channel == NEW and pending.bot_tokens == (NEW_BOT,)
    assert apply_activation(pending, row.backend)
    store = MongoStore(row.backend)
    payload = store.export()
    assert payload["storage_channel_id"] == NEW
    assert payload["drive_id"] == row.original["drive_id"]
    assert payload["revision"] == row.original["revision"]
    file = store.get_file(node_path(row.item))
    assert file["message_id"] == 1101
    assert [part["message_id"] for part in file["parts"]] == [1101, 1102]
    assert file["sha256"] == hashlib.sha256(b"abcdef").hexdigest()
    assert file["starred"] is True
    assert all(store.authorize_file(node_path(row.item), token) for token in row.tokens)
    assert {link["label"] for link in store.list_shares()} == {"Review", "External"}
    store.close()
    assert row.backend.db.jobs.count_documents({}) == 0
    assert runtime.find_one({"_id": HISTORY_INDEX}) is None
    assert row.backend.db.receipts.count_documents({}) == 0
    assert row.backend.db.operations.count_documents({}) == 0
    assert row.backend.db.backups.count_documents({}) == 0
    document = read_document(row.settings.resolved_data_dir)
    assert document is not None
    assert [
        client.credential.get_secret_value()
        for client in document.clients
        if client.enabled
    ] == [NEW_BOT]
    assert (
        next(
            client for client in document.clients if client.id == "original-bot"
        ).enabled
        is False
    )
    assert (
        row.backend.db.settings.find_one({"_id": "performance-preferences"})[
            "document"
        ]["timezone"]
        == "UTC"
    )
    archive = (
        row.settings.resolved_data_dir
        / "recovery-archive"
        / identity
        / "mongodb-before.json"
    )
    saved = json.loads(read_private(archive))
    assert saved["jobs"][0]["_id"] == "old-running-job"
    assert saved["catalog"][0]["storage_channel_id"] == OLD
    assert archive.stat().st_mode & 0o777 == 0o600
    assert not list(row.settings.resolved_data_dir.glob("*.sqlite3"))
    assert not (row.settings.resolved_data_dir / "telegram-settings.json").exists()
    assert not apply_activation(pending, row.backend)


def test_live_mongo_interrupted_load_leaves_files_settings_and_jobs_untouched(
    deployment, monkeypatch
):
    row = deployment
    prepare_activation(row.settings, row.candidate)
    before = MongoStore(row.backend).export()
    settings_before = list(row.backend.db.settings.find({}))
    from pymongo.synchronous.collection import Collection

    original = Collection.insert_many
    once = True

    def interrupt(collection, documents, **kwargs):
        nonlocal once
        result = original(collection, documents, **kwargs)
        if (
            once
            and collection.database.name == row.backend.db.name
            and collection.name.startswith("restore_")
            and collection.name.endswith("_nodes")
        ):
            once = False
            raise RuntimeError("synthetic transaction interruption")
        return result

    monkeypatch.setattr(Collection, "insert_many", interrupt)
    with pytest.raises(RuntimeError, match="transaction interruption"):
        apply_activation(row.settings, row.backend)
    assert MongoStore(row.backend).export() == before
    assert list(row.backend.db.settings.find({})) == settings_before
    assert row.backend.db.jobs.find_one({"_id": "old-running-job"})
    assert row.backend.db.receipts.find_one({"_id": "old-receipt"})
    assert (
        json.loads(read_private(row.settings.resolved_data_dir / MANIFEST))["phase"]
        == "installing"
    )
    assert apply_activation(row.settings, row.backend)
    assert MongoStore(row.backend).storage_channel_id == NEW
    assert not leftovers(row.backend)


@pytest.mark.parametrize("renamed", [0, 1, 5, len(COLLECTIONS)])
def test_live_mongo_switch_finishes_without_the_data_directory(
    deployment, monkeypatch, renamed
):
    from pymongo.synchronous.collection import Collection

    row = deployment
    prepare_activation(row.settings, row.candidate)
    rename = Collection.rename
    done = 0

    def interrupt(collection, *args, **kwargs):
        nonlocal done
        if done == renamed:
            raise RuntimeError("synthetic power loss")
        done += 1
        return rename(collection, *args, **kwargs)

    commit = row.backend.transaction

    def lose_commit(operation):
        if operation.__name__ == "commit":
            raise RuntimeError("synthetic power loss")
        return commit(operation)

    with monkeypatch.context() as scoped:
        scoped.setattr(Collection, "rename", interrupt)
        scoped.setattr(row.backend, "transaction", lose_commit)
        with pytest.raises(RuntimeError, match="power loss"):
            apply_activation(row.settings, row.backend)
    assert row.backend.db.catalog.find_one({"_id": "catalog"}) is None
    (row.settings.resolved_data_dir / MANIFEST).unlink()

    assert apply_activation(row.settings, row.backend)
    assert not leftovers(row.backend)
    store = MongoStore(row.backend)
    file = store.get_file(node_path(row.item))
    assert [part["message_id"] for part in file["parts"]] == [1101, 1102]
    # Opening the drive builds the indexes that the renamed collections lack.
    assert "active_sibling_names" in row.backend.db.nodes.index_information()
    store.create_folder("/", "Usable")
    store.close()


def empty_target(backend):
    """A new server: MongoDB holds only the ownership record."""
    for name in ("catalog", *COLLECTIONS):
        backend.db[name].delete_many({})
    backend._settings_cached, backend._settings_document = False, None


def restored_rows(backend):
    return {
        name: sorted(backend.db[name].find({}), key=lambda row: str(row["_id"]))
        for name in ("nodes", "shares", "jobs", "bot_folders", "operations")
    }


class PowerLoss(BaseException):
    """The process is gone; nothing in it can retry."""


@pytest.mark.parametrize("target", ["empty", "live"])
@pytest.mark.parametrize("renamed", [0, 1, 6, len(COLLECTIONS)])
@pytest.mark.parametrize("again", [0, 1])
def test_live_mongo_retried_switch_never_loses_rows(
    deployment, monkeypatch, target, renamed, again
):
    """The connection drops during the switch, and the retry is killed too."""
    from pymongo.errors import AutoReconnect
    from pymongo.synchronous.collection import Collection

    row = deployment
    if target == "empty":
        empty_target(row.backend)
    prepare_activation(row.settings, row.candidate)
    monkeypatch.setattr(
        replica_activation, "time", SimpleNamespace(sleep=lambda _seconds: None)
    )
    rename, transaction = Collection.rename, row.backend.transaction
    allowed, failures = [renamed, again], [AutoReconnect("blip"), PowerLoss()]

    def fail_or_count():
        if failures:
            if not allowed[0]:
                allowed.pop(0)
                raise failures.pop(0)
            allowed[0] -= 1

    def interrupted_rename(collection, *args, **kwargs):
        fail_or_count()
        return rename(collection, *args, **kwargs)

    def interrupted_transaction(operation):
        if operation.__name__ == "commit":
            fail_or_count()
        return transaction(operation)

    with monkeypatch.context() as scoped:
        scoped.setattr(Collection, "rename", interrupted_rename)
        scoped.setattr(row.backend, "transaction", interrupted_transaction)
        try:
            apply_activation(row.settings, row.backend)
        except PowerLoss:
            assert row.backend.db.catalog.find_one({"_id": "catalog"}) is None
    apply_activation(row.settings, row.backend)
    assert not leftovers(row.backend)
    rows = restored_rows(row.backend)
    metadata = row.backend.db.catalog.find_one({"_id": "catalog"})
    assert metadata["storage_channel_id"] == NEW
    names = {node["name"] for node in rows["nodes"]}
    assert names == {"/", "Projects", "split.bin"}
    assert len(rows["shares"]) == 2 and not rows["jobs"]
    store = MongoStore(row.backend)
    file = store.get_file(node_path(row.item))
    assert [part["message_id"] for part in file["parts"]] == [1101, 1102]
    store.close()


@pytest.mark.parametrize("target", ["empty", "live"])
@pytest.mark.parametrize("manifest", ["applied", "lost"])
def test_live_mongo_use_of_an_earlier_version_is_kept(
    deployment, monkeypatch, target, manifest
):
    """It restored the drive its own way after a switch had stopped half way."""
    from pymongo.synchronous.collection import Collection

    row = deployment
    if target == "empty":
        empty_target(row.backend)
    prepare_activation(row.settings, row.candidate)
    rename, done = Collection.rename, []

    def interrupted_rename(collection, *args, **kwargs):
        if len(done) == 3:
            raise PowerLoss
        done.append(collection.name)
        return rename(collection, *args, **kwargs)

    with monkeypatch.context() as scoped:
        scoped.setattr(Collection, "rename", interrupted_rename)
        with pytest.raises(PowerLoss):
            apply_activation(row.settings, row.backend)
    step = row.backend.db.runtime.find_one({"_id": MARKER})
    assert step["phase"] == "switching"
    # It writes every row and the catalog in one transaction, and no marker.
    row.backend.db.catalog.insert_one(step["catalog"])
    row.backend.db.jobs.insert_one({"_id": "made-by-the-earlier-version"})
    path = row.settings.resolved_data_dir / MANIFEST
    if manifest == "lost":
        path.unlink()
    else:
        path.write_text(
            json.dumps(json.loads(path.read_bytes()) | {"phase": "applied"})
        )
    before = restored_rows(row.backend)
    assert not apply_activation(row.settings, row.backend)
    assert not leftovers(row.backend)
    assert restored_rows(row.backend) == before
    assert row.backend.db.catalog.find_one({"_id": "catalog"}) == step["catalog"]


def test_live_mongo_unfinished_load_without_its_files_is_removed(deployment):
    row = deployment
    before = MongoStore(row.backend).export()
    begin_loading(row.backend, "a" * 64)
    assert len(leftovers(row.backend)) == len(COLLECTIONS) + 1
    assert not apply_activation(row.settings, row.backend)
    assert not leftovers(row.backend)
    assert MongoStore(row.backend).export() == before


def test_live_mongo_lost_commit_reply_reuses_marker_and_preserves_later_revision(
    deployment, monkeypatch
):
    row = deployment
    prepare_activation(row.settings, row.candidate)
    transaction = row.backend.transaction
    once = True

    def lose_reply(operation):
        nonlocal once
        result = transaction(operation)
        if once and operation.__name__ == "commit":
            once = False
            raise RuntimeError("synthetic lost commit reply")
        return result

    monkeypatch.setattr(row.backend, "transaction", lose_reply)
    with pytest.raises(RuntimeError, match="lost commit reply"):
        apply_activation(row.settings, row.backend)
    metadata = row.backend.db.catalog.find_one({"_id": "catalog"})
    assert metadata["storage_channel_id"] == NEW
    assert metadata["replica_activation_id"]
    assert row.backend.db.settings.find_one({"_id": "telegram"})["revision"] == 2
    assert apply_activation(row.settings, row.backend)
    assert (
        row.backend.db.catalog.find_one({"_id": "catalog"})["generation"]
        == metadata["generation"]
    )
    active = MongoStore(row.backend)
    active.create_folder("/", "Created after recovery")
    revision = active.revision
    active.close()
    assert not apply_activation(row.settings, row.backend)
    assert MongoStore(row.backend).revision == revision


def test_live_mongo_foreign_or_changed_catalog_cannot_be_overwritten(deployment):
    from bson import json_util

    from tgdrive.recovery.recovery_file import capture_database
    from tgdrive.recovery.staged_snapshot import stage_snapshot

    row = deployment
    foreign_db = capture_database(row.backend)
    foreign_db["jobs"] = []
    foreign_db["catalog"][0]["drive_id"] = "different-drive"
    staging = row.settings.resolved_data_dir / "recovery-staging" / "foreign"
    staging.mkdir(parents=True, exist_ok=True, mode=0o700)
    source_json = staging / "snapshot.json"
    source_json.write_text(
        json_util.dumps(
            {
                "format": "tgdrive-backup",
                "version": 2,
                "complete": True,
                "created_at": "2026-10-28T10:00:00Z",
                "database": foreign_db,
                "replica": {"channel": NEW, "messages": {"101": 1101, "102": 1102}},
                "credentials": row.candidate["credentials"],
            }
        ),
        encoding="utf-8",
    )
    index = stage_snapshot(source_json, staging / "snapshot.sqlite")
    foreign = copy.deepcopy(row.candidate)
    foreign["catalog"]["drive_id"] = "different-drive"
    foreign["staged"] = {
        "path": index.path.relative_to(row.settings.resolved_data_dir).as_posix(),
        "sha256": index.digest,
    }
    with pytest.raises(ActivationError, match="different drive"):
        prepare_activation(row.settings, foreign)
    prepare_activation(row.settings, row.candidate)
    current = MongoStore(row.backend)
    current.create_folder("/", "Newer owner work")
    revision = current.revision
    current.close()
    with pytest.raises(ActivationError, match="metadata changed"):
        apply_activation(row.settings, row.backend)
    assert MongoStore(row.backend).revision == revision
    assert row.backend.db.jobs.find_one({"_id": "old-running-job"})


def test_live_mongo_same_channel_database_recovery_preserves_share_secret(deployment):
    row = deployment
    original = copy.deepcopy(row.candidate)
    original["catalog"] = {
        key: row.original[key]
        for key in (
            "schema_version",
            "drive_id",
            "revision",
            "backed_up_revision",
            "storage_channel_id",
        )
    }
    prepare_activation(row.settings, original)
    active = effective_settings(row.settings)
    assert active.storage_channel == OLD
    assert active.session_key == row.settings.session_key
    assert apply_activation(active, row.backend)
    reopened = MongoStore(row.backend)
    assert reopened.get_file(node_path(row.item))["message_id"] == 101
    assert all(
        reopened.authorize_file(node_path(row.item), token) for token in row.tokens
    )
    reopened.close()


@pytest.mark.parametrize("interrupted", [False, True])
def test_live_mongo_unified_file_restores_durable_state_without_replaying_work(
    deployment, monkeypatch, interrupted
):
    from argon2 import PasswordHasher
    from bson import Binary, json_util
    from pymongo.synchronous.collection import Collection

    from tgdrive.recovery.mongo_backup import COLLECTIONS as SAVED
    from tgdrive.recovery.recovery_file import capture_database
    from tgdrive.recovery.staged_snapshot import stage_snapshot
    from tgdrive.replication.replica_settings import credentials_from_snapshot

    row = deployment
    backend = row.backend
    # The legacy fixture's minimal job is replaced with a real journal record.
    backend.write(backend.db.jobs, "delete_one", {"_id": "old-running-job"})
    backend.write(
        backend.db.jobs,
        "insert_one",
        {
            "_id": "interrupted-v2-upload",
            "data": {
                "id": "interrupted-v2-upload",
                "phase": "uploading",
                "status": "running",
                "current": 3,
                "total": 6,
                "created_at": 1000.0,
                "updated_at": 1001.0,
                "context": {
                    "kind": "upload",
                    "name": "split.bin",
                    "local_path": "/old/upload.part",
                },
            },
        },
    )
    extra = {
        "_id": "extra-saved-policy",
        "document": {
            "at": datetime(2026, 10, 28, tzinfo=UTC),
            "value": Binary(b"durable", subtype=128),
        },
    }
    backend.write(backend.db.settings, "insert_one", extra)
    backend.write(backend.db.sessions, "insert_one", {"_id": "old-browser-session"})
    backend.write(
        backend.db.bot_folders,
        "insert_one",
        {"_id": "saved-bot-folder", "node_id": "root"},
    )
    before = {name: list(backend.db[name].find({})) for name in SAVED}
    database = capture_database(backend)
    credentials = dict(
        credentials_from_snapshot(row.settings, database),
        bot_tokens=[NEW_BOT],
    )
    envelope = {
        "format": "tgdrive-backup",
        "version": 2,
        "complete": True,
        "created_at": "2026-10-28T10:00:00Z",
        "database": database,
        "replica": {"channel": NEW, "messages": {"101": 1101, "102": 1102}},
        "credentials": credentials,
    }
    staging = row.settings.resolved_data_dir / "recovery-staging" / "unified"
    staging.mkdir(parents=True, exist_ok=True, mode=0o700)
    source_json = staging / "snapshot.json"
    source_json.write_text(json_util.dumps(envelope), encoding="utf-8")
    index = stage_snapshot(source_json, staging / "snapshot.sqlite")
    candidate = copy.deepcopy(row.candidate)
    candidate.update(
        backup_config={"channel": -100555666, "token": BACKUP_BOT},
        credentials=credentials,
        staged={
            "path": index.path.relative_to(row.settings.resolved_data_dir).as_posix(),
            "sha256": index.digest,
        },
    )
    prepare_activation(row.settings, candidate)
    active = effective_settings(row.settings)
    original_insert = Collection.insert_many
    fail_once = interrupted

    def interrupt(collection, documents, **kwargs):
        nonlocal fail_once
        result = original_insert(collection, documents, **kwargs)
        if (
            fail_once
            and collection.database.name == backend.db.name
            and collection.name.startswith("restore_")
            and collection.name.endswith("_nodes")
        ):
            fail_once = False
            raise RuntimeError("synthetic unified transaction interruption")
        return result

    monkeypatch.setattr(Collection, "insert_many", interrupt)
    if interrupted:
        with pytest.raises(RuntimeError, match="unified transaction interruption"):
            apply_activation(active, backend)
        assert {name: list(backend.db[name].find({})) for name in SAVED} == before
    assert apply_activation(active, backend)
    reopened = MongoStore(backend)
    assert reopened.storage_channel_id == NEW
    assert [
        part["message_id"] for part in reopened.get_file(node_path(row.item))["parts"]
    ] == [1101, 1102]
    assert all(
        reopened.authorize_file(node_path(row.item), token) for token in row.tokens
    )
    reopened.close()
    assert backend.db.settings.find_one({"_id": extra["_id"]}) == extra
    assert backend.db.bot_folders.find_one({"_id": "saved-bot-folder"})
    assert not any(
        backend.db[name].count_documents({})
        for name in (
            "sessions",
            "identities",
            "operations",
            "deletions",
            "preparations",
            "receipts",
            "backups",
        )
    )
    history = list(backend.db.jobs.find({}))
    assert len(history) == 1 and history[0]["archived"] is True
    assert (
        history[0]["status"] == "cancelled"
        and history[0]["summary"]["name"] == "split.bin"
    )
    assert "data" not in history[0] and "context" not in history[0]["summary"]
    bootstrap = backend.db.settings.find_one({"_id": "bootstrap"})["document"]
    assert bootstrap["STORAGE_CHANNEL"] == NEW and bootstrap["BOT_TOKENS"] == NEW_BOT
    assert PasswordHasher().verify(
        bootstrap["ADMIN_PASSWORD_HASH"], "synthetic recovery owner password"
    )
    assert not apply_activation(active, backend)
