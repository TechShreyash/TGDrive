"""CatalogSession write fencing and schema-migration fencing tests."""

from __future__ import annotations

from typing import cast
from unittest.mock import Mock

import pytest

from tests.support.mongo_fixtures import FakeMongoBackend, new_store
from tgdrive.storage.mongo import DatabaseUnavailable, MongoBackend
from tgdrive.storage.mongo_store import MongoStore


def test_every_write_transaction_fences_unconditionally_and_bumps_generation_once(
    monkeypatch,
):
    backend = FakeMongoBackend()
    fences = 0

    def counting_fence(_session):
        nonlocal fences
        fences += 1

    monkeypatch.setattr(backend, "fence", counting_fence)
    store = MongoStore.create(cast(MongoBackend, backend))
    try:
        before_fences = fences
        folder = store.create_folder("/", "Work")
        assert fences == before_fences + 1

        # A write transaction that exits without calling bump() (e.g., an
        # idempotent/no-op write or progress write) still fences once on commit.
        with store.metadata_batch():
            pass
        assert fences == before_fences + 2

        # record_share_open writes without bumping catalog revision/generation,
        # and still commits under unconditional write fencing.
        token = store.create_share("/" + folder["id"])
        assert fences == before_fences + 3
        before_rev = store.revision
        store.record_share_open("/" + folder["id"], token, "evt-1")
        assert fences == before_fences + 4
        assert store.revision == before_rev
    finally:
        store.close()


def test_write_transaction_does_not_fence_when_aborted(monkeypatch):
    backend = FakeMongoBackend()
    fences = 0

    def counting_fence(_session):
        nonlocal fences
        fences += 1

    monkeypatch.setattr(backend, "fence", counting_fence)
    store = MongoStore.create(cast(MongoBackend, backend))
    try:
        before_fences = fences
        with pytest.raises(RuntimeError, match="abort"), store.metadata_batch():
            store.create_folder("/", "Rolled Back")
            raise RuntimeError("abort")
        assert fences == before_fences
        assert store.list_directory("/") == {}
    finally:
        store.close()


def test_node_fields_migration_writes_run_through_owned_write_wrapper(monkeypatch):
    store = new_store()
    backend = cast(FakeMongoBackend, store.backend)
    item = store.add_file("/", "legacy.txt", 77, 3)
    store.close()

    backend.db.catalog.update_one(
        {"_id": "catalog"}, {"$unset": {"node_fields_version": ""}}
    )
    backend.db.nodes.update_one(
        {"_id": item["id"]},
        {
            "$set": {"id": item["id"], "fold": "legacy.txt", "grams": ["leg"]},
            "$unset": {"group": "", "tokens": "", "natural_name": ""},
        },
    )

    write_calls: list[tuple[object, str]] = []
    original_write = backend.write

    def tracked_write(collection, method, *args, **kwargs):
        write_calls.append((collection, method))
        return original_write(collection, method, *args, **kwargs)

    monkeypatch.setattr(backend, "write", tracked_write)

    def fail_fence(_session):
        raise DatabaseUnavailable("Ownership lost during migration")

    monkeypatch.setattr(backend, "fence", fail_fence)

    # Use a write wrapper that invokes fence() like real MongoBackend.write.
    def fenced_write(collection, method, *args, **kwargs):
        write_calls.append((collection, method))
        backend.fence(None)
        return original_write(collection, method, *args, **kwargs)

    monkeypatch.setattr(backend, "write", fenced_write)
    with pytest.raises(DatabaseUnavailable, match="Ownership lost during migration"):
        MongoStore(cast(MongoBackend, backend))
    assert write_calls, "Migration must route writes through backend.write"
    catalog_doc = backend.db.catalog.find_one({"_id": "catalog"})
    assert catalog_doc is not None
    assert catalog_doc.get("node_fields_version") is None

    # Restore healthy fence and confirm migration completes through backend.write.
    monkeypatch.setattr(backend, "fence", Mock())
    write_calls.clear()
    reopened = MongoStore(cast(MongoBackend, backend))
    try:
        assert any(col is backend.db.nodes for col, _ in write_calls)
        assert any(col is backend.db.catalog for col, _ in write_calls)
        migrated = backend.db.nodes.find_one({"_id": item["id"]})
        assert migrated is not None
        assert migrated["group"] == "docs"
        assert "legacy" in migrated["tokens"]
        assert migrated["natural_name"] == "legacy.txt"
        assert not {"id", "fold", "grams"} & migrated.keys()
        assert (
            backend.db.catalog.find_one({"_id": "catalog"})["node_fields_version"] == 2
        )
    finally:
        reopened.close()
