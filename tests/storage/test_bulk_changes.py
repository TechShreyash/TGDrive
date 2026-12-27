"""Selections change together: same round trips for any size, same results."""

from __future__ import annotations

import threading
from types import SimpleNamespace
from typing import Any, cast

import pytest

from tests.support.mongo_fixtures import Collection, FakeMongoBackend
from tgdrive.core.errors import (
    InvalidPathError,
    NotFoundError,
    TrashedItemError,
    ValidationError,
)
from tgdrive.storage.catalog_schema import recount_totals
from tgdrive.storage.mongo import MongoBackend
from tgdrive.storage.mongo_store import MongoStore


class MergedBackend(FakeMongoBackend):
    """A server with the client bulk command, which takes any collection."""

    def __init__(self) -> None:
        super().__init__()
        self.db.name = "tgdrive"  # type: ignore[attr-defined]
        self.single_commands = True
        # Looked up late, so a test can count the calls.
        self.client.bulk_write = lambda *args, **options: self.bulk_write(
            *args, **options
        )

    def bulk_write(self, statements, *, session, ordered, verbose_results):
        assert session is not None and ordered and verbose_results
        updates = {}
        for index, statement in enumerate(statements):
            database, collection = statement._namespace.split(".", 1)
            assert database == "tgdrive"
            target = self.db[collection]
            if type(statement).__name__ == "UpdateOne":
                updates[index] = target.update_one(statement._filter, statement._doc)
            else:
                target.bulk_write([statement])
        return SimpleNamespace(update_results=updates)


@pytest.fixture(params=[FakeMongoBackend, MergedBackend], ids=["separate", "merged"])
def store(request):
    value = MongoStore.create(cast(MongoBackend, request.param()))
    yield value
    value.close()


@pytest.fixture
def commands(monkeypatch):
    """Names of the commands a server would receive, in order."""
    sent: list[str] = []
    inside = threading.local()

    def counted(name, original):
        def call(self, *args, **kwargs):
            if getattr(inside, "busy", False):
                return original(self, *args, **kwargs)
            sent.append(name)
            inside.busy = True
            try:
                return original(self, *args, **kwargs)
            finally:
                inside.busy = False

        return call

    for name in (
        "find",
        "find_one",
        "aggregate",
        "count_documents",
        "insert_many",
        "delete_many",
        "find_one_and_update",
        "bulk_write",
    ):
        original = getattr(Collection, name)
        monkeypatch.setattr(Collection, name, counted(name, original))
    # One command, although this fixture hands its statements on one by one.
    merged = counted("client.bulk_write", MergedBackend.bulk_write)
    monkeypatch.setattr(MergedBackend, "bulk_write", merged)
    return sent


def files(store, parent: str, count: int, name="file {}.txt") -> list[str]:
    start = store.db.nodes.count_documents({}) + 1000
    return [
        parent.rstrip("/")
        + "/"
        + store.add_file(parent, name.format(index), start + index, 1)["id"]
        for index in range(count)
    ]


def names(store, folder="/") -> list[str]:
    return [row["name"] for row in store.list_page(folder, limit=500)["items"]]


def counted(store) -> dict[str, int]:
    return recount_totals(store.backend)


@pytest.mark.parametrize("action", ["trash", "restore", "move", "delete"])
def test_round_trips_do_not_grow_with_the_selection(store, commands, action):
    sent = {}
    if action == "delete":  # Another unfinished deletion is always looked at.
        (other,) = files(store, "/", 1, "Other.txt")
        store.set_trashed(other, True)
        store.begin_deletion(other)
    for size in (3, 150):
        target = "/" + store.create_folder("/", f"Target {size}")["id"]
        selected = files(store, "/", size, f"{size} {{}}.txt")
        if action in {"restore", "delete"}:
            store.set_trashed_many(selected, True)
        reopened = MongoStore(store.backend)  # Remembers nothing.
        commands.clear()
        if action == "trash":
            reopened.set_trashed_many(selected, True)
        elif action == "restore":
            reopened.set_trashed_many(selected, False)
        elif action == "move":
            reopened.move_many(selected, target)
        else:
            reopened.begin_deletions(selected)
        sent[size] = commands.copy()
        assert store.db.catalog.rows[0]["revision"] == reopened.revision
    assert sent[3] == sent[150], sent
    assert len(sent[3]) <= 9, sent[3]


def test_restoring_a_selection_numbers_names_that_are_taken(store):
    old = [store.add_file("/", "report.pdf", 1, 1)]
    for message in (2, 3):
        store.set_trashed("/" + old[-1]["id"], True)
        old.append(store.add_file("/", "report.pdf", message, 1))
    store.create_folder("/", "report (1).pdf")
    selected = ["/" + row["id"] for row in old]
    results = store.set_trashed_many(selected, False)
    assert [row["name"] for row in results] == [
        "report (2).pdf",
        "report (3).pdf",
        "report.pdf",  # It was never in Trash.
    ]
    assert sorted(names(store)) == [
        "report (1).pdf",
        "report (2).pdf",
        "report (3).pdf",
        "report.pdf",
    ]
    assert store.statistics() == counted(store)


def test_moving_items_with_the_same_name_keeps_or_skips_every_one(store):
    folders = ["/" + store.create_folder("/", f"Source {n}")["id"] for n in range(3)]
    target = "/" + store.create_folder("/", "Target")["id"]
    selected = [files(store, folder, 1, "Same.txt")[0] for folder in folders]
    other = files(store, "/", 1, "same (1).txt")
    skipped = store.move_many([*selected, *other], target, conflict="skip")
    # Names compare without case; the first one keeps it.
    assert [row and row["name"] for row in skipped] == [
        "Same.txt",
        None,
        None,
        "same (1).txt",
    ]
    revision = store.revision
    kept = store.move_many(["/" + path.rsplit("/", 1)[-1] for path in selected], target)
    assert [row["name"] for row in kept if row] == [
        "Same.txt",
        "Same (2).txt",
        "Same (3).txt",
    ]
    assert all(row["path"] == target for row in kept if row)
    assert store.revision == revision + 2  # The first one was there already.
    assert len(names(store, target)) == 4


def test_a_folder_and_items_inside_it_can_be_selected_together(store):
    outer = "/" + store.create_folder("/", "Outer")["id"]
    inner = outer + "/" + store.create_folder(outer, "Inner")["id"]
    deep = files(store, inner, 2)
    store.set_trashed_many([outer, deep[0]], True)
    assert store.statistics() == counted(store)
    assert store.statistics()["trashed_files"] == 2
    # Both come back; the file alone could not, because its folder is in Trash.
    with pytest.raises(TrashedItemError):
        store.set_trashed_many([deep[0]], False)
    store.set_trashed_many([deep[0], outer], False)
    assert store.statistics() == counted(store)
    assert store.statistics()["files"] == 2


def test_one_refused_item_changes_nothing(store):
    good = files(store, "/", 2)
    target = "/" + store.create_folder("/", "Target")["id"]
    nested = target + "/" + store.create_folder(target, "Nested")["id"]
    before = store.export()
    with pytest.raises(NotFoundError):
        store.set_trashed_many([*good, "/missing"], True)
    with pytest.raises(InvalidPathError, match="its subtree"):
        store.move_many([*good, target], nested)
    with pytest.raises(TrashedItemError):
        store.begin_deletions(good)
    assert store.export() == before


def test_a_selection_around_a_pending_deletion_is_refused(store):
    outer = "/" + store.create_folder("/", "Outer")["id"]
    inner = outer + "/" + store.create_folder(outer, "Inner")["id"]
    other = files(store, "/", 1)
    store.set_trashed(inner, True)
    store.begin_deletion(inner)
    for change in (
        lambda: store.set_trashed_many([*other, outer], True),
        lambda: store.move_many([outer], "/" + store.create_folder("/", "T")["id"]),
        lambda: store.set_trashed_many([inner], False),
    ):
        with pytest.raises(ValidationError, match="pending permanent deletion"):
            change()


@pytest.mark.parametrize("many_links", [False, True])
def test_trash_and_restore_revoke_every_link_below_the_selection(store, many_links):
    outer = "/" + store.create_folder("/", "Outer")["id"]
    inner = outer + "/" + store.create_folder(outer, "Inner")["id"]
    deep = files(store, inner, 1)[0]
    single, untouched = files(store, "/", 2, "single {}.txt")
    links = [store.create_share(path) for path in (outer, inner, deep, single)]
    kept = store.create_share(untouched)
    store._graph.batch_size = 2 if many_links else 1000
    store.set_trashed_many([outer, single], True)
    for token in links:
        with pytest.raises(PermissionError):
            store.share_password_hash(token)
    assert store.share_password_hash(kept) is None
    # A link that somehow survived in Trash must not come back with the item.
    row = store.db.shares.rows[0] | {"_id": "old", "id": "old", "token_hash": "x"}
    store.db.shares.insert_one(row | {"node_id": deep.rsplit("/", 1)[-1]})
    store.set_trashed_many([outer, single], False)
    assert [row["node_id"] for row in store.db.shares.rows] == [untouched[1:]]


def test_a_deletion_batch_records_every_message_of_every_item(store):
    folder = "/" + store.create_folder("/", "Folder")["id"]
    nested = folder + "/" + store.create_folder(folder, "Nested")["id"]
    many = files(store, nested, 700)
    single = files(store, "/", 1, "single.txt")
    store.set_trashed_many([folder, *single], True)
    intents = store.begin_deletions([folder, *single], channel_id=-1001234567890)
    repeated = store.begin_deletions([folder, *single])
    assert [row | {"new": True} for row in repeated] == intents
    assert not any("new" in row for row in repeated)
    messages = store.finish_deletion(intents[0]["id"])
    assert len(messages) == len(many) == 700
    assert len(store.finish_deletion(intents[1]["id"])) == 1
    assert store.statistics() == counted(store) == dict.fromkeys(counted(store), 0)


def test_withdrawn_deletions_leave_ordinary_items_in_trash(store):
    folders = ["/" + store.create_folder("/", name)["id"] for name in ("A", "B")]
    for folder in folders:
        files(store, folder, 600)
    single = files(store, "/", 1, "single.txt")
    store.set_trashed_many([*folders, *single], True)
    before = store.statistics()
    first, failed, last = store.begin_deletions([*folders, *single])
    store.fail_deletion(failed["id"], "stopped")
    token = store.change_token
    store.withdraw_deletions([first["id"], failed["id"], last["id"]])
    assert store.change_token != token
    # A failed deletion may have been worked on, so it stays with its messages.
    assert [row["id"] for row in store.pending_deletions()] == [failed["id"]]
    assert store.statistics() == before and len(store.list_trash()) == 3
    store.set_trashed_many([folders[0], *single], False)
    assert store.list_page(folders[0])["total"] == 600
    assert len(store.finish_deletion(failed["id"])) == 600
    assert store.db.deletions.count_documents({}) == 1


def test_totals_match_a_recount_after_every_step(store):
    """Stored totals once lost items that were put in Trash one by one."""

    def folder(parent: str, name: str) -> str:
        return parent.rstrip("/") + "/" + store.create_folder(parent, name)["id"]

    def check(step: str) -> dict[str, int]:
        assert store.statistics() == counted(store), step
        return store.statistics()

    outer = folder("/", "Outer")
    middle = folder(outer, "Middle")
    inner = folder(middle, "Inner")
    elsewhere = folder("/", "Elsewhere")
    first, second = files(store, inner, 2)
    files(store, outer, 1, "top.txt")
    assert check("create")["folders"] == 4

    store.set_trashed(first, True)
    check("trash a file")
    store.set_trashed(inner, True)
    check("trash its folder")
    store.set_trashed(outer, True)
    assert check("trash the parent")["trashed_files"] == 3
    store.set_trashed(outer, False)
    assert check("restore the parent")["files"] == 1
    store.set_trashed(inner, False)
    assert check("restore the child")["files"] == 2
    store.set_trashed(first, False)
    check("restore the file")

    store.set_trashed(second, True)
    store.move(inner, elsewhere)
    check("move a folder with a trashed file in")
    inner = store.resolve_id(inner.rsplit("/", 1)[-1])
    store.move(inner, middle)
    check("move it out")

    empty = folder("/", "Empty")
    kept, separate = folder(empty, "Kept"), folder(empty, "Separate")
    folder(separate, "Below")
    store.set_trashed(separate, True)
    assert check("trash an empty subfolder")["folders"] == 6
    store.delete(empty)
    assert check("delete the empty tree")["folders"] == 4
    assert kept

    store.set_trashed(outer, True)
    intent = store.begin_deletion(outer)
    store.finish_deletion(intent["id"])
    assert check("purge") == {
        "files": 0,
        "folders": 1,
        "total_bytes": 0,
        "trashed_files": 0,
        "trashed_bytes": 0,
    }


def test_totals_of_a_current_drive_are_repaired_once_on_opening(store):
    outer = "/" + store.create_folder("/", "Outer")["id"]
    files(store, outer, 2)
    store.set_trashed(files(store, outer, 1, "third.txt")[0], True)
    correct = store.statistics()
    schema = store.db.catalog.rows[0]["schema_version"]
    wrong: dict[str, Any] = {"folders": -118, "files": 9, "trashed_files": 40}
    store.db.catalog.update_one({"_id": "catalog"}, {"$set": wrong})
    store.db.catalog.update_one({"_id": "catalog"}, {"$unset": {"totals_version": ""}})
    revision = store.revision
    reopened = MongoStore(store.backend)
    assert reopened.statistics() == correct
    saved = store.db.catalog.rows[0]
    assert saved["schema_version"] == schema and saved["totals_version"] == 1
    assert reopened.revision == revision
    # Once is enough: later starts do not read every item again.
    store.db.catalog.update_one({"_id": "catalog"}, {"$set": {"files": 7}})
    assert MongoStore(store.backend).statistics()["files"] == 7


def test_items_outside_every_folder_are_not_counted_and_do_not_stop_the_repair(store):
    kept, orphan = files(store, "/", 2)
    loop = ["/" + store.create_folder("/", name)["id"] for name in ("A", "B")]
    for path, parent in (
        (orphan, "gone"),
        (loop[0], loop[1][1:]),
        (loop[1], loop[0][1:]),
    ):
        store.db.nodes.update_one({"_id": path[1:]}, {"$set": {"parent_id": parent}})
    before = store.db.nodes.rows.copy()
    store.db.catalog.update_one({"_id": "catalog"}, {"$unset": {"totals_version": ""}})
    reopened = MongoStore(store.backend)
    assert [row["id"] for row in reopened.list_page("/")["items"]] == [kept[1:]]
    assert reopened.statistics()["files"] == 1
    assert reopened.statistics()["folders"] == 0
    assert store.db.nodes.rows == before
