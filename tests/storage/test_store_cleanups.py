"""Seam tests for MongoStore cleanups (cursors, indexes, ancestry, begin_deletion)."""

from __future__ import annotations

from typing import cast
from unittest.mock import Mock

import pytest

from tests.support.mongo_fixtures import FakeMongoBackend, new_store
from tgdrive.core.errors import RootMutationError, TrashedItemError, ValidationError
from tgdrive.storage.mongo import MongoBackend
from tgdrive.storage.mongo_store import MongoStore


def test_redundant_marked_prefix_indexes_are_not_created():
    backend = FakeMongoBackend()
    store = MongoStore.create(cast(MongoBackend, backend))
    try:
        indexes = backend.db.nodes.index_information()
        assert "trash_roots" not in indexes
        assert "starred_items" not in indexes
        for flag in ("trashed", "starred"):
            assert f"{flag}_1_name_key_1__id_1" in indexes
            for sort in ("name", "size", "date"):
                for suffix in ("asc", "desc"):
                    assert f"marked_{flag}_{sort}_{suffix}" in indexes
    finally:
        store.close()


def test_begin_deletion_avoids_duplicate_validation_and_batch_requeries(monkeypatch):
    from tgdrive.storage import deletion_batches

    store = new_store()
    try:
        monkeypatch.setattr(deletion_batches, "BUCKET_SIZE", 2)

        folder = store.create_folder("/", "Delete")
        folder_path = "/" + folder["id"]
        # Test with distinct message IDs > BUCKET_SIZE (2), including duplicates,
        # so the count must reflect distinct message IDs across batches.
        store.add_file(folder_path, "a.bin", 1, 1)
        store.add_file(folder_path, "a-dup.bin", 1, 1)
        store.add_file(folder_path, "b.bin", 2, 1)
        store.add_file(folder_path, "c.bin", 5, 1)
        store.set_trashed(folder_path, True)

        validate_spy = Mock(wraps=store.validate_deletion)
        monkeypatch.setattr(store, "validate_deletion", validate_spy)
        mutable_spy = Mock(wraps=store._graph.ensure_mutable)
        monkeypatch.setattr(store._graph, "ensure_mutable", mutable_spy)
        batch_reads = 0
        original_find = store._catalog_session.find

        def tracked_find(collection, query, projection=None, **options):
            nonlocal batch_reads
            if collection == "deletions" and "intent_id" in query:
                batch_reads += 1
            return original_find(collection, query, projection, **options)

        monkeypatch.setattr(store._catalog_session, "find", tracked_find)

        intent = store.begin_deletion(folder_path, channel_id=-100123)
        assert intent["message_count"] == 3
        assert intent["message_ids"] == []
        assert validate_spy.call_count == 0
        assert mutable_spy.call_count == 1
        assert batch_reads == 0

        # Also validate root & untrashed validation still hold inside begin_deletion.
        with pytest.raises(RootMutationError):
            store.begin_deletion("/")
        active = store.create_folder("/", "Active")
        with pytest.raises(TrashedItemError):
            store.begin_deletion("/" + active["id"])
        with pytest.raises(ValidationError, match="channel does not match"):
            store.begin_deletion(folder_path, channel_id=-100999)
    finally:
        store.close()


def test_list_recent_cursor_round_trips_and_rejects_malformed_cursors():
    store = new_store()
    try:
        ids = []
        for idx in range(30):
            ids.append(store.add_file("/", f"file-{idx:02d}.bin", idx + 1, 1)["id"])
        first = store.list_recent(limit=25)
        assert len(first["items"]) == 25
        assert first["next_cursor"]
        second = store.list_recent(limit=25, after=first["next_cursor"])
        assert len(second["items"]) == 5
        assert second["next_cursor"] is None
        assert {row["id"] for row in first["items"] + second["items"]} == set(ids)

        with pytest.raises(ValidationError, match="Invalid cursor"):
            store.list_recent(after="not-valid-base64")
    finally:
        store.close()


def test_mark_opened_routes_through_catalog_session_write():
    from tgdrive.storage.mongo import DatabaseUnavailable

    store = new_store()
    write_spy = Mock(wraps=store._catalog_session.write)
    store._catalog_session.write = write_spy
    try:
        item = store.add_file("/", "readme.txt", 7, 1)
        store.mark_opened(item["id"])
        assert write_spy.call_count == 1
        assert write_spy.call_args[0][:2] == ("nodes", "update_one")
    finally:
        store.close()
    with pytest.raises(DatabaseUnavailable, match="closed"):
        store.mark_opened(item["id"])


def test_add_file_validates_inputs_in_tree_domain():
    store = new_store()
    try:
        with pytest.raises(ValidationError, match="keep_both"):
            store.add_file("/", "bad.txt", 1, 1, keep_both="yes")  # type: ignore[arg-type]
        with pytest.raises(ValidationError, match="message_id"):
            store.add_file("/", "bad.txt", 0, 1)
    finally:
        store.close()
