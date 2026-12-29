"""Disk-backed recovery validation preserves the V2 catalog contract."""

import copy
import hashlib
import io
import json
import sqlite3
import stat
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import UTC, datetime
from itertools import chain
from types import SimpleNamespace
from typing import cast

import pytest
from bson import BSON, Binary, ObjectId, json_util

from tests.support.mongo_fixtures import FakeMongoBackend
from tests.support.recovery_fixtures import settings as recovery_settings
from tgdrive.recovery import staged_snapshot
from tgdrive.recovery.mongo_backup import COLLECTIONS
from tgdrive.recovery.recovery_file import (
    NewerRecoveryFile,
    snapshot_catalog,
)
from tgdrive.replication.replica_settings import credentials_from_snapshot
from tgdrive.storage.mongo import MongoBackend
from tgdrive.storage.mongo_store import MongoStore
from tgdrive.storage.portable_catalog import PortableCatalog

MAIN = -1001234567890
BACKUP = -1002234567890


class UnexpandedPath(str):
    def __getitem__(self, key):
        value = super().__getitem__(key)
        return type(self)(value) if isinstance(key, slice) else value

    def split(self, *args, **kwargs):
        raise AssertionError("recovery paths must not expand into component lists")

    def strip(self, *args, **kwargs):
        raise AssertionError("compare recovery path bounds without copying the path")


@pytest.fixture
def snapshot(tmp_path):
    backend = FakeMongoBackend()
    store = MongoStore.create(cast(MongoBackend, backend), storage_channel=MAIN)
    try:
        folder = store.create_folder("/", "Folder")
        store.add_file("/" + folder["id"], "Document.txt", 41, 3)
        records = {name: list(backend.db[name].find({})) for name in COLLECTIONS}
        records["jobs"] = [
            {
                "_id": ObjectId("000000000000000000000001"),
                "finished_at": datetime(2026, 10, 28, tzinfo=UTC),
                "data": Binary(b"example", 128),
            }
        ]
        yield {
            "format": "tgdrive-backup",
            "version": 2,
            "complete": True,
            "created_at": "2026-10-28T10:00:00Z",
            "database": records,
            "replica": {"channel": BACKUP, "messages": {"41": 141}},
            "credentials": credentials_from_snapshot(
                recovery_settings(tmp_path), records
            ),
        }
    finally:
        store.close()


def stage(tmp_path, snapshot):
    path = tmp_path / "snapshot.json"
    path.write_text(json_util.dumps(snapshot), encoding="utf-8")
    return staged_snapshot.stage_snapshot(path, tmp_path / "snapshot.sqlite")


def file_node(snapshot):
    return next(row for row in snapshot["database"]["nodes"] if row["kind"] == "file")


def test_round_trip_typed_rows_and_replica_messages(tmp_path, snapshot):
    result = stage(tmp_path, snapshot)
    assert stat.S_IMODE(result.path.stat().st_mode) == 0o600
    assert result.catalog == snapshot["database"]["catalog"][0]
    assert result.header["replica"] == {"channel": BACKUP}
    assert result.file_count == 1
    assert result.total_bytes == 3
    assert result.mapping("41") == 141
    assert len(result.digest) == 64
    records = {name: list(result.records(name)) for name in COLLECTIONS}
    assert records == snapshot["database"]
    # Catalog metadata is exposed separately with validated envelope integers;
    # raw BSON rows keep Int64 for insertion back into MongoDB.
    records["catalog"] = [result.catalog]
    assert snapshot_catalog(records) == snapshot_catalog(snapshot["database"])
    assert (
        next(row for row in result.nodes(BACKUP) if row["kind"] == "file")["message_id"]
        == 141
    )
    assert list(result.nodes()) == snapshot["database"]["nodes"]
    with pytest.raises(ValueError, match="mapping"):
        list(result.nodes(MAIN))
    with pytest.raises(KeyError):
        result.mapping("42")


def test_a_copied_file_moves_to_the_backup_channel_with_its_original(
    tmp_path, snapshot
):
    """A copy lists the same Telegram messages as its original."""
    original = file_node(snapshot)
    copied = PortableCatalog.node_document(
        "copied-file-id", "root", "Copy.txt", "file", message_id=41, size=3
    )
    snapshot["database"]["nodes"].append(copied)
    result = stage(tmp_path, snapshot)
    assert result.file_count == 2
    moved = {row["_id"]: row["message_id"] for row in result.nodes(BACKUP)}
    assert moved[original["_id"]] == moved["copied-file-id"] == 141


@pytest.mark.parametrize(
    "location", ["envelope", "collection", "record", "nested", "mapping"]
)
def test_duplicate_json_fields_reject_and_remove_partial_index(
    tmp_path, snapshot, location
):
    raw = json_util.dumps(snapshot)
    if location == "envelope":
        raw = raw.replace('"version": 2', '"version": 2, "version": 2', 1)
    elif location == "collection":
        raw = raw.replace('"sessions": []', '"sessions": [], "sessions": []', 1)
    elif location == "record":
        raw = raw.replace('"name": "/"', '"name": "/", "name": "/"', 1)
    elif location == "nested":
        raw = raw.replace('"data": {', '"data": {"x": 1, "x": 2,', 1)
    else:
        raw = raw.replace('"41": 141', '"41": 141, "41": 141', 1)
    source, destination = tmp_path / "bad.json", tmp_path / "bad.sqlite"
    source.write_text(raw, encoding="utf-8")
    with pytest.raises(ValueError):
        staged_snapshot.stage_snapshot(source, destination)
    assert not destination.exists()


@pytest.mark.parametrize(
    "mutation",
    [
        "missing_collection",
        "unknown_collection",
        "unknown_header",
        "duplicate_id",
        "missing_parent",
        "cycle",
        "sibling",
        "invalid_name",
        "invalid_timestamp",
        "bad_parts",
        "extra_mapping",
        "missing_mapping",
        "duplicate_destination",
        "bad_channel",
        "browser_session",
        "user_session",
        "bootstrap_session",
        "invalid_bson",
        "nonfinite",
        "nonfinite_decimal",
        "operation_folder",
        "missing_share_node",
    ],
)
def test_invalid_snapshot_is_refused_before_rows_are_exposed(
    tmp_path, snapshot, mutation
):
    database = snapshot["database"]
    node = file_node(snapshot)
    if mutation == "missing_collection":
        database.pop("receipts")
    elif mutation == "unknown_collection":
        database["surprise"] = []
    elif mutation == "unknown_header":
        snapshot["surprise"] = True
    elif mutation == "duplicate_id":
        database["jobs"].append(copy.deepcopy(database["jobs"][0]))
    elif mutation == "missing_parent":
        node["parent_id"] = "absent"
    elif mutation == "cycle":
        folder = next(row for row in database["nodes"] if row["name"] == "Folder")
        folder["parent_id"] = folder["_id"]
    elif mutation == "sibling":
        database["nodes"].append(dict(node, _id="another-file"))
    elif mutation == "invalid_name":
        node.update(name="../bad", name_key="../bad")
    elif mutation == "invalid_timestamp":
        node["upload_date"] = "yesterday"
    elif mutation == "bad_parts":
        node["parts"] = [
            {"index": 0, "offset": 1, "message_id": 41, "size": 3, "sha256": "a" * 64}
        ]
    elif mutation == "extra_mapping":
        snapshot["replica"]["messages"]["42"] = 142
    elif mutation == "missing_mapping":
        snapshot["replica"]["messages"].clear()
    elif mutation == "duplicate_destination":
        snapshot["replica"]["messages"]["42"] = 141
    elif mutation == "bad_channel":
        snapshot["replica"]["channel"] = MAIN
    elif mutation == "browser_session":
        database["sessions"] = [{"_id": "browser", "token": "secret"}]
    elif mutation == "user_session":
        database["settings"] = [
            {
                "_id": "telegram",
                "document": {"clients": [{"kind": "user", "credential": "secret"}]},
            }
        ]
    elif mutation == "bootstrap_session":
        database["settings"] = [
            {"_id": "bootstrap", "document": {"STRING_SESSIONS": "secret"}}
        ]
    elif mutation == "invalid_bson":
        database["jobs"][0]["bad"] = {"$numberInt": "broken"}
    elif mutation == "nonfinite":
        database["jobs"][0]["bad"] = {"$numberDouble": "NaN"}
    elif mutation == "nonfinite_decimal":
        database["jobs"][0]["bad"] = {"$numberDecimal": "NaN"}
    elif mutation == "operation_folder":
        database["operations"] = [
            {"_id": "op", "operation_id": "op", "node_id": "root"}
        ]
    elif mutation == "missing_share_node":
        database["shares"] = [
            {
                "_id": "share",
                "id": "share",
                "node_id": "absent",
                "token_hash": "a" * 64,
                "created_at": snapshot["created_at"],
                "expires_at": None,
            }
        ]
    with pytest.raises(ValueError):
        stage(tmp_path, snapshot)
    assert not (tmp_path / "snapshot.sqlite").exists()


@pytest.mark.parametrize("kind", [None, "share", "download", "upload", 1])
def test_a_backup_carries_known_link_kinds_only(tmp_path, snapshot, kind):
    node = file_node(snapshot)
    link = {
        "_id": "link",
        "id": "link",
        "node_id": node["_id"],
        "token_hash": "a" * 64,
        "created_at": snapshot["created_at"],
        "expires_at": None,
    }
    if kind is not None:
        link["kind"] = kind
    snapshot["database"]["shares"] = [link]
    if kind in (None, "share", "download"):
        assert list(stage(tmp_path, snapshot).records("shares")) == [link]
    else:
        with pytest.raises(ValueError):
            stage(tmp_path, snapshot)


def test_records_beyond_old_catalog_ceiling_are_accepted(tmp_path, snapshot):
    snapshot["database"]["jobs"] = [{"_id": f"job-{index}"} for index in range(10_001)]
    result = stage(tmp_path, snapshot)
    assert sum(1 for _ in result.records("jobs")) == 10_001


@pytest.mark.parametrize("change", [None, "messages", "path", "active", "completed"])
def test_deletion_receipt_matches_retained_subtree(tmp_path, snapshot, change):
    database = snapshot["database"]
    folder = next(row for row in database["nodes"] if row["name"] == "Folder")
    folder["trashed"] = True
    intent = {
        "_id": "deletion",
        "id": "deletion",
        "root_id": folder["_id"],
        "path": "/" + folder["_id"],
        "channel_id": MAIN,
        "state": "pending",
        "created_at": snapshot["created_at"],
        "error": None,
        "message_ids": [41],
        "pending_message_ids": [41],
    }
    database["deletions"] = [intent]
    if change == "messages":
        intent.update(message_ids=[42], pending_message_ids=[42])
    elif change == "path":
        intent["path"] = "/wrong"
    elif change == "active":
        folder["trashed"] = False
    elif change == "completed":
        intent.update(state="completed", pending_message_ids=[])
    if change is None:
        result = stage(tmp_path, snapshot)
        assert result.file_count == 1
        assert result.counters == {
            "files": 0,
            "folders": 0,
            "total_bytes": 0,
            "trashed_files": 1,
            "trashed_bytes": 3,
        }
    else:
        with pytest.raises(ValueError):
            stage(tmp_path, snapshot)


def test_null_replica_and_duplicate_numeric_database_ids(tmp_path, snapshot):
    snapshot["replica"] = None
    result = stage(tmp_path, snapshot)
    assert result.header["replica"] is None
    snapshot["database"]["jobs"] = [{"_id": 1}, {"_id": 1.0}]
    (tmp_path / "snapshot.sqlite").unlink()
    with pytest.raises(ValueError):
        stage(tmp_path, snapshot)


@pytest.mark.parametrize("limit", ["token", "record", "nesting"])
def test_single_value_limits_do_not_require_catalog_limits(
    tmp_path, snapshot, monkeypatch, limit
):
    if limit == "token":
        monkeypatch.setattr(staged_snapshot, "MAX_TOKEN_BYTES", 512)
        monkeypatch.setattr(staged_snapshot, "READ_BYTES", 64)
        snapshot["database"]["jobs"][0]["bad"] = "x" * 4096
    elif limit == "record":
        monkeypatch.setattr(staged_snapshot, "MAX_BSON_BYTES", 256)
        snapshot["database"]["jobs"][0]["bad"] = "x" * 4096
    else:
        monkeypatch.setattr(staged_snapshot, "MAX_NESTING", 8)
        snapshot["database"]["jobs"][0]["bad"] = [[[[[[[[[0]]]]]]]]]
    with pytest.raises(ValueError, match="limit"):
        stage(tmp_path, snapshot)


def test_validation_uses_and_removes_a_private_index(tmp_path, snapshot):
    source = tmp_path / "snapshot.json"
    source.write_text(json_util.dumps(snapshot), encoding="utf-8")
    staged_snapshot.validate_snapshot(source)
    assert list(tmp_path.iterdir()) == [source]


def test_existing_destination_is_preserved(tmp_path, snapshot):
    destination = tmp_path / "snapshot.sqlite"
    destination.write_bytes(b"preserve this index")
    with pytest.raises(FileExistsError):
        stage(tmp_path, snapshot)
    assert destination.read_bytes() == b"preserve this index"


def test_decoder_refuses_an_unterminated_token_before_accumulating_it(monkeypatch):
    monkeypatch.setattr(staged_snapshot, "MAX_TOKEN_BYTES", 4096)
    monkeypatch.setattr(staged_snapshot, "READ_BYTES", 128)
    source = io.BytesIO(b'{"large":"' + b"x" * 1024**2)
    parser = staged_snapshot._Parser(source)
    parser.expect("start_map")
    parser.expect("map_key")
    with pytest.raises(ValueError, match="token"):
        parser.value()
    assert source.tell() <= 4096 + 128


def test_document_boundary_accepts_exact_size_and_rejects_one_extra_byte(
    tmp_path, snapshot, monkeypatch
):
    limit = 4096
    row = {"_id": "boundary", "data": ""}
    row["data"] = "x" * (limit - len(BSON.encode(row)))
    snapshot["database"]["jobs"] = [row]
    monkeypatch.setattr(staged_snapshot, "MAX_BSON_BYTES", limit)
    result = stage(tmp_path, snapshot)
    assert next(result.records("jobs")) == row
    result.path.unlink()
    row["data"] += "x"
    with pytest.raises(ValueError, match="limit"):
        stage(tmp_path, snapshot)


def test_json_record_progress_is_bounded_between_small_tokens(
    tmp_path, snapshot, monkeypatch
):
    monkeypatch.setattr(staged_snapshot, "MAX_VALUE_BYTES", 1024)
    monkeypatch.setattr(staged_snapshot, "READ_BYTES", 64)
    snapshot["database"]["jobs"][0]["values"] = ["x"] * 1000
    with pytest.raises(ValueError, match="record exceeds"):
        stage(tmp_path, snapshot)


@pytest.mark.parametrize("opening,closing", [(b"[", b"]"), (b'{"a":', b"}")])
def test_json_record_progress_includes_closing_container_whitespace(
    monkeypatch, opening, closing
):
    monkeypatch.setattr(staged_snapshot, "MAX_VALUE_BYTES", 64)
    monkeypatch.setattr(staged_snapshot, "MAX_TOKEN_BYTES", 64)
    monkeypatch.setattr(staged_snapshot, "READ_BYTES", 8)
    prefix = opening * 4 + b"0"
    expected = 0
    for _ in range(4):
        expected = [expected] if opening == b"[" else {"a": expected}
    padding = (64 - len(prefix) - 4) // 4
    near_boundary = prefix + (b" " * padding + closing) * 4
    assert staged_snapshot._Parser(io.BytesIO(near_boundary)).value() == expected

    oversized = prefix + (b" " * 48 + closing) * 4
    with pytest.raises(staged_snapshot.RecoveryResourceLimit, match="record exceeds"):
        staged_snapshot._Parser(io.BytesIO(oversized)).value()


@pytest.mark.parametrize("chunk_bytes", [1, 7, 8])
def test_json_record_limit_is_checked_after_a_map_key(monkeypatch, chunk_bytes):
    monkeypatch.setattr(staged_snapshot, "MAX_VALUE_BYTES", 64)
    monkeypatch.setattr(staged_snapshot, "MAX_TOKEN_BYTES", 128)
    monkeypatch.setattr(staged_snapshot, "READ_BYTES", 8)

    class Chunks(io.BytesIO):
        def read(self, size: int | None = -1):
            return super().read(
                min(size, chunk_bytes)
                if size is not None and size >= 0
                else chunk_bytes
            )

    key = b"k" * 24
    parser = staged_snapshot._Parser(
        Chunks(b'{"a":0,' + b" " * 48 + b'"' + key + b'":0}')
    )
    events, read_event = [], parser.next

    def observe():
        event = read_event()
        events.append(event)
        return event

    monkeypatch.setattr(parser, "next", observe)
    with pytest.raises(staged_snapshot.RecoveryResourceLimit, match="record exceeds"):
        parser.value()
    assert events[-1] == ("map_key", key.decode())


@pytest.mark.parametrize("record_bytes,accepted", [(79, True), (81, False)])
def test_json_record_buffering_allowance_is_bounded(
    monkeypatch, record_bytes, accepted
):
    monkeypatch.setattr(staged_snapshot, "MAX_VALUE_BYTES", 64)
    monkeypatch.setattr(staged_snapshot, "MAX_TOKEN_BYTES", 128)
    monkeypatch.setattr(staged_snapshot, "READ_BYTES", 8)
    record = b"[0" + b" " * (record_bytes - 3) + b"]"
    parser = staged_snapshot._Parser(io.BytesIO(b"[" + record + b"]"))
    parser.expect("start_array")
    first = parser.next()
    if accepted:
        assert parser.value(first) == [0]
        parser.expect("end_array")
    else:
        with pytest.raises(
            staged_snapshot.RecoveryResourceLimit, match="record exceeds"
        ):
            parser.value(first)


def test_flat_catalog_is_streamed_without_a_total_record_ceiling(tmp_path, snapshot):
    source = tmp_path / "large.json"
    template = file_node(snapshot)
    root = next(row for row in snapshot["database"]["nodes"] if row["_id"] == "root")
    snapshot["replica"] = None
    with source.open("w", encoding="utf-8") as target:
        target.write("{")
        for name, value in snapshot.items():
            if name != "database":
                target.write(json.dumps(name) + ":" + json_util.dumps(value) + ",")
        target.write('"database":{')
        for collection_index, name in enumerate(COLLECTIONS):
            if collection_index:
                target.write(",")
            target.write(json.dumps(name) + ":[")
            rows = snapshot["database"][name]
            if name == "nodes":
                rows = chain(
                    [root],
                    (
                        dict(
                            template,
                            _id=f"file-{index}",
                            parent_id="root",
                            name=f"{index}.txt",
                            name_key=f"{index}.txt",
                        )
                        for index in range(25_000)
                    ),
                )
            for index, row in enumerate(rows):
                if index:
                    target.write(",")
                target.write(json_util.dumps(row))
            target.write("]")
        target.write("}}")
    result = staged_snapshot.stage_snapshot(source, tmp_path / "large.sqlite")
    assert result.file_count == 25_000
    assert result.total_bytes == 75_000
    assert result.counters == {
        "files": 25_000,
        "folders": 0,
        "total_bytes": 75_000,
        "trashed_files": 0,
        "trashed_bytes": 0,
    }
    assert sum(1 for _ in result.nodes()) == 25_001


@pytest.mark.parametrize("late", [False, True])
def test_disk_reserve_is_checked_before_and_during_staging(
    tmp_path, snapshot, monkeypatch, late
):
    calls = 0

    def usage(_directory):
        nonlocal calls
        calls += 1
        return SimpleNamespace(
            total=1024**4, used=0, free=1024**2 if late and calls < 4 else 128 * 1024
        )

    rows = 3 * staged_snapshot.CHECK_EVERY_RECORDS
    snapshot["database"]["jobs"] = [{"_id": f"job-{index}"} for index in range(rows)]
    source = tmp_path / "snapshot.json"
    source.write_text(json_util.dumps(snapshot), encoding="utf-8")
    monkeypatch.setattr("tgdrive.storage.capacity.shutil.disk_usage", usage)
    with pytest.raises(OSError, match="temporary space"):
        staged_snapshot.stage_snapshot(
            source, tmp_path / "index.sqlite", min_free_bytes=128 * 1024
        )
    assert not (tmp_path / "index.sqlite").exists()
    assert calls == (4 if late else 1)


def test_catalog_from_2_2_is_upgraded_while_it_is_staged(tmp_path, snapshot):
    from tgdrive.core.encryption import key_record

    database = snapshot["database"]
    current = file_node(snapshot).copy()
    database["catalog"][0]["schema_version"] = 4
    for row in database["nodes"]:
        for name in ("tokens", "group", "natural_name"):
            row.pop(name)
    database["settings"] = [
        {"_id": "bootstrap", "document": {"MONGODB_BACKUP_KEY": "a" * 64}}
    ]
    credentials = snapshot["credentials"]
    credentials["mongodb_backup_key"] = "a" * 64
    credentials["preferences"]["transfer-preferences.json"] = {"uploads_per_bot": 1}
    path = tmp_path / "snapshot.json"
    path.write_text(json_util.dumps(snapshot), encoding="utf-8")
    staged = staged_snapshot.stage_snapshot(
        path, tmp_path / "snapshot.sqlite", encryption_record=key_record("e" * 64)
    )
    assert staged.catalog["schema_version"] == 5
    [node] = [row for row in staged.records("nodes") if row["kind"] == "file"]
    assert node == current
    assert "mongodb_backup_key" not in staged.header["credentials"]
    assert set(staged.header["credentials"]["preferences"]) == {
        "performance-preferences.json",
        "bot-preferences.json",
    }
    assert {row["_id"]: row["document"] for row in staged.records("settings")} == {
        "bootstrap": {},
        "encryption": key_record("e" * 64)["document"],
    }


def test_current_backup_never_receives_this_servers_key_record(tmp_path, snapshot):
    """A missing record must still stop the restore of a newer drive."""
    from tgdrive.core.encryption import key_record

    path = tmp_path / "snapshot.json"
    path.write_text(json_util.dumps(snapshot), encoding="utf-8")
    staged = staged_snapshot.stage_snapshot(
        path, tmp_path / "snapshot.sqlite", encryption_record=key_record("e" * 64)
    )
    assert "encryption" not in {row["_id"] for row in staged.records("settings")}


def test_preparation_receipts_validate_their_own_historical_ancestry(
    tmp_path, snapshot
):
    from tgdrive.storage.store import _folder_manifest, _manifest_json

    manifest = _folder_manifest("/", "Prepared", [["Child"]])
    record = {
        "_id": "request-1234567890",
        "request_id": "request-1234567890",
        "fingerprint": hashlib.sha256(_manifest_json(manifest).encode()).hexdigest(),
        "manifest": manifest,
        "created_at": snapshot["created_at"],
        "result": {
            "root": {
                "id": "prepared",
                "name": "Prepared",
                "path": "/",
                "size": 0,
                "type": "folder",
                "upload_date": snapshot["created_at"],
            },
            "folders": {"": "/prepared", "Child": "/prepared/child"},
        },
    }
    snapshot["database"]["preparations"] = [record]
    result = stage(tmp_path, snapshot)
    assert next(result.records("preparations")) == record
    result.path.unlink()
    record["result"]["folders"]["Child"] = "/unrelated/child"
    with pytest.raises(ValueError):
        stage(tmp_path, snapshot)


@pytest.mark.parametrize("field", ["deletion", "destination", "returned_folder"])
def test_recovery_paths_validate_without_expanding_components(
    tmp_path, snapshot, field
):
    from tgdrive.storage.store import _manifest_json

    destination = "/a" * 4096
    if field == "deletion":
        record = {
            "id": "historical-deletion",
            "root_id": "gone",
            "path": UnexpandedPath(destination + "/gone"),
            "channel_id": MAIN,
            "state": "completed",
            "created_at": snapshot["created_at"],
            "error": None,
            "message_ids": [],
            "pending_message_ids": [],
        }
        PortableCatalog.validate_deletion_record(record)
        snapshot["database"]["deletions"] = [dict(record, _id=record["id"])]
        assert stage(tmp_path, snapshot).file_count == 1
        return

    if field == "destination":
        destination = UnexpandedPath(destination)
    manifest = {
        "destination": destination,
        "root_name": "Prepared",
        "folders": [["Child"]],
    }
    child_path = destination + "/prepared/child"
    record = {
        "request_id": "request-1234567890",
        "fingerprint": hashlib.sha256(_manifest_json(manifest).encode()).hexdigest(),
        "manifest": manifest,
        "created_at": snapshot["created_at"],
        "result": {
            "root": {
                "id": "prepared",
                "name": "Prepared",
                "path": destination,
                "size": 0,
                "type": "folder",
                "upload_date": snapshot["created_at"],
            },
            "folders": {
                "": destination + "/prepared",
                "Child": UnexpandedPath(child_path)
                if field == "returned_folder"
                else child_path,
            },
        },
    }
    PortableCatalog.validate_folder_preparation(record)
    snapshot["database"]["preparations"] = [dict(record, _id=record["request_id"])]
    assert stage(tmp_path, snapshot).file_count == 1


@pytest.mark.parametrize("extra_components", [False, True])
def test_deletion_ancestry_compares_path_bounds_without_a_component_list(
    tmp_path, snapshot, monkeypatch, extra_components
):
    folder = next(
        row for row in snapshot["database"]["nodes"] if row["name"] == "Folder"
    )
    folder["trashed"] = True
    path = ("/a" * 4096 if extra_components else "") + "/" + folder["_id"]
    snapshot["database"]["deletions"] = [
        {
            "_id": "deletion",
            "id": "deletion",
            "root_id": folder["_id"],
            "path": path,
            "channel_id": MAIN,
            "state": "pending",
            "created_at": snapshot["created_at"],
            "error": None,
            "message_ids": [41],
            "pending_message_ids": [41],
        }
    ]
    unpack_row = staged_snapshot._unpack

    def unpack(raw):
        row = unpack_row(raw)
        if "pending_message_ids" in row:
            row["path"] = UnexpandedPath(row["path"])
        return row

    monkeypatch.setattr(staged_snapshot, "_unpack", unpack)
    if extra_components:
        with pytest.raises(ValueError, match="path does not match ancestry"):
            stage(tmp_path, snapshot)
        assert not (tmp_path / "snapshot.sqlite").exists()
    else:
        assert stage(tmp_path, snapshot).file_count == 1


def test_stateless_node_cursor_can_advance_on_different_workers(tmp_path, snapshot):
    result = stage(tmp_path, snapshot)
    rows, sequence = [], 0
    with (
        ThreadPoolExecutor(max_workers=1) as first,
        ThreadPoolExecutor(max_workers=1) as second,
    ):
        while found := first.submit(
            result.nodes_after, sequence, BACKUP, limit=2
        ).result():
            rows.extend(row for _, row in found)
            sequence = found[-1][0]
            found = second.submit(result.nodes_after, sequence, BACKUP).result()
            rows.extend(row for _, row in found)
            sequence = found[-1][0] if found else sequence
        assert rows == list(result.nodes(BACKUP))


@pytest.mark.parametrize(
    "value",
    [
        {"$numberInt": "2147483648"},
        {"$numberLong": True},
        {"$numberLong": "9223372036854775808"},
        {"$numberLong": " 1 "},
        {"$binary": {"base64": "!!!!", "subType": "00"}},
        {"$binary": {"base64": "YQ==", "subType": "00"}, "ignored": True},
        {"$binary": "!!!!", "$type": "00"},
        {"$date": True},
        {"$date": 1.5},
        {"$timestamp": {"t": True, "i": 1}},
        {"$undefined": False},
        {"$undefined": True, "ignored": True},
        {"$regex": "x", "$options": "z"},
        {"$regularExpression": {"pattern": "x", "options": "z"}},
        {"$numberDecimal": "not-a-number"},
    ],
)
def test_malformed_extended_bson_is_not_silently_coerced(tmp_path, snapshot, value):
    snapshot["database"]["jobs"][0]["bad"] = value
    with pytest.raises(ValueError):
        stage(tmp_path, snapshot)


@pytest.mark.parametrize("failure", [False, True])
def test_node_iterator_closes_nested_records_before_returning_to_another_thread(
    tmp_path, snapshot, monkeypatch, failure
):
    result = stage(tmp_path, snapshot)
    records = []
    original = staged_snapshot.StagedSnapshot.records
    remap = staged_snapshot.StagedSnapshot._remap_node

    def tracked(snapshot, collection):
        iterator = original(snapshot, collection)
        records.append(iterator)
        return iterator

    def failed_remap(self, db, row, channel):
        if row["_id"] != "root":
            raise ValueError("Synthetic remapping failure")
        return remap(self, db, row, channel)

    monkeypatch.setattr(staged_snapshot.StagedSnapshot, "records", tracked)
    if failure:
        monkeypatch.setattr(staged_snapshot.StagedSnapshot, "_remap_node", failed_remap)

    def consume():
        iterator = result.nodes(BACKUP)
        try:
            next(iterator)
            if failure:
                with pytest.raises(ValueError, match="remapping failure"):
                    next(iterator)
            else:
                iterator.close()
            assert records and all(record.gi_frame is None for record in records)
        finally:
            iterator.close()
            for record in records:
                record.close()

    with ThreadPoolExecutor(max_workers=1) as worker:
        worker.submit(consume).result()


@pytest.mark.parametrize(
    "value,items",
    [
        ([None] * 8, 8),
        ({"a": [{}, [None, None]], "b": {"c": None}}, 7),
    ],
)
def test_record_item_budget_combines_nested_fields_and_array_items(
    monkeypatch, value, items
):
    raw = json.dumps(value).encode()
    monkeypatch.setattr(staged_snapshot, "MAX_VALUE_ITEMS", items)
    assert staged_snapshot._Parser(io.BytesIO(raw)).value() == value
    monkeypatch.setattr(staged_snapshot, "MAX_VALUE_ITEMS", items - 1)
    with pytest.raises(ValueError, match="item limit"):
        staged_snapshot._Parser(io.BytesIO(raw)).value()


def test_record_item_budget_resets_between_independent_values(monkeypatch):
    monkeypatch.setattr(staged_snapshot, "MAX_VALUE_ITEMS", 2)
    parser = staged_snapshot._Parser(io.BytesIO(b"[[null,null],[null,null]]"))
    parser.expect("start_array")
    assert parser.value() == [None, None]
    assert parser.value() == [None, None]
    parser.expect("end_array")


def test_structural_amplification_is_refused_before_bson_encoding(
    tmp_path, snapshot, monkeypatch
):
    monkeypatch.setattr(staged_snapshot, "MAX_VALUE_ITEMS", 65_536)
    snapshot["database"]["jobs"] = [
        {
            "_id": "amplified",
            "values": [None] * (staged_snapshot.MAX_VALUE_ITEMS + 1),
        }
    ]
    original = staged_snapshot._pack

    def pack(value):
        if value.get("_id") == "amplified":
            pytest.fail("An excessive record reached BSON encoding")
        return original(value)

    monkeypatch.setattr(staged_snapshot, "_pack", pack)
    with pytest.raises(ValueError, match="item limit"):
        stage(tmp_path, snapshot)
    assert not (tmp_path / "snapshot.sqlite").exists()


def test_one_record_can_have_as_many_items_as_mongodb_allows(tmp_path, snapshot):
    """The upload of a folder with 20,000 subfolders has one row for all of them."""
    values: list[None] = [None] * 1_000_000
    snapshot["database"]["jobs"] = [{"_id": "many-items", "values": values}]
    result = stage(tmp_path, snapshot)
    with closing(result.records("jobs")) as rows:
        assert next(rows)["values"] == values


def test_valid_large_binary_fits_the_json_token_budget(tmp_path, snapshot):
    payload = Binary(b"x" * (13 * 1024**2), subtype=128)
    snapshot["database"]["jobs"] = [{"_id": "large-binary", "data": payload}]
    result = stage(tmp_path, snapshot)
    with closing(result.records("jobs")) as rows:
        row = next(rows)
        assert row["_id"] == "large-binary"
        assert row["data"] == payload


def test_parser_resource_errors_are_distinct_from_duplicate_fields(monkeypatch):
    monkeypatch.setattr(staged_snapshot, "MAX_VALUE_ITEMS", 3)
    with pytest.raises(staged_snapshot.RecoveryResourceLimit):
        staged_snapshot._Parser(io.BytesIO(b'{"x":[null,null,null]}')).value()
    with pytest.raises(ValueError, match="Duplicate") as invalid:
        staged_snapshot._Parser(io.BytesIO(b'{"x":1,"x":2}')).value()
    assert not isinstance(invalid.value, staged_snapshot.RecoveryResourceLimit)


@pytest.mark.parametrize("kind", ["video", "pdf"])
def test_reading_progress_is_validated_and_kept_private_to_raw_records(
    tmp_path, snapshot, kind
):
    row = next(row for row in snapshot["database"]["nodes"] if row["kind"] == "file")
    field = kind + "_progress"
    row[field] = (
        {
            "position_seconds": 20.0,
            "duration_seconds": 200.0,
            "updated_at": 1000.0,
        }
        if kind == "video"
        else {"page_number": 2, "page_count": 3, "updated_at": 1000.0}
    )
    row[field + "_session"] = {
        "id": "a" * 32,
        "sequence": 1,
        "started_at": 999.0,
        "saved_at": 1000.0,
        "closed": False,
    }
    staged = stage(tmp_path, snapshot)
    with closing(staged.records("nodes")) as nodes:
        restored = next(node for node in nodes if node["kind"] == "file")
    assert restored[field] == row[field]
    assert restored[field + "_session"] == row[field + "_session"]
    portable = snapshot_catalog(snapshot["database"])
    assert field not in json_util.dumps(portable)


@pytest.mark.parametrize("change", ["nan", "extra", "writer", "folder"])
@pytest.mark.parametrize("kind", ["video", "pdf"])
def test_invalid_saved_reading_metadata_is_rejected_before_activation(
    tmp_path, snapshot, change, kind
):
    row = next(row for row in snapshot["database"]["nodes"] if row["kind"] == "file")
    field = kind + "_progress"
    row[field] = (
        {
            "position_seconds": 20.0,
            "duration_seconds": 200.0,
            "updated_at": 1000.0,
        }
        if kind == "video"
        else {"page_number": 2, "page_count": 3, "updated_at": 1000.0}
    )
    if change == "nan":
        row[field]["updated_at"] = float("nan")
    elif change == "extra":
        row[field]["token"] = "invalid"
    elif change == "writer":
        row[field + "_session"] = {"id": "bad"}
    else:
        folder = next(
            row for row in snapshot["database"]["nodes"] if row["kind"] == "folder"
        )
        folder[field] = row.pop(field)
    with pytest.raises(ValueError):
        stage(tmp_path, snapshot)
    assert not (tmp_path / "snapshot.sqlite").exists()


@pytest.mark.parametrize("damage", [None, "orphan", "count", "unrelated", "pending"])
def test_recovery_validates_batched_deletion_membership(tmp_path, snapshot, damage):
    records = snapshot["database"]
    folder = next(row for row in records["nodes"] if row["name"] == "Folder")
    folder["trashed"] = True
    identity = "batched-deletion"
    header = {
        "_id": identity,
        "id": identity,
        "root_id": folder["_id"],
        "path": "/" + folder["_id"],
        "channel_id": MAIN,
        "state": "pending",
        "created_at": snapshot["created_at"],
        "error": None,
        "message_ids": [],
        "pending_message_ids": [],
        "message_count": 1,
    }
    batch = {
        "_id": identity + ":0",
        "intent_id": identity,
        "bucket": 0,
        "message_ids": [41],
        "pending_message_ids": [],
    }
    records["deletions"] = [batch, header]
    if damage == "orphan":
        records["deletions"].remove(header)
    elif damage == "count":
        header["message_count"] = 2
    elif damage == "unrelated":
        batch["message_ids"] = [99]
    elif damage == "pending":
        batch["pending_message_ids"] = [99]

    if damage is not None:
        with pytest.raises(ValueError, match=r"[Dd]eletion"):
            stage(tmp_path, snapshot)
        return

    staged = stage(tmp_path, snapshot)
    assert staged.file_count == 1
    assert list(staged.records("deletions")) == [batch, header]
    portable = snapshot_catalog(records)["deletions"][0]
    assert portable["message_ids"] == [41]
    assert portable["pending_message_ids"] == []


def multipart(snapshot):
    """Give the fixture's file two parts and a preview, all copied."""
    node = file_node(snapshot)
    node.update(
        parts=[
            {"index": 0, "offset": 0, "message_id": 41, "size": 1, "sha256": "a" * 64},
            {"index": 1, "offset": 1, "message_id": 42, "size": 2, "sha256": "b" * 64},
        ],
        thumbnail={"message_id": 43, "size": 5, "sha256": "c" * 64},
    )
    snapshot["replica"]["messages"] = {"41": 141, "42": 142, "43": 143}
    return node


def test_messages_without_a_copy_are_listed_and_keep_a_unique_stand_in(
    tmp_path, snapshot
):
    multipart(snapshot)
    snapshot["replica"].update(messages={"41": 141}, missing=[42, 43])
    result = stage(tmp_path, snapshot)
    assert result.header["replica"] == {"channel": BACKUP}
    assert list(result.copied()) == [(41, 141)]
    assert list(result.missing()) == [42, 43]
    [copied] = [row for row in result.nodes(BACKUP) if row["kind"] == "file"]
    assert copied["message_id"] == copied["parts"][0]["message_id"] == 141
    stand_in = copied["parts"][1]["message_id"]
    assert staged_snapshot.is_missing_message(stand_in)
    assert "thumbnail" not in copied, "TGDrive can draw a missing preview again"
    # The original channel's branch is not changed by what its copy lacks.
    [original] = [row for row in result.nodes() if row["kind"] == "file"]
    assert original["thumbnail"]["message_id"] == 43
    with pytest.raises(KeyError):
        result.mapping(42)


@pytest.mark.parametrize(
    "missing",
    [[42], [42, 43, 41], [42, 43, 99], [42, 43, 43], [42, "43"], [42, True], {}],
    ids=["incomplete", "also-copied", "unknown", "twice", "text", "flag", "object"],
)
def test_wrong_list_of_missing_messages_is_refused(tmp_path, snapshot, missing):
    multipart(snapshot)
    snapshot["replica"].update(messages={"41": 141}, missing=missing)
    with pytest.raises((ValueError, sqlite3.Error)):
        stage(tmp_path, snapshot)
    assert not (tmp_path / "snapshot.sqlite").exists()


def test_index_staged_by_an_earlier_release_still_opens(tmp_path, snapshot):
    result = stage(tmp_path, snapshot)
    with closing(sqlite3.connect(result.path)) as db:
        db.execute("DROP TABLE missing")
        db.commit()
    reopened = staged_snapshot.StagedSnapshot(result.path)
    assert list(reopened.missing()) == []
    assert list(reopened.nodes(BACKUP)) == list(reopened.nodes(BACKUP))
    with pytest.raises(KeyError):
        reopened.mapping(99)


@pytest.mark.parametrize(
    "change", ["version", "collection", "envelope", "replica", "schema", "credentials"]
)
def test_backup_from_a_newer_release_is_named_instead_of_called_damaged(
    tmp_path, snapshot, change
):
    if change == "version":
        snapshot["version"] = 3
    elif change == "collection":
        snapshot["database"]["surprise"] = []
    elif change == "envelope":
        snapshot["surprise"] = True
    elif change == "replica":
        snapshot["replica"]["surprise"] = []
    elif change == "schema":
        snapshot["database"]["catalog"][0]["schema_version"] += 1
    else:
        snapshot["credentials"]["surprise"] = True
    with pytest.raises(NewerRecoveryFile, match="newer TGDrive"):
        stage(tmp_path, snapshot)


def test_collection_added_later_is_optional_in_older_backups(
    tmp_path, snapshot, monkeypatch
):
    monkeypatch.setattr(
        "tgdrive.recovery.mongo_backup.COLLECTIONS", (*COLLECTIONS, "added_later")
    )
    result = stage(tmp_path, snapshot)
    assert list(result.records("added_later")) == []
