"""CatalogSession write fencing and schema-migration fencing tests."""

from __future__ import annotations

import copy
from contextlib import contextmanager
from typing import cast
from unittest.mock import Mock

import pytest

from tests.support.mongo_fixtures import FakeMongoBackend, new_store
from tgdrive.core.errors import DuplicateNameError
from tgdrive.storage import catalog_session
from tgdrive.storage.mongo import (
    CommitUnknown,
    DatabaseUnavailable,
    MongoBackend,
    TransactionConflict,
)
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

        # Saving link visits does not raise the catalog revision and generation,
        # and still commits under unconditional write fencing.
        token = store.create_share("/" + folder["id"])
        assert fences == before_fences + 3
        before_rev = store.revision
        store.record_share_open("/" + folder["id"], token, "evt-1")
        assert fences == before_fences + 3  # Collected in memory first.
        store.save_share_opens()
        assert fences == before_fences + 4
        assert store.revision == before_rev
    finally:
        store.close()


def test_an_aborted_write_transaction_proves_ownership_once_before_its_work(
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
        with pytest.raises(RuntimeError, match="abort"), store.metadata_batch():
            store.create_folder("/", "Rolled Back")
            raise RuntimeError("abort")
        assert fences == before_fences + 1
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


class UnreliableBackend(FakeMongoBackend):
    """Plays one outcome for each commit: saved, conflict, lost, or lost-unsaved."""

    def __init__(self) -> None:
        super().__init__()
        self.outcomes: list[str] = []
        self.reachable = True
        self.catalog_unsettled = None

    def check_owner(self) -> None:
        if self.catalog_unsettled is not None:
            raise DatabaseUnavailable("MongoDB has not confirmed the last change yet")

    @contextmanager
    def session_transaction(self):
        if not self.reachable:
            raise DatabaseUnavailable("MongoDB is unreachable")
        outcome = self.outcomes.pop(0) if self.outcomes else "saved"
        before = {
            name: copy.deepcopy(collection.rows)
            for name, collection in self.db.collections.items()
        }
        with super().session_transaction() as session:
            yield session
        if outcome in {"conflict", "lost-unsaved"}:
            for name, collection in self.db.collections.items():
                collection.rows = before.get(name, [])
        if outcome == "conflict":
            raise TransactionConflict("Another transaction was first")
        if outcome.startswith("lost"):
            raise CommitUnknown("The commit was never answered")


@pytest.fixture
def unreliable(monkeypatch):
    backend = UnreliableBackend()
    store = MongoStore.create(cast(MongoBackend, backend))
    # Only the request itself settles its outcome in these tests.
    monkeypatch.setattr(store._catalog_session, "_settle_soon", lambda: None)
    monkeypatch.setattr(catalog_session.time, "sleep", lambda _seconds: None)
    yield backend, store
    store.close()


@pytest.mark.parametrize(
    "outcomes",
    [["conflict", "conflict"], ["lost"], ["lost-unsaved"], ["conflict", "lost"]],
    ids="-".join,
)
def test_a_change_is_saved_exactly_once_despite_database_trouble(unreliable, outcomes):
    backend, store = unreliable
    revision = store.revision
    backend.outcomes = outcomes.copy()
    # Repeating a saved change would report that the name already exists.
    folder = store.create_folder("/", "Work")
    assert backend.outcomes == []
    assert [row["name"] for row in backend.db.nodes.find({"kind": "folder"})] == [
        "/",
        "Work",
    ]
    assert store.revision == revision + 1
    assert store.statistics()["folders"] == 1
    assert store.list_page("/" + folder["id"])["folder"]["name"] == "Work"


def test_a_database_that_stays_in_conflict_fails_after_a_bounded_time(
    unreliable, monkeypatch
):
    backend, store = unreliable
    clock = iter(range(0, 1000, 5))
    monkeypatch.setattr(catalog_session.time, "monotonic", lambda: next(clock))
    backend.outcomes = ["conflict"] * 50
    with pytest.raises(TransactionConflict):
        store.create_folder("/", "Work")
    assert 2 <= 50 - len(backend.outcomes) <= 5
    assert store.revision == 1


def test_nothing_is_trusted_until_an_unanswered_commit_is_settled(unreliable):
    backend, store = unreliable
    folder = "/" + store.create_folder("/", "Work")["id"]
    token = store.create_share(folder)
    assert store.authorize_directory(folder, token) == folder
    before = store.change_token
    backend.outcomes = ["lost"]
    settle = store._catalog_session.settle

    def unreachable():
        if backend.catalog_unsettled is not None:
            backend.reachable = False
        settle()

    store._catalog_session.settle = unreachable
    with pytest.raises(DatabaseUnavailable):
        store.set_trashed(folder, True)
    # The trashing may have worked, so a kept decision must not be reused.
    assert store.change_token != before
    with pytest.raises(DatabaseUnavailable, match="not confirmed"):
        backend.check_owner()
    assert store.authorize_directory(folder, token) is None
    with pytest.raises(DatabaseUnavailable):
        store.create_folder("/", "Later")

    store._catalog_session.settle = settle
    backend.reachable = True
    later = store.create_folder("/", "Later")
    backend.check_owner()
    assert store.list_trash().keys() == {folder[1:]}
    assert [row["id"] for row in store.list_page("/")["items"]] == [later["id"]]


def test_a_failed_statement_does_not_count_as_an_unknown_commit(unreliable):
    backend, store = unreliable
    before = store.change_token
    with pytest.raises(DuplicateNameError):
        store.create_folder("/", "Work")
        store.create_folder("/", "work")
    assert backend.catalog_unsettled is None
    assert store.change_token == (before[0] + 1, before[1])
