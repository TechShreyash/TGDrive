"""Folders of any size change at once; the slow part follows in small steps."""

from __future__ import annotations

import copy
import time
from contextlib import contextmanager
from typing import Any, cast

import pytest

from tests.storage.test_catalog_session import UnreliableBackend
from tests.support.mongo_fixtures import FakeMongoBackend
from tgdrive.core.errors import TrashedItemError, ValidationError
from tgdrive.storage import (
    catalog_common,
    catalog_deletions,
    catalog_session,
    catalog_totals,
    catalog_tree,
    deletion_batches,
)
from tgdrive.storage.catalog_schema import recount_totals
from tgdrive.storage.mongo import MongoBackend
from tgdrive.storage.mongo_store import MongoStore
from tgdrive.storage.store import ROOT_ID


def opened(backend: Any, *, background: bool = False) -> Any:
    """A store whose background count runs only when a test asks for it."""
    store = MongoStore(cast(MongoBackend, backend))
    if not background:
        store._totals.close()
    return store


@pytest.fixture
def store(monkeypatch):
    monkeypatch.setattr(catalog_tree, "COUNTED_AT_ONCE", 3)
    backend = FakeMongoBackend()
    MongoStore.create(cast(MongoBackend, backend)).close()
    value = opened(backend)
    yield value
    value.close()


def folder(store, parent: str, name: str) -> str:
    return parent.rstrip("/") + "/" + store.create_folder(parent, name)["id"]


def files(store, parent: str, count: int, size: int = 5) -> list[str]:
    first = store.db.nodes.count_documents({}) + 100
    return [
        parent.rstrip("/")
        + "/"
        + store.add_file(parent, f"{number}.txt", number, size)["id"]
        for number in range(first, first + count)
    ]


def tree(store, name: str = "Large") -> tuple[str, str]:
    """A folder with eight items below it, one of them trashed on its own."""
    outer = folder(store, "/", name)
    inner = folder(store, outer, "Inner")
    files(store, outer, 3)
    store.set_trashed(files(store, inner, 4)[0], True)
    return outer, inner


def pending(store) -> int:
    return store.db.catalog.rows[0].get("totals_pending", 0)


def settled(store) -> None:
    """Wait for the background count."""
    deadline = time.monotonic() + 5
    while pending(store) and time.monotonic() < deadline:
        time.sleep(0.01)


def test_a_large_folder_changes_at_once_and_the_totals_follow(store, monkeypatch):
    outer, inner = tree(store)
    link = store.create_share(inner)
    before, revision = store.statistics(), store.revision
    walked = []
    walk = store._graph.walk

    def counted(*args, **kwargs):
        for row in walk(*args, **kwargs):
            walked.append(row["_id"])
            yield row

    monkeypatch.setattr(store._graph, "walk", counted)
    store.set_trashed(outer, True)
    assert len(walked) <= 4  # Stops as soon as the folder proves to be large.
    assert store.list_page("/")["items"] == []
    with pytest.raises(PermissionError):
        store.share_password_hash(link)
    assert store.revision == revision + 1 and pending(store) == 1
    assert store.statistics() == before

    store._totals.recount()
    assert store.statistics() == recount_totals(store.backend)
    assert store.statistics()["trashed_files"] == 7
    assert not pending(store)
    assert store.revision == revision + 1  # The items are the same as before.

    store.set_trashed(outer, False)
    store.set_trashed(outer, True)
    store.set_trashed(outer, False)  # Undo while nothing was counted yet.
    assert pending(store) == 3
    store._totals.recount()
    assert store.statistics() == recount_totals(store.backend) == before


def test_a_small_folder_still_changes_together_with_its_totals(store):
    small = folder(store, "/", "Small")
    files(store, small, 2)
    store.set_trashed(small, True)
    assert not pending(store)
    assert store.statistics() == recount_totals(store.backend)


def test_changes_during_the_count_are_neither_lost_nor_counted_twice(
    store, monkeypatch
):
    outer, inner = tree(store)
    other, _ = tree(store, "Other")
    store.set_trashed(outer, True)
    count = store._totals._count
    steps = [
        # Other large changes, which this count does not know about.
        lambda: store.set_trashed(other, True),
        lambda: (store.set_trashed(outer, False), files(store, inner, 1)),
        # Counted changes inside and outside the folder.
        lambda: (
            files(store, inner, 2),
            store.set_trashed(files(store, "/", 1)[0], True),
        ),
    ]

    def interrupted():
        found = count()
        if steps:
            steps.pop(0)()
        return found

    monkeypatch.setattr(store._totals, "_count", interrupted)
    store._totals.recount()
    assert not steps and not pending(store)
    assert store.statistics() == recount_totals(store.backend)


def test_a_count_that_was_killed_is_repeated_after_the_restart(store, monkeypatch):
    monkeypatch.setattr(catalog_totals, "_DELAY_SECONDS", 0)
    outer, _ = tree(store)
    store.set_trashed(outer, True)
    saved = copy.deepcopy(store.db.catalog.rows[0])

    def killed(*_args, **_kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(store._catalog_session, "bump", killed)
    with pytest.raises(KeyboardInterrupt):
        store._totals.recount()
    # The mark and the totals change together or not at all.
    assert store.db.catalog.rows[0] == saved
    store.close()

    reopened = opened(store.backend, background=True)
    settled(reopened)
    assert reopened.statistics() == recount_totals(store.backend)
    reopened.close()


@pytest.mark.parametrize("outcome", ["conflict", "lost", "lost-unsaved"])
def test_a_count_is_added_once_despite_database_trouble(monkeypatch, outcome):
    monkeypatch.setattr(catalog_tree, "COUNTED_AT_ONCE", 3)
    monkeypatch.setattr(catalog_session.time, "sleep", lambda _seconds: None)
    backend = UnreliableBackend()
    MongoStore.create(cast(MongoBackend, backend)).close()
    store = opened(backend)
    monkeypatch.setattr(store._catalog_session, "_settle_soon", lambda: None)
    outer, _ = tree(store)
    store.set_trashed(outer, True)
    backend.outcomes = [outcome]
    store._totals.recount()
    assert not backend.outcomes and not pending(store)
    assert store.statistics() == recount_totals(cast(MongoBackend, backend))
    store.close()


def test_the_background_count_starts_by_itself(store, monkeypatch):
    monkeypatch.setattr(catalog_totals, "_DELAY_SECONDS", 0)
    running = opened(store.backend, background=True)
    outer, _ = tree(running)
    for trashed in (True, False, True):
        running.set_trashed(outer, trashed)
    settled(running)
    assert running.statistics() == recount_totals(store.backend)
    running.close()


def test_many_links_are_checked_from_their_own_list(store, monkeypatch):
    """The cost follows the number of links, not what the folder holds."""
    outer, inner = tree(store)
    inside = [
        store.create_share(path) for path in (outer, inner, *files(store, inner, 3))
    ]
    outside = [store.create_share(path) for path in files(store, "/", 4)]
    monkeypatch.setattr(store._graph, "_batch_size", 2)
    walked = []
    walk = store._graph.walk
    monkeypatch.setattr(
        store._graph,
        "walk",
        lambda *args, **kwargs: (
            walked.append(1) or row for row in walk(*args, **kwargs)
        ),
    )
    store.set_trashed(outer, True)
    assert len(walked) <= 8
    for token in inside:
        with pytest.raises(PermissionError):
            store.share_password_hash(token)
    assert all(store.share_password_hash(token) is None for token in outside)
    assert store.db.shares.count_documents({}) == 4


class Killed(BaseException):
    """The process ended here."""


class MortalBackend(FakeMongoBackend):
    """Ends the process at a chosen transaction, before or after its commit."""

    def __init__(self, rows: dict[str, list[dict[str, Any]]]) -> None:
        super().__init__()
        for name, values in rows.items():
            self.db[name].rows = copy.deepcopy(values)
        self.left: int | None = None
        self.saved = False

    @contextmanager
    def session_transaction(self):
        last = self.left == 0
        if self.left is not None:
            self.left -= 1
        with super().session_transaction() as session:
            yield session
            if last and not self.saved:
                raise Killed
        if last:
            raise Killed

    def rows(self) -> dict[str, list[dict[str, Any]]]:
        return {
            name: copy.deepcopy(collection.rows)
            for name, collection in self.db.collections.items()
        }


@pytest.fixture
def small_steps(monkeypatch):
    monkeypatch.setattr(catalog_common, "BATCH_SIZE", 3)
    monkeypatch.setattr(catalog_deletions, "LISTED_AT_ONCE", 3)
    monkeypatch.setattr(catalog_deletions, "_MANIFEST_ROWS", 1)
    monkeypatch.setattr(deletion_batches, "BUCKET_SIZE", 2)


def shown(store) -> set[str]:
    return {row["id"] for row in store.list_page("/")["items"]}


@pytest.mark.usefixtures("small_steps")
def test_deleting_a_large_folder_is_accepted_before_its_contents_are_read(
    store, monkeypatch
):
    outer, inner = tree(store)
    [moved] = files(store, inner, 1)
    store.move(moved, "/")
    other, _ = tree(store, "Other")
    [single] = files(store, "/", 1)
    store.set_trashed_many([outer, single], True)
    read = []
    walk = store._graph.walk
    monkeypatch.setattr(
        store._graph,
        "walk",
        lambda *args, **kwargs: (
            read.append(1) or row for row in walk(*args, **kwargs)
        ),
    )
    large, listed = store.begin_deletions([outer, single])
    assert len(read) == 4
    assert large["message_count"] == 0 and large["message_ids"] == []
    assert listed["message_ids"] == [
        store.db.nodes.find_one({"_id": single[1:]})["message_id"]
    ]
    # From now on nobody can see it or bring it back.
    assert not {outer[1:], single[1:]} & (store.list_trash().keys() | shown(store))
    for change in (
        lambda: store.set_trashed(outer, False),
        lambda: store.move(inner, "/"),
        lambda: store.add_file(inner, "late.txt", 9_999, 1),
    ):
        with pytest.raises((ValidationError, TrashedItemError)):
            change()
    assert store.begin_deletion(outer)["id"] == large["id"]
    # A backup made now holds the whole item, still in Trash.
    copied = store.export()
    assert [row["id"] for row in copied["deletions"]] == [listed["id"]]
    assert store.db.shares.count_documents({}) == 0

    steps = []
    store.finish_deletion(
        large["id"], report=lambda removed, items: steps.append((removed, items))
    )
    assert (0, 8) in steps and steps[-1] == (8, 8)
    assert steps == sorted(steps)
    store._totals.recount()
    assert shown(store) == {moved.rsplit("/", 1)[-1], other[1:]}
    assert store.statistics() == recount_totals(store.backend)
    assert store.statistics()["trashed_files"] == 2  # ``single``, and one in Other.
    assert store.db.deletions.count_documents({"intent_id": large["id"]}) == 0


@pytest.mark.usefixtures("small_steps")
@pytest.mark.parametrize("saved", [False, True])
def test_a_deletion_killed_at_any_step_stays_hidden_and_goes_on(store, saved):
    """Nothing comes back half-deleted, and nothing outside the folder is lost."""
    outer, inner = tree(store)
    empty = folder(store, outer, "Empty")
    shared = store.db.nodes.find_one({"kind": "file"})["message_id"]
    # Two files can use the same Telegram message.
    store.add_file(empty, "copy.txt", shared, 5)
    [moved] = files(store, inner, 1)
    store.move(moved, "/")
    tree(store, "Other")
    store._totals.recount()
    kept = {row["_id"] for row in store.db.nodes.rows}
    store.set_trashed(outer, True)
    removed = {outer[1:], *(row["_id"] for row in store._graph.walk(outer[1:]))}
    kept -= removed
    intent = store.begin_deletion(outer)["id"]
    start = {
        name: copy.deepcopy(collection.rows)
        for name, collection in store.db.collections.items()
    }

    stops = 0
    seen = set()
    while True:
        backend = MortalBackend(start)
        first = opened(backend)
        backend.left, backend.saved = stops, saved
        try:
            first.finish_deletion(intent, return_messages=False)
        except Killed:
            pass
        else:
            break
        stops += 1
        backend = MortalBackend(backend.rows())
        after = opened(backend)
        present = {row["_id"] for row in backend.db.nodes.rows}
        assert kept <= present
        copied = after.export()  # Checks that the listed messages match the items.
        if after.pending_deletions():
            assert outer[1:] in present
            assert not removed & (after.list_trash().keys() | shown(after))
            with pytest.raises(ValidationError, match="pending permanent deletion"):
                after.set_trashed(outer, False)
            with pytest.raises(ValidationError, match="pending permanent deletion"):
                after.delete(outer)
            whole = removed <= present
            seen.add((whole, bool(copied["deletions"])))
            assert whole or copied["deletions"]
            after.finish_deletion(intent, return_messages=False)
        assert {row["_id"] for row in backend.db.nodes.rows} == kept
        after._totals.recount()
        assert after.statistics() == recount_totals(cast(MongoBackend, backend))
        assert after.export()["deletions"][0]["state"] == "completed"
        after.close()
    assert stops >= 5
    # Listed and whole, and partly removed were both tried. The first change saves
    # the whole list, so only a kill before its commit finds nothing listed.
    assert seen == {(True, True), (False, True)} | (set() if saved else {(True, False)})


@pytest.mark.usefixtures("small_steps")
def test_a_deletion_stops_between_two_batches_and_is_never_taken_back(store):
    outer, _ = tree(store)
    store.set_trashed(outer, True)
    [intent] = store.begin_deletions([outer])

    class Stopped(Exception):
        pass

    def stop(removed: int, _items: int) -> None:
        if removed:
            raise Stopped

    with pytest.raises(Stopped):
        store.finish_deletion(intent["id"], report=stop)
    left = store.db.nodes.count_documents({})
    assert left == 1 + 9 - 3
    store.close()

    # After a restart, whatever happened to its job, only the removal can go on.
    store = opened(store.backend)
    store.withdraw_deletions([intent["id"]])
    store.fail_deletion(intent["id"], "An upload could not be stopped")
    store.confirm_deletion_messages(intent["id"], [])
    store.withdraw_deletions([intent["id"]])
    [pending_intent] = store.pending_deletions()
    assert pending_intent["state"] == "pending"
    assert not store.list_trash()
    with pytest.raises(ValidationError, match="pending permanent deletion"):
        store.set_trashed(outer, False)
    store.finish_deletion(intent["id"])
    assert [row["_id"] for row in store.db.nodes.rows] == [ROOT_ID]
    assert store.export()["deletions"][0]["error"] is None
    store.close()
