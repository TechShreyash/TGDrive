"""Unified recovery files keep one consistent database and both channel mappings."""

import secrets
import zlib
from contextlib import nullcontext
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import cast
from unittest.mock import Mock

import pytest
from bson import json_util
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from tests.support.mongo_fixtures import FakeMongoBackend
from tests.support.recovery_fixtures import settings as recovery_settings
from tgdrive.recovery import recovery_file, staged_snapshot
from tgdrive.recovery.mongo_backup import COLLECTIONS
from tgdrive.replication.replica_settings import credentials_from_snapshot
from tgdrive.replication.replica_state import (
    ReplicaJournal,
    decode_bundle,
    encode_bundle,
    files_in,
    parts_in,
    remap_catalog,
)
from tgdrive.storage.mongo import MongoBackend
from tgdrive.storage.mongo_store import MongoStore

KEY = "a1" * 32
MAIN = -1001234567890
BACKUP = -1002234567890


@pytest.fixture
def source(tmp_path):
    settings = recovery_settings(tmp_path)
    backend = FakeMongoBackend()
    backend.client = SimpleNamespace(
        start_session=Mock(return_value=nullcontext(object()))
    )
    store = MongoStore.create(cast(MongoBackend, backend), storage_channel=MAIN)
    store.add_file("/", "Report.txt", 41, 3)
    backend.db.settings.insert_one(
        {
            "_id": "telegram",
            "revision": 1,
            "document": {
                "schema_version": 1,
                "revision": 1,
                "api_id": 12345,
                "api_hash": "a" * 32,
                "clients": [
                    {
                        "id": "bot",
                        "label": "Storage",
                        "kind": "bot",
                        "enabled": True,
                        "credential": settings.bot_tokens[0],
                        "runtime_name": None,
                    },
                    {
                        "id": "account",
                        "label": "Premium",
                        "kind": "user",
                        "enabled": True,
                        "credential": "sensitive-telegram-session",
                        "runtime_name": None,
                    },
                ],
            },
        }
    )
    backend.db.settings.insert_one(
        {
            "_id": "bootstrap",
            "document": {
                "STRING_SESSIONS": "sensitive-telegram-session",
                "MONGODB_BACKUP_KEY": KEY,
            },
        }
    )
    backend.db.sessions.insert_one(
        {"_id": "browser-login", "token": "sensitive-cookie"}
    )
    backend.db.jobs.insert_one(
        {
            "_id": "finished-job",
            "status": "completed",
            "archived": True,
            "summary": {"name": "Stored upload"},
            "finished_at": datetime(2026, 10, 28, tzinfo=UTC),
        }
    )
    try:
        yield settings, backend, store
    finally:
        store.close()


def bundle(source):
    settings, backend, _store = source
    database = recovery_file.capture_database(backend)
    catalog = recovery_file.snapshot_catalog(database)
    mapping = {
        str(part["message_id"]): part["message_id"] + 100
        for node in files_in(catalog)
        for part in parts_in(node)
    }
    return {
        "catalog": catalog,
        "replica_catalog": remap_catalog(catalog, BACKUP, mapping),
        "database": database,
        "credentials": credentials_from_snapshot(settings, database),
        "created_at": "2026-10-28T10:00:00Z",
        "recovery_token": "234567:" + "b" * 30,
    }


def open_raw(content):
    offset = len(recovery_file.MAGIC)
    return zlib.decompress(
        AESGCM(bytes.fromhex(KEY)).decrypt(
            content[offset : offset + 12],
            content[offset + 12 :],
            recovery_file.MAGIC,
        )
    )


def seal_raw(raw):
    nonce = secrets.token_bytes(12)
    return (
        recovery_file.MAGIC
        + nonce
        + AESGCM(bytes.fromhex(KEY)).encrypt(
            nonce,
            zlib.compress(raw),
            recovery_file.MAGIC,
        )
    )


def test_authenticated_compression_bomb_is_bounded_before_json_decode(monkeypatch):
    monkeypatch.setattr(recovery_file, "MAX_EXPANDED_BYTES", 1024)
    content = seal_raw(b" " * 1025)
    monkeypatch.setattr(
        recovery_file.json_util,
        "loads",
        lambda *_args, **_kwargs: pytest.fail("decoded oversize JSON"),
    )
    with pytest.raises(ValueError, match="validation failed"):
        decode_bundle(content, KEY)


def test_matching_expanded_boundary_round_trips_and_producer_refuses_excess(
    source, monkeypatch
):
    value = bundle(source)
    content = encode_bundle(value, KEY)
    size = len(open_raw(content))
    monkeypatch.setattr(recovery_file, "MAX_EXPANDED_BYTES", size)
    assert decode_bundle(content, KEY)["catalog"] == value["catalog"]
    monkeypatch.setattr(recovery_file, "MAX_EXPANDED_BYTES", size - 1)
    with pytest.raises(ValueError, match="metadata limit"):
        encode_bundle(value, KEY)


def test_capture_stops_before_materializing_excess_database_records(
    source, monkeypatch
):
    _, backend, _ = source
    monkeypatch.setattr(recovery_file, "MAX_DATABASE_RECORDS", 1)
    with pytest.raises(ValueError, match="record or memory budget"):
        recovery_file.capture_database(backend)


def test_authenticated_schema_4_backup_requires_version_matched_restore(source):
    content = encode_bundle(bundle(source), KEY)
    raw = json_util.loads(open_raw(content))
    raw["database"]["catalog"][0]["schema_version"] = 4
    with pytest.raises(recovery_file.LegacyRecoveryFile, match=r"tagged v2\.2"):
        decode_bundle(seal_raw(json_util.dumps(raw).encode()), KEY)


@pytest.mark.parametrize("signature", recovery_file.LEGACY_MAGICS)
def test_legacy_signature_gives_version_matched_guidance_without_trusting_input(
    signature,
):
    with pytest.raises(recovery_file.LegacyRecoveryFile, match=r"tagged v2\.2"):
        decode_bundle(signature + b"opaque legacy bytes", KEY)


def test_unified_file_has_one_catalog_copy_and_preserves_database_history(source):
    value = bundle(source)
    encrypted = encode_bundle(value, KEY)
    raw = json_util.loads(open_raw(encrypted))
    assert "catalog" not in raw and "replica_catalog" not in raw
    assert set(raw["replica"]) == {"channel", "messages"}
    assert b"Report.txt" not in encrypted
    decoded = decode_bundle(encrypted, KEY)
    assert decoded["catalog"] == value["catalog"]
    assert decoded["replica_catalog"] == value["replica_catalog"]
    assert decoded["database"] == value["database"]
    assert decoded["recovery_token"] == value["recovery_token"]
    assert decoded["database"]["jobs"][0]["finished_at"].tzinfo is not None


def test_capture_omits_logged_in_sessions_without_changing_source(source):
    _settings, backend, _store = source
    value = bundle(source)
    raw = json_util.dumps(value)
    assert "sensitive-telegram-session" not in raw
    assert "sensitive-cookie" not in raw
    assert value["database"]["sessions"] == []
    assert backend.db.sessions.find_one({})["token"] == "sensitive-cookie"
    assert (
        len(backend.db.settings.find_one({"_id": "telegram"})["document"]["clients"])
        == 2
    )


def test_newer_live_catalog_cannot_be_mixed_with_captured_database(source):
    value = bundle(source)
    source[2].create_folder("/", "Later")
    value["catalog"] = source[2].export()
    with pytest.raises(ValueError, match="different restore points"):
        encode_bundle(value, KEY)


def test_rebased_recovery_file_uses_replacement_channel_and_retains_safe_history(
    source,
):
    value = bundle(source)
    replacement = value["replica_catalog"]
    original_database = value["database"]
    rebased = recovery_file.rebase_database(original_database, replacement)
    assert recovery_file.snapshot_catalog(rebased) == replacement
    assert rebased["jobs"] == original_database["jobs"]
    assert rebased["sessions"] == rebased["operations"] == rebased["deletions"] == []
    assert rebased["preparations"] == rebased["receipts"] == []
    assert recovery_file.snapshot_catalog(original_database) == value["catalog"]
    value.update(database=rebased, catalog=replacement, replica_catalog=None)
    restored = decode_bundle(encode_bundle(value, KEY), KEY)
    assert restored["catalog"]["storage_channel_id"] == BACKUP
    assert restored["database"]["jobs"] == original_database["jobs"]


@pytest.mark.parametrize(
    "damage", ["key", "ciphertext", "mapping", "duplicate", "nonfinite", "truncated"]
)
def test_invalid_unified_files_never_expose_restore_state(source, monkeypatch, damage):
    content = encode_bundle(bundle(source), KEY)
    key = KEY
    if damage == "key":
        key = "b2" * 32
    elif damage == "ciphertext":
        content = content[:-1] + bytes([content[-1] ^ 1])
    elif damage == "mapping":
        value = json_util.loads(open_raw(content))
        value["replica"]["messages"]["999"] = 999
        content = seal_raw(json_util.dumps(value).encode())
    elif damage == "duplicate":
        content = seal_raw(
            open_raw(content).replace(b'"version":2', b'"version":2,"version":2', 1)
        )
    elif damage == "nonfinite":
        value = json_util.loads(open_raw(content))
        value["database"]["jobs"][0]["extra"] = float("nan")
        content = seal_raw(json_util.dumps(value).encode())
    else:
        content = content[:-1]
    with pytest.raises(ValueError, match="nothing changed"):
        decode_bundle(content, key)


@pytest.mark.parametrize("reader", ["bounded", "disk-backed"])
@pytest.mark.parametrize(
    "damage",
    [
        "schema_number",
        "starred_string",
        "parts_object",
        "empty_parts",
        "nonfinite_number",
        "noncanonical_bson",
        "nonfinite_decimal",
        "deletion_identity",
        "deletion_path",
    ],
)
def test_catalog_validation_matches_bounded_and_disk_readers(
    source, tmp_path, damage, reader
):
    value = json_util.loads(open_raw(encode_bundle(bundle(source), KEY)))
    database = value["database"]
    file = next(row for row in database["nodes"] if row["kind"] == "file")
    if damage == "schema_number":
        catalog = database["catalog"][0]
        catalog["schema_version"] = float(catalog["schema_version"])
    elif damage == "starred_string":
        file["starred"] = "false"
    elif damage == "parts_object":
        file["parts"] = {}
    elif damage == "empty_parts":
        file["parts"] = []
    elif damage == "nonfinite_number":
        database["jobs"][0]["bad"] = "raw nonfinite number"
    elif damage == "noncanonical_bson":
        database["jobs"][0]["bad"] = {"$numberInt": "01"}
    elif damage == "nonfinite_decimal":
        database["jobs"][0]["bad"] = {"$numberDecimal": "NaN"}
    else:
        file["trashed"] = True
        database["deletions"] = [
            {
                "_id": "wrong" if damage == "deletion_identity" else "deletion",
                "id": "deletion",
                "root_id": file["_id"],
                "path": "/" + file["_id"] + ("/" if damage == "deletion_path" else ""),
                "channel_id": MAIN,
                "state": "pending",
                "created_at": value["created_at"],
                "error": None,
                "message_ids": [41],
                "pending_message_ids": [41],
            }
        ]
    raw = json_util.dumps(value).encode()
    if damage == "nonfinite_number":
        raw = raw.replace(b'"raw nonfinite number"', b"1e999")
    if reader == "bounded":
        with pytest.raises(ValueError, match="nothing changed"):
            decode_bundle(seal_raw(raw), KEY)
        return

    plaintext = tmp_path / "snapshot.json"
    plaintext.write_bytes(raw)
    index = tmp_path / "snapshot.sqlite"
    with pytest.raises(ValueError):
        staged_snapshot.stage_snapshot(plaintext, index)
    assert not index.exists()


def test_both_readers_accept_historical_null_parts_for_single_message(source, tmp_path):
    value = json_util.loads(open_raw(encode_bundle(bundle(source), KEY)))
    file = next(row for row in value["database"]["nodes"] if row["kind"] == "file")
    file["parts"] = None
    raw = json_util.dumps(value).encode()

    bounded = decode_bundle(seal_raw(raw), KEY)
    recovered = next(files_in(bounded["catalog"]))
    assert "parts" not in recovered
    assert recovered["message_id"] == 41

    plaintext = tmp_path / "snapshot.json"
    plaintext.write_bytes(raw)
    staged = staged_snapshot.stage_snapshot(plaintext, tmp_path / "snapshot.sqlite")
    recovered = next(row for row in staged.nodes() if row["kind"] == "file")
    assert recovered["parts"] is None
    assert recovered["message_id"] == 41


def test_capture_uses_one_shared_mongodb_snapshot_session(source, monkeypatch):
    _settings, backend, _store = source
    observed = []
    for name in COLLECTIONS:
        collection = backend.db[name]
        find = collection.find

        def record(*args, _find=find, **kwargs):
            observed.append(kwargs["session"])
            return _find(*args, **kwargs)

        monkeypatch.setattr(collection, "find", record)
    recovery_file.capture_database(backend)
    backend.client.start_session.assert_called_once_with(snapshot=True)
    assert (
        len(observed) == len(COLLECTIONS) - 1
    )  # Browser sessions are omitted at capture.
    assert all(session is observed[0] for session in observed)


def test_replica_journal_retains_bson_datetimes(tmp_path):
    journal = ReplicaJournal(tmp_path, FakeMongoBackend())
    value = {"finished_at": datetime(2026, 10, 28, tzinfo=UTC)}
    journal.set("database", value)
    assert journal.get("database") == value


def test_standalone_recovery_file_keeps_free_space_reserve(
    source, tmp_path, monkeypatch
):
    from types import SimpleNamespace

    from tgdrive.recovery.backup import BackupError

    configured, backend, _store = source
    path = tmp_path / "blocked-backup.tgdb"
    monkeypatch.setattr(
        "tgdrive.storage.capacity.shutil.disk_usage",
        lambda _path: SimpleNamespace(total=1024**4, used=0, free=0),
    )
    with pytest.raises(BackupError, match="temporary space"):
        recovery_file.write_recovery_snapshot(
            backend, path, bytes.fromhex(KEY), configured
        )
    assert not path.exists()
