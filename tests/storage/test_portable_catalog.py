"""In-process PortableCatalog validation and record conversion without MongoDB."""

from __future__ import annotations

import hashlib
import sqlite3

import pytest

from tgdrive.core.errors import (
    CorruptStoreError,
    UnsupportedSchemaError,
    ValidationError,
)
from tgdrive.storage.portable_catalog import PortableCatalog
from tgdrive.storage.store import ROOT_ID, SCHEMA_VERSION

_NOW = "2026-10-28T10:00:00Z"


def _sample_payload() -> dict:
    token_hash = hashlib.sha256(b"share-token").hexdigest()
    return {
        "schema_version": SCHEMA_VERSION,
        "drive_id": "drive-abc123",
        "revision": 3,
        "backed_up_revision": 2,
        "storage_channel_id": -1001234567890,
        "root": {
            "id": ROOT_ID,
            "name": "/",
            "type": "folder",
            "upload_date": _NOW,
            "trashed": False,
            "share_hashes": [],
            "children": {
                "folder1": {
                    "id": "folder1",
                    "name": "Photos",
                    "type": "folder",
                    "upload_date": _NOW,
                    "trashed": False,
                    "starred": True,
                    "share_hashes": [token_hash],
                    "children": {
                        "file1": {
                            "id": "file1",
                            "name": "sunset 01.jpg",
                            "type": "file",
                            "upload_date": _NOW,
                            "trashed": False,
                            "share_hashes": [],
                            "message_id": 42,
                            "size": 128,
                        }
                    },
                },
                "trashed1": {
                    "id": "trashed1",
                    "name": "old.bin",
                    "type": "file",
                    "upload_date": _NOW,
                    "trashed": True,
                    "share_hashes": [],
                    "message_id": 99,
                    "size": 64,
                },
            },
        },
        "shares": [
            {
                "id": "share1",
                "node_id": "folder1",
                "token_hash": token_hash,
                "created_at": _NOW,
                "expires_at": None,
                "label": "Album",
            }
        ],
        "operations": [{"operation_id": "op1", "node_id": "file1"}],
        "deletions": [
            {
                "id": "del1",
                "root_id": "trashed1",
                "path": "/trashed1",
                "channel_id": -1001234567890,
                "state": "pending",
                "created_at": _NOW,
                "error": None,
                "message_ids": [99],
                "pending_message_ids": [99],
            }
        ],
    }


def test_portable_catalog_validates_payload_and_counters_without_db(monkeypatch):
    monkeypatch.setattr(
        sqlite3, "connect", lambda *_a, **_k: pytest.fail("No SQLite needed")
    )
    payload = _sample_payload()
    PortableCatalog.validate_payload(payload)
    assert PortableCatalog.counters(payload) == {
        "files": 1,
        "folders": 1,
        "total_bytes": 128,
        "trashed_files": 1,
        "trashed_bytes": 64,
    }
    nodes = PortableCatalog.mongo_nodes(payload)
    assert {row["_id"] for row in nodes} == {ROOT_ID, "folder1", "file1", "trashed1"}
    file_doc = next(row for row in nodes if row["_id"] == "file1")
    assert file_doc["group"] == "media"
    assert file_doc["natural_name"] == "sunset 000011.jpg"


def test_portable_catalog_rejects_bad_schema_and_corrupt_records():
    bad_schema = _sample_payload()
    bad_schema["schema_version"] = SCHEMA_VERSION - 1
    with pytest.raises(UnsupportedSchemaError):
        PortableCatalog.validate_payload(bad_schema)

    bad_share = _sample_payload()
    bad_share["shares"][0]["token_hash"] = "not-a-hash"
    with pytest.raises(CorruptStoreError, match="metadata validation failed"):
        PortableCatalog.validate_payload(bad_share)

    bad_deletion = _sample_payload()
    bad_deletion["deletions"][0]["message_ids"] = [100]
    bad_deletion["deletions"][0]["pending_message_ids"] = [100]
    with pytest.raises(CorruptStoreError, match="retained subtree"):
        PortableCatalog.validate_payload(bad_deletion)

    with pytest.raises(ValidationError):
        PortableCatalog.validate_share_record({"id": "s1"})
    share = _sample_payload()["shares"][0]
    for kind in ("share", "download"):
        assert (
            PortableCatalog.validate_share_record({**share, "kind": kind})["kind"]
            == kind
        )
    assert "kind" not in PortableCatalog.validate_share_record(share)
    for kind in ("upload", None, 1):
        with pytest.raises(ValidationError):
            PortableCatalog.validate_share_record({**share, "kind": kind})
    with pytest.raises(ValidationError):
        PortableCatalog.validate_deletion_record({"id": "d1"})
    with pytest.raises(ValidationError):
        PortableCatalog.validate_node({"type": "file", "id": "x"})


def test_portable_catalog_validates_snapshot_records_and_portable_node():
    payload = _sample_payload()
    nodes = PortableCatalog.mongo_nodes(payload)
    for row in nodes:
        portable = PortableCatalog.portable_node(row)
        PortableCatalog.validate_node(portable)

    records = {
        "catalog": [
            {
                "_id": "catalog",
                "schema_version": SCHEMA_VERSION,
                "generation": 2,
                "drive_id": payload["drive_id"],
                "revision": payload["revision"],
                "backed_up_revision": payload["backed_up_revision"],
                "storage_channel_id": payload["storage_channel_id"],
            }
        ],
        "nodes": nodes,
        "shares": [dict(row, _id=row["id"]) for row in payload["shares"]],
        "operations": [
            dict(row, _id=row["operation_id"]) for row in payload["operations"]
        ],
        "deletions": [dict(row, _id=row["id"]) for row in payload["deletions"]],
        "preparations": [],
    }
    exported = PortableCatalog.validate_snapshot_records(records)
    assert exported["drive_id"] == payload["drive_id"]
    assert exported["shares"][0]["label"] == "Album"

    records["catalog"][0]["generation"] = -1
    with pytest.raises(CorruptStoreError, match="Archive catalog metadata is invalid"):
        PortableCatalog.validate_snapshot_records(records)

    with pytest.raises(CorruptStoreError, match="metadata is missing"):
        PortableCatalog.from_records(None, [], [], [], [], [])
