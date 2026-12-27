"""MongoDB-only startup must not replace saved or partially lost drive state."""

from types import SimpleNamespace
from typing import cast
from unittest.mock import Mock

import pytest
from pymongo.errors import InvalidURI

from tgdrive.core.errors import CorruptStoreError
from tgdrive.recovery.mongo_backup import COLLECTIONS
from tgdrive.storage.mongo import (
    DatabaseUnavailable,
    MongoBackend,
    _compression,
    database_is_empty,
    for_settings,
    initialize_if_empty,
)


class Collections(dict):
    __getattr__ = dict.__getitem__


@pytest.fixture
def backend():
    collections = Collections(
        {
            name: SimpleNamespace(find_one=Mock(return_value=None))
            for name in COLLECTIONS
        }
    )
    return SimpleNamespace(
        db=collections,
        fence=Mock(),
        transaction=lambda callback: callback(None),
    )


def test_missing_mongodb_configuration_has_no_local_backend_fallback():
    with pytest.raises(DatabaseUnavailable, match="MONGODB_URI is required"):
        for_settings(SimpleNamespace(mongodb_uri=None))


def test_malformed_uri_error_does_not_expose_database_credentials(monkeypatch):
    secret = "mongodb://private-user:private-password@synthetic.invalid"
    monkeypatch.setattr(
        "tgdrive.storage.mongo.MongoClient", Mock(side_effect=InvalidURI(secret))
    )
    with pytest.raises(DatabaseUnavailable, match="configuration is invalid") as caught:
        MongoBackend(secret, "tgdrive")
    assert "private-user" not in str(caught.value)
    assert "private-password" not in str(caught.value)
    assert caught.value.__suppress_context__


@pytest.mark.parametrize("collection", ["settings", "jobs", "nodes", "backups"])
def test_missing_catalog_with_saved_records_is_never_initialized(
    tmp_path, monkeypatch, backend, collection
):
    backend.db[collection].find_one.return_value = {"_id": "saved"}
    create = Mock()
    monkeypatch.setattr(
        "tgdrive.storage.mongo_store.MongoStore.initialize_catalog", create
    )
    with pytest.raises(CorruptStoreError, match="saved drive state"):
        initialize_if_empty(SimpleNamespace(resolved_data_dir=tmp_path), backend)
    create.assert_not_called()


def test_encryption_record_alone_is_existing_drive_state(backend):
    assert database_is_empty(backend)
    backend.db.settings.find_one.return_value = {"_id": "encryption"}
    assert not database_is_empty(backend)


def test_existing_catalog_is_reused_without_initialization(
    tmp_path, monkeypatch, backend
):
    backend.db.catalog.find_one.return_value = {"_id": "catalog"}
    create = Mock()
    monkeypatch.setattr(
        "tgdrive.storage.mongo_store.MongoStore.initialize_catalog", create
    )
    assert not initialize_if_empty(SimpleNamespace(resolved_data_dir=tmp_path), backend)
    create.assert_not_called()


def test_first_setup_rolls_back_catalog_when_initial_settings_cannot_be_saved(
    tmp_path, monkeypatch
):
    from tests.support.app_fixtures import make_settings
    from tests.support.mongo_fixtures import register_test_backend

    settings = make_settings(tmp_path)
    backend = register_test_backend(monkeypatch, settings)
    backend.db.settings.insert_many = Mock(side_effect=RuntimeError("write failed"))

    with pytest.raises(RuntimeError, match="write failed"):
        initialize_if_empty(settings, cast(MongoBackend, backend))

    assert backend.db.catalog.find_one({}) is None
    assert backend.db.nodes.find_one({}) is None


def test_first_setup_applies_initial_connections_without_a_restart(
    tmp_path, monkeypatch
):
    from tests.support.app_fixtures import make_settings
    from tests.support.mongo_fixtures import register_test_backend
    from tgdrive.settings.management import ConnectionManager

    settings = make_settings(tmp_path)
    backend = register_test_backend(monkeypatch, settings)
    assert initialize_if_empty(settings, cast(MongoBackend, backend))

    manager = ConnectionManager(settings, SimpleNamespace(mongo=backend))
    assert settings.managed_revision == 1
    assert tuple(row.id for row in manager.active) == settings.managed_client_ids


def test_recovery_shell_session_survives_clean_catalog_initialization(
    tmp_path, monkeypatch
):
    from tests.support.app_fixtures import make_settings
    from tests.support.mongo_fixtures import register_test_backend
    from tgdrive.core.security import SessionManager

    settings = make_settings(tmp_path)
    backend = register_test_backend(monkeypatch, settings)
    sessions = SessionManager(b"k" * 32, 300, mongo_backend=backend)
    token = sessions.create(recovery_shell=True)

    assert initialize_if_empty(settings, cast(MongoBackend, backend))
    assert backend.db.catalog.find_one({"_id": "catalog"}) is not None
    assert SessionManager(b"k" * 32, 300, mongo_backend=backend).verify(token)


@pytest.mark.parametrize(
    ("uri", "compressed"),
    [
        ("mongodb://user:pw@mongodb:27017/drive?replicaSet=rs0", False),
        ("mongodb://localhost,127.0.0.1:27018,[::1]:27019", False),
        ("mongodb://10.0.0.5", False),
        ("mongodb://db-1,db.example.com", True),
        ("mongodb://8.8.8.8:27017", True),
        ("mongodb+srv://user:pw@cluster0.example.net/drive", True),
        ("mongodb+srv://cluster0.example.net/?compressors=zlib", False),
    ],
)
def test_only_a_distant_database_connection_is_compressed(uri, compressed):
    assert ("compressors" in _compression(uri)) is compressed
