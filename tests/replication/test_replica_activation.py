"""Crash boundaries for explicit catalog/channel activation, never live overwrite."""

from __future__ import annotations

import copy
import itertools
import json
import math
import pickle
import shutil
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, nullcontext
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock

import pytest
from argon2 import PasswordHasher
from bson import Binary, Decimal128, Int64, json_util
from pydantic import SecretStr
from pymongo.errors import AutoReconnect, OperationFailure

from tests.support.mongo_fixtures import Collection as FixtureCollection
from tests.support.mongo_fixtures import new_store
from tgdrive.core.config import Settings
from tgdrive.recovery.stopping import WorkStopped, stop_when
from tgdrive.replication import replica_activation, restore_switch
from tgdrive.replication.replica_activation import (
    MANIFEST,
    ActivationError,
    apply_activation,
    effective_settings,
    prepare_activation,
)
from tgdrive.replication.replica_settings import BOTS_ROW, POLICIES
from tgdrive.replication.replica_state import read_private
from tgdrive.settings.managed_settings import (
    ManagedClient,
    ManagedDocument,
    ManagedMainBot,
    SettingsProblem,
    apply_document,
    credential_id,
    read_document,
    save_document,
)
from tgdrive.storage.mongo import DatabaseUnavailable, MongoBackend, for_settings
from tgdrive.storage.mongo_store import MongoStore
from tgdrive.storage.store import SCHEMA_VERSION

OLD = -100111222
NEW = -100333444
OLD_BOT = "12345:" + "a" * 24
NEW_BOT = "54321:" + "b" * 24
BACKUP_BOT = "67890:" + "c" * 24


@pytest.fixture
def settings(tmp_path, monkeypatch):
    configured = Settings(
        _env_file=None,
        MONGODB_URI="mongodb://synthetic.invalid",
        API_ID=12345,
        API_HASH="a" * 32,
        BOT_TOKENS=OLD_BOT,
        STORAGE_CHANNEL=OLD,
        ADMIN_PASSWORD="test activation password",
        SESSION_SECRET="s" * 40,
        ENCRYPTION_KEY="e" * 64,
        DATA_DIR=tmp_path / "data",
        CACHE_DIR=tmp_path / "cache",
    )

    backend = Backend(_seed_catalog())
    import tgdrive.storage.mongo as mongo

    monkeypatch.setattr(mongo, "configure", lambda *_args, **_kwargs: backend)
    monkeypatch.setattr(mongo, "for_settings", lambda _settings: backend)
    monkeypatch.setattr(mongo, "for_directory", lambda _directory: backend)
    return configured


def _seed_catalog():
    store = new_store()
    store.bind_storage_channel(OLD)
    item = store.add_file("/", "original.bin", 123, 42)
    store.set_starred("/" + item["id"], True)
    store.create_share("/" + item["id"], label="Review")
    payload = store.export()
    store.close()
    return payload


def catalog(settings):
    return installed(settings)


def _apply(settings):
    return apply_activation(settings, for_settings(settings))


def inline_candidate(payload):
    value = copy.deepcopy(payload)
    value["storage_channel_id"] = NEW
    for node in value["root"]["children"].values():
        if node["type"] == "file":
            node["message_id"] += 1000
    return {
        "catalog": value,
        "complete": True,
        "credentials": {
            "api_id": 9876,
            "api_hash": "b" * 32,
            "session_secret": "r" * 40,
            "bot_tokens": [NEW_BOT],
            "managed_document": json.loads(
                ManagedDocument(
                    revision=1,
                    api_id=9876,
                    api_hash=SecretStr("b" * 32),
                    clients=[
                        ManagedClient(
                            id="recovery-bot",
                            label="Recovery bot",
                            kind="bot",
                            credential=SecretStr(NEW_BOT),
                        )
                    ],
                ).private_bytes()
            ),
            "preferences": {
                filename: model.model_validate({}).model_dump()
                for filename, model in POLICIES.items()
            },
        },
        "token": BACKUP_BOT,
        "key": "d" * 64,
    }


def staged_candidate(
    settings,
    payload=None,
    *,
    database=None,
    credentials=None,
    jobs=(),
    backup_config=None,
    channel=NEW,
    tag="case",
):
    from tgdrive.core.encryption import key_record
    from tgdrive.recovery.mongo_backup import COLLECTIONS
    from tgdrive.recovery.recovery_file import sanitize_database
    from tgdrive.recovery.staged_snapshot import stage_snapshot

    raw_payload = copy.deepcopy(payload) if payload is not None else catalog(settings)
    value = inline_candidate(raw_payload)
    value["catalog"]["storage_channel_id"] = channel
    if credentials is not None:
        value["credentials"] = credentials
    if backup_config is not None:
        value["backup_config"] = backup_config
    if database is not None:
        snapshot = copy.deepcopy(database)
    elif payload is None:
        backend = cast(Backend, for_settings(settings))
        snapshot = {
            name: copy.deepcopy(backend.data.get(name, [])) for name in COLLECTIONS
        }
        snapshot["jobs"] = []
        snapshot["settings"].append(key_record(settings.encryption_key))
        if snapshot.get("catalog"):
            snapshot["catalog"][0]["drive_id"] = value["catalog"]["drive_id"]
            snapshot["catalog"][0]["revision"] = value["catalog"]["revision"]
            snapshot["catalog"][0]["backed_up_revision"] = value["catalog"][
                "backed_up_revision"
            ]
    else:
        raw_data = Backend(raw_payload).data
        snapshot = {name: raw_data.get(name, []) for name in COLLECTIONS}
        snapshot["jobs"] = []
        snapshot["settings"].append(key_record(settings.encryption_key))
    snapshot = sanitize_database(snapshot)
    if jobs:
        snapshot["jobs"] = list(jobs)
    file_id = next(
        (row["_id"] for row in snapshot.get("nodes", []) if row["kind"] == "file"),
        None,
    )
    if file_id is not None:
        snapshot["operations"] = [
            {
                "_id": "old-operation",
                "operation_id": "old-operation",
                "node_id": file_id,
            }
        ]
    messages = {}
    for row in snapshot.get("nodes", []):
        if row.get("kind") == "file":
            if row.get("message_id") is not None:
                messages[str(row["message_id"])] = row["message_id"] + 1000
            for part in row.get("parts") or ():
                if part.get("message_id") is not None:
                    messages[str(part["message_id"])] = part["message_id"] + 1000
    envelope = {
        "format": "tgdrive-backup",
        "version": 2,
        "complete": True,
        "created_at": "2026-10-28T10:00:00Z",
        "database": snapshot,
        "replica": {"channel": channel, "messages": messages},
        "credentials": value["credentials"],
    }
    directory = settings.resolved_data_dir / "recovery-staging" / tag
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    source = directory / "snapshot.json"
    staged_path = directory / "snapshot.sqlite"
    if staged_path.exists():
        staged_path.unlink()
    source.write_text(json_util.dumps(envelope), encoding="utf-8")
    index = stage_snapshot(source, staged_path)
    value["catalog"] = {
        name: value["catalog"][name]
        for name in (
            "schema_version",
            "drive_id",
            "revision",
            "backed_up_revision",
            "storage_channel_id",
        )
    }
    value["staged"] = {
        "path": index.path.relative_to(settings.resolved_data_dir).as_posix(),
        "sha256": index.digest,
    }
    value["file_count"] = index.file_count
    value["total_bytes"] = index.total_bytes
    return value, index


def candidate(
    settings,
    payload=None,
    *,
    database=None,
    credentials=None,
    backup_config=None,
    channel=NEW,
    tag="case",
):
    value, _index = staged_candidate(
        settings,
        payload=payload,
        database=database,
        credentials=credentials,
        backup_config=backup_config,
        channel=channel,
        tag=tag,
    )
    return value


def installed(settings):
    store = MongoStore(for_settings(settings))
    try:
        return store.export()
    finally:
        store.close()


def test_prepare_preserves_live_mongo_catalog_and_archives_replaced_state(settings):
    before = catalog(settings)
    backend = cast(Backend, for_settings(settings))
    original_jobs = copy.deepcopy(backend.data["jobs"])
    source = candidate(settings, before)
    identity = prepare_activation(settings, source)
    assert installed(settings) == before
    assert (settings.resolved_data_dir / MANIFEST).stat().st_mode & 0o777 == 0o600
    next_settings = effective_settings(settings)
    assert next_settings.storage_channel == NEW
    assert next_settings.bot_tokens == (NEW_BOT,)
    assert next_settings.string_sessions == ()
    assert _apply(next_settings)
    result = installed(settings)
    node = next(iter(result["root"]["children"].values()))
    assert result["storage_channel_id"] == NEW
    assert result["drive_id"] == before["drive_id"]
    assert node["message_id"] == 1123 and node["starred"] is True
    assert result["shares"] == before["shares"]
    archive = settings.resolved_data_dir / "recovery-archive" / identity
    saved = json.loads(read_private(archive / "mongodb-before.json"))
    assert saved["jobs"] == original_jobs
    assert saved["catalog"][0]["storage_channel_id"] == OLD
    assert backend.data["jobs"] == [] and backend.data["receipts"] == []
    document = read_document(settings.resolved_data_dir)
    assert document is not None
    assert document.clients[0].credential.get_secret_value() == NEW_BOT
    assert not _apply(next_settings)


def test_apply_replays_after_catalog_swap_before_manifest_update(settings, monkeypatch):
    before = catalog(settings)
    prepare_activation(settings, candidate(settings, before))
    import tgdrive.replication.replica_activation as module

    original = module._write
    once = True

    def crash(config, value):
        nonlocal once
        if once and value["phase"] == "applied":
            once = False
            raise OSError("synthetic power loss")
        return original(config, value)

    monkeypatch.setattr(module, "_write", crash)
    with pytest.raises(OSError, match="synthetic"):
        _apply(settings)
    assert installed(settings)["storage_channel_id"] == NEW
    assert (
        json.loads(read_private(settings.resolved_data_dir / MANIFEST))["phase"]
        == "installing"
    )
    assert _apply(settings)
    assert not _apply(settings)


def test_changed_catalog_and_foreign_nonempty_drive_are_never_overwritten(settings):
    before = catalog(settings)
    other = copy.deepcopy(before)
    other["drive_id"] = "another-drive"
    with pytest.raises(ActivationError, match="different drive"):
        prepare_activation(settings, candidate(settings, other))
    assert not (settings.resolved_data_dir / MANIFEST).exists()
    prepare_activation(settings, candidate(settings, before))
    store = MongoStore(for_settings(settings))
    store.create_folder("/", "Added after inspection")
    store.close()
    with pytest.raises(ActivationError, match="metadata changed"):
        _apply(settings)
    assert installed(settings)["storage_channel_id"] == OLD
    assert not (settings.resolved_data_dir / "recovery-archive").exists()


def test_this_servers_main_bot_stays_off_after_a_restore(settings):
    settings.main_bot_token = SecretStr("33333:" + "m" * 24)  # The original drive's.
    prepare_activation(settings, candidate(settings, catalog(settings)))
    _apply(settings)
    restored = effective_settings(settings)
    assert restored.main_bot_token_value == "33333:" + "m" * 24
    assert restored.managed_main_bot_enabled is False  # Until the owner turns it on.
    # Later starts no longer read the recovery record, so the choice is saved.
    current = read_document(settings.resolved_data_dir)
    assert current is not None and current.main_bot is not None
    apply_document(settings, current)
    assert settings.main_bot_token_value == "33333:" + "m" * 24
    assert settings.managed_main_bot_enabled is False
    token = "44444:" + "n" * 24
    save_document(
        settings.resolved_data_dir,
        current.model_copy(
            update={
                "revision": current.revision + 1,
                "main_bot": ManagedMainBot(credential=SecretStr(token)),
            }
        ),
        current.revision,
    )
    restored = effective_settings(settings)
    assert restored.main_bot_token_value == token
    assert restored.managed_main_bot_enabled is True


def test_a_restored_main_bot_stays_off_until_the_owner_turns_it_on(settings):
    token = "55555:" + "r" * 24
    settings.main_bot_token = SecretStr("33333:" + "m" * 24)
    catalog(settings)
    backend = for_settings(settings)
    backend.db.settings.insert_one(
        {
            "_id": BOTS_ROW,
            "document": {
                "avoid_temporary_copies": True,
                "main_bot": {"credential": token, "enabled": True},
                "allowed_users": [{"id": 42, "name": "Ann"}],
            },
        }
    )
    value = candidate(settings)
    backend.db.settings.delete_one({"_id": BOTS_ROW})
    prepare_activation(settings, value)
    _apply(settings)
    restored = effective_settings(settings)
    assert restored.main_bot_token_value == token
    assert restored.managed_main_bot_enabled is False
    saved = backend.db.settings.find_one({"_id": "bot-preferences"})
    assert saved is not None
    assert saved["allowed_users"] == [{"id": 42, "name": "Ann"}]
    assert saved["avoid_temporary_copies"] is True
    assert backend.db.settings.find_one({"_id": BOTS_ROW}) is None
    # An earlier version still opens the restored drive.
    assert set(saved["document"]) == {"folder_path", "site_url", "encrypt"}
    connections = backend.db.settings.find_one({"_id": "telegram"})
    assert connections is not None and "main_bot" not in connections["document"]


def test_applied_settings_keep_newer_connections_and_never_reinstall_catalog(settings):
    before = catalog(settings)
    prepare_activation(settings, candidate(settings, before))
    _apply(settings)
    current = read_document(settings.resolved_data_dir)
    assert current is not None
    newer = ManagedDocument(
        revision=current.revision + 1,
        api_id=55555,
        api_hash=SecretStr("e" * 32),
        clients=[
            ManagedClient(
                id="updated-bot",
                label="Updated",
                kind="bot",
                credential=SecretStr("22222:" + "f" * 24),
            )
        ],
    )
    save_document(settings.resolved_data_dir, newer, current.revision)
    active = effective_settings(settings)
    assert active.api_id == 55555
    assert active.api_hash.get_secret_value() == "e" * 32
    assert active.bot_tokens == ("22222:" + "f" * 24,)
    # A secret rotated in the environment after the restore must take effect.
    assert active.session_secret.get_secret_value() == "s" * 40
    assert active.storage_channel == NEW
    store = MongoStore(for_settings(settings))
    store.create_folder("/", "After activation")
    revision = store.revision
    store.close()
    assert not _apply(active)
    assert installed(settings)["revision"] == revision


@pytest.mark.parametrize(
    "change",
    [
        {"complete": "true"},
        {"key": "bad"},
        {"token": "bad"},
        {
            "credentials": {
                "api_id": True,
                "api_hash": "b" * 32,
                "session_secret": "r" * 40,
                "bot_tokens": [NEW_BOT],
            }
        },
        {
            "credentials": {
                "api_id": 123,
                "api_hash": "bad",
                "session_secret": "short",
                "bot_tokens": [NEW_BOT],
            }
        },
    ],
)
def test_invalid_activation_never_writes_or_leaks_credentials(settings, change):
    before = catalog(settings)
    value = candidate(settings, before)
    for field, replacement in change.items():
        if field == "credentials":
            value[field].update(replacement)
        else:
            value[field] = replacement
    with pytest.raises(ActivationError) as error:
        prepare_activation(settings, value)
    assert NEW_BOT not in str(error.value)
    assert "r" * 40 not in str(error.value)
    assert installed(settings) == before
    assert not (settings.resolved_data_dir / MANIFEST).exists()


def test_pending_conflict_and_corrupt_manifest_preserve_original_intent(settings):
    before = catalog(settings)
    value = candidate(settings, before)
    prepare_activation(settings, value)
    path = settings.resolved_data_dir / MANIFEST
    original = path.read_bytes()
    different = candidate(settings, before, channel=NEW - 1, tag="different")
    with pytest.raises(ActivationError, match="pending"):
        prepare_activation(settings, different)
    assert path.read_bytes() == original
    assert prepare_activation(settings, value)
    damaged = json.loads(original)
    damaged["candidate"]["credentials"]["api_id"] += 1
    path.write_text(json.dumps(damaged))
    with pytest.raises(ActivationError, match="private activation record"):
        effective_settings(settings)
    assert installed(settings) == before


class Collection(FixtureCollection):
    """Shared fixture queries over this backend's swappable ``data`` mapping."""

    def __init__(self, backend, name):
        self.backend, self.name, self.database = backend, name, backend.db

    @property
    def rows(self):
        return self.backend.data.setdefault(self.name, [])

    @rows.setter
    def rows(self, value):
        self.backend.data[self.name] = value

    def delete_many(self, query, **kwargs):
        return super().delete_many(query or {}, **kwargs)

    def insert_many(self, documents, **kwargs):
        if self.backend.fail_insert and self.name.endswith("_nodes"):
            self.backend.fail_insert = False
            raise RuntimeError("synthetic transaction interruption")
        self.rows.extend(copy.deepcopy(documents))

    def drop(self):
        self.backend.data.pop(self.name, None)
        self.backend.step()

    def rename(self, name, *, dropTarget=False):
        assert dropTarget
        if self.name not in self.backend.data:
            raise OperationFailure("source namespace does not exist", code=26)
        self.backend.data[name] = self.backend.data.pop(self.name)
        self.backend.step()


class Database:
    def __init__(self, backend):
        self._backend = backend

    def __getitem__(self, name):
        return Collection(self._backend, name)

    def __getattr__(self, name):
        return self[name]

    def list_collection_names(self):
        return list(self._backend.data)

    def create_collection(self, name):
        assert name not in self._backend.data
        self._backend.data[name] = []
        self._backend.step()


class PowerLoss(Exception):
    """The process stops right after a step that MongoDB or the disk saved."""


class Backend:
    def __init__(self, payload):
        from tgdrive.storage.portable_catalog import PortableCatalog

        self.steps, self.stop_after = 0, None
        self.data = {
            "nodes": PortableCatalog.mongo_nodes(payload),
            "shares": [dict(row, _id=row["id"]) for row in payload.get("shares", [])],
            "catalog": [
                {
                    "_id": "catalog",
                    "schema_version": SCHEMA_VERSION,
                    "drive_id": payload["drive_id"],
                    "generation": 2,
                    "revision": payload["revision"],
                    "backed_up_revision": payload["revision"],
                    "storage_channel_id": OLD,
                }
            ],
            "jobs": [{"_id": "old-job", "message_id": 123}],
            "receipts": [{"_id": "old-receipt"}],
            "settings": [{"_id": "bootstrap", "document": {"STORAGE_CHANNEL": OLD}}],
        }
        for name in ("runtime", *restore_switch.COLLECTIONS):
            self.data.setdefault(name, [])
        self.db = Database(self)
        self._settings_lock = threading.RLock()
        self._settings_cached = False
        self._settings_document = None
        self.fail_insert = False
        self.lose_reply = False
        self.fences = 0

    def fence(self, _session):
        self.fences += 1

    def check_owner(self):
        pass

    def step(self):
        self.steps += 1
        if self.steps == self.stop_after:
            raise PowerLoss

    def write(self, collection, method, *args, **kwargs):
        result = getattr(collection, method)(*args, **kwargs)
        self.step()
        return result

    @contextmanager
    def session_transaction(self):
        before = copy.deepcopy(self.data)
        try:
            yield object()
        except BaseException:
            self.data = before
            raise

    def transaction(self, operation):
        before = copied(self.data)
        try:
            result = operation(object())
        except BaseException:
            self.data = before
            raise
        row = next(iter(self.data["catalog"]), {})
        if self.lose_reply and row.get("replica_activation_id"):
            self.lose_reply = False
            raise RuntimeError("synthetic lost commit reply")
        self.step()
        return result


def copied(data):
    """Copy plain rows several times faster than ``copy.deepcopy``."""
    return pickle.loads(pickle.dumps(data))  # noqa: S301  # nosec B301 - synthetic


def live(backend):
    """Return the open drive's rows without those of an unfinished restore."""
    return {
        name: copied(rows)
        for name, rows in backend.data.items()
        if name != "runtime" and not name.startswith("restore_")
    }


def mongo_settings(settings, monkeypatch):
    payload = catalog(settings)
    backend = Backend(payload)
    import tgdrive.storage.mongo as mongo

    monkeypatch.setattr(mongo, "configure", lambda *_args, **_kwargs: backend)
    monkeypatch.setattr(mongo, "for_settings", lambda _settings: backend)
    monkeypatch.setattr(mongo, "for_directory", lambda _directory: backend)
    configured = settings.model_copy(
        update={"mongodb_uri": SecretStr("mongodb://synthetic.invalid")}
    )
    return (
        configured,
        backend,
        candidate(configured, payload),
    )


def test_mongo_activation_is_fenced_atomic_and_has_no_sqlite_fallback(
    settings, monkeypatch
):
    settings, backend, source = mongo_settings(settings, monkeypatch)
    identity = prepare_activation(settings, source)
    before = live(backend)
    backend.fail_insert = True
    with pytest.raises(RuntimeError, match="transaction interruption"):
        apply_activation(settings, backend)
    assert live(backend) == before
    assert (
        json.loads(read_private(settings.resolved_data_dir / MANIFEST))["phase"]
        == "installing"
    )
    assert apply_activation(settings, backend)
    metadata = backend.data["catalog"][0]
    assert metadata["storage_channel_id"] == NEW
    assert metadata["replica_activation_id"] == identity
    assert backend.data["jobs"] == [] and backend.data["receipts"] == []
    bootstrap = backend.db.settings.find_one({"_id": "bootstrap"})
    assert bootstrap is not None and bootstrap["document"]["STORAGE_CHANNEL"] == NEW
    assert backend.fences >= 3
    saved = json.loads(
        read_private(
            settings.resolved_data_dir
            / "recovery-archive"
            / identity
            / "mongodb-before.json"
        )
    )
    assert saved["jobs"][0]["_id"] == "old-job"
    assert not apply_activation(settings, backend)


def test_mongo_commit_response_loss_replays_without_replacing_committed_state(
    settings, monkeypatch
):
    settings, backend, source = mongo_settings(settings, monkeypatch)
    prepare_activation(settings, source)
    backend.lose_reply = True
    with pytest.raises(RuntimeError, match="lost commit reply"):
        apply_activation(settings, backend)
    assert backend.data["catalog"][0]["storage_channel_id"] == NEW
    generation = backend.data["catalog"][0]["generation"]
    assert apply_activation(settings, backend)
    assert backend.data["catalog"][0]["generation"] == generation
    assert effective_settings(settings).storage_channel == NEW


def test_restore_survives_power_loss_after_every_step(settings, monkeypatch):
    """Repeat the restore with a crash after step 1, 2, 3 and so on."""
    settings, backend, _ = mongo_settings(settings, monkeypatch)
    database = database_snapshot(settings)
    source = candidate(settings, catalog(settings), database=database, tag="crash")
    backend.data["sessions"] = [{"_id": "current-browser-cookie"}]
    backend.data["runtime"] = [{"_id": "owner"}]
    start = copy.deepcopy(backend.data)
    write = replica_activation._write

    def saved(*args, **kwargs):
        write(*args, **kwargs)
        backend.step()

    monkeypatch.setattr(replica_activation, "_write", saved)

    def attempt(stop_after, *, data_directory_lost):
        backend.data = copy.deepcopy(start)
        for path in (
            settings.resolved_data_dir / MANIFEST,
            settings.resolved_data_dir / "recovery-archive",
        ):
            if path.is_dir():
                shutil.rmtree(path)
            else:
                path.unlink(missing_ok=True)
        prepare_activation(settings, source)
        backend.steps, backend.stop_after = 0, stop_after
        try:
            assert apply_activation(settings, backend)
            crashed = False
        except PowerLoss:
            crashed = True
        backend.stop_after = None
        intact = bool(backend.data["catalog"]) and (
            backend.data["catalog"][0]["storage_channel_id"] == OLD
        )
        if intact:
            assert live(backend) == live(SimpleNamespace(data=start))
        elif not backend.data["catalog"]:
            # An older or restarted server must see that a switch is unfinished.
            step = restore_switch.pending_restore(backend)
            assert step is not None and step["phase"] == "switching"
        if data_directory_lost:
            (settings.resolved_data_dir / MANIFEST).unlink()
        apply_activation(settings, backend)
        apply_activation(settings, backend)
        assert backend.data["runtime"] == [{"_id": "owner"}]
        assert not [name for name in backend.data if name.startswith("restore_")]
        return crashed, intact

    def check_restored():
        result = installed(settings)
        node = next(iter(result["root"]["children"].values()))
        assert result["storage_channel_id"] == NEW
        assert node["message_id"] == 1123
        assert len(backend.data["jobs"]) == 1
        assert backend.data["sessions"] == [] and backend.data["receipts"] == []
        assert backend.db.settings.find_one({"_id": "extra-saved-policy"})

    for data_directory_lost in (False, True):
        outcomes = []
        for stop_after in itertools.count(1):
            crashed, intact = attempt(
                stop_after, data_directory_lost=data_directory_lost
            )
            if data_directory_lost and intact:
                assert live(backend) == live(SimpleNamespace(data=start))
            else:
                check_restored()
            if not crashed:
                break
            outcomes.append(intact)
        assert len(outcomes) > 25
        # The live drive stays complete until the switch, then never comes back.
        assert outcomes == sorted(outcomes, reverse=True)
        assert outcomes[0] and not outcomes[-1]


class Restart:
    """Restore one backup again and again, each time with other failures."""

    def __init__(self, settings, monkeypatch, target):
        settings, self.backend, _ = mongo_settings(settings, monkeypatch)
        # A random password hash would make two equal restores differ.
        settings.admin_password_hash = SecretStr(PasswordHasher().hash("synthetic"))
        self.settings = settings
        source = candidate(
            settings,
            catalog(settings),
            database=database_snapshot(settings),
            tag=target,
        )
        self.nodes = {row["_id"] for row in self.backend.data["nodes"]}
        self.backend.data["runtime"] = [{"_id": "owner"}]
        if target == "empty":
            for name in ("catalog", *restore_switch.COLLECTIONS):
                self.backend.data[name] = []
        self.manifest = settings.resolved_data_dir / MANIFEST
        prepare_activation(settings, source)
        self.prepared = self.manifest.read_bytes()
        self.start = copy.deepcopy(self.backend.data)
        # Every row is its own step, so a list can also stop half way.
        monkeypatch.setattr(restore_switch, "_BATCH_ROWS", 1)
        monkeypatch.setattr(
            replica_activation, "time", SimpleNamespace(sleep=lambda _seconds: None)
        )
        write = replica_activation._write

        def saved(*args, **kwargs):
            write(*args, **kwargs)
            self.backend.step()

        check, checked = replica_activation._candidate, []

        def check_once(*args, **kwargs):
            # Checking the same saved settings again takes most of the time.
            if not checked:
                checked.append(check(*args, **kwargs))
            return checked[0]

        monkeypatch.setattr(replica_activation, "_candidate", check_once)
        monkeypatch.setattr(replica_activation, "_write", saved)
        monkeypatch.setattr(self.backend, "step", self.step)
        self.plan, self.count = [], 0
        self.reset()
        assert self.run()
        self.restored = live(self.backend)
        assert {row["_id"] for row in self.restored["nodes"]} == self.nodes
        assert len(self.nodes) > 1

    def reset(self, *plan):
        """``plan`` has (number of steps to do, then this error) pairs."""
        self.backend.data = copied(self.start)
        archive = self.settings.resolved_data_dir / "recovery-archive"
        shutil.rmtree(archive, ignore_errors=True)
        self.manifest.write_bytes(self.prepared)
        self.manifest.chmod(0o600)
        self.plan, self.count = list(plan), 0

    def step(self):
        self.count += 1
        if self.plan and self.count == self.plan[0][0]:
            self.count = 0
            raise self.plan.pop(0)[1]

    def run(self):
        try:
            return apply_activation(self.settings, self.backend)
        except PowerLoss:
            return None

    def finish(self):
        """Start again until no failure happens; return how many happened."""
        planned = left = len(self.plan)
        self.run()
        while left != len(self.plan):
            left = len(self.plan)
            self.run()
        return planned - left

    def begin_switch(self) -> dict[str, Any]:
        """Stop right after the switch began, and return its marker."""
        for step in itertools.count(1):
            self.reset((step, PowerLoss()))
            assert not self.run(), "The switch never began"
            marker = restore_switch.pending_restore(self.backend)
            if marker and marker["phase"] == "switching":
                return marker
        raise AssertionError

    def check_clean(self):
        assert self.backend.data["runtime"] == [{"_id": "owner"}]
        assert not [name for name in self.backend.data if name.startswith("restore_")]


@pytest.mark.parametrize("target", ["empty", "live"])
@pytest.mark.parametrize("first", [AutoReconnect("blip"), PowerLoss()], ids=repr)
@pytest.mark.parametrize("second", [AutoReconnect("blip"), PowerLoss()], ids=repr)
def test_restore_is_complete_after_two_failures_at_any_steps(
    settings, monkeypatch, target, first, second
):
    """The retry of an interrupted switch must not fill its collections again."""
    restart = Restart(settings, monkeypatch, target)
    first_step, failures = 0, 2
    for first_step in itertools.count(1):
        for second_step in itertools.count(1):
            restart.reset((first_step, first), (second_step, second))
            failures = restart.finish()
            restart.check_clean()
            assert live(restart.backend) == restart.restored, (first_step, second_step)
            if failures < 2:
                break
        if not failures:
            break
    assert first_step > 30


@pytest.mark.parametrize("target", ["empty", "live"])
def test_restore_that_is_stopped_at_any_point_is_finished_by_the_next_start(
    settings, monkeypatch, target
):
    """A shutdown ends the long steps, but never a switch that has begun."""
    restart = Restart(settings, monkeypatch, target)
    monkeypatch.setattr("tgdrive.recovery.stopping._SQLITE_STEPS", 50)
    phases, stop_at = set(), 0
    for stop_at in itertools.count(1):
        restart.reset()
        looks = itertools.count(1)

        def stop(looks=looks, stop_at=stop_at):
            return next(looks) >= stop_at

        try:
            with stop_when(stop):
                assert restart.run()
            break
        except WorkStopped:
            marker = restore_switch.pending_restore(restart.backend) or {}
            phases.add(marker.get("phase"))
        assert restart.backend.data["catalog"] == restart.start["catalog"]
        assert restart.run()
        restart.check_clean()
        assert live(restart.backend) == restart.restored, stop_at
    assert stop_at > 5
    assert phases == {None, "loading"}


@pytest.mark.parametrize("target", ["empty", "live"])
@pytest.mark.parametrize("manifest", ["applied", "lost"])
def test_use_of_an_earlier_version_after_an_unfinished_switch_is_kept(
    settings, monkeypatch, target, manifest
):
    """That version finished the restore its own way, and days went by."""
    restart = Restart(settings, monkeypatch, target)
    backend, switched = restart.backend, 0
    for step in itertools.count(1):
        restart.reset((step, PowerLoss()))
        if restart.run():
            break
        marker = restore_switch.pending_restore(backend) or {}
        if backend.data["catalog"] and not marker:
            continue
        switched += marker.get("phase") == "switching"
        # It replaces every row in one transaction and knows no marker.
        for name, rows in restart.restored.items():
            backend.data[name] = copy.deepcopy(rows)
        uploaded = dict(backend.data["nodes"][-1], _id="later", name="later.bin")
        backend.data["nodes"].append(uploaded)
        backend.data["catalog"][0]["revision"] += 1
        used = live(backend)
        if manifest == "lost":
            restart.manifest.unlink()
        else:
            value = json.loads(restart.manifest.read_bytes())
            restart.manifest.write_text(json.dumps(value | {"phase": "applied"}))
        assert restart.finish() == 0
        assert live(backend) == used, step
        restart.check_clean()
    # After the switch began, after each rename.
    assert switched == 1 + len(restore_switch.COLLECTIONS)


def test_collections_of_a_begun_switch_are_never_filled_or_dropped(
    settings, monkeypatch
):
    restart = Restart(settings, monkeypatch, "live")
    backend = restart.backend
    marker = restart.begin_switch()
    identity, before = marker["id"], copy.deepcopy(backend.data)
    for refused in (
        lambda: restore_switch.begin_loading(backend, identity),
        lambda: restore_switch.begin_loading(backend, "b" * 64),
        lambda: restore_switch.load_rows(
            backend, identity, "nodes", [{"_id": "x"}] * 9
        ),
        lambda: restore_switch.discard_loading(backend),
    ):
        with pytest.raises(DatabaseUnavailable):
            refused()
        assert backend.data == before


@pytest.mark.parametrize("collection", ["nodes", "shares"])
def test_incomplete_collection_never_becomes_the_drive(
    settings, monkeypatch, collection
):
    restart = Restart(settings, monkeypatch, "live")
    backend = restart.backend
    marker = restart.begin_switch()
    side = restore_switch.side_name(marker["id"], collection)
    lost = backend.data[side].pop()
    before = live(backend)
    for _ in range(2):
        with pytest.raises(ActivationError, match="not complete"):
            apply_activation(restart.settings, backend)
        assert live(backend) == before and not backend.data["catalog"]
    # Nothing was dropped, so the restore still finishes with every row.
    backend.data[side].append(lost)
    assert apply_activation(restart.settings, backend)
    assert live(backend) == restart.restored


def test_changed_live_drive_stops_the_switch_after_loading(settings, monkeypatch):
    settings, backend, source = mongo_settings(settings, monkeypatch)
    prepare_activation(settings, source)
    load = replica_activation.load_rows

    def changed_meanwhile(backend, identity, name, rows):
        count = load(backend, identity, name, rows)
        if name == "nodes":
            backend.data["catalog"][0]["revision"] += 1
        return count

    monkeypatch.setattr(replica_activation, "load_rows", changed_meanwhile)
    with pytest.raises(ActivationError, match="metadata changed"):
        apply_activation(settings, backend)
    assert backend.data["catalog"][0]["storage_channel_id"] == OLD
    assert backend.data["jobs"] == [{"_id": "old-job", "message_id": 123}]


def test_database_problem_is_retried_then_shown_instead_of_stopping_startup(
    settings, monkeypatch
):
    settings, backend, source = mongo_settings(settings, monkeypatch)
    prepare_activation(settings, source)
    waits, failures = [], 0
    transaction = backend.transaction

    def unreliable(operation):
        nonlocal failures
        if operation.__name__ == "insert" and failures > 0:
            failures -= 1
            raise DatabaseUnavailable("synthetic outage")
        return transaction(operation)

    monkeypatch.setattr(backend, "transaction", unreliable)
    monkeypatch.setattr(replica_activation, "time", SimpleNamespace(sleep=waits.append))
    before = live(backend)
    failures = 3
    with pytest.raises(ActivationError, match="next start continues"):
        apply_activation(settings, backend)
    assert waits == [2, 4]
    assert live(backend) == before

    failures = 1
    assert apply_activation(settings, backend)
    assert installed(settings)["storage_channel_id"] == NEW

    # Another instance that took over is left alone.
    prepare_activation(
        settings, candidate(settings, catalog(settings), channel=NEW - 1, tag="again")
    )
    failures = 1
    monkeypatch.setattr(
        backend, "check_owner", Mock(side_effect=DatabaseUnavailable("ownership lost"))
    )
    with pytest.raises(DatabaseUnavailable, match="ownership lost"):
        apply_activation(settings, backend)


def test_finished_restore_keeps_no_credentials_and_follows_the_environment(settings):
    value = candidate(settings, catalog(settings))
    identity = prepare_activation(settings, value)
    pending = effective_settings(settings)
    assert _apply(pending)
    directory = settings.resolved_data_dir
    # Removing local staging must not stop a drive that is already restored.
    index = directory / value["staged"]["path"]
    content = index.read_bytes()
    index.unlink()
    assert effective_settings(settings).storage_channel == NEW
    index.write_bytes(content)
    index.chmod(0o600)

    replica_activation.retire_activation(pending, replaces=OLD)
    assert not (directory / MANIFEST).exists() and not index.exists()
    assert not (directory / "recovery-archive" / identity / MANIFEST).exists()
    assert (directory / "recovery-archive" / identity / "mongodb-before.json").exists()
    left = b"".join(path.read_bytes() for path in directory.glob("*") if path.is_file())
    assert NEW_BOT.encode() not in left and b"r" * 40 not in left

    # The environment still names the old channel, then the owner updates it.
    active = effective_settings(settings)
    assert active.storage_channel == NEW
    assert active.session_secret.get_secret_value() == "s" * 40
    updated = settings.model_copy(update={"storage_channel": NEW})
    assert effective_settings(updated) is updated
    # A channel chosen later, for example for a new database, is respected.
    other = settings.model_copy(update={"storage_channel": NEW - 5})
    assert effective_settings(other) is other


def test_second_restore_still_replaces_the_channel_in_the_environment(settings):
    for channel, tag in ((NEW, "first"), (NEW - 1, "second")):
        current = effective_settings(settings)
        prepare_activation(
            current, candidate(settings, catalog(settings), channel=channel, tag=tag)
        )
        assert _apply(effective_settings(settings))
        replica_activation.retire_activation(
            effective_settings(settings), replaces=current.storage_channel
        )
    assert effective_settings(settings).storage_channel == NEW - 1

    # Restoring onto the environment's own channel leaves nothing to override.
    current = effective_settings(settings)
    value = candidate(settings, catalog(settings), tag="third")
    value["catalog"]["storage_channel_id"] = OLD
    prepare_activation(current, value)
    assert _apply(effective_settings(settings))
    replica_activation.retire_activation(settings, replaces=current.storage_channel)
    assert effective_settings(settings) is settings
    assert not (
        settings.resolved_data_dir / replica_activation.RESTORED_CHANNEL
    ).exists()


def test_restore_keeps_the_names_of_the_bots(settings):
    credentials = saved_credentials(settings)
    credentials["bot_tokens"] = [NEW_BOT, OLD_BOT]
    document = replica_activation._document(credentials, 8)
    assert [(row.label, row.enabled) for row in document.clients] == [
        ("Storage bot 1", True),
        ("Former bot", True),
        ("Former Backup Bot", False),
    ]


def test_mongo_pending_activation_never_uses_local_sqlite(settings, monkeypatch):
    settings, _backend, source = mongo_settings(settings, monkeypatch)
    local = settings.resolved_data_dir / "drive.sqlite3"
    local.parent.mkdir(parents=True, exist_ok=True)
    local.write_bytes(b"legacy local catalog")
    before = local.read_bytes()
    prepare_activation(settings, source)
    with pytest.raises(ActivationError, match="no fallback"):
        apply_activation(settings)
    assert (settings.resolved_data_dir / "drive.sqlite3").read_bytes() == before


def saved_credentials(settings, payload=None):
    from tgdrive.settings.performance_preferences import PerformancePreferences

    value = inline_candidate(payload if payload is not None else catalog(settings))
    old = ManagedDocument(
        revision=7,
        api_id=12345,
        api_hash=SecretStr("a" * 32),
        clients=[
            ManagedClient(
                id="old-bot",
                label="Former bot",
                kind="bot",
                credential=SecretStr(OLD_BOT),
            ),
            ManagedClient(
                id="old-backup-bot",
                label="Former Backup Bot",
                kind="bot",
                credential=SecretStr(BACKUP_BOT),
            ),
        ],
    )
    value["credentials"].update(
        {
            "managed_document": json.loads(old.private_bytes()),
            "preferences": value["credentials"]["preferences"]
            | {
                "performance-preferences.json": PerformancePreferences(
                    timezone="UTC", cache_memory_bytes=0
                ).model_dump(),
            },
        }
    )
    return value["credentials"]


def with_saved_settings(settings, payload=None):
    return candidate(
        settings, payload, credentials=saved_credentials(settings, payload)
    )


def test_recovery_restores_mongo_policies_and_keeps_previous_connections_disabled(
    settings,
):
    backend = cast(Backend, for_settings(settings))
    backend.db.settings.replace_one(
        {"_id": "performance-preferences"},
        {"_id": "performance-preferences", "document": {"timezone": "Asia/Tokyo"}},
        upsert=True,
    )
    value = with_saved_settings(settings, catalog(settings))
    identity = prepare_activation(settings, value)
    pending = effective_settings(settings)
    assert pending.timezone == "UTC"
    assert pending.cache_memory_bytes == 0
    assert pending.string_sessions == ()
    assert _apply(pending)
    document = read_document(settings.resolved_data_dir)
    assert document is not None
    assert [row.id for row in document.clients if row.enabled] == [
        credential_id("bot", NEW_BOT)
    ]
    assert {row.label for row in document.clients if not row.enabled} == {
        "Former bot",
        "Former Backup Bot",
    }
    saved = backend.db.settings.find_one({"_id": "performance-preferences"})
    assert saved is not None
    assert saved["document"]["timezone"] == "UTC"
    archived = json.loads(
        read_private(
            settings.resolved_data_dir
            / "recovery-archive"
            / identity
            / "mongodb-before.json"
        )
    )
    old_policy = next(
        row for row in archived["settings"] if row["_id"] == "performance-preferences"
    )
    assert old_policy["document"]["timezone"] == "Asia/Tokyo"
    assert not _apply(settings)


def test_restored_preferences_keep_the_other_fields_of_their_row(settings):
    """The document holds at most 8 transfers for older versions, the row all."""
    from tgdrive.replication.replica_activation import _restored_settings

    manifest = {"candidate": with_saved_settings(settings), "settings_revision": 1}
    row = {
        "_id": "performance-preferences",
        "document": {},
        "max_concurrent_transfers": 20,
    }
    restored = {
        item["_id"]: item for item in _restored_settings(settings, manifest, [row])
    }
    result = restored["performance-preferences"]
    assert result["max_concurrent_transfers"] == 20
    assert result["document"]["timezone"] == "UTC"


def test_mongo_activation_restores_only_saved_domain_preferences(settings, monkeypatch):
    settings, backend, _value = mongo_settings(settings, monkeypatch)
    value = with_saved_settings(settings)
    prepare_activation(settings, value)
    assert apply_activation(settings, backend)
    saved = backend.db.settings.find_one({"_id": "performance-preferences"})
    assert saved is not None and saved["document"]["timezone"] == "UTC"
    assert backend.data["jobs"] == [] and backend.data["receipts"] == []


def test_applied_manifest_rejects_missing_baseline_without_changes(
    settings, monkeypatch
):
    import tgdrive.replication.replica_activation as module

    settings, backend, _value = mongo_settings(settings, monkeypatch)
    value = with_saved_settings(settings)
    prepare_activation(settings, value)
    assert apply_activation(settings, backend)
    path = settings.resolved_data_dir / MANIFEST
    manifest = json.loads(read_private(path))
    manifest.pop("mongodb_key_before_sha256")
    module.atomic_private(path, module._raw(manifest))
    before = copy.deepcopy(backend.data)
    private_files = {
        file.relative_to(settings.resolved_data_dir): file.read_bytes()
        for file in settings.resolved_data_dir.rglob("*")
        if file.is_file()
    }
    with pytest.raises(ActivationError, match="record is invalid"):
        effective_settings(settings)
    with pytest.raises(ActivationError, match="record is invalid"):
        apply_activation(settings, backend)
    assert backend.data == before
    assert {
        file.relative_to(settings.resolved_data_dir): file.read_bytes()
        for file in settings.resolved_data_dir.rglob("*")
        if file.is_file()
    } == private_files


def test_applied_key_baseline_is_bound_to_activation_identity(settings):
    import tgdrive.replication.replica_activation as module

    value = with_saved_settings(settings, catalog(settings))
    prepare_activation(settings, value)
    path = settings.resolved_data_dir / MANIFEST
    manifest = json.loads(read_private(path))
    manifest["mongodb_key_before_sha256"] = "f" * 64
    module.atomic_private(path, module._raw(manifest))
    with pytest.raises(ActivationError, match="record is invalid"):
        effective_settings(settings)


def test_applied_mongo_settings_outage_rejects_startup_without_writes(
    settings, monkeypatch
):
    import tgdrive.replication.replica_activation as module

    settings, backend, _value = mongo_settings(settings, monkeypatch)
    value = with_saved_settings(settings)
    prepare_activation(settings, value)
    assert apply_activation(settings, backend)
    before = copy.deepcopy(backend.data)

    def unavailable(_directory):
        raise DatabaseUnavailable("MongoDB is unavailable")

    monkeypatch.setattr(module, "read_document", unavailable)
    with pytest.raises(DatabaseUnavailable, match="MongoDB is unavailable"):
        effective_settings(settings)
    assert backend.data == before


def test_applied_mongo_invalid_connection_document_still_fails_closed(
    settings, monkeypatch
):
    import tgdrive.replication.replica_activation as module

    prepare_activation(settings, candidate(settings, catalog(settings)))
    assert _apply(settings)

    def invalid(_directory):
        raise SettingsProblem("Private Telegram settings are invalid.", status=503)

    monkeypatch.setattr(module, "read_document", invalid)
    with pytest.raises(ActivationError, match="connection settings are invalid"):
        effective_settings(settings)


def test_recovery_policy_path_injection_is_rejected_before_preparation(settings):
    value = candidate(settings, catalog(settings))
    value["credentials"]["preferences"] = {"../escaped.json": {"uploads_per_bot": 2}}
    with pytest.raises(ActivationError):
        prepare_activation(settings, value)
    assert not (settings.resolved_data_dir / MANIFEST).exists()


@pytest.mark.parametrize("missing", ["managed_document", "preferences", "bot-policy"])
def test_incomplete_recovery_settings_are_rejected_before_preparation(
    settings, missing
):
    before = catalog(settings)
    value = candidate(settings, before)
    if missing == "bot-policy":
        value["credentials"]["preferences"].pop("bot-preferences.json")
    else:
        value["credentials"].pop(missing)
    with pytest.raises(ActivationError):
        prepare_activation(settings, value)
    assert installed(settings) == before
    assert not (settings.resolved_data_dir / MANIFEST).exists()


def test_archive_symlink_leaves_catalog_untouched(settings):
    before = catalog(settings)
    value = candidate(settings, before)
    prepare_activation(settings, value)
    outside = settings.resolved_data_dir.parent / "outside"
    outside.mkdir()
    (settings.resolved_data_dir / "recovery-archive").symlink_to(
        outside, target_is_directory=True
    )
    with pytest.raises(ActivationError, match="archive path is unsafe"):
        _apply(settings)
    assert list(outside.iterdir()) == []
    assert installed(settings) == before


def test_connection_edit_after_confirmation_stops_before_catalog_replacement(settings):
    before = catalog(settings)
    prepare_activation(settings, candidate(settings, before))
    changed = ManagedDocument(
        revision=1,
        api_id=44444,
        api_hash=SecretStr("e" * 32),
        clients=[
            ManagedClient(
                id="changed-bot",
                label="Changed",
                kind="bot",
                credential=SecretStr(OLD_BOT),
            )
        ],
    )
    save_document(settings.resolved_data_dir, changed, 0)
    with pytest.raises(ActivationError, match="Connection settings changed"):
        _apply(settings)
    assert installed(settings) == before
    assert not (settings.resolved_data_dir / "recovery-archive").exists()


def test_full_historical_connection_list_is_archived_without_auto_enabling_it(settings):
    credentials = inline_candidate(catalog(settings))["credentials"]
    historical = ManagedDocument(
        revision=1,
        api_id=12345,
        api_hash=SecretStr("a" * 32),
        clients=[
            ManagedClient(
                id=f"old-bot-{i}",
                label=f"Former bot {i}",
                kind="bot",
                credential=SecretStr(str(100000 + i) + ":" + "a" * 24),
            )
            for i in range(50)
        ],
    )
    credentials["managed_document"] = json.loads(historical.private_bytes())
    value = candidate(settings, catalog(settings), credentials=credentials)
    prepare_activation(settings, value)
    assert _apply(settings)
    saved = read_document(settings.resolved_data_dir)
    assert saved is not None
    # The recovery bot plus every former connection: no account count limit.
    assert len(saved.clients) == 51
    assert sum(row.enabled for row in saved.clients) == 1
    manifest = json.loads(read_private(settings.resolved_data_dir / MANIFEST))
    assert (
        len(manifest["candidate"]["credentials"]["managed_document"]["clients"]) == 50
    )


def database_snapshot(settings):
    from tgdrive.recovery.mongo_backup import COLLECTIONS

    backend = cast(Backend, for_settings(settings))
    records = {name: copy.deepcopy(backend.data.get(name, [])) for name in COLLECTIONS}
    from tgdrive.core.encryption import key_record

    records["settings"].append(key_record(settings.encryption_key))
    records["jobs"] = [
        {
            "_id": "interrupted-upload",
            "data": {
                "id": "interrupted-upload",
                "phase": "uploading",
                "status": "running",
                "current": 3,
                "total": 42,
                "error": None,
                "created_at": 1000.0,
                "updated_at": 1001.0,
                "context": {
                    "kind": "upload",
                    "name": "original.bin",
                    "destination": "/",
                    "local_path": "/old-host/private.upload",
                    "multipart_plan": {"parts": [{"message_id": 123}]},
                },
            },
        },
    ]
    records["sessions"] = [{"_id": "old-browser-cookie"}]
    records["identities"] = [{"_id": "old-login-identity"}]
    records["bot_folders"] = [{"_id": "saved-folder", "node_id": "root"}]
    records["settings"].append(
        {
            "_id": "extra-saved-policy",
            "document": {
                "at": datetime(2026, 10, 28, tzinfo=UTC),
                "value": Binary(b"saved", subtype=128),
            },
        }
    )
    return records


def test_wrong_deployment_key_is_rejected_before_preparing_activation(settings):
    from tgdrive.core.encryption import key_record

    database = database_snapshot(settings)
    database["settings"] = [key_record("f" * 64)]
    value = candidate(settings, catalog(settings), database=database)
    before = copy.deepcopy(cast(Backend, for_settings(settings)).data)
    with pytest.raises(ActivationError, match="ENCRYPTION_KEY does not match"):
        prepare_activation(settings, value)
    assert cast(Backend, for_settings(settings)).data == before
    assert not (settings.resolved_data_dir / MANIFEST).exists()


@pytest.mark.parametrize("interrupted", [False, True])
def test_unified_file_restores_database_settings_and_history_safely(
    settings, interrupted
):
    from argon2 import PasswordHasher

    before = catalog(settings)
    database = database_snapshot(settings)
    value = candidate(
        settings,
        before,
        database=database,
        backup_config={"channel": OLD, "token": BACKUP_BOT},
    )
    backend = cast(Backend, for_settings(settings))
    backend.data["sessions"] = [{"_id": "current-browser-cookie"}]
    prepare_activation(settings, value)
    manifest = json_util.loads(
        read_private(settings.resolved_data_dir / MANIFEST),
        json_options=json_util.JSONOptions(tz_aware=True),
    )
    normalized = manifest["candidate"]
    assert normalized["backup_config"] == value["backup_config"]
    assert "database" not in normalized
    pending = effective_settings(settings)
    if interrupted:
        backend.fail_insert = True
        with pytest.raises(RuntimeError, match="transaction interruption"):
            _apply(pending)
        assert installed(settings) == before
        assert not backend.db.settings.find_one({"_id": "extra-saved-policy"})
        assert backend.data["sessions"] == [{"_id": "current-browser-cookie"}]
    assert _apply(pending)
    restored = installed(settings)
    assert restored["storage_channel_id"] == value["catalog"]["storage_channel_id"]
    assert restored["drive_id"] == value["catalog"]["drive_id"]
    assert next(iter(restored["root"]["children"].values()))["message_id"] == 1123
    assert restored["shares"] == before["shares"]
    assert (
        backend.db.settings.find_one({"_id": "extra-saved-policy"})
        == database["settings"][-1]
    )
    assert backend.data["bot_folders"] == database["bot_folders"]
    assert backend.data["sessions"] == [] and backend.data["identities"] == []
    assert backend.data["operations"] == [] and backend.data["receipts"] == []
    assert backend.data["deletions"] == [] and backend.data["preparations"] == []
    assert backend.data["backups"] == []
    history = backend.data["jobs"]
    assert len(history) == 1 and history[0]["archived"] is True
    assert history[0]["status"] == "cancelled"
    assert history[0]["summary"]["name"] == "original.bin"
    assert history[0]["summary"]["retained"] is False
    assert "data" not in history[0] and "context" not in history[0]["summary"]
    row = backend.db.settings.find_one({"_id": "bootstrap"})
    assert row is not None
    bootstrap = row["document"]
    assert PasswordHasher().verify(
        bootstrap["ADMIN_PASSWORD_HASH"], "test activation password"
    )
    assert bootstrap["STORAGE_CHANNEL"] == NEW
    assert bootstrap["BOT_TOKENS"] == NEW_BOT and bootstrap["STRING_SESSIONS"] == ""
    assert not _apply(pending)


def test_unified_file_recovers_a_missing_mongodb_catalog(settings):
    value = candidate(settings, catalog(settings), database=database_snapshot(settings))
    backend = cast(Backend, for_settings(settings))
    backend.data = {name: [] for name in backend.data}
    prepare_activation(settings, value)
    assert _apply(effective_settings(settings))
    assert installed(settings)["storage_channel_id"] == NEW
    assert backend.db.settings.find_one({"_id": "extra-saved-policy"})


@pytest.mark.parametrize("change", ["revision", "drive-id", "backup-channel"])
def test_unified_file_rejects_mismatched_database_or_backup_before_activation(
    settings, change
):
    before = catalog(settings)
    database = database_snapshot(settings)
    backup_config = None
    if change == "revision":
        database["catalog"][0]["revision"] += 1
    elif change == "drive-id":
        database["catalog"][0]["drive_id"] = "other-drive"
    else:
        backup_config = {"channel": NEW, "token": BACKUP_BOT}
    value = candidate(settings, before, database=database, backup_config=backup_config)
    with pytest.raises(ActivationError):
        prepare_activation(settings, value)
    assert installed(settings) == before
    assert not (settings.resolved_data_dir / MANIFEST).exists()


def test_staged_activation_streams_bounded_batches_and_retains_history(
    settings, monkeypatch
):
    before = catalog(settings)
    jobs = (
        {"_id": f"job-{index}", "archived": True, "summary": {"name": "Saved"}}
        for index in range(700)
    )
    value, _index = staged_candidate(settings, jobs=jobs)
    batches = []
    original = Collection.insert_many

    def insert(collection, rows, **kwargs):
        batches.append((collection.name, len(rows)))
        return original(collection, rows, **kwargs)

    monkeypatch.setattr(Collection, "insert_many", insert)
    monkeypatch.setattr(restore_switch, "_BATCH_ROWS", 256)
    prepare_activation(settings, value)
    assert installed(settings) == before
    manifest = read_private(settings.resolved_data_dir / MANIFEST)
    assert len(manifest) < 16 * 1024
    assert b'"database"' not in manifest and b'"root"' not in manifest
    assert _apply(effective_settings(settings))
    after = installed(settings)
    assert after["storage_channel_id"] == NEW
    assert next(iter(after["root"]["children"].values()))["message_id"] == 1123
    assert after["shares"] == before["shares"]
    backend = cast(Backend, for_settings(settings))
    assert len(backend.data["jobs"]) == 700
    assert [count for name, count in batches if name.endswith("_jobs")] == [
        256,
        256,
        188,
    ]
    assert backend.data["operations"] == [] and backend.data["deletions"] == []
    assert backend.data["preparations"] == [] and backend.data["sessions"] == []
    assert backend.data["identities"] == [] and backend.data["receipts"] == []
    assert max(count for _name, count in batches) <= 256
    assert not _apply(settings)


@pytest.mark.parametrize(
    "change",
    [
        "digest",
        "permissions",
        "symlink",
        "parent_symlink",
        "path",
        "credentials",
        "channel",
        "key",
    ],
)
def test_staged_activation_refuses_changed_or_unsafe_source_before_prepare(
    settings, change
):
    from tgdrive.core.encryption import key_record
    from tgdrive.recovery.staged_snapshot import stage_snapshot

    value, index = staged_candidate(settings)
    if change == "digest":
        value["staged"]["sha256"] = "0" * 64
    elif change == "permissions":
        index.path.chmod(0o644)
    elif change == "symlink":
        target = index.path.with_suffix(".saved")
        index.path.rename(target)
        index.path.symlink_to(target)
    elif change == "parent_symlink":
        parent = index.path.parent
        target = parent.with_name("saved")
        parent.rename(target)
        parent.symlink_to(target, target_is_directory=True)
    elif change == "path":
        value["staged"]["path"] = "recovery-staging/../snapshot.sqlite"
    elif change == "credentials":
        value["credentials"]["session_secret"] = "changed" * 8
    elif change == "channel":
        value["catalog"]["storage_channel_id"] = -100999999
    else:
        source = index.path.with_suffix(".json")
        raw = json_util.loads(source.read_bytes())
        raw["database"]["settings"] = [key_record("f" * 64)]
        source.write_text(json_util.dumps(raw), encoding="utf-8")
        index.path.unlink()
        value["staged"]["sha256"] = stage_snapshot(source, index.path).digest
    before = copy.deepcopy(cast(Backend, for_settings(settings)).data)
    with pytest.raises(ActivationError):
        prepare_activation(settings, value)
    assert cast(Backend, for_settings(settings)).data == before
    assert not (settings.resolved_data_dir / MANIFEST).exists()


@pytest.mark.parametrize("relative", ["a" * 4097, "é" * 2049], ids=["ascii", "utf8"])
def test_staged_descriptor_path_budget_precedes_derived_allocations(
    settings, monkeypatch, relative
):
    import tgdrive.replication.replica_activation as module

    class UnexpandedPath(str):
        def split(self, *args, **kwargs):
            pytest.fail("Split an oversized staged descriptor path")

        def encode(self, *args, **kwargs):
            assert len(self) <= 4096, "Encoded an oversized staged path"
            return super().encode(*args, **kwargs)

    monkeypatch.setattr(
        module, "Path", lambda *_args: pytest.fail("Constructed an oversized Path")
    )
    descriptor = {"path": UnexpandedPath(relative), "sha256": "a" * 64}
    with pytest.raises(ActivationError) as failure:
        module._staged_source(settings, descriptor)
    assert failure.value.code == "ACTIVATION_RESOURCE_LIMIT"
    assert failure.value.status == 409
    assert "4096 UTF-8 byte limit" in str(failure.value)


@pytest.mark.parametrize("relative", ["a" * 4096, "é" * 2048], ids=["ascii", "utf8"])
def test_staged_descriptor_path_budget_accepts_exact_utf8_boundary(
    settings, monkeypatch, relative
):
    import tgdrive.replication.replica_activation as module

    class PathValidationReached(Exception):
        pass

    def check_path(value):
        assert value == relative
        raise PathValidationReached

    monkeypatch.setattr(module, "Path", check_path)
    with pytest.raises(PathValidationReached):
        module._staged_source(settings, {"path": relative, "sha256": "a" * 64})


def test_pending_staged_descriptor_overflow_preserves_input_before_path_or_identity(
    settings, monkeypatch
):
    import tgdrive.replication.replica_activation as module

    value, index = staged_candidate(settings)
    prepare_activation(settings, value)
    path = settings.resolved_data_dir / MANIFEST
    manifest = json_util.loads(read_private(path))
    manifest["candidate"]["staged"]["path"] = "a/" * (3 * 1024**2 // 2) + "index"
    original = module._raw(manifest)
    module.atomic_private(path, original)
    backend = cast(Backend, for_settings(settings))
    before = copy.deepcopy(backend.data)
    digest = index.digest
    monkeypatch.setattr(
        module, "Path", lambda *_args: pytest.fail("Constructed the oversized Path")
    )
    monkeypatch.setattr(
        module,
        "_activation_identity",
        lambda *_args: pytest.fail("Constructed the rejected activation identity"),
    )
    with pytest.raises(ActivationError) as failure:
        module._load(settings)
    assert failure.value.code == "ACTIVATION_RESOURCE_LIMIT"
    assert failure.value.status == 409
    assert "4096 UTF-8 byte limit" in str(failure.value)
    assert path.read_bytes() == original
    assert index.digest == digest
    assert backend.data == before
    assert not (path.parent / "recovery-archive").exists()


def test_staged_activation_rechecks_index_and_replays_atomic_failure(settings):
    value, index = staged_candidate(settings)
    backend = cast(Backend, for_settings(settings))
    before = live(backend)
    prepare_activation(settings, value)
    original = index.path.read_bytes()
    with index.path.open("ab") as changed:
        changed.write(b"changed")
    with pytest.raises(ActivationError):
        _apply(settings)
    assert live(backend) == before
    index.path.write_bytes(original)
    backend.fail_insert = True
    with pytest.raises(RuntimeError, match="transaction interruption"):
        _apply(settings)
    assert live(backend) == before
    assert _apply(settings)
    assert installed(settings)["storage_channel_id"] == NEW
    assert not _apply(settings)


def test_existing_large_preservation_archive_is_checked_without_loading(
    settings, monkeypatch
):
    import tgdrive.replication.replica_activation as module

    archive = settings.resolved_data_dir / "recovery-archive" / "private"
    archive.mkdir(parents=True, mode=0o700)
    path = archive / "mongodb-before.json"
    with path.open("wb") as source:
        source.truncate(128 * 1024**2)
    path.chmod(0o600)
    monkeypatch.setattr(
        module, "private_reader", lambda _path: pytest.fail("read whole archive")
    )
    module._preserve_mongo(for_settings(settings), archive)


def test_staged_policy_normalization_remains_replayable(settings):
    from tgdrive.recovery.staged_snapshot import stage_snapshot

    value, index = staged_candidate(settings)
    source = index.path.with_suffix(".json")
    raw = json_util.loads(source.read_bytes())
    raw["credentials"]["preferences"]["performance-preferences.json"] = {
        "timezone": "UTC"
    }
    value["credentials"] = copy.deepcopy(raw["credentials"])
    source.write_text(json_util.dumps(raw), encoding="utf-8")
    index.path.unlink()
    value["staged"]["sha256"] = stage_snapshot(source, index.path).digest
    prepare_activation(settings, value)
    assert effective_settings(settings).timezone == "UTC"
    assert _apply(settings)
    assert not _apply(settings)


@pytest.mark.parametrize("failure", [None, "history", "insert"])
def test_staged_activation_closes_partial_iterators_in_their_worker(
    settings, monkeypatch, failure
):
    from tgdrive.recovery.staged_snapshot import StagedSnapshot, stage_snapshot

    jobs = (
        [{"_id": "bad", "archived": True, "summary": "invalid"}]
        if failure == "history"
        else []
    )
    value, index = staged_candidate(settings, jobs=jobs)
    if failure == "insert":
        source = index.path.with_suffix(".json")
        raw = json_util.loads(source.read_bytes())
        template = next(
            row for row in raw["database"]["nodes"] if row["kind"] == "file"
        )
        raw["database"]["nodes"].extend(
            dict(
                template,
                _id=f"bulk-{number}",
                name=f"bulk-{number}.bin",
                name_key=f"bulk-{number}.bin",
            )
            for number in range(600)
        )
        source.write_text(json_util.dumps(raw), encoding="utf-8")
        index.path.unlink()
        value["staged"]["sha256"] = stage_snapshot(source, index.path).digest
    observed, closed = [], []
    original = StagedSnapshot.records

    def tracked(snapshot, collection):
        def stream():
            origin = threading.get_ident()
            try:
                yield from original(snapshot, collection)
            finally:
                closed.append((origin, threading.get_ident()))

        iterator = stream()
        observed.append(iterator)  # Retain it as an exception traceback/GC could.
        return iterator

    monkeypatch.setattr(StagedSnapshot, "records", tracked)
    with ThreadPoolExecutor(max_workers=1) as worker:
        try:
            if failure == "history":
                with pytest.raises(ActivationError):
                    worker.submit(prepare_activation, settings, value).result()
            else:
                worker.submit(prepare_activation, settings, value).result()
                if failure == "insert":
                    cast(Backend, for_settings(settings)).fail_insert = True
                    with pytest.raises(RuntimeError, match="transaction interruption"):
                        worker.submit(_apply, settings).result()
            assert observed and all(iterator.gi_frame is None for iterator in observed)
            assert closed and all(origin == closer for origin, closer in closed)
        finally:
            # Keep a failing regression safe to collect on the test's thread.
            worker.submit(lambda: [iterator.close() for iterator in observed]).result()


def test_oversize_pending_activation_is_a_preserved_resource_limit(settings):
    path = settings.resolved_data_dir / MANIFEST
    path.parent.mkdir(parents=True)
    with path.open("wb") as record:
        record.write(b"preserve this activation")
        record.truncate(64 * 1024**2 + 1)
    path.chmod(0o600)
    before = path.stat()
    backend = cast(Backend, for_settings(settings))
    database = copy.deepcopy(backend.data)
    for load in (effective_settings, _apply):
        with pytest.raises(ActivationError) as failure:
            load(settings)
        assert failure.value.code == "ACTIVATION_RESOURCE_LIMIT"
        assert failure.value.status == 409
        detail = str(failure.value)
        assert len(detail) < 400
        assert "64 MiB compatibility admission limit" in detail
        assert (
            "does not establish corruption" in detail
            and "record is preserved" in detail
        )
        assert (
            "intact compatible archive" in detail
            and "no fallback is established" in detail
        )
        assert "docs/backup-recovery.md" in detail
    assert backend.data == database
    assert path.stat().st_size == before.st_size
    assert path.stat().st_mtime_ns == before.st_mtime_ns
    assert list(path.parent.iterdir()) == [path]


@pytest.mark.parametrize("step", ["decode", "catalog"])
def test_pending_activation_memory_exhaustion_is_not_misreported_as_corruption(
    settings, monkeypatch, step
):
    import tgdrive.replication.replica_activation as module

    prepare_activation(settings, candidate(settings, catalog(settings)))
    path = settings.resolved_data_dir / MANIFEST
    original = path.read_bytes()

    def exhausted(*_args, **_kwargs):
        raise MemoryError("Synthetic allocation failure")

    if step == "decode":
        monkeypatch.setattr(module, "read_legacy_value", exhausted)
    else:
        from tgdrive.recovery.staged_snapshot import StagedSnapshot

        monkeypatch.setattr(StagedSnapshot, "records", exhausted)
    with pytest.raises(ActivationError) as failure:
        effective_settings(settings)
    assert failure.value.code == "ACTIVATION_RESOURCE_LIMIT"
    assert "available memory" in str(failure.value)
    assert len(str(failure.value)) < 400
    assert path.read_bytes() == original
    assert not (path.parent / "recovery-archive").exists()


def test_legacy_whole_manifest_resource_limit_precedes_candidate_construction(
    settings, monkeypatch
):
    import tgdrive.recovery.staged_snapshot as staged
    import tgdrive.replication.replica_activation as module

    prepare_activation(settings, candidate(settings, catalog(settings)))
    path = settings.resolved_data_dir / MANIFEST
    original = path.read_bytes()
    before = copy.deepcopy(cast(Backend, for_settings(settings)).data)
    monkeypatch.setattr(staged, "MAX_VALUE_ITEMS", 32)
    monkeypatch.setattr(
        module,
        "_candidate",
        lambda *_args: pytest.fail("Constructed excessive candidate"),
    )
    with pytest.raises(ActivationError) as failure:
        effective_settings(settings)
    assert failure.value.code == "ACTIVATION_RESOURCE_LIMIT"
    assert path.read_bytes() == original
    assert cast(Backend, for_settings(settings)).data == before
    assert not (path.parent / "recovery-archive").exists()


def test_bounded_legacy_loader_preserves_canonical_extended_json_and_identity(settings):
    import io

    import tgdrive.replication.replica_activation as module

    database = database_snapshot(settings)
    jobs = [
        {
            "_id": "typed-history",
            "archived": True,
            "summary": {
                "name": "Typed history",
                "at": datetime(2026, 10, 28, tzinfo=UTC),
                "large": Int64(2**40),
                "binary": Binary(b"typed", 128),
            },
        }
    ]
    value, _index = staged_candidate(settings, database=database, jobs=jobs)
    identity = prepare_activation(settings, value)
    path = settings.resolved_data_dir / MANIFEST
    loaded = module._load(settings)
    assert loaded is not None
    assert loaded["id"] == identity == module._activation_identity(loaded)
    assert module._raw(loaded) == path.read_bytes()
    assert effective_settings(settings).storage_channel == NEW
    roundtrip = module.read_legacy_value(
        io.BytesIO(
            module._raw({"decimal": Decimal128("NaN"), "floating": float("nan")})
        )
    )
    assert (
        isinstance(roundtrip["decimal"], Decimal128)
        and roundtrip["decimal"].to_decimal().is_nan()
    )
    assert math.isnan(roundtrip["floating"])


def test_activation_writer_rejects_unreadable_phase_before_replacing_the_record(
    settings, monkeypatch
):
    import tgdrive.recovery.staged_snapshot as staged
    import tgdrive.replication.replica_activation as module

    prepare_activation(settings, candidate(settings, catalog(settings)))
    path = settings.resolved_data_dir / MANIFEST
    original = path.read_bytes()
    value = module._load(settings)
    assert value is not None
    value["phase"] = "preserved"
    monkeypatch.setattr(staged, "MAX_VALUE_ITEMS", 8)
    with pytest.raises(ActivationError) as failure:
        module._write(settings, value)
    assert failure.value.code == "ACTIVATION_RESOURCE_LIMIT"
    assert path.read_bytes() == original
    assert json.loads(original)["phase"] == "prepared"
    assert {entry.name for entry in path.parent.iterdir()} == {
        MANIFEST,
        "recovery-staging",
    }


@pytest.mark.parametrize("interrupted", [False, True])
@pytest.mark.parametrize("kind", ["video", "pdf"])
def test_activation_keeps_reading_position_but_invalidates_writer(
    settings, interrupted, kind
):
    backend = cast(Backend, for_settings(settings))
    identity = next(
        row["_id"] for row in backend.data["nodes"] if row["kind"] == "file"
    )
    progress = (
        {
            "position_seconds": 20.0,
            "duration_seconds": 200.0,
            "updated_at": 1000.0,
        }
        if kind == "video"
        else {"page_number": 2, "page_count": 3, "updated_at": 1000.0}
    )
    field = kind + "_progress"
    old_writer = {
        "id": "a" * 32,
        "sequence": 1,
        "started_at": 999.0,
        "saved_at": 1000.0,
        "closed": False,
    }
    backend.db.nodes.update_one(
        {"_id": identity},
        {"$set": {field: progress, field + "_session": old_writer}},
    )
    value, _index = staged_candidate(settings)
    prepare_activation(settings, value)
    pending = effective_settings(settings)
    if interrupted:
        backend.fail_insert = True
        with pytest.raises(RuntimeError, match="transaction interruption"):
            _apply(pending)
        preserved = backend.db.nodes.find_one({"_id": identity})
        assert preserved is not None
        assert preserved[field] == progress
        assert preserved[field + "_session"] == old_writer
    assert _apply(pending)
    restored = backend.db.nodes.find_one({"_id": identity})
    assert restored is not None
    assert restored["message_id"] == 1123
    assert restored[field] == progress
    assert field + "_session" not in restored
    assert field not in json_util.dumps(installed(settings))


def test_missing_backing_probe_preserves_prepared_activation_and_original_catalog(
    settings,
):
    import tgdrive.replication.replica_activation as module

    backend = cast(Backend, for_settings(settings))
    proposed = candidate(settings, catalog(settings))
    before = copy.deepcopy(backend.data)
    prepare_activation(settings, proposed)
    manifest = settings.resolved_data_dir / MANIFEST
    original = manifest.read_bytes()
    settings.data_backing_capacity_dir = settings.resolved_data_dir / "missing-probe"
    with pytest.raises(OSError):
        _apply(settings)
    assert manifest.read_bytes() == original
    assert backend.data == before
    value = module._load(settings)
    assert value is not None and value["phase"] == "prepared"
    assert not list((settings.resolved_data_dir / "recovery-archive").rglob("*.tmp"))


@pytest.mark.parametrize("with_database", [False, True])
def test_obsolete_v1_inline_candidate_and_manifest_fail_with_v2_reimport_guidance(
    settings, with_database
):
    import tgdrive.replication.replica_activation as module

    before = catalog(settings)
    inline = inline_candidate(before)
    if with_database:
        inline["database"] = database_snapshot(settings)
    with pytest.raises(ActivationError) as prepared_error:
        prepare_activation(settings, inline)
    assert prepared_error.value.code == "LEGACY_RECOVERY_RECORD"
    assert "V2" in str(prepared_error.value)
    assert (
        "re-inspect" in str(prepared_error.value).lower()
        or "re-import" in str(prepared_error.value).lower()
    )
    assert not (settings.resolved_data_dir / MANIFEST).exists()

    manifest_path = settings.resolved_data_dir / MANIFEST
    manifest_value = {
        "version": 1,
        "candidate": inline,
        "expected": {"kind": "missing"},
        "settings_revision": 0,
        "settings_sha256": None,
        "backend": "mongodb",
        "mongodb_key_before_sha256": None,
        "phase": "prepared",
    }
    manifest_value["id"] = module._activation_identity(manifest_value)
    module.atomic_private(manifest_path, module._raw(manifest_value))
    original_bytes = manifest_path.read_bytes()
    for check in (effective_settings, _apply):
        with pytest.raises(ActivationError) as manifest_error:
            check(settings)
        assert manifest_error.value.code == "LEGACY_RECOVERY_RECORD"
        assert "V2" in str(manifest_error.value)
    assert manifest_path.read_bytes() == original_bytes
    assert installed(settings) == before


@pytest.mark.parametrize("dead_phase", ["catalog", "configured"])
def test_removed_activation_phases_are_rejected_and_never_written(
    settings, monkeypatch, dead_phase
):
    import tgdrive.replication.replica_activation as module

    value, _index = staged_candidate(settings)
    seen_phases = []
    original_write = module._write

    def record_write(config, payload, **kwargs):
        seen_phases.append(payload["phase"])
        return original_write(config, payload, **kwargs)

    monkeypatch.setattr(module, "_write", record_write)
    prepare_activation(settings, value)
    assert _apply(settings)
    assert seen_phases == ["prepared", "preserved", "installing", "applied"]

    manifest_path = settings.resolved_data_dir / MANIFEST
    manifest = json.loads(read_private(manifest_path))
    manifest["phase"] = dead_phase
    module.atomic_private(manifest_path, module._raw(manifest))
    with pytest.raises(ActivationError):
        effective_settings(settings)


def test_corrupt_dual_source_or_empty_candidates_are_not_misclassified_as_v1(
    settings,
):
    import tgdrive.replication.replica_activation as module

    dual_source, _ = staged_candidate(settings)
    dual_source["database"] = database_snapshot(settings)
    for corrupt in (dual_source, {"complete": False}, {}):
        assert module.is_legacy_inline_candidate(corrupt) is False
        with pytest.raises(ActivationError) as error:
            prepare_activation(settings, corrupt)
        assert error.value.code == "RECOVERY_ACTIVATION_FAILED"


@pytest.mark.parametrize("removed", [False, True])
def test_a_restore_finishes_a_deletion_that_was_running_at_the_backup(
    settings, monkeypatch, removed
):
    """A folder that is already half gone must not come back as an item in Trash."""
    from tests.support.mongo_fixtures import FakeMongoBackend
    from tgdrive.storage import catalog_common, catalog_deletions

    monkeypatch.setattr(catalog_common, "BATCH_SIZE", 2)
    monkeypatch.setattr(catalog_deletions, "LISTED_AT_ONCE", 2)
    source = FakeMongoBackend()
    for name, rows in cast(Backend, for_settings(settings)).data.items():
        source.db[name].rows = copy.deepcopy(rows)
    drive = MongoStore(cast(MongoBackend, source))
    folder = "/" + drive.create_folder("/", "Large")["id"]
    for number in range(200, 207):
        drive.add_file(folder, f"{number}.txt", number, 1)
    drive.set_trashed(folder, True)
    intent = drive.begin_deletion(folder, channel_id=OLD)

    class Stopped(Exception):
        pass

    def stop(gone, _items):
        if gone:
            raise Stopped

    if removed:
        with pytest.raises(Stopped):
            drive.finish_deletion(intent["id"], report=stop)
    items = drive.db.nodes.count_documents({})
    assert items == (8 if removed else 10)
    payload = drive.export()
    database = database_snapshot(settings)
    for name in ("catalog", "nodes", "shares", "operations", "deletions"):
        database[name] = copy.deepcopy(source.db[name].rows)
    drive.close()
    value = candidate(settings, payload, database=database)
    prepare_activation(settings, value)
    assert _apply(effective_settings(settings))

    restored = FakeMongoBackend()
    for name, rows in cast(Backend, for_settings(settings)).data.items():
        restored.db[name].rows = copy.deepcopy(rows)
    store = MongoStore(cast(MongoBackend, restored))
    assert store.list_trash() == {}
    [waiting] = store.pending_deletions()
    assert waiting["root_id"] == folder[1:] and waiting["channel_id"] == NEW
    # The restored history can still hold a job with the old ID.
    assert waiting["id"] != intent["id"]
    assert store.db.nodes.count_documents({}) == items
    store.export()
    store.finish_deletion(waiting["id"])
    assert store.db.nodes.count_documents({}) == 2
    assert store.statistics() == {
        "files": 1,
        "folders": 0,
        "total_bytes": 42,
        "trashed_files": 0,
        "trashed_bytes": 0,
    }
    store.close()


def test_a_count_of_the_totals_does_not_stop_a_prepared_restore(settings, monkeypatch):
    """The background count can finish after the owner has confirmed the restore."""
    from tgdrive.storage import catalog_totals, catalog_tree

    monkeypatch.setattr(catalog_totals.CatalogTotals, "recount_soon", lambda _self: 0)
    monkeypatch.setattr(catalog_tree, "COUNTED_AT_ONCE", 1)
    value = candidate(settings)
    backend = for_settings(settings)
    sessions = SimpleNamespace(start_session=lambda **_kwargs: nullcontext(object()))
    monkeypatch.setattr(backend, "client", sessions, raising=False)
    live = MongoStore(backend)
    folder = "/" + live.create_folder("/", "Large")["id"]
    live.add_file(folder, "1.txt", 200, 1)
    live.set_trashed(folder, True)
    prepare_activation(settings, value)
    live._totals.recount()
    assert live.statistics()["trashed_files"] == 1
    live.close()
    assert _apply(effective_settings(settings))
    assert installed(settings)["storage_channel_id"] == NEW
