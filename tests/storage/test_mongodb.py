"""Focused live MongoDB persistence checks using disposable, isolated databases.

Opt in with TGDRIVE_MONGO_TESTS=1. The configured TGDrive database is never used.
"""

from __future__ import annotations

import hashlib
import os
import secrets
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from functools import partial
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from pymongo import InsertOne, monitoring

from tests.support.mongo_fixtures import new_store, store_from_payload
from tgdrive.core.errors import (
    DuplicateNameError,
    NotFoundError,
    TrashedItemError,
    ValidationError,
)
from tgdrive.core.security import InvalidSession, SessionManager
from tgdrive.storage import mongo as mongo_module
from tgdrive.storage.catalog_shares import ShareDenied, SharePasswordRequired
from tgdrive.storage.mongo import (
    COMMAND_SECONDS,
    ENDED_LEASE_SECONDS,
    DatabaseUnavailable,
    MongoBackend,
    OwnershipBusy,
    OwnershipHeld,
    _OwnershipRefused,
    configure,
)
from tgdrive.storage.mongo_store import MongoStore
from tgdrive.telegram.client_identity import IdentityCache
from tgdrive.transfers.tasks import TransferRegistry, TransferStatus

pytestmark = pytest.mark.skipif(
    os.environ.get("TGDRIVE_MONGO_TESTS") != "1",
    reason="Set TGDRIVE_MONGO_TESTS=1 for isolated live MongoDB checks",
)


def mongo_uri():
    uri = os.environ.get("TGDRIVE_TEST_MONGODB_URI")
    if not uri:
        raise pytest.UsageError(
            "Set TGDRIVE_TEST_MONGODB_URI to an isolated MongoDB replica set"
        )
    return uri


@contextmanager
def isolated_backend(tmp_path):
    uri = mongo_uri()
    name = "tgdrive_test_" + secrets.token_hex(8)
    instance = configure(tmp_path, uri, name)
    instance.acquire()
    try:
        yield instance
    finally:
        instance.release()
        assert instance.db.name == name and name.startswith("tgdrive_test_")
        instance.client.drop_database(name)
        instance.client.close()


@pytest.fixture
def backend(tmp_path):
    with isolated_backend(tmp_path) as instance:
        yield instance


@pytest.fixture
def store(backend):
    instance = MongoStore.create(backend)
    try:
        yield instance
    finally:
        instance.close()


def path(row):
    return row["path"].rstrip("/") + "/" + row["id"]


@pytest.mark.parametrize(
    "kind,filename,older,newer",
    [
        ("video", "movie.mp4", (10, 200), (80, 200)),
        ("pdf", "reading.pdf", (2, 12), (8, 12)),
    ],
)
def test_progress_handoff_rejects_delayed_activation_and_final_save(
    store, kind, filename, older, newer
):
    from tgdrive.storage.reader_progress import ReaderProgressError

    identity = store.add_file("/", filename, 7, 3)["id"]
    old_writer = store.begin_reader_progress(
        identity, store.reader_progress_generation(identity, kind), kind=kind
    )["session_id"]
    store.save_reader_progress(identity, old_writer, 1, older, kind=kind)
    delayed_generation = store.reader_progress_generation(identity, kind)
    writer = store.begin_reader_progress(identity, delayed_generation, kind=kind)[
        "session_id"
    ]
    latest = store.save_reader_progress(identity, writer, 1, newer, kind=kind)

    with pytest.raises(ReaderProgressError) as stale_begin:
        store.begin_reader_progress(identity, delayed_generation, kind=kind)
    with pytest.raises(ReaderProgressError) as stale_close:
        store.save_reader_progress(
            identity, old_writer, 2, older, kind=kind, final=True
        )

    assert (
        stale_begin.value.code
        == stale_close.value.code
        == (f"{kind.upper()}_PROGRESS_SESSION_CHANGED")
    )
    assert store.reader_progress(identity, kind) == latest


async def test_pristine_startup_builds_catalog_indexes_once(
    backend, tmp_path, monkeypatch
):
    from tests.support.app_fixtures import make_settings
    from tgdrive.recovery.mongo_backup import MongoProtection
    from tgdrive.storage import catalog_schema
    from tgdrive.storage.mongo import initialize_if_empty

    settings = make_settings(tmp_path)
    indexes = Mock(wraps=catalog_schema.ensure_indexes)
    monkeypatch.setattr(catalog_schema, "ensure_indexes", indexes)

    assert initialize_if_empty(settings, backend)
    store = await MongoProtection(settings, None, backend).restore()
    try:
        indexes.assert_called_once_with(backend)
        folder = store.create_folder("/", "Reopened")
        assert store.get_directory(path(folder))["name"] == "Reopened"
        assert "active_sibling_names" in backend.db.nodes.index_information()
    finally:
        store.close()


def test_discovery_retries_after_owner_signs_in_to_empty_drive(
    backend, tmp_path, monkeypatch
):
    from fastapi.testclient import TestClient

    from tests.support.app_fixtures import login, make_settings
    from tgdrive.core.runtime import Runtime
    from tgdrive.replication.replica_recovery import ReplicaRecovery
    from tgdrive.replication.replica_transport import ReplicaTransportError
    from tgdrive.web.app import create_app

    settings = make_settings(tmp_path)
    backend.release()
    monkeypatch.setattr("tgdrive.storage.mongo.for_settings", lambda _: backend)
    transport = SimpleNamespace(
        start=AsyncMock(),
        pinned_message=AsyncMock(
            side_effect=[
                ReplicaTransportError("Channel access was lost.", "REPLICA_ACCESS"),
                None,
            ]
        ),
        close=AsyncMock(),
    )
    monkeypatch.setattr(
        ReplicaRecovery,
        "recovery_transport",
        lambda self, token, credentials=None: transport,
    )
    for first_start in (True, False):
        runtime = Runtime(settings)
        monkeypatch.setattr(
            runtime.pool,
            "start",
            AsyncMock(side_effect=ConnectionError("Offline synthetic Telegram")),
        )
        with TestClient(
            create_app(settings, runtime=runtime), base_url="https://testserver"
        ) as client:
            assert runtime.recovery_only is first_start
            if first_start:
                login(client)
                status = client.get("/api/v1/replica").json()
                assert status["backup_discovery_unconfirmed"] is True
                assert status["error"]["code"] == "REPLICA_ACCESS"
                assert (
                    backend.db.sessions.count_documents({"recovery_shell": True}) == 1
                )
                assert backend.db.catalog.count_documents({}) == 0
            else:
                assert runtime.ready
                assert backend.db.catalog.count_documents({"_id": "catalog"}) == 1
                login(client)
                status = client.get("/api/v1/replica").json()
                assert status["phase"] == "disabled"
                assert status["error"] is None
                assert any(
                    entry["message"] == "Channel access was lost."
                    for entry in status["report"]
                )
    assert transport.pinned_message.await_count == 2


def test_empty_catalog_keeps_a_saved_candidate_for_recovery(
    backend, tmp_path, monkeypatch
):
    from fastapi.testclient import TestClient

    from tests.replication.test_replica_activation import candidate
    from tests.support.app_fixtures import login, make_settings
    from tgdrive.core.runtime import Runtime
    from tgdrive.replication.replica import ChannelReplica
    from tgdrive.replication.replica_state import ReplicaJournal
    from tgdrive.web.app import create_app

    settings = make_settings(tmp_path)
    with closing(new_store()) as source:
        source.bind_storage_channel(settings.storage_channel)
        source.add_file("/", "retained.txt", 77, 3)
        saved = candidate(settings, source.export())
    ReplicaJournal(tmp_path, backend).set("candidate", saved)
    backend.release()
    monkeypatch.setattr("tgdrive.storage.mongo.for_settings", lambda _: backend)
    discovery = Mock(side_effect=AssertionError("Saved recovery must take precedence"))
    monkeypatch.setattr(ChannelReplica, "discover_backup", discovery)
    runtime = Runtime(settings)
    with TestClient(
        create_app(settings, runtime=runtime), base_url="https://testserver"
    ) as client:
        assert runtime.recovery_only and runtime.store is None
        assert runtime.replica.journal.get("candidate") == saved
        assert backend.db.catalog.count_documents({}) == 0
        login(client)
        assert client.get("/api/v1/replica").status_code == 200
    discovery.assert_not_called()


def test_pending_deletion_survives_an_unrelated_precommit_receipt_read(
    store, backend, monkeypatch
):
    import threading
    from concurrent.futures import ThreadPoolExecutor

    target = store.create_folder("/", "Delete me")
    other = store.create_folder("/", "Keep me")
    store.add_file(path(target), "retained.txt", 77, 3)
    store.set_trashed(path(target), True)
    before = store.statistics()
    entered, release = threading.Event(), threading.Event()
    original = backend.fence

    def hold_before_commit(session):
        original(session)
        entered.set()
        assert release.wait(5), "The test did not release the committing deletion"

    monkeypatch.setattr(backend, "fence", hold_before_commit)
    with ThreadPoolExecutor(max_workers=1) as workers:
        deletion = workers.submit(store.begin_deletion, path(target))
        try:
            assert entered.wait(3)
            # Receipt destination inspection is read-only and sees the prior
            # committed state while the deletion transaction is still open.
            assert store.upload_destination(path(other))["id"] == other["id"]
        finally:
            release.set()
        intent = deletion.result(timeout=3)
    monkeypatch.setattr(backend, "fence", original)
    with pytest.raises(ValidationError, match="pending permanent deletion"):
        store.set_trashed(path(target), False)
    assert store.statistics() == before
    store.finish_deletion(intent["id"])
    after = store.statistics()
    assert after["files"] == after["trashed_files"] == after["trashed_bytes"] == 0
    assert store.get_directory(path(other))["name"] == "Keep me"


@pytest.mark.parametrize("mutation", ["move", "delete"])
def test_search_locations_use_the_candidate_snapshot(store, monkeypatch, mutation):
    import threading
    from concurrent.futures import ThreadPoolExecutor

    first = store.create_folder("/", "First")
    second = store.create_folder("/", "Second")
    item = store.add_file(path(first), "snapshot result.txt", 77, 3)
    entered, release = threading.Event(), threading.Event()
    original = store._graph.chains

    def hold_locations(identities):
        if threading.current_thread() is not threading.main_thread():
            entered.set()
            assert release.wait(5), "The test did not release the folder lookup"
        return original(identities)

    monkeypatch.setattr(store._graph, "chains", hold_locations)
    with ThreadPoolExecutor(max_workers=1) as workers:
        search = workers.submit(store.search_page, "snapshot result")
        try:
            assert entered.wait(3)
            if mutation == "move":
                store.move(path(item), path(second))
            else:
                store.set_trashed(path(item), True)
                intent = store.begin_deletion(path(item))
                store.finish_deletion(intent["id"])
        finally:
            release.set()
        result = search.result(timeout=3)
    assert [row["id"] for row in result["items"]] == [item["id"]]
    assert result["items"][0]["path"] == path(first)
    assert result["items"][0]["parent_names"] == ["First"]
    latest = store.search_page("snapshot result")["items"]
    assert [row["path"] for row in latest] == (
        [path(second)] if mutation == "move" else []
    )


@pytest.mark.parametrize("by_id", [False, True], ids=["path", "id"])
@pytest.mark.parametrize("listing_style", ["paged", "legacy"])
def test_shared_listing_never_mixes_two_states_when_a_folder_moves(
    store, monkeypatch, listing_style, by_id
):
    import threading
    from concurrent.futures import ThreadPoolExecutor

    shared = store.create_folder("/", "Shared")
    child = store.create_folder(path(shared), "Child")
    private = store.create_folder("/", "Private")
    public_file = store.add_file(path(child), "public.txt", 77, 3)
    secret = store.add_file(path(private), "secret.txt", 78, 4)
    token = store.create_share(path(shared))
    entered, release = threading.Event(), threading.Event()
    original = store._shares.authorized_home

    def hold_after_authorization(chain, supplied, unlock=None):
        result = original(chain, supplied, unlock)
        if result is not None:
            entered.set()
            assert release.wait(5), "The test did not release shared page loading"
        return result

    def shared_items(folder):
        if listing_style == "legacy":
            result, home = store.get_shared_directory(folder, token)
            return list(result["contents"].values()), home
        result = store.list_page(folder, share_token=token)
        return result["items"], result["share_home"]

    # The old full path is gone after the move; the ID still finds the folder, and
    # then the link does not cover it.
    asked, refused = (
        ("/" + child["id"], ShareDenied) if by_id else (path(child), NotFoundError)
    )
    assert shared_items(asked)[1] == path(shared)
    monkeypatch.setattr(store._shares, "authorized_home", hold_after_authorization)
    with ThreadPoolExecutor(max_workers=1) as workers:
        listing = workers.submit(shared_items, asked)
        try:
            assert entered.wait(3)
            moved = store.move(path(child), path(private))
            store.move(path(secret), path(moved))
        finally:
            release.set()
        # The folder left the shared one while its contents were being read. The
        # request starts over, so it never lists the private file and answers like
        # any request after the move.
        with pytest.raises(refused):
            listing.result(timeout=3)
    with pytest.raises(refused):
        shared_items(asked)
    assert store.get_file("/" + public_file["id"])["message_id"] == 77


def test_performance_history_survives_restart_without_local_sqlite(
    backend, tmp_path, monkeypatch
):
    import sqlite3

    from tgdrive.observability.telemetry_history import (
        RETENTION_SECONDS,
        TelemetryHistory,
    )

    monkeypatch.setattr(
        sqlite3,
        "connect",
        lambda *_a, **_k: pytest.fail("SQLite used for Mongo telemetry"),
    )

    def sample(at):
        return dict(
            at=at,
            cpu_percent=25,
            cpu_scope="cgroup",
            memory_bytes=1024,
            memory_limit_bytes=8192,
            received_bytes_per_second=100,
            sent_bytes_per_second=50,
            network_interface="eth0",
        )

    def counters(value):
        return dict(
            network=dict(available=True, received_bytes=value, sent_bytes=value * 2),
            upload_bytes=value * 3,
            download_bytes=value * 4,
            requests=value,
            errors=0,
        )

    history = TelemetryHistory(tmp_path)
    history.observe(sample(960), counters(100))
    history.observe(sample(963), counters(200))
    history.flush(force=True, now=964)
    history.flush(force=True, now=964)
    restarted = TelemetryHistory(tmp_path)
    restarted.observe(sample(966), counters(5))
    restarted.observe(sample(969), counters(10))
    restarted.flush(force=True, now=970)
    result = TelemetryHistory(tmp_path).query(960, 1020, now=1100)
    assert result["samples"][0]["memory_bytes"] == 1024
    assert result["samples"][0]["coverage_seconds"]["cpu_percent"] == 6
    assert result["totals"]["network_received_bytes"] == 210
    assert result["tracked_since"] == 960
    assert backend.db.telemetry_minutes.count_documents({}) == 1
    assert not (tmp_path / "telemetry.sqlite3").exists()
    now = 970 + RETENTION_SECONDS + 120
    restarted.observe(sample(now), counters(20))
    restarted.flush(force=True, now=now)
    assert backend.db.telemetry_minutes.count_documents({}) == 0
    assert (
        backend.db.telemetry_state.find_one({"_id": "lifetime"})["totals"][
            "network_received_bytes"
        ]
        == 220
    )


def test_container_keys_and_owner_survive_move_without_local_volume(
    backend, tmp_path, monkeypatch
):
    from argon2 import PasswordHasher

    from tgdrive.core.config import Settings
    from tgdrive.storage.mongo import bootstrap_values

    fixture = {
        "TGDRIVE_AUTO_SECRETS": "true",
        "MONGODB_URI": mongo_uri(),
        "MONGODB_DATABASE": backend.db.name,
        "DATA_DIR": str(tmp_path / "first-server"),
        "API_ID": "12345",
        "API_HASH": "a" * 32,
        "BOT_TOKENS": "123456:" + "x" * 30,
        "STORAGE_CHANNEL": "-1001234567890",
        "ADMIN_PASSWORD": "synthetic deployment owner password",
        "ENCRYPTION_KEY": "e" * 64,
    }
    for key, value in fixture.items():
        monkeypatch.setenv(key, value)
    for key in ("SESSION_SECRET", "ADMIN_PASSWORD_HASH"):
        monkeypatch.delenv(key, raising=False)
    first = Settings(_env_file=None)
    catalog = MongoStore.create(backend)
    catalog.bind_storage_channel(first.storage_channel)
    drive_id = catalog.drive_id
    backend.write(
        backend.db.settings,
        "replace_one",
        {"_id": "bootstrap"},
        {"_id": "bootstrap", "document": bootstrap_values(first)},
        upsert=True,
    )
    browser_session = SessionManager(
        first.session_key, 3600, mongo_backend=backend
    ).create()
    for key in ("API_ID", "API_HASH", "BOT_TOKENS", "STORAGE_CHANNEL"):
        monkeypatch.delenv(key)
    monkeypatch.setenv("ADMIN_PASSWORD", "")
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "second-server"))
    reopened = Settings(_env_file=None)
    assert reopened.session_secret == first.session_secret
    assert reopened.admin_password_hash is not None
    assert PasswordHasher().verify(
        reopened.admin_password_hash.get_secret_value(), fixture["ADMIN_PASSWORD"]
    )
    assert MongoStore(backend).drive_id == drive_id
    assert SessionManager(reopened.session_key, 3600, mongo_backend=backend).verify(
        browser_session
    )
    assert not (tmp_path / "second-server" / "deployment-secrets.json").exists()


def test_catalog_roundtrip_without_local_sqlite(store, backend, monkeypatch):
    import sqlite3

    monkeypatch.setattr(
        sqlite3, "connect", lambda *_a, **_k: pytest.fail("SQLite used")
    )
    store.bind_storage_channel(-1001234567890)
    folder = store.create_folder("/", "Résumé")
    item = store.add_file(
        path(folder), "notes.txt", 42, 128, operation_id="operation123"
    )
    reopened = MongoStore(backend)
    assert reopened.export() == store.export()
    assert reopened.get_file(path(item))["message_id"] == 42
    assert reopened.upload_destination("/", directory_id=folder["id"])["path"] == path(
        folder
    )


def test_atomic_batch_rollback_and_savepoint(store, backend):
    first = store.create_folder("/", "First")
    before = store.export()
    with pytest.raises(NotFoundError), store.metadata_batch():
        store.rename(path(first), "Changed")
        store.rename("/missing", "Fail")
    assert store.export() == before
    assert MongoStore(backend).export() == before
    with store.metadata_batch():
        store.rename(path(first), "Final")
        with pytest.raises(DuplicateNameError):
            store.create_folder("/", "FINAL")
        second = store.create_folder("/", "Second")
    assert (
        MongoStore(backend).get_directory("/")["contents"][second["id"]]["name"]
        == "Second"
    )
    with store.metadata_batch():
        store.rename(path(first), "Temporary")
        store.rename(path(second), "Final")
        store.rename(path(first), "Second")
    loaded = MongoStore(backend).get_directory("/")["contents"]
    assert loaded[first["id"]]["name"] == "Second"
    assert loaded[second["id"]]["name"] == "Final"


def test_a_new_process_reads_folders_for_a_zip_and_inside_a_change(store, backend):
    from tgdrive.transfers.archives import archive_members

    top = store.create_folder("/", "Top")
    store.create_folder(path(top), "Inner")
    for number in range(120):
        store.add_file(path(top), f"{number:03}.txt", number + 1, 1)
    # A new store remembers no folder, as after a restart.
    assert len(archive_members(MongoStore(backend), [path(top)])) == 122
    fresh = MongoStore(backend)
    with fresh.metadata_batch():
        first = fresh.list_page(path(top), limit=100)
        rest = fresh.list_page(path(top), limit=100, after=first["next_cursor"])
    names = [row["name"] for row in first["items"] + rest["items"]]
    assert names == ["Inner", *(f"{number:03}.txt" for number in range(120))]


def test_folder_manifest_retry_move_search_and_uniqueness(store):
    request_id = "folder-request-id-12345"
    result = store.prepare_folder_tree("/", "Root", [["Inner"]], request_id)
    assert store.prepare_folder_tree("/", "Root", [["Inner"]], request_id) == result
    inner = result["folders"]["Inner"]
    item = store.add_file(inner, "100%_notes.txt", 43, 7)
    destination = store.create_folder("/", "Destination")
    store.move(path(result["root"]), path(destination))
    current, group = store.bind_folder_upload(
        inner,
        {
            "id": request_id,
            "name": "Old title",
            "root_path": path(result["root"]),
            "created_at": 0.0,
        },
    )
    assert current["path"] == path(destination) + inner
    assert group["root_path"] == path(destination) + path(result["root"])
    assert group["name"] == "Root"
    matches = store.search_page("%_")
    assert len(matches["items"]) == 1 and matches["items"][0]["id"] == item["id"]
    assert matches["items"][0]["parent_names"] == ["Destination", "Root", "Inner"]
    with pytest.raises(DuplicateNameError):
        store.create_folder("/", "destination")


def test_parts_idempotency_shares_and_catalog_deletion(store, backend):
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
    kwargs = dict(
        operation_id="multipart-op",
        parts=parts,
        sha256=hashlib.sha256(b"abcdef").hexdigest(),
    )
    item = store.add_file("/", "large.bin", 101, 6, **kwargs)
    assert store.add_file("/", "large.bin", 101, 6, **kwargs) == item
    token = store.create_share(path(item))
    assert store.authorize_file(path(item), token)
    store.set_trashed(path(item), True)
    assert not store.authorize_file(path(item), token)
    intent = store.begin_deletion(path(item), channel_id=-100123)
    assert intent["message_ids"] == [101, 102]
    assert store.list_trash() == {}
    with pytest.raises(ValidationError):
        store.confirm_deletion_messages(intent["id"], [103])
    store.confirm_deletion_messages(intent["id"], [101])
    reopened = MongoStore(backend)
    assert reopened.pending_deletions()[0]["pending_message_ids"] == [102]
    assert reopened.list_trash() == {}
    store.fail_deletion(intent["id"], "Backup temporarily unavailable")
    assert set(store.list_trash()) == {item["id"]}
    store.confirm_deletion_messages(intent["id"], [])
    assert store.list_trash() == {}
    assert store.finish_deletion(intent["id"]) == [101, 102]
    assert store.finish_deletion(intent["id"]) == []
    assert store.pending_deletions() == []
    completed = backend.db.deletions.find_one({"_id": intent["id"]})
    assert completed["message_ids"] == completed["pending_message_ids"] == []
    assert backend.db.nodes.find_one({"_id": item["id"]}) is None
    assert store.has_file_operation("multipart-op")
    with pytest.raises(ValidationError):
        store.add_file("/", "large.bin", 101, 6, **kwargs)


def test_ownership_excludes_second_process_and_fences_expired_writer(store, backend):
    other = MongoBackend(mongo_uri(), backend.db.name)
    try:
        with pytest.raises(DatabaseUnavailable):
            other.acquire()
        backend.db.runtime.update_one(
            {"_id": "owner"}, {"$set": {"token": "different-owner"}}
        )
        before = store.export()
        with pytest.raises(DatabaseUnavailable):
            store.create_folder("/", "Must not commit")
        assert store.export() == before
        assert backend.db.nodes.count_documents({"name": "Must not commit"}) == 0
    finally:
        other.client.close()


def test_the_lease_of_an_ended_process_is_shortened_but_never_taken(backend):
    def remaining() -> float:
        [row] = backend.db.runtime.aggregate(
            [
                {"$match": {"_id": "owner"}},
                {"$project": {"left": {"$subtract": ["$expires_at", "$$NOW"]}}},
            ]
        )
        return row["left"] / 1000

    other = MongoBackend(mongo_uri(), backend.db.name)
    try:
        assert backend._renew_lease() is True
        other.shorten_lease("another-process")
        assert remaining() > 50
        other.shorten_lease(backend.token)
        # A command that started just before the crash still has time to end.
        assert COMMAND_SECONDS < remaining() <= ENDED_LEASE_SECONDS
        with pytest.raises(OwnershipHeld):
            other.acquire()
        # It never makes a lease longer.
        lease(backend, expires_at=datetime(2000, 1, 1, tzinfo=UTC))
        other.shorten_lease(backend.token)
        assert remaining() < 0
        # A process that is alive after all keeps the database.
        assert backend._renew_lease() is True
        assert remaining() > 50
        with pytest.raises(OwnershipHeld):
            other.acquire()
    finally:
        other.client.close()


def test_an_open_change_of_a_killed_process_only_delays_the_next_start(
    backend, monkeypatch
):
    lease(backend, expires_at=datetime(2000, 1, 1, tzinfo=UTC))
    monkeypatch.setattr(mongo_module, "COMMAND_SECONDS", 1)
    other = MongoBackend(mongo_uri(), backend.db.name)
    try:
        with backend.client.start_session() as session:
            session.start_transaction()
            backend.db.runtime.update_one(
                {"_id": "owner"}, {"$set": {"checked": 1}}, session=session
            )
            with pytest.raises(OwnershipBusy):
                other.acquire()
            session.abort_transaction()
        other.acquire()
        assert other.token
    finally:
        other.client.close()


async def test_interrupted_bot_intake_review_survives_mongodb_reopen(backend):
    registry = TransferRegistry(mongo=backend.db.jobs, mongo_backend=backend)
    plan = {"dispatched": True, "random_id": 123}
    job = await registry.create(
        "interrupted", context={"bot_intake": plan, "source_kind": "telegram"}
    )
    assert job.bot_intake_review_required
    await registry.review_bot_intake(job.id)

    reopened = TransferRegistry(mongo=backend.db.jobs, mongo_backend=backend)
    restored = reopened.get(job.id)
    assert restored.status is TransferStatus.ERROR
    assert restored.phase == "bot_intake_reviewed"
    assert restored.context["bot_intake"] == plan | {"reviewed_at": restored.updated_at}
    assert not restored.bot_intake_review_required


async def test_confirmed_copy_review_and_failed_restart_survive_mongodb_reopen(
    backend,
):
    registry = TransferRegistry(mongo=backend.db.jobs, mongo_backend=backend)
    job = await registry.create(
        "downloading",
        context={
            "source_kind": "telegram",
            "bot_intake": {"dispatched": True, "message_id": 77},
        },
    )
    await registry.update(job.id, status=TransferStatus.RUNNING)
    registry.close()

    restarted = TransferRegistry(mongo=backend.db.jobs, mongo_backend=backend)
    await restarted.fail_interrupted_bot_imports()
    restarted.close()

    reopened = TransferRegistry(mongo=backend.db.jobs, mongo_backend=backend)
    restored = reopened.get(job.id)
    assert restored.status is TransferStatus.ERROR
    assert restored.phase == "interrupted"
    assert restored.requires_new_upload
    assert restored.bot_intake_review_required
    assert await reopened.clear_history() == 0
    await reopened.review_bot_intake(job.id)
    assert restored.phase == "interrupted"
    assert restored.requires_new_upload
    assert not restored.bot_intake_review_required


async def test_jobs_sessions_names_and_connection_settings_use_mongodb(
    backend, tmp_path
):
    from pydantic import SecretStr

    from tgdrive.settings.managed_settings import (
        ManagedClient,
        ManagedDocument,
        read_document,
        save_document,
    )

    registry = TransferRegistry(mongo=backend.db.jobs)
    job = await registry.create("queued", total=9)
    job.context.update(kind="upload", name="file.txt", retry_at=123.0)
    await registry.persist(job)
    reopened = TransferRegistry(mongo=backend.db.jobs)
    assert reopened.get(job.id).context == job.context
    await reopened.update(job.id, status=TransferStatus.COMPLETED)
    assert TransferRegistry(mongo=backend.db.jobs).get(job.id).terminal
    sessions = SessionManager(b"x" * 32, 3600, mongo_backend=backend)
    token = sessions.create()
    assert sessions.verify(token)
    assert SessionManager(b"x" * 32, 3600, mongo_backend=backend).verify(token)
    sessions.revoke(token)
    with pytest.raises(InvalidSession):
        sessions.verify(token)
    cache = IdentityCache(tmp_path)
    cache.write("bot-123", {"display_name": "Example", "username": "example_bot"})
    cache.defer("bot-123", 12345.0)
    cached = cache.read("bot-123")
    assert cached is not None and cached["display_name"] == "Example"
    assert cache.retry_at("bot-123") == 12345.0
    document = ManagedDocument(
        revision=1,
        api_id=12345,
        api_hash=SecretStr("a" * 32),
        clients=[
            ManagedClient(
                id="bot-test",
                label="Bot",
                kind="bot",
                credential=SecretStr("123456:AA" + "x" * 24),
            )
        ],
    )
    save_document(tmp_path, document, 0)
    saved = read_document(tmp_path)
    assert saved is not None and saved.revision == 1
    assert not list(tmp_path.glob("*.sqlite3"))
    assert not (tmp_path / "telegram-settings.json").exists()


def test_receipts_survive_new_instance_without_sqlite(backend, store, tmp_path):
    from tgdrive.transfers.uploads import ResumableUploads

    settings = SimpleNamespace(
        resolved_data_dir=tmp_path,
        resolved_cache_dir=tmp_path / "cache",
        max_concurrent_transfers=2,
        upload_limit=1024**3,
        staging_budget_bytes=1024**3,
        min_free_bytes=0,
        upload_session_ttl_seconds=3600,
    )
    manager = SimpleNamespace(
        store=store, registry=TransferRegistry(mongo=backend.db.jobs)
    )
    # Explicit backend already bound to this private directory.
    from unittest.mock import patch

    with patch("tgdrive.storage.mongo.for_settings", return_value=backend):
        receipt = ResumableUploads(settings, manager)
        item = receipt.create("file.txt", "/", 12)
        reopened = ResumableUploads(settings, manager)
        assert reopened.get_unchecked(item["id"])["total_size"] == 12
        receipt.close()
        reopened.close()
    assert not list(tmp_path.glob("*.sqlite3"))


def test_readers_see_only_committed_writes(store, backend):
    import threading
    from concurrent.futures import ThreadPoolExecutor

    entered = threading.Event()
    proceed = threading.Event()
    original = backend._commit

    def delayed(session):
        entered.set()
        assert proceed.wait(5)
        return original(session)

    backend._commit = delayed
    try:
        with ThreadPoolExecutor(max_workers=1) as executor:
            task = executor.submit(store.create_folder, "/", "Pending")
            assert entered.wait(5)
            try:
                # The insert is inside an open transaction: readers cannot see it.
                assert store.get_directory("/")["contents"] == {}
            finally:
                proceed.set()
            node = task.result(timeout=10)
    finally:
        backend._commit = original
    assert node["id"] in store.get_directory("/")["contents"]


def test_lost_commit_acknowledgement_replays_safely(store, backend, monkeypatch):
    original = backend.session_transaction
    failed = False

    from contextlib import contextmanager

    @contextmanager
    def lost():
        nonlocal failed
        with original() as session:
            yield session
        if not failed:
            failed = True
            raise DatabaseUnavailable("Synthetic lost acknowledgement")

    monkeypatch.setattr(backend, "session_transaction", lost)
    with pytest.raises(DatabaseUnavailable):
        store.add_file("/", "safe.txt", 77, 2**32, operation_id="lost-ack-operation")
    row = store.add_file("/", "safe.txt", 77, 2**32, operation_id="lost-ack-operation")
    assert row["size"] == 2**32
    assert backend.db.nodes.count_documents({"name": "safe.txt"}) == 1
    assert MongoStore(backend).get_file(path(row))["size"] == 2**32


def test_primary_database_commits_do_not_wait_for_telegram_backups(
    store, backend, tmp_path
):
    import asyncio

    from tgdrive.recovery.mongo_backup import MongoProtection

    settings = SimpleNamespace(
        storage_channel=-1001234567890,
        resolved_cache_dir=tmp_path,
        mongodb_backup_seconds=3600,
    )
    service = MongoProtection(settings, object(), backend)
    store.bind_storage_channel(settings.storage_channel)
    item = store.add_file("/", "saved.txt", 81, 1)
    assert asyncio.run(service.ensure_revision(store, store.revision)) == store.revision
    assert backend.db.nodes.find_one({"_id": item["id"]}) is not None
    assert service.protection_status(store)["state"] == "protected"
    assert backend.db.backups.count_documents({}) == 0


def test_backup_is_one_moment_of_a_drive_that_changes_meanwhile(
    store, backend, tmp_path, monkeypatch
):
    from tests.support.recovery_fixtures import settings
    from tgdrive.recovery import recovery_file, snapshot_stream

    configured = settings(tmp_path).model_copy(update={"min_free_bytes": 0})
    store.bind_storage_channel(configured.storage_channel)
    before = store.create_folder("/", "Before")
    revision, changes = store.revision, []
    rows = snapshot_stream._Writer.rows

    def change_after_read(writer, source):
        """Commit a change after each collection, before the next one is read."""
        count = rows(writer, source)
        folder = store.create_folder("/", f"After {len(changes)}")
        store.create_share(path(folder))
        changes.append(folder["name"])
        return count

    monkeypatch.setattr(snapshot_stream._Writer, "rows", change_after_read)
    target, key = tmp_path / "backup.tgdb", b"k" * 32
    saved, counts, _ = recovery_file.write_recovery_snapshot(
        backend, target, key, configured
    )
    assert len(changes) > 10 and store.revision > revision
    assert (saved, counts["nodes"], counts["shares"]) == (revision, 2, 0)
    value = recovery_file.decode_recovery_file(target.read_bytes(), key.hex())
    names = {row["name"] for row in value["database"]["nodes"]}
    assert before["name"] in names and names.isdisjoint(changes)


async def test_transfer_journal_cannot_write_after_owner_takeover(backend):
    registry = TransferRegistry(mongo=backend.db.jobs, mongo_backend=backend)
    record = await registry.create("queued", total=10)
    backend.db.runtime.update_one({"_id": "owner"}, {"$set": {"token": "new-owner"}})
    with pytest.raises(DatabaseUnavailable):
        await registry.update(record.id, status=TransferStatus.COMPLETED)
    assert record.status is TransferStatus.QUEUED
    assert backend.db.jobs.find_one({"_id": record.id})["data"]["status"] == "queued"


@pytest.mark.asyncio
async def test_grouped_child_jobs_survive_reopen(backend):
    registry = TransferRegistry(mongo=backend.db.jobs, mongo_backend=backend)
    await registry.create("queued", transfer_id="child-1", context={"kind": "upload"})
    children = [
        (
            f"child-{index}",
            index + 1,
            {
                "kind": "upload",
                "archive_parent_id": "parent",
                "archive_file_index": index,
            },
        )
        for index in range(20)
    ]
    await registry.create_group("queued", children[2:])
    await registry.create_group("queued", children)
    reopened = TransferRegistry(mongo=backend.db.jobs, mongo_backend=backend)
    assert {job.id for job in reopened.list()} == {row[0] for row in children}
    assert reopened.get("child-19").total == 20
    assert reopened.get("child-19").workspace_parent_id == "parent"
    # The first job already existed, so the group leaves it as it was.
    assert reopened.get("child-1").workspace_parent_id is None


async def test_transfer_history_archive_survives_pruning_and_reopen(backend):
    import json
    import time

    registry = TransferRegistry(
        mongo=backend.db.jobs, mongo_backend=backend, ttl_seconds=1
    )
    record = await registry.create("uploading", total=100)
    record.context.update(
        name="history.bin",
        kind="upload",
        destination="/",
        source_url="https://private/?token=secret",
        local_path="/private/staging",
    )
    await registry.update(record.id, status=TransferStatus.COMPLETED, current=100)
    await registry.prune(now=time.time() + 2)
    assert registry.list() == []
    row = backend.db.jobs.find_one({"_id": record.id})
    assert row["archived"] is True
    assert "data" not in row
    assert "context" not in row["summary"]
    assert "secret" not in json.dumps(row)
    reopened = TransferRegistry(mongo=backend.db.jobs, mongo_backend=backend)
    assert reopened.list() == []
    page = await reopened.history(status="completed", limit=1)
    assert page["jobs"][0]["name"] == "history.bin"
    assert (await reopened.history(query="HISTORY.BIN"))["jobs"][0]["id"] == record.id
    assert (await reopened.history(query=".*"))["jobs"] == []
    assert page["jobs"][0]["retained"] is False
    registry.close()
    reopened.close()


@pytest.mark.asyncio
async def test_archived_search_casefold_and_cursor_are_literal(backend):
    import time

    registry = TransferRegistry(
        mongo=backend.db.jobs, mongo_backend=backend, ttl_seconds=1
    )
    names = [
        "Straße [.*] 0.bin",
        "STRASSE [.*] 1.bin",
        "strasse [.*] 2.bin",
        "ΟΣ.txt",
        "unrelated.bin",
    ]
    for index, name in enumerate(names):
        record = await registry.create("uploading", total=10)
        record.context.update(name=name, kind="upload", destination="/")
        record.created_at = 1000 + index
        await registry.update(record.id, status=TransferStatus.COMPLETED, current=10)
    await registry.prune(now=time.time() + 2)
    first = await registry.history(query="STRASSE [.*]", limit=2)
    assert [row["name"] for row in first["jobs"]] == names[1:3][::-1]
    assert first["has_more"] is True
    second = await registry.history(
        query="strasse [.*]",
        limit=2,
        before=(first["next_before"], first["next_before_id"]),
    )
    assert [row["name"] for row in second["jobs"]] == [names[0]]
    assert not second["has_more"]
    assert (await registry.history(query="\u03bf\u03c3"))["jobs"][0]["name"] == "ΟΣ.txt"
    assert (await registry.history(query=".*"))["jobs"][0]["name"] == names[2]
    assert backend.db.jobs.count_documents({"search_name": {"$exists": False}}) == 0
    registry.close()


def test_transfer_locations_follow_exact_moved_and_deleted_item(store):
    from tests.transfers.test_transfer_locations import check_locations

    check_locations(store)


def test_share_listing_copyability_expiry_and_move(store, backend, monkeypatch):
    from pydantic import SecretStr

    from tgdrive.web.share_links import token_factory

    factory = token_factory(SimpleNamespace(session_secret=SecretStr("s" * 48)))
    parent = store.create_folder("/", "Destination")
    item = store.add_file("/", "report.txt", 42, 4)
    original = path(item)
    token = store.create_share(original, token_factory=factory)
    record = store.list_shares(include_expired=True, token_factory=factory)[0]
    assert record["copyable"] and factory(record["id"]) == token
    assert token not in str(store.export())
    store.move(original, path(parent))
    store.rename(store.resolve_id(item["id"]), "renamed.txt")
    reopened = MongoStore(backend)
    record = reopened.list_shares(token_factory=factory)[0]
    assert record["folder_label"] == "My Files / Destination"
    assert record["name"] == "renamed.txt" and record["copyable"]
    assert reopened.authorize_file(record["path"], token)
    monkeypatch.setattr(
        "tgdrive.storage.store._utc_now", lambda: "9999-01-01T00:00:00Z"
    )
    assert reopened.list_shares() == []
    assert len(reopened.list_shares(include_expired=True)) == 1
    assert not reopened.authorize_file(record["path"], token)
    reopened.close()


async def test_operator_performance_policy_survives_new_service_with_mongodb(
    backend, tmp_path
):
    from unittest.mock import AsyncMock

    from tgdrive.settings.performance_preferences import PerformanceSettings

    def state():
        return SimpleNamespace(
            mongo=backend,
            pool=SimpleNamespace(
                _slots=[],
                set_media_per_bot=AsyncMock(),
                set_media_queue_limit=AsyncMock(),
            ),
        )

    settings = SimpleNamespace(
        resolved_data_dir=tmp_path / "policy-data",
        max_file_size=0,
        staging_budget_bytes=16 * 1024**3,
    )
    first, second = state(), state()
    service = PerformanceSettings(settings, first)
    try:
        before = await service.snapshot()
        saved = await service.save(
            {"timezone": "UTC", "auto_preload": False},
            expected=before["revision"],
        )
        restarted = PerformanceSettings(settings, second)
        observed = await restarted.snapshot()
        assert observed["revision"] == saved["revision"]
        assert observed["timezone"] == "UTC"
        assert observed["auto_preload"] is False
        assert not (
            settings.resolved_data_dir / "performance-preferences.json"
        ).exists()
    finally:
        for runtime in (first, second):
            manager = getattr(runtime, "preloads", None)
            if manager is not None:
                await manager.close()


def test_multiple_independent_share_links_survive_mongo_reopen_and_snapshot(
    store, backend
):

    folder = store.create_folder("/", "Reading")
    target = path(folder)
    first = store.create_share(target, label="Alex", expires_at=None)
    second = store.create_share(target, label="Team")
    first_id = next(
        row["id"] for row in store.list_shares(target) if row["label"] == "Alex"
    )
    store.update_share(
        first_id,
        label="Alex review",
        expires_at=(datetime.now(UTC) + timedelta(days=30)).isoformat(),
    )
    reopened = MongoStore(backend)
    assert reopened.authorize_directory(target, first) == target
    assert reopened.authorize_directory(target, second) == target
    assert {row["label"] for row in reopened.list_shares(target)} == {
        "Alex review",
        "Team",
    }
    portable = store_from_payload(reopened.export())
    try:
        assert portable.authorize_directory(target, first) == target
        assert portable.authorize_directory(target, second) == target
    finally:
        portable.close()
    reopened.revoke_share(first_id)
    assert not reopened.authorize_directory(target, first)
    assert reopened.authorize_directory(target, second) == target


def test_protected_share_stays_locked_after_mongo_reopen_and_recovery(store, backend):
    from tgdrive.web.share_links import share_password_hasher

    file_path = path(store.add_file("/", "Report.pdf", 42, 100))
    password_hash = share_password_hasher.hash("fixture-password")
    token = store.create_share(file_path, password_hash=password_hash)
    reopened = MongoStore(backend)
    portable = store_from_payload(reopened.export())
    try:
        for catalog in (reopened, portable):
            assert catalog.list_shares(file_path)[0]["password_required"]
            with pytest.raises(SharePasswordRequired):
                catalog.authorize_file(file_path, token)
            assert catalog.authorize_file(
                file_path, token, share_unlock=lambda value: value == password_hash
            )
    finally:
        portable.close()


def test_shared_file_lookup_revalidates_scope_password_and_expiry(
    store, backend, monkeypatch
):
    import tgdrive.storage.store as store_mod
    from tgdrive.web.share_links import share_password_hasher

    folder = path(store.create_folder("/", "Shared"))
    other = path(store.create_folder("/", "Private"))
    item = store.add_file(folder, "Report.pdf", 42, 100)
    short_path = "/" + item["id"]
    original = share_password_hasher.hash("first-fixture-password")
    replacement = share_password_hasher.hash("second-fixture-password")
    token = store.create_share(folder, password_hash=original)
    share_id = store.list_shares(folder)[0]["id"]

    def unlock(value):
        return value == original

    def separate_share_read(_token):
        pytest.fail("Shared file delivery should use the joined share document")

    monkeypatch.setattr(store._shares, "active_share", separate_share_read)
    assert (
        store.get_file(short_path, share_token=token, share_unlock=unlock)["id"]
        == item["id"]
    )
    assert "requested_share" not in store.get_file(
        short_path, share_token=token, share_unlock=unlock
    )
    store.update_share(share_id, password_hash=replacement)
    with pytest.raises(SharePasswordRequired):
        store.get_file(short_path, share_token=token, share_unlock=unlock)

    store.update_share(share_id, password_hash=None, expires_at="2099-01-01T00:00:00Z")
    with monkeypatch.context() as expired:
        expired.setattr(store_mod, "_utc_now", lambda: "2099-01-01T00:00:00Z")
        with pytest.raises(ShareDenied):
            store.get_file(short_path, share_token=token)
    assert store.get_file(short_path, share_token=token)["message_id"] == 42

    store.move(short_path, other)
    with pytest.raises(ShareDenied):
        store.get_file(short_path, share_token=token)
    assert store.get_file(short_path)["message_id"] == 42
    assert backend.db.shares.count_documents({}) == 1


@pytest.mark.parametrize("few", [0, 5000])
def test_shared_search_stays_inside_the_share_across_folder_batches(
    store, monkeypatch, few
):
    """It gives the same answer from the matching words and from the folders."""
    listings = "tgdrive.storage.catalog_listings"
    monkeypatch.setattr("tgdrive.storage.catalog_common.BATCH_SIZE", 2)
    monkeypatch.setattr(f"{listings}._SHARED_FOLDER_BATCH", 2)
    monkeypatch.setattr(f"{listings}._FEW_MATCHES", few)
    store.add_file("/", "clip outside.mp4", 1, 1)
    shared = path(store.create_folder("/", "Shared"))
    for index in range(5):
        season = path(store.create_folder(shared, f"Season {index}"))
        extras = path(store.create_folder(season, "Extras"))
        store.add_file(extras, f"clip {index}.mp4", index + 2, 1)
        if index == 4:
            store.set_trashed(season, True)
    token = store.create_share(shared)
    first = store.search_page("clip", limit=3, share_token=token)
    rest = store.search_page("clip", limit=3, offset=3, share_token=token)
    assert (first["total"], first["capped"]) == (4, False)
    assert {
        row["name"]: row["parent_names"] for row in first["items"] + rest["items"]
    } == {
        f"clip {index}.mp4": ["Shared", f"Season {index}", "Extras"]
        for index in range(4)
    }
    assert store.search_page("clip 0", share_token=token)["total"] == 1
    assert store.search_page("_", share_token=token)["total"] == 0
    # Above the limit, the first names of all folders are among the results.
    monkeypatch.setattr(f"{listings}.MAX_SEARCH_MATCHES", 2)
    most = store.search_page("clip", sort="name", order="asc", share_token=token)
    assert (most["total"], most["capped"]) == (2, True)
    assert [row["name"] for row in most["items"]] == ["clip 0.mp4", "clip 1.mp4"]


def test_shared_search_reads_only_the_shared_folder_or_the_few_matches(store):
    """The size of the rest of the drive must not decide what a visitor costs."""
    from tgdrive.storage.portable_catalog import PortableCatalog

    db = store.backend.db
    shared, private = (store.create_folder("/", name) for name in ("Shared", "Private"))

    def add(parent, word, count):
        db.nodes.insert_many(
            PortableCatalog.node_document(
                f"{word}-{parent['id']}-{index}",
                parent["id"],
                f"{word} {index}.jpg",
                "file",
                message_id=index + 1,
                size=1,
                upload_date=datetime(2020, 1, 1, tzinfo=UTC).isoformat(),
            )
            for index in range(count)
        )

    add(private, "scan", 20_000)
    add(shared, "scan", 200)
    add(shared, "other", 1_800)
    add(shared, "unique", 1)
    token = store.create_share(path(shared))

    def documents_read(query):
        """How many documents one search loads, and how many it finds."""
        db.system.profile.drop()
        db.command("profile", 2)
        try:
            found = store.search_page(query, limit=50, share_token=token)["total"]
        finally:
            db.command("profile", 0)
        reads = db.system.profile.find({"ns": f"{db.name}.nodes"})
        return sum(row.get("docsExamined", 0) for row in reads), found

    read, found = documents_read("scan")
    assert found == 200 and 200 <= read <= 2_500
    read, found = documents_read("unique")
    assert found == 1 and 1 <= read <= 50
    read, found = documents_read("scan unique")
    assert found == 0 and read <= 50
    read, found = documents_read("absent")
    assert found == 0 and read <= 50


def test_share_opens_concurrently_deduplicate_and_restore_legacy_counts(store, backend):
    from concurrent.futures import ThreadPoolExecutor

    item = path(store.add_file("/", "Report.pdf", 42, 100))
    token = store.create_share(item)
    row = store.list_shares(item)[0]
    assert row["opens_since"] == row["created_at"]
    # Older portable snapshots have neither field.
    originals = store.export()
    originals["shares"][0].pop("open_count")
    originals["shares"][0].pop("opens_since")
    legacy = store_from_payload(originals)
    try:
        assert legacy.list_shares()[0]["open_count"] == 0
        assert legacy.list_shares()[0]["opens_since"] is None
        legacy.record_share_open(item, token, "1" * 32)
        legacy.save_share_opens()
        assert legacy.list_shares()[0]["open_count"] == 1
        assert legacy.list_shares()[0]["opens_since"]
    finally:
        legacy.close()

    identities = [f"{index:032x}" for index in range(12)] * 3
    with ThreadPoolExecutor(max_workers=8) as workers:
        list(
            workers.map(
                lambda event: store.record_share_open(item, token, event), identities
            )
        )
    assert store.list_shares()[0]["open_count"] == 12
    store.save_share_opens()
    assert backend.db.share_open_events.count_documents({}) == 12
    assert (
        backend.db.share_open_events.index_information()["expire_at_1"][
            "expireAfterSeconds"
        ]
        == 0
    )
    store.update_share(row["id"], label="Review copy")
    reopened = MongoStore(backend)
    assert reopened.list_shares()[0]["open_count"] == 12
    portable = reopened.export()
    assert "share_open_events" not in portable and identities[0] not in repr(portable)
    restored = store_from_payload(portable)
    try:
        assert restored.list_shares()[0]["open_count"] == 12
        assert restored.list_shares()[0]["label"] == "Review copy"
        assert reopened.revoke_share(row["id"])
        assert not reopened.list_shares()
        with pytest.raises(ShareDenied):
            reopened.record_share_open(item, token, "f" * 32)
    finally:
        restored.close()
        reopened.close()


def test_starred_mongo_paths_snapshot_and_restart(store, backend):
    from tests.web.test_starred import check_starred, starred

    check_starred(store)
    assert len(starred(MongoStore(backend))) == 1


def test_marked_and_share_pages_keep_mongodb_reads_bounded(tmp_path, monkeypatch):
    from tests.support.mixed_workload_probe import MongoCommands
    from tgdrive.storage import mongo

    commands = MongoCommands()
    mongo_client = mongo.MongoClient

    def monitored_client(*args, **kwargs):
        return mongo_client(*args, event_listeners=[commands], **kwargs)

    monkeypatch.setattr(mongo, "MongoClient", monitored_client)

    def read_page(view, read, *, query_limit=4):
        before = commands.snapshot()
        page = read()
        observed = commands.snapshot() - before
        queries = sum(
            count
            for (_, command), count in observed.items()
            if command in {"find", "aggregate", "getMore", "count", "distinct"}
        )
        assert 0 < queries <= query_limit, (view, observed)
        return page

    with (
        isolated_backend(tmp_path) as backend,
        closing(MongoStore.create(backend)) as store,
    ):
        commands.database = backend.db.name
        items = []
        for index in range(26):
            folder = path(store.create_folder("/", f"Folder {index:02d}"))
            item = path(
                store.add_file(folder, f"File {index:02d}.txt", index + 100, index + 1)
            )
            items.append(item)
            store.set_starred(item, True)
            store.create_share(item)

        starred = read_page(
            "starred", lambda: store.list_marked_page("starred", limit=25)
        )
        first_ids = [item.rsplit("/", 1)[-1] for item in items[:25]]
        assert list(starred["contents"]) == first_ids
        assert starred["next_cursor"]

        shares = read_page("shares", lambda: store.list_shares_page(limit=25))
        shared_paths = {row["path"] for row in shares["shares"]}
        assert shared_paths.issubset(items)
        assert len(shared_paths) == 25 and shares["next_cursor"]

        for item in items:
            store.set_trashed(item, True)
        trash = read_page("trash", lambda: store.list_marked_page("trash", limit=25))
        assert list(trash["contents"]) == first_ids
        assert trash["next_cursor"]

        for view in ("starred", "trash"):
            if view == "starred":
                for item in items:
                    store.set_trashed(item, False)
            options = dict(sort="size", order="desc", group="docs", limit=25)
            first = read_page(
                view,
                partial(store.sorted_marked_page, view, "", after=None, **options),
                query_limit=5,
            )
            assert list(first["contents"]) == [
                item.rsplit("/", 1)[-1] for item in reversed(items[1:])
            ]
            tail = read_page(
                view,
                partial(
                    store.sorted_marked_page,
                    view,
                    "",
                    after=first["next_cursor"],
                    **options,
                ),
                query_limit=5,
            )
            assert list(tail["contents"]) == [items[0].rsplit("/", 1)[-1]]
            assert tail["next_cursor"] is None
            assert store.marked_counts(view, "", "docs") == {
                "total": 26,
                "type_counts": {"docs": 26},
            }
            if view == "starred":
                for item in items:
                    store.set_trashed(item, True)


def test_legacy_node_migration_survives_restart_and_skips_completed_scans(
    store, backend, monkeypatch
):
    node = store.add_file("/", "legacy.txt", 77, 3)
    identity = node["_id"] if "_id" in node else node["id"]
    backend.db.catalog.update_one(
        {"_id": "catalog"}, {"$unset": {"node_fields_version": ""}}
    )
    backend.db.nodes.update_one(
        {"_id": identity},
        {
            "$set": {"id": identity, "fold": "legacy.txt", "grams": ["leg"]},
            "$unset": {"group": "", "tokens": "", "natural_name": ""},
        },
    )

    from tgdrive.storage import catalog_schema

    # The backfill is safe to repeat if the process dies before marking it done.
    catalog_schema.migrate_node_fields(backend)
    backend.db.catalog.update_one(
        {"_id": "catalog"}, {"$unset": {"node_fields_version": ""}}
    )
    MongoStore(backend).close()
    migrated = backend.db.nodes.find_one({"_id": identity})
    assert migrated is not None
    assert migrated["group"] and "legacy" in migrated["tokens"]
    assert migrated["natural_name"] == "legacy.txt"
    assert not {"id", "fold", "grams"} & migrated.keys()

    backend.db.catalog.update_one(
        {"_id": "catalog"}, {"$set": {"node_fields_version": 1}}
    )
    backend.db.nodes.update_one({"_id": identity}, {"$unset": {"natural_name": ""}})

    def lost_ownership(_session):
        raise DatabaseUnavailable("Ownership unavailable")

    with monkeypatch.context() as lost:
        lost.setattr(backend, "fence", lost_ownership)
        with pytest.raises(DatabaseUnavailable, match="Ownership unavailable"):
            MongoStore(backend)
    assert backend.db.catalog.find_one({"_id": "catalog"})["node_fields_version"] == 1
    assert "natural_name" not in backend.db.nodes.find_one({"_id": identity})
    MongoStore(backend).close()
    assert backend.db.nodes.find_one({"_id": identity})["natural_name"] == "legacy.txt"

    def unexpected(_backend):
        pytest.fail("Completed node migration ran again")

    monkeypatch.setattr(catalog_schema, "migrate_node_fields", unexpected)
    MongoStore(backend).close()


@pytest.mark.asyncio
async def test_old_history_expires_and_the_saved_total_stays_right(
    backend, monkeypatch
):
    import time

    from tgdrive.transfers import history_store, task_history_index
    from tgdrive.transfers.task_history_index import HISTORY_INDEX

    monkeypatch.setattr(task_history_index, "_BATCH", 3)
    monkeypatch.setattr(history_store, "_EXPIRY_PAUSE_SECONDS", 0)
    now = time.time()

    def row(identity, days, folder=None, changed=None):
        at = now - days * 86400
        summary = {
            "id": identity,
            "kind": "upload",
            "name": identity,
            "status": "completed",
            "created_at": at,
            "updated_at": at if changed is None else now - changed * 86400,
        }
        if folder:
            summary["folder_upload"] = {
                "id": folder,
                "name": folder,
                "created_at": at,
            }
        return {
            "_id": identity,
            "archived": True,
            "created_at": at,
            "status": "completed",
            "summary": summary,
        }

    backend.db.jobs.insert_many(
        [
            *(row(f"old-{n}", 100 + n) for n in range(5)),
            *(row(f"photo-{n}", 95, "Photos") for n in range(7)),
            row("long-1", 95, "Long"),
            row("long-2", 95, "Long", changed=1),
            row("new", 1),
        ]
    )
    registry = TransferRegistry(mongo=backend.db.jobs, mongo_backend=backend)
    active = await registry.create("uploading", context={"kind": "upload"})
    # The first pass also builds the index of a drive that never opened its history.
    assert await registry.expire_history() == 12
    left = {item["_id"] for item in backend.db.jobs.find({"archived": True})}
    assert left == {"long-1", "long-2", "new"}
    assert backend.db.jobs.find_one({"_id": active.id})
    header = backend.db.runtime.find_one({"_id": HISTORY_INDEX})
    assert header["total_tasks"] == backend.db.transfer_tasks.count_documents({}) == 2
    page = await registry.task_history(status="finished")
    assert page["total_tasks"] == 2
    assert await registry.expire_history() == 0
    await registry.shutdown()


@pytest.mark.asyncio
async def test_indexed_numbered_history_matches_legacy_across_rebuild_and_archive(
    backend, monkeypatch
):
    import time

    from tgdrive.transfers import task_history_index
    from tgdrive.transfers.task_history import HistoryQuery
    from tgdrive.transfers.task_history_index import HISTORY_INDEX

    monkeypatch.setattr(task_history_index, "_BATCH", 2)
    folder = {
        "id": "summer-photos",
        "name": "Śummer folder",
        "created_at": 15,
        "root_path": "/summer",
    }
    other = {
        "id": "older-folder",
        "name": "Other",
        "created_at": 1,
        "root_path": "/older",
    }
    members = [
        ("scan-a", 40, "completed", "report [*.txt]", None),
        ("scan-b", 36, "completed", "old report", None),
        ("scan-c", 35, "error", "other error", None),
        ("scan-d", 33, "completed", "Straße.jpg", folder),
        ("scan-e", 25, "cancelled", "nested picture", folder),
        ("scan-f", 8, "completed", "other nested picture", other),
    ]
    backend.db.jobs.insert_many(
        [
            {
                "_id": identity,
                "archived": True,
                "created_at": at,
                "status": status,
                "summary": {
                    "id": identity,
                    "kind": "upload",
                    "created_at": at,
                    "status": status,
                    "name": name,
                    **({"folder_upload": parent} if parent else {}),
                },
            }
            for identity, at, status, name, parent in members
        ]
    )
    registry = TransferRegistry(
        mongo=backend.db.jobs, mongo_backend=backend, ttl_seconds=1
    )
    index = registry._history_index
    assert index is not None
    index.ensure_indexes()
    assert not index.rebuild_step()
    header = backend.db.runtime.find_one({"_id": HISTORY_INDEX})
    assert not header["ready"] and header["total_tasks"] == 2
    # Simulate resuming a partial generation written before totals were stored.
    backend.db.runtime.update_one(
        {"_id": HISTORY_INDEX}, {"$unset": {"total_tasks": ""}}
    )
    created = await registry.create(
        "running",
        total=10,
        transfer_id="live-child",
        context={"kind": "upload", "name": "Live photo", "folder_upload": folder},
    )
    created.created_at = 18
    await registry.update(created.id, status=TransferStatus.RUNNING)
    live = [registry.history_snapshot(record) for record in registry.list()]
    pending = HistoryQuery(limit=2)
    legacy = registry._history_store._numbered_history(live, pending)
    assert index.numbered(live, pending) is None
    # Reopen on the durable backfill cursor and complete the index.
    registry.close()
    registry = TransferRegistry(
        mongo=backend.db.jobs, mongo_backend=backend, ttl_seconds=1
    )
    try:
        assert await registry.task_history(limit=2) == legacy
        builder = registry._history_builder
        if builder is not None:
            await builder
        header = backend.db.runtime.find_one({"_id": HISTORY_INDEX})
        assert header["ready"] and header["total_tasks"] == 5
        reopened_index = registry._history_index
        assert reopened_index is not None
        with monkeypatch.context() as no_count:

            def unexpected_count(*args, **kwargs):
                raise AssertionError("Unfiltered history recounted archived tasks")

            no_count.setattr(
                type(reopened_index.tasks), "count_documents", unexpected_count
            )
            assert reopened_index.numbered(live, pending) == legacy
            finished = replace(pending, status="finished")
            assert reopened_index.numbered(
                live, finished
            ) == registry._history_store._numbered_history(live, finished)

        with monkeypatch.context() as counted:
            aggregate = Mock(wraps=reopened_index.jobs.aggregate)
            counted.setattr(reopened_index.jobs, "aggregate", aggregate)
            options = replace(pending, query="nested")
            assert reopened_index.numbered(
                live, options
            ) == registry._history_store._numbered_history(live, options)
            archive_searches = [
                call
                for call in aggregate.call_args_list
                if any("$lookup" in stage for stage in call.args[0])
            ]
            assert len(archive_searches) == 1

        for options in (
            replace(pending, query="nested", page=10**22),
            replace(pending, query="nested", offset=10**22),
        ):
            assert reopened_index.numbered(
                live, options
            ) == registry._history_store._numbered_history(live, options)

        for status in ("all", "finished", "running", "completed", "error", "cancelled"):
            for query in ("", "strasse", "[*.txt]", "śummer", "nested", "no matches"):
                for page, offset in (
                    (1, None),
                    (2, None),
                    (99, None),
                    (1, 2),
                    (1, 4),
                    (1, 99),
                ):
                    options = replace(
                        pending,
                        status=status,
                        query=query,
                        page=page,
                        offset=offset,
                    )
                    reopened_index = registry._history_index
                    assert reopened_index is not None
                    assert reopened_index.numbered(
                        live, options
                    ) == registry._history_store._numbered_history(live, options)

        for status, query, expected in (
            (
                "all",
                "",
                [
                    ["scan-a"],
                    ["scan-b"],
                    ["scan-c"],
                    ["live-child", "scan-e", "scan-d"],
                    ["scan-f"],
                ],
            ),
            ("all", "nested", [["live-child", "scan-e", "scan-d"], ["scan-f"]]),
            ("running", "S\u0301UMMER", [["live-child", "scan-e", "scan-d"]]),
        ):
            before = None
            for number, identities in enumerate(expected, start=1):
                page = await registry.history(
                    status=status,
                    query=query,
                    before=before,
                    limit=1,
                )
                numbered = await registry.task_history(
                    status=status,
                    query=query,
                    limit=1,
                    page=number,
                )
                assert [row["id"] for row in page["jobs"]] == identities
                assert [row["id"] for row in numbered["jobs"]] == identities
                assert page["has_more"] == (number < len(expected))
                if page["has_more"] is True:
                    before = page["next_before"], page["next_before_id"]

        raw_cursor = await registry.history(
            query="nested", before=(33, "scan-d"), limit=1
        )
        assert [row["id"] for row in raw_cursor["jobs"]] == ["scan-e"]
        assert raw_cursor["next_before_id"] == "scan-e"

        # The derived collection and members change together when clearing.
        assert await registry.clear_history(exclude_folders=(other["id"],)) == 3
        after = await registry.task_history(limit=2)
        assert after["total_tasks"] == 2
        assert backend.db.runtime.find_one({"_id": HISTORY_INDEX})["total_tasks"] == 2
        assert {row["id"] for row in after["jobs"]} == {
            "scan-d",
            "scan-e",
            "scan-f",
            "live-child",
        }

        await registry.update("live-child", status=TransferStatus.COMPLETED)
        await registry.prune(now=time.time() + 2)
        assert (await registry.task_history(status="cancelled"))["total_tasks"] == 1
        assert backend.db.runtime.find_one({"_id": HISTORY_INDEX})["total_tasks"] == 2

        separate = await registry.create(
            "running", total=1, context={"kind": "upload", "name": "Standalone"}
        )
        await registry.update(separate.id, status=TransferStatus.COMPLETED)
        await registry.prune(now=time.time() + 2)
        assert backend.db.runtime.find_one({"_id": HISTORY_INDEX})["total_tasks"] == 3

        # A source replay of an archived member must retire it from the index.
        reused = await registry.create(
            "queued",
            transfer_id="scan-e",
            context={"kind": "upload", "name": "Replay"},
        )
        assert (await registry.task_history(status="cancelled"))["total_tasks"] == 0
        assert (await registry.task_history(status="queued"))["jobs"][0][
            "id"
        ] == reused.id
        assert backend.db.runtime.find_one({"_id": HISTORY_INDEX})["total_tasks"] == 3
        expected = await registry.task_history()
        assert expected["total_tasks"] == 4

        # A ready generation without a saved total still serves current history.
        backend.db.runtime.update_one(
            {"_id": HISTORY_INDEX}, {"$unset": {"total_tasks": ""}}
        )
        assert await registry.task_history() == expected
        builder = registry._history_builder
        if builder is not None:
            await builder
        assert backend.db.runtime.find_one({"_id": HISTORY_INDEX})["total_tasks"] == 3
    finally:
        await registry.shutdown()
        registry.close()


def test_large_deletion_manifest_resumes_with_small_buckets(
    store, backend, monkeypatch
):
    from tgdrive.storage import catalog_common
    from tgdrive.storage.deletion_batches import BUCKET_SIZE

    monkeypatch.setattr(catalog_common, "BATCH_SIZE", 2)

    folder = store.create_folder("/", "Delete multipart tree")
    unrelated = store.add_file("/", "Retain.bin", 77_777, 1)
    root = path(folder)
    branch = store.create_folder(root, "Branch")
    nested = store.create_folder(path(branch), "Nested")
    empty = store.create_folder(root, "Empty")
    surviving_share = store.create_share(path(unrelated))
    store.create_share(root)
    store.create_share(path(branch))
    store.create_share(path(nested))
    store.create_share(path(empty))
    checksum = "a" * 64
    count = BUCKET_SIZE + 18
    parts = [
        {"index": i, "offset": i, "size": 1, "message_id": i + 1, "sha256": checksum}
        for i in range(count)
    ]
    poster_id = 2 * BUCKET_SIZE + 1
    file = store.add_file(
        path(nested),
        "parts.mkv",
        1,
        count,
        parts=parts,
        sha256=checksum,
        poster={"message_id": poster_id, "size": 8, "sha256": checksum},
    )
    store.set_trashed(root, True)
    assert store.authorize_file(path(unrelated), surviving_share)
    assert backend.db.shares.count_documents({}) == 1
    intent = store.begin_deletion(root, channel_id=-100123)
    identity = intent["id"]
    assert intent["message_count"] == count + 1
    assert intent["message_ids"] == []
    batches = backend.db.deletions.find({"intent_id": identity}).sort("bucket", 1)
    assert [len(part["message_ids"]) for part in batches] == [BUCKET_SIZE, 18, 1]
    assert store.list_trash() == {}

    # Many messages keep no list of confirmations. A valid one may repeat, and
    # an unrelated one is still refused.
    with pytest.raises(ValidationError, match="unrelated"):
        store.confirm_deletion_messages(
            identity, [1, unrelated.get("message_id", 77_777)]
        )
    store.confirm_deletion_messages(identity, [1, BUCKET_SIZE + 1])
    store.fail_deletion(identity, "simulated interruption")
    reopened = MongoStore(backend)
    try:
        restored = reopened.deletion_intent(identity)
        assert restored is not None and restored["state"] == "failed"
        assert reopened.begin_deletion(root)["id"] == identity
        reopened.confirm_deletion_messages(identity, [1, BUCKET_SIZE + 1])
        [exported] = reopened.export()["deletions"]
        assert exported["message_ids"] == [*range(1, count + 1), poster_id]
        assert exported["pending_message_ids"] == []
        assert reopened.finish_deletion(identity, return_messages=False) == []
        assert reopened.finish_deletion(identity) == []
        assert reopened.pending_deletions() == []
        assert reopened.message_ids(path(unrelated)) == [77_777]
        removed = [row["id"] for row in (folder, branch, nested, empty, file)]
        assert backend.db.nodes.count_documents({"_id": {"$in": removed}}) == 0
        assert backend.db.deletions.count_documents({"intent_id": identity}) == 0
    finally:
        reopened.close()


@pytest.mark.parametrize("batched_manifest", [False, True])
def test_staged_deletion_recovers_with_connected_tree_and_shared_references(
    store, backend, monkeypatch, batched_manifest
):
    from tgdrive.storage import catalog_common, deletion_batches

    monkeypatch.setattr(catalog_common, "BATCH_SIZE", 2)
    target = path(store.create_folder("/", "Delete"))
    first = path(store.create_folder(target, "First"))
    second = path(store.create_folder(first, "Second"))
    messages = [41] * 5
    if batched_manifest:
        monkeypatch.setattr(deletion_batches, "BUCKET_SIZE", 2)
        messages = [41, 41, 41, 45, 2500]
    files = [
        store.add_file(second, f"File {i}", message, 3)
        for i, message in enumerate(messages)
    ]
    unrelated = path(store.add_file("/", "Keep", 41, 3))
    share = store.create_share(unrelated)
    store.set_trashed(target, True)
    intent = store.begin_deletion(target)
    original = store._deletions.remove_nodes
    committed = 0

    def interrupt_after_first_batch(identities, deadline):
        nonlocal committed
        if committed:
            raise RuntimeError("stopped between committed deletion batches")
        count = original(identities, deadline)
        committed += count
        return count

    with monkeypatch.context() as interrupted:
        interrupted.setattr(
            store._deletions, "remove_nodes", interrupt_after_first_batch
        )
        with pytest.raises(RuntimeError, match="between committed"):
            store.finish_deletion(intent["id"])
    assert committed == 2
    assert store.statistics()["trashed_files"] == 3
    remaining = sorted(
        {
            row["message_id"]
            for row in backend.db.nodes.find(
                {"_id": {"$in": [file["id"] for file in files]}}
            )
        }
    )
    assert 41 in remaining
    retained = store.deletion_intent(intent["id"])
    assert retained is not None
    if batched_manifest:
        assert retained["message_count"] == len(remaining)
    else:
        assert retained["message_ids"] == remaining
    snapshot = store_from_payload(store.export())
    try:
        assert snapshot.statistics()["trashed_bytes"] == 9
        exported = snapshot.deletion_intent(intent["id"])
        assert exported is not None
        assert exported["message_ids"] == remaining
        assert snapshot.get_file(unrelated, share_token=share)["message_id"] == 41
    finally:
        snapshot.close()

    reopened = MongoStore(backend)
    try:
        assert reopened.finish_deletion(intent["id"]) == remaining
        assert reopened.finish_deletion(intent["id"]) == []
        assert reopened.pending_deletions() == []
        assert reopened.statistics()["trashed_files"] == 0
        assert reopened.get_file(unrelated, share_token=share)["message_id"] == 41
    finally:
        reopened.close()


@pytest.mark.parametrize("larger_subtree", [False, True])
async def test_deletion_resumes_after_committed_catalog_cleanup(
    store, backend, tmp_path, monkeypatch, larger_subtree
):
    from unittest.mock import AsyncMock

    from tests.support.transfer_fixtures import Telegram, manager_for
    from tgdrive.settings.managed_settings import SettingsProblem
    from tgdrive.storage import catalog_common
    from tgdrive.telegram.client_pool import ClientPool

    telegram = Telegram()
    pool = ClientPool([telegram])
    message_ids = [77, 78, 79, 80, 81] if larger_subtree else [77]
    for message_id in message_ids:
        telegram.messages[message_id] = SimpleNamespace(id=message_id)
    if larger_subtree:
        monkeypatch.setattr(catalog_common, "BATCH_SIZE", 2)
        target = path(store.create_folder("/", "Selected subtree"))
        nested = path(store.create_folder(target, "Nested"))
        for message_id in message_ids:
            store.add_file(nested, f"{message_id}.bin", message_id, 1)
    else:
        target = path(store.add_file("/", "Selected file", 77, 1))
    untouched = path(store.add_file("/", "Outside the selection", 999, 1))
    store.set_trashed(target, True)
    deletion_store = MongoStore(backend)

    def open_manager(catalog):
        return manager_for(
            tmp_path,
            pool,
            store=catalog,
            registry=TransferRegistry(mongo=backend.db.jobs, mongo_backend=backend),
        )

    manager = open_manager(deletion_store)
    reason = "The storage channel is unavailable. Check Connections and retry."
    manager._ensure_catalog = AsyncMock(side_effect=SettingsProblem(reason))
    completed_batches = 0
    try:
        job = await manager.start_deletion(target)
        assert job.task is not None
        await job.task
        assert job.status is TransferStatus.ERROR
        assert job.error == reason
        assert job.context["name"] == (
            "Selected subtree" if larger_subtree else "Selected file"
        )
        assert store.message_ids(target, include_trashed=True) == message_ids
        assert set(store.list_trash()) == {target.rsplit("/", 1)[-1]}
        assert not telegram.deleted

        manager._ensure_catalog = AsyncMock()
        remove_nodes = deletion_store._deletions.remove_nodes
        finish_deletion = deletion_store.finish_deletion

        def stop_after_batch(identities, deadline):
            nonlocal completed_batches
            if completed_batches:
                raise ConnectionError("connection lost between cleanup batches")
            count = remove_nodes(identities, deadline)
            completed_batches += 1
            return count

        def lose_completion_acknowledgement(intent_id, **kwargs):
            finish_deletion(intent_id, **kwargs)
            raise ConnectionError("catalog completion acknowledgement lost")

        with monkeypatch.context() as interrupted:
            if larger_subtree:
                interrupted.setattr(
                    deletion_store._deletions, "remove_nodes", stop_after_batch
                )
            else:
                interrupted.setattr(
                    deletion_store, "finish_deletion", lose_completion_acknowledgement
                )
            retry = await manager.retry_job(job.id)
            assert retry.task is not None
            await retry.task
        assert retry.status is TransferStatus.ERROR
        assert retry.phase == "deletion_retry_pending"
        assert store.list_trash() == {}
        assert store.statistics()["trashed_files"] == (3 if larger_subtree else 0)
        if larger_subtree:
            assert completed_batches == 1
            assert store.pending_deletions()[0]["state"] == "pending"
            with pytest.raises(ValidationError, match="pending permanent deletion"):
                store.set_trashed(target, False)
        with pytest.raises(ValueError, match="cannot be cancelled"):
            await manager.cancel_job(job.id)

        history_job = await manager.registry.create(
            "uploading", context={"kind": "upload", "name": "Outside the selection"}
        )
        await manager.registry.update(history_job.id, status=TransferStatus.COMPLETED)
        pending = store.pending_deletions()
        assert await manager.registry.clear_history() == 1
        assert store.pending_deletions() == pending
        assert store.message_ids(untouched) == [999]
    finally:
        await manager.close()
        manager.registry.close()
        deletion_store.close()

    reopened = MongoStore(backend)
    recovered = open_manager(reopened)
    try:
        assert (await recovered.registry.history())["jobs"] == []
        await recovered.recover()
        completed = recovered.registry.get(job.id)
        if larger_subtree:
            assert completed.task is not None
            await completed.task
        else:
            assert completed.task is None
        assert completed.status is TransferStatus.COMPLETED
        # Counted in items: the folder and three files were left to remove.
        assert completed.current == completed.total == (4 if larger_subtree else 1)
        assert reopened.pending_deletions() == []
        assert reopened.statistics()["trashed_files"] == 0
        assert reopened.message_ids(untouched) == [999]
        assert set(telegram.messages) == set(message_ids)
        assert telegram.delete_calls == 0
    finally:
        await recovered.close()
        recovered.registry.close()
        reopened.close()


@pytest.mark.parametrize("outside_links", [1, 5])
def test_trash_revokes_links_across_large_subtree_batches(
    store, monkeypatch, outside_links
):
    from tgdrive.storage import catalog_common

    monkeypatch.setattr(catalog_common, "BATCH_SIZE", 3)
    target = path(store.create_folder("/", "Target"))
    branch = path(store.create_folder(target, "Branch"))
    inside = path(store.add_file(branch, "Inside.bin", 1, 1))
    store.add_file(target, "First.bin", 2, 1)
    store.add_file(branch, "Second.bin", 3, 1)
    store.create_share(target)
    store.create_share(inside)
    outside = path(store.add_file("/", "Outside.bin", 4, 1))
    kept = [store.create_share(outside) for _ in range(outside_links)]
    ancestry_batches = []
    chains = store._graph.chains

    def track_chains(identities):
        ancestry_batches.append(len(identities))
        return chains(identities)

    monkeypatch.setattr(store._graph, "chains", track_chains)
    store.set_trashed(target, True)
    assert ancestry_batches == ([3] if outside_links == 1 else [])
    store.set_trashed(target, False)
    assert store.list_shares(target) == []
    assert store.list_shares(inside) == []
    assert len(store.list_shares(outside)) == outside_links
    for token in kept:
        assert store.get_file(outside, share_token=token)["message_id"] == 4


# ---------------------------------------------- ownership rules on the server


@pytest.fixture
def modern(backend):
    """Single-command writes, which need MongoDB 8."""
    version = backend.client.server_info()["versionArray"]
    if version[0] < 8:
        assert backend.single_commands is False
        pytest.skip("This server uses transactions for every write")
    assert backend.single_commands is True
    return backend


def lease(backend, **fields):
    backend.db.runtime.update_one({"_id": "owner"}, {"$set": fields})


def owned_insert(backend, identity):
    statement = InsertOne({"_id": identity}, namespace=f"{backend.db.name}.jobs")
    with backend.client.start_session() as session:
        return backend._owned_command(session, statement)


def test_the_server_refuses_a_single_write_without_enough_ownership(modern):
    backend = modern
    jobs, runtime = backend.db.jobs, backend.db.runtime
    owner = runtime.find_one({"_id": "owner"})
    now = datetime.now(UTC)
    owned_insert(backend, "owned")
    # Only the lease is short, already over, missing, or another process has it.
    for state in (
        {"expires_at": now + timedelta(seconds=5)},
        {"expires_at": now - timedelta(days=1)},
        {"expires_at": None},
        {"token": "f" * 32},
        {"token": None},
    ):
        lease(backend, **state)
        with pytest.raises(_OwnershipRefused):
            owned_insert(backend, "refused")
        runtime.replace_one({"_id": "owner"}, owner)
    runtime.delete_one({"_id": "owner"})
    with pytest.raises(_OwnershipRefused):
        owned_insert(backend, "refused")
    assert runtime.find_one({"_id": "owner"}) is None
    runtime.insert_one(owner)
    owned_insert(backend, "again")
    assert {row["_id"] for row in jobs.find({})} == {"owned", "again"}
    # The check itself never changes the record.
    assert runtime.find_one({"_id": "owner"}) == owner


def test_a_repeated_command_checks_ownership_again(modern):
    """The driver may send a command twice; the check is not remembered as done."""
    backend = modern
    name = backend.db.name
    check = backend._ownership_check()
    statements = [
        {
            "update": 0,
            "filter": check._filter,
            "updateMods": check._doc,
            "multi": False,
            "upsert": True,
        },
        {"insert": 1, "document": {"_id": "late"}},
    ]

    def send(session, operations):
        # Always the same number, exactly like a repeated command.
        return backend.client.admin.command(
            {
                "bulkWrite": 1,
                "ops": operations,
                "nsInfo": [{"ns": f"{name}.runtime"}, {"ns": f"{name}.jobs"}],
                "ordered": True,
                "errorsOnly": True,
                "txnNumber": session._server_session.transaction_id,
                "writeConcern": {"w": "majority"},
            },
            session=session,
        )

    with backend.client.start_session() as session:
        backend._owned_command(session)
        session._server_session.inc_transaction_id()
        assert send(session, statements[:1])["nErrors"] == 0
        lease(backend, token="another-process")
        assert send(session, statements)["nErrors"] == 1
    assert backend.db.jobs.count_documents({}) == 0


def test_an_older_command_of_a_settled_session_is_refused(modern):
    """This is what makes a lost answer safe: nothing of it can arrive later."""
    from bson import Int64
    from pymongo.errors import OperationFailure

    backend = modern
    with backend.client.start_session() as session:
        backend._owned_command(session)
        late = {
            "insert": "jobs",
            "documents": [{"_id": "late"}],
            "txnNumber": Int64(session._server_session._transaction_id - 1),
        }
        backend._owned_command(session)
        with pytest.raises(OperationFailure):
            backend.db.command(late, session=session)
    assert backend.db.jobs.count_documents({}) == 0


def test_a_single_write_does_not_disturb_an_open_transaction(modern, store):
    backend = modern
    with store.metadata_batch():
        store.create_folder("/", "First")
        for number in range(3):
            owned_insert(backend, f"job {number}")
            backend.write(
                backend.db.jobs,
                "update_one",
                {"_id": f"job {number}"},
                {"$set": {"state": "running"}},
            )
        store.create_folder("/", "Second")
    assert store.list_page("/")["total"] == 2
    assert backend.db.jobs.count_documents({"state": "running"}) == 3


def test_an_open_transaction_delays_renewal_and_takeover(store, backend):
    import threading
    from concurrent.futures import ThreadPoolExecutor

    other = MongoBackend(mongo_uri(), backend.db.name)
    opened, release = threading.Event(), threading.Event()

    def long_change():
        with store.metadata_batch():
            folder = store.create_folder("/", "Long")
            opened.set()
            assert release.wait(10)
            return folder

    # The saved lease has run out, so without the transaction it could be taken.
    lease(backend, expires_at=datetime(2000, 1, 1, tzinfo=UTC))
    try:
        with ThreadPoolExecutor(max_workers=3) as workers:
            change = workers.submit(long_change)
            assert opened.wait(5)
            renewal = workers.submit(backend._renew_lease)
            takeover = workers.submit(other.acquire)
            with pytest.raises(TimeoutError):
                takeover.result(timeout=1)
            release.set()
            folder = change.result(timeout=10)
            assert renewal.result(timeout=10) is True
            with pytest.raises(OwnershipHeld):
                takeover.result(timeout=10)
    finally:
        release.set()
        other.client.close()
    backend.check_owner()
    assert store.list_page("/")["items"][0]["id"] == folder["id"]


def test_an_expired_lease_is_renewed_but_a_takeover_is_final(store, backend):
    lost = backend.on_ownership_lost = Mock()
    lease(backend, expires_at=datetime(2000, 1, 1, tzinfo=UTC))
    backend._healthy_until = 0.0
    with pytest.raises(DatabaseUnavailable, match="resume when"):
        store.create_folder("/", "Too early")
    assert backend._renew_lease() is True
    store.create_folder("/", "After the outage")
    lost.assert_not_called()

    lease(backend, token="another-process")
    assert backend._renew_lease() is False
    lost.assert_called_once_with()
    for write in (
        lambda: store.create_folder("/", "Refused"),
        lambda: backend.write(backend.db.jobs, "insert_one", {"_id": "refused"}),
    ):
        with pytest.raises(DatabaseUnavailable):
            write()
    assert store.list_page("/")["total"] == 1
    assert backend.db.jobs.count_documents({}) == 0


def test_a_commit_whose_answer_is_lost_is_neither_repeated_nor_missed(store, backend):
    from tgdrive.storage.mongo import CommitUnknown

    commit = backend._commit
    for saved in (True, False):

        def unanswered(session, saved=saved):
            backend._commit = commit
            if saved:
                commit(session)
            else:
                session.abort_transaction()
            raise CommitUnknown("The answer was lost")

        backend._commit = unanswered
        store.create_folder("/", f"Saved {saved}")
    assert [row["name"] for row in store.list_page("/")["items"]] == [
        "Saved False",
        "Saved True",
    ]
    assert store.statistics()["folders"] == 2


def test_large_selections_need_few_commands_and_keep_the_totals(tmp_path, monkeypatch):
    from tests.support.mixed_workload_probe import MongoCommands
    from tgdrive.storage import mongo
    from tgdrive.storage.catalog_schema import recount_totals

    commands = MongoCommands()
    mongo_client = mongo.MongoClient
    monkeypatch.setattr(
        mongo,
        "MongoClient",
        lambda *args, **options: mongo_client(
            *args, event_listeners=[commands], **options
        ),
    )
    with (
        isolated_backend(tmp_path) as backend,
        closing(MongoStore.create(backend)) as store,
    ):
        commands.database = backend.db.name
        target = path(store.create_folder("/", "Target"))
        with store.metadata_batch():
            selected = [
                path(store.add_file("/", f"File {n}.txt", n + 1, 1)) for n in range(400)
            ]
            nested = path(store.create_folder("/", "Nested"))
            selected.append(nested)
            store.add_file(nested, "File 1.txt", 900, 1)
        links = [store.create_share(row) for row in selected[:20]]

        def bounded(change, limit=20):
            before = commands.snapshot()
            result = change()
            sent = (commands.snapshot() - before).total()
            assert sent <= limit, commands.snapshot() - before
            assert store.statistics() == recount_totals(backend)
            assert MongoStore(backend).statistics() == store.statistics()
            return result

        bounded(lambda: store.set_trashed_many(selected, True))
        assert store.statistics()["trashed_files"] == 401
        for row, token in zip(selected, links, strict=False):
            with pytest.raises((ShareDenied, TrashedItemError)):
                store.get_file(row, share_token=token)
        for number in range(3):
            store.add_file("/", f"file {number}.TXT", 1000 + number, 1)
        restored = bounded(lambda: store.set_trashed_many(selected, False))
        assert [row["name"] for row in restored[:4]] == [
            "File 0 (1).txt",
            "File 1 (1).txt",
            "File 2 (1).txt",
            "File 3.txt",
        ]
        moved = bounded(lambda: store.move_many(selected, target))
        assert all(row and row["path"] == target for row in moved)
        assert store.list_page(target)["total"] == 401
        selected = ["/" + row.rsplit("/", 1)[-1] for row in selected]
        store.set_trashed_many(selected, True)
        intents = bounded(lambda: store.begin_deletions(selected))
        assert [len(row["message_ids"]) for row in intents] == [1] * 401


def test_startup_repairs_totals_and_opens_without_an_impossible_index(
    store, backend, caplog
):
    folder = path(store.create_folder("/", "Folder"))
    store.set_trashed(path(store.add_file(folder, "One.txt", 1, 5)), True)
    second = store.add_file(folder, "Two.txt", 2, 7)
    correct = store.statistics()
    backend.db.nodes.drop_index("active_sibling_names")
    twin = backend.db.nodes.find_one({"_id": second["id"]}) | {"_id": "twin"}
    backend.db.nodes.insert_one(twin)
    backend.db.catalog.update_one(
        {"_id": "catalog"},
        {"$set": {"folders": -118}, "$unset": {"totals_version": ""}},
    )
    before = sorted(backend.db.nodes.find({}), key=lambda row: row["_id"])
    with closing(MongoStore(backend)) as reopened:
        assert reopened.statistics() == correct | {
            "files": correct["files"] + 1,
            "total_bytes": correct["total_bytes"] + 7,
        }
        assert reopened.list_page(folder)["total"] == 2
        assert "nodes.active_sibling_names" in caplog.text
        assert sorted(backend.db.nodes.find({}), key=lambda r: r["_id"]) == before
        # Names stay unique for every new change, and the index returns later.
        with pytest.raises(DuplicateNameError):
            reopened.create_folder(folder, "two.TXT")
        reopened.rename("/twin", "Three.txt")
    MongoStore(backend).close()
    assert "active_sibling_names" in backend.db.nodes.index_information()


class SentReads(monitoring.CommandListener):
    """Every read of the catalog items, so a test can ask MongoDB to explain it."""

    PARTS = ("find", "filter", "projection", "sort", "skip", "limit")

    def __init__(self):
        self.sent = []

    def started(self, event):
        command = event.command
        if event.command_name == "find" and command["find"] == "nodes":
            self.sent.append({k: command[k] for k in self.PARTS if k in command})
        elif event.command_name == "aggregate" and command["aggregate"] == "nodes":
            pipeline = {"pipeline": command["pipeline"], "cursor": {}}
            self.sent.append({"aggregate": "nodes"} | pipeline)

    def succeeded(self, event):
        pass

    def failed(self, event):
        pass


def items_read(database, command) -> int:
    """How many items MongoDB reads for a command, besides its indexes."""

    def values(plan):
        if isinstance(plan, dict):
            for key, value in plan.items():
                if key == "totalDocsExamined":
                    yield value
                else:
                    yield from values(value)
        elif isinstance(plan, list):
            for value in plan:
                yield from values(value)

    plan = database.command("explain", command, verbosity="executionStats")
    return sum(values(plan))


def test_large_folders_and_common_words_are_answered_from_indexes(
    tmp_path, monkeypatch
):
    from tgdrive.storage import catalog_listings, mongo
    from tgdrive.storage.catalog_schema import recount_totals

    reads = SentReads()
    mongo_client = mongo.MongoClient
    monkeypatch.setattr(
        mongo,
        "MongoClient",
        lambda *args, **options: mongo_client(
            *args, event_listeners=[reads], **options
        ),
    )
    monkeypatch.setattr(catalog_listings, "MAX_SEARCH_MATCHES", 20)
    with (
        isolated_backend(tmp_path) as backend,
        closing(MongoStore.create(backend)) as store,
    ):
        folder = path(store.create_folder("/", "Large"))
        with store.metadata_batch():
            for number in range(300):
                kind = "jpg" if number % 3 else "txt"
                store.add_file(folder, f"Rome photo {number}.{kind}", number + 1, 1)
            for number in range(5):
                store.create_folder(folder, f"Photos {number}")

        def read_by(action):
            reads.sent.clear()
            result = action()
            sent = reads.sent.copy()
            assert sent
            return result, [items_read(backend.db, command) for command in sent]

        totals, read = read_by(lambda: recount_totals(backend))
        assert totals == store.statistics() and read == [0, 0]
        node = store._graph.get(folder[1:])
        assert node is not None
        counted, read = read_by(lambda: store._tree.totals([node], limit=1000))
        assert counted == (300, 6, 300) and sum(read) == 0
        for group, count in ((None, 305), ("media", 200)):
            for sort in ("name", "size", "date", "type"):
                if group and sort in {"size", "date"}:
                    continue
                whole = store.list_page(folder, limit=500, sort=sort, group=group)
                page, read = read_by(
                    lambda sort=sort, group=group, count=count: store.list_page(
                        folder, offset=count - 4, limit=10, sort=sort, group=group
                    )
                )
                assert page["items"] == whole["items"][-4:]
                assert page["total"] == whole["total"] == count
                # Only the four items of the page. There is no index for "type".
                assert sum(read) == 4 or sort == "type", (sort, group, read)
        page, read = read_by(lambda: store.search_page("photo", limit=25))
        assert page["capped"] and page["total"] == 20
        assert page["items"][0]["name"].startswith("Photos ")
        assert max(read) <= 21, read


def test_large_folder_totals_follow_while_other_changes_go_on(
    store, backend, monkeypatch
):
    from tgdrive.storage import catalog_totals, catalog_tree
    from tgdrive.storage.catalog_schema import recount_totals

    monkeypatch.setattr(catalog_tree, "COUNTED_AT_ONCE", 5)
    monkeypatch.setattr(catalog_totals, "_DELAY_SECONDS", 0.01)
    large = path(store.create_folder("/", "Large"))
    inner = path(store.create_folder(large, "Inner"))
    with store.metadata_batch():
        for number in range(40):
            store.add_file(inner, f"{number}.txt", number + 1, 3)

    def toggle():
        for number in range(15):
            store.set_trashed(large, number % 2 == 0)

    def add():
        for number in range(30):
            item = path(store.add_file("/", f"New {number}.txt", 1000 + number, 5))
            if number % 3 == 0:
                store.set_trashed(item, True)

    with ThreadPoolExecutor(2) as workers:
        for work in [workers.submit(toggle), workers.submit(add)]:
            work.result(60)
    deadline = time.monotonic() + 30
    while backend.db.catalog.find_one({"_id": "catalog"})["totals_pending"]:
        assert time.monotonic() < deadline
        time.sleep(0.05)
    assert store.statistics() == recount_totals(backend)
    assert store.statistics()["trashed_files"] == 40 + 10


def test_copies_share_messages_and_live_on_without_their_original(store, backend):
    from tgdrive.storage.catalog_schema import recount_totals

    large = path(store.create_folder("/", "Large"))
    with store.metadata_batch():
        for number in range(600):
            store.add_file(large, f"{number:03}.txt", number + 1, 3)
        for number in range(200):
            store.create_folder(large, f"Folder {number}")
    root = large[1:]
    [first] = store.add_copies("first-copy-job-1", [root], "root", limit=1000)
    assert store.add_copies("other-copy-job-1", [root], "root", limit=800) is None
    [second] = store.add_copies("second-copy-job", [root], "root")
    after = None
    for _ in range(2):  # Repeated, as after a restart.
        while (
            page := store.add_copied_page("second-copy-job", root, after, [root])
        ).after is not None:
            after = page.after
        after = None
    store.set_trashed(large, True)
    intent = store.begin_deletion(large)
    store.finish_deletion(intent["id"])
    for copied in (first, second):
        shown = store.list_page(path(copied), limit=500)
        assert shown["total"] == 800
    assert backend.db.nodes.count_documents({"message_id": 600}) == 2
    assert store.statistics()["files"] == 1200
    assert store.statistics() == recount_totals(backend)


def test_a_large_deletion_is_hidden_at_once_and_valid_at_every_step(
    store, backend, monkeypatch
):
    from tgdrive.storage import catalog_common, catalog_deletions, deletion_batches

    monkeypatch.setattr(catalog_common, "BATCH_SIZE", 10)
    monkeypatch.setattr(catalog_deletions, "LISTED_AT_ONCE", 5)
    monkeypatch.setattr(catalog_deletions, "_MANIFEST_ROWS", 2)
    monkeypatch.setattr(deletion_batches, "BUCKET_SIZE", 4)
    large = path(store.create_folder("/", "Large"))
    inner = path(store.create_folder(large, "Inner"))
    with store.metadata_batch():
        for number in range(40):
            store.add_file(inner, f"{number}.txt", number + 1, 3)
    moved = path(store.add_file(inner, "moved.txt", 900, 3))
    store.move(moved, "/")
    small = path(store.add_file("/", "small.txt", 901, 3))
    store.set_trashed_many([large, small], True)
    intent, other = store.begin_deletions([large, small])
    assert intent["message_count"] == 0
    states = []

    def check(removed, items):
        assert items <= 41 and not store.list_trash()
        with pytest.raises(ValidationError, match="pending permanent deletion"):
            store.set_trashed(large, False)
        listed = {
            row.get("intent_id", row["_id"]) for row in backend.db.deletions.find({})
        }
        states.append((removed, intent["id"] in listed))
        waiting = backend.db.catalog.find_one({"_id": "catalog"})["deletion_requests"]
        assert (intent["id"] in waiting) != (intent["id"] in listed)
        assert other["id"] in listed
        if store._session is None:  # Not in the middle of saving the list.
            # Checks the listed messages against the items that are left.
            exported = {row["id"] for row in store.export()["deletions"]}
            assert exported == listed
        store.add_file("/", f"during {len(states)}.txt", 2000 + len(states), 1)

    messages = store.finish_deletion(intent["id"], report=check)
    assert messages == list(range(1, 41))
    assert states[0] == (0, False) and states[-1] == (41, True)
    assert len(states) > 8
    assert backend.db.nodes.count_documents({"kind": "folder"}) == 1
    assert backend.db.deletions.count_documents({"intent_id": intent["id"]}) == 0
    names = {row["name"] for row in store.list_page("/", limit=100)["items"]}
    assert "moved.txt" in names and len(names) == 1 + len(states)
    assert store.statistics()["trashed_files"] == 1
