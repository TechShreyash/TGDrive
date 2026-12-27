"""Folders of any size change at once; the slow part follows in small steps."""

from __future__ import annotations

import copy
import time
from typing import Any, cast

import pytest

from tests.storage.test_catalog_session import UnreliableBackend
from tests.support.mongo_fixtures import FakeMongoBackend
from tgdrive.storage import catalog_session, catalog_totals, catalog_tree
from tgdrive.storage.catalog_schema import recount_totals
from tgdrive.storage.mongo import MongoBackend
from tgdrive.storage.mongo_store import MongoStore


def opened(backend: Any, *, background: bool = False) -> MongoStore:
    """A store whose background count runs only when a test asks for it."""
    store = MongoStore(cast(MongoBackend, backend))
    if not background:
        store._catalog_session.totals_incomplete = lambda: None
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
    assert "totals_pending" not in store.db.catalog.rows[0]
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
