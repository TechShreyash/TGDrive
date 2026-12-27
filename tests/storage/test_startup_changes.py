"""Opening an existing drive in this version changes no saved data.

The first start removes two unused node fields, rebuilds the search fields from the
name, adds indexes and corrects the totals. It can stop at any point and run again.
"""

from __future__ import annotations

import copy
from typing import Any, cast

import pytest
from pymongo.errors import DuplicateKeyError, OperationFailure

from tests.support.mongo_fixtures import Collection, FakeMongoBackend
from tgdrive.storage import catalog_schema
from tgdrive.storage.mongo import MongoBackend
from tgdrive.storage.mongo_store import MongoStore
from tgdrive.storage.store import ROOT_ID

TOTALS = {"files", "folders", "total_bytes", "trashed_files", "trashed_bytes"}
# Copies of the ID and name that nothing reads any more.
UNUSED = {"id", "fold", "grams"}


def saved(backend: FakeMongoBackend) -> dict[str, list[dict[str, Any]]]:
    return {
        name: copy.deepcopy(collection.rows)
        for name, collection in backend.db.collections.items()
        if collection.rows
    }


@pytest.fixture
def old_drive() -> FakeMongoBackend:
    """Every kind of saved record, with the node fields of the first 2.3 drives."""
    backend = FakeMongoBackend()
    store = MongoStore.create(cast(MongoBackend, backend), storage_channel=-1001234567)
    work = "/" + store.create_folder("/", "Work 2026")["id"]
    nested = work + "/" + store.create_folder(work, "Ünïcode Notes")["id"]
    episode = store.add_file(
        nested, "Show - 03 (1080p).mkv", 11, 5, operation_id="upload-operation"
    )
    store.add_file("/", "photo.JPG", 12, 7, sha256="a" * 64)
    old = store.add_file("/", "old draft.docx", 13, 9)
    removed = store.create_folder("/", "Removed")
    store.add_file("/" + removed["id"], "gone.zip", 14, 2)
    store.set_starred(work, True)
    store.create_share(work, label="Team")
    store.create_share("/" + episode["id"], expires_at=None)
    store.prepare_folder_tree(work, "Uploads", [["A"], ["A", "B"]], "r" * 20)
    store.set_trashed("/" + old["id"], True)
    store.set_trashed("/" + removed["id"], True)
    store.begin_deletion("/" + removed["id"])
    writer = store.begin_reader_progress(
        episode["id"],
        store.reader_progress_generation(episode["id"], "video"),
        kind="video",
    )
    assert writer
    store.close()
    db = backend.db
    db.settings.insert_many(
        [{"_id": "bootstrap", "document": {"A": 1}}, {"_id": "telegram", "revision": 3}]
    )
    db.jobs.insert_one({"_id": "job", "state": "done"})
    for row in db.nodes.rows:
        row |= {"id": row["_id"], "fold": row["name"].casefold(), "grams": ["wor"]}
        for name in ("tokens", "group", "natural_name"):
            row.pop(name)
    catalog = db.catalog.rows[0]
    for name in ("node_fields_version", "totals_version"):
        catalog.pop(name)
    catalog.update(folders=-118, files=40)
    return backend


def check_only_derived_fields_changed(before, backend) -> None:
    after = saved(backend)
    assert after.keys() == before.keys()
    for name in after.keys() - {"nodes", "catalog"}:
        assert after[name] == before[name], name
    nodes = {row["_id"]: row for row in after["nodes"]}
    assert nodes.keys() == {row["_id"] for row in before["nodes"]}
    for row in before["nodes"]:
        now = dict(nodes[row["_id"]])
        assert now.pop("group") and now.pop("natural_name")
        assert now.pop("tokens") or row["_id"] == ROOT_ID
        assert now == {key: row[key] for key in row.keys() - UNUSED}
    (old,), (new,) = before["catalog"], after["catalog"]
    assert new.keys() - old.keys() == {"node_fields_version", "totals_version"}
    assert {key: new[key] for key in old.keys() - TOTALS} == {
        key: old[key] for key in old.keys() - TOTALS
    }


def stop_after(backend: FakeMongoBackend, writes: int, *, lost_reply: bool) -> None:
    """Kill the process at a later write, before or just after MongoDB saved it."""
    write, done = backend.write, 0

    def stopping(*args, **kwargs):
        nonlocal done
        done += 1
        if done <= writes:
            return write(*args, **kwargs)
        if lost_reply:
            write(*args, **kwargs)
        raise KeyboardInterrupt("The process was killed")

    backend.write = stopping  # type: ignore[method-assign]
    try:
        MongoStore(cast(MongoBackend, backend)).close()
    finally:
        backend.write = write  # type: ignore[method-assign]


@pytest.mark.parametrize("lost_reply", [False, True])
def test_startup_changes_can_stop_at_every_step_and_run_again(
    old_drive, monkeypatch, lost_reply
):
    monkeypatch.setattr(catalog_schema, "BATCH_SIZE", 2)
    before = saved(old_drive)
    stops = 0
    finished = False
    while not finished:
        backend = FakeMongoBackend()
        for name, rows in before.items():
            backend.db[name].rows = copy.deepcopy(rows)
        try:
            stop_after(backend, stops, lost_reply=lost_reply)
            finished = True
        except KeyboardInterrupt:
            stops += 1
        store = MongoStore(cast(MongoBackend, backend))
        check_only_derived_fields_changed(before, backend)
        assert store.statistics() == {
            "files": 2,
            "folders": 5,
            "total_bytes": 12,
            "trashed_files": 2,
            "trashed_bytes": 11,
        }
        assert len(store.search_page("show 3")["items"]) == 1
        store.close()
    assert stops > 6  # Several batches of nodes, both versions and the totals.


def test_a_current_drive_is_opened_without_writing_anything(old_drive):
    MongoStore(cast(MongoBackend, old_drive)).close()
    before = saved(old_drive)

    def refuse(*_args, **_kwargs):
        raise AssertionError("Nothing is left to change")

    old_drive.write = refuse  # type: ignore[method-assign]
    MongoStore(cast(MongoBackend, old_drive)).close()
    assert saved(old_drive) == before


def test_an_index_that_old_rows_do_not_allow_is_reported_and_left_out(
    old_drive, monkeypatch, caplog
):
    before = saved(old_drive)
    for collection in (old_drive.db.nodes, old_drive.db.shares):
        collection.__dict__.pop("indexes", None)
    create = Collection.create_indexes

    def create_indexes(self, indexes, **options):
        if any(index.document["name"] == "active_sibling_names" for index in indexes):
            raise DuplicateKeyError("Two items have the same name", 11000)
        return create(self, indexes, **options)

    monkeypatch.setattr(Collection, "create_indexes", create_indexes)
    store = MongoStore(cast(MongoBackend, old_drive))
    check_only_derived_fields_changed(before, old_drive)
    assert "nodes.active_sibling_names (error 11000)" in caplog.text
    built = old_drive.db.nodes.index_information()
    assert "active_sibling_names" not in built
    assert {"tokens_1", "recent_activity"} <= built.keys()
    assert "token_hash_1" in old_drive.db.shares.index_information()
    store.close()

    monkeypatch.setattr(
        Collection, "create_indexes", lambda *_args, **_options: refuse_every_index()
    )
    MongoStore(cast(MongoBackend, old_drive)).close()


def refuse_every_index():
    raise OperationFailure("The build took too long", 50)
