"""Remembered folders and files must never weaken an access decision."""

from __future__ import annotations

from typing import cast

import pytest

from tests.support.mongo_fixtures import FakeMongoBackend
from tgdrive.core.errors import NotFoundError, TrashedItemError
from tgdrive.storage import catalog_cache
from tgdrive.storage.catalog_cache import CatalogCache
from tgdrive.storage.catalog_shares import ShareDenied
from tgdrive.storage.mongo import DatabaseUnavailable, MongoBackend
from tgdrive.storage.mongo_store import MongoStore


@pytest.fixture
def store():
    value = MongoStore.create(cast(MongoBackend, FakeMongoBackend()))
    yield value
    value.close()


@pytest.fixture
def lookups(store, monkeypatch):
    """Every ancestry question MongoDB is asked."""
    asked = []
    aggregate = store.db.nodes.aggregate

    def counted(stages, **options):
        if any("$graphLookup" in stage for stage in stages):
            asked.append(stages[0]["$match"])
        return aggregate(stages, **options)

    monkeypatch.setattr(store.db.nodes, "aggregate", counted)
    return asked


@pytest.fixture
def shared(store):
    """A link to a folder, and a file two folders below it."""
    home = "/" + store.create_folder("/", "Shared")["id"]
    inner = home + "/" + store.create_folder(home, "Inner")["id"]
    file = inner + "/" + store.add_file(inner, "file.txt", 5, 3)["id"]
    return home, inner, file, store.create_share(home)


def test_repeated_access_checks_ask_for_the_folders_once(store, shared, lookups):
    _, inner, file, token = shared
    for _ in range(5):
        assert store.get_file(file, share_token=token)["name"] == "file.txt"
        assert store.authorize_file(file, token)
        assert store.authorize_directory(inner, token)
        store.list_page(inner, share_token=token)
        store.upload_destination(inner)
    assert len(lookups) == 1  # The file itself; its folders were known already.


def test_a_search_reads_the_folders_above_its_matches_once(store, monkeypatch):
    path = ""
    for level in range(5):
        path += "/" + store.create_folder(path or "/", f"level {level}")["id"]
    inner = ""
    for number in range(8):
        inner = f"{path}/{store.create_folder(path, f'folder {number}')['id']}"
        store.add_file(inner, f"apple {number}.txt", 5, number + 1)
    store.set_trashed(inner, True)
    before = store.search_page("apple")
    store.backend.catalog_cache.reset(store.revision)  # As after a start.
    read = []
    aggregate = store.db.nodes.aggregate

    def counted(stages, **options):
        rows = list(aggregate(stages, **options))
        read.append(len(rows))
        return iter(rows)

    monkeypatch.setattr(store.db.nodes, "aggregate", counted)
    found = store.search_page("apple")
    assert found == before
    assert found["total"] == 7  # Not the one in a trashed folder.
    assert found["items"][0]["parent_names"][:5] == [f"level {n}" for n in range(5)]
    assert read == [1 + 5 + 8]  # The drive, the levels and the folders.


@pytest.mark.parametrize("change", ["revoke", "trash", "trash above", "move", "delete"])
def test_a_change_applies_to_the_very_next_check(store, shared, change):
    home, inner, file, token = shared
    assert store.get_file(file, share_token=token)
    assert store.list_page(inner, share_token=token)["items"]
    item = "/" + file.rsplit("/", 1)[-1]
    before = store.change_token
    if change == "revoke":
        store.revoke_share(home)
    elif change == "trash":
        store.set_trashed(file, True)
    elif change == "trash above":
        store.set_trashed(inner, True)
    elif change == "move":
        store.move(file, "/")
    else:
        store.set_trashed(file, True)
        intent = store.begin_deletion(file)
        store.finish_deletion(intent["id"])
    assert store.change_token != before
    denied = (ShareDenied, NotFoundError, TrashedItemError)
    with pytest.raises(denied):
        store.get_file(item, share_token=token)
    if change == "delete":
        with pytest.raises(NotFoundError):
            store.authorize_file(item, token)
    else:
        assert store.authorize_file(item, token) is False
    if change in {"revoke", "trash above"}:
        with pytest.raises(denied):
            store.list_page(inner, share_token=token)
    else:
        assert store.list_page(inner, share_token=token)["items"] == []


@pytest.mark.parametrize("change", ["revoke", "move", "trash"])
def test_a_change_during_a_shared_listing_starts_it_over(
    store, shared, change, monkeypatch
):
    """The permission and the contents must belong to one state."""
    home, inner, _, token = shared
    store.list_page(inner, share_token=token, limit=50)  # Not the page read below.
    rows = store._listings._page_rows
    sessions = []

    def changed_meanwhile(*args):
        sessions.append(store._session)
        if len(sessions) == 1:
            if change == "revoke":
                store.revoke_share(home)
            elif change == "move":
                store.move(inner, "/")
            else:
                store.set_trashed(inner, True)
        return rows(*args)

    monkeypatch.setattr(store._listings, "_page_rows", changed_meanwhile)
    with pytest.raises((ShareDenied, TrashedItemError, NotFoundError)):
        store.list_page("/" + inner.rsplit("/", 1)[-1], share_token=token)
    assert sessions == [None]


@pytest.mark.parametrize("by_id", [False, True], ids=["path", "id"])
@pytest.mark.parametrize("whole", [False, True], ids=["paged", "whole"])
def test_a_folder_that_moves_away_during_a_listing_never_shows_new_contents(
    store, shared, monkeypatch, whole, by_id
):
    _, inner, _, token = shared
    private = "/" + store.create_folder("/", "Private")["id"]
    secret = private + "/" + store.add_file(private, "secret.txt", 9, 3)["id"]
    identity = inner.rsplit("/", 1)[-1]
    # An old full path is gone after the move. The ID still finds the folder, and
    # then the link does not cover it.
    asked, refused = ("/" + identity, ShareDenied) if by_id else (inner, NotFoundError)
    home = store._shares.authorized_home
    allowed = []

    def move_once_allowed(*args):
        allowed.append(home(*args))
        if len(allowed) == 1:
            store.move(inner, private)
            store.move(secret, f"{private}/{identity}")
        return allowed[-1]

    def listing():
        if whole:
            return store.get_shared_directory(asked, token)
        return store.list_page(asked, share_token=token)

    monkeypatch.setattr(store._shares, "authorized_home", move_once_allowed)
    with pytest.raises(refused):
        listing()
    assert allowed[0] is not None
    with pytest.raises(refused):  # The same answer as for any later request.
        listing()


def test_an_unrelated_change_during_a_shared_listing_still_answers(
    store, shared, monkeypatch
):
    _, inner, _, token = shared
    rows = store._listings._page_rows
    sessions = []

    def changed_meanwhile(*args):
        sessions.append(store._session)
        if len(sessions) == 1:
            store.create_folder("/", "Elsewhere")
        return rows(*args)

    monkeypatch.setattr(store._listings, "_page_rows", changed_meanwhile)
    assert store.list_page(inner, share_token=token)["total"] == 1
    # The second answer came from one MongoDB snapshot.
    assert sessions[0] is None and sessions[1] is not None


def test_nothing_remembered_is_used_while_ownership_is_uncertain(
    store, shared, lookups, monkeypatch
):
    _, inner, file, token = shared
    store.get_file(file, share_token=token)
    # Another instance took over and moved the file out of the shared folder.
    store.db.nodes.update_one(
        {"_id": file.rsplit("/", 1)[-1]}, {"$set": {"parent_id": "root"}}
    )

    def uncertain():
        raise DatabaseUnavailable("The lease ran out")

    monkeypatch.setattr(store.backend, "check_owner", uncertain)
    lookups.clear()
    with pytest.raises((ShareDenied, NotFoundError)):
        store.get_file("/" + file.rsplit("/", 1)[-1], share_token=token)
    assert len(lookups) == 1
    with pytest.raises((ShareDenied, NotFoundError)):
        store.authorize_file(file, token)
    assert store.list_page(inner, share_token=token)["items"] == []


def test_a_transaction_sees_its_own_changes(store, shared):
    home, inner, file, _ = shared
    store.get_file(file)
    with store.metadata_batch():
        store.move(inner, "/")
        moved = "/" + inner.rsplit("/", 1)[-1]
        assert store.upload_destination(moved)["path"] == moved
        store.rename(moved, "Renamed")
        assert store.get_file(file.rsplit("/", 1)[-1].join(["/", ""]))["path"] == moved
        store.create_folder(moved, "New")
    assert [row["name"] for row in store.list_page(home)["items"]] == []
    assert store.list_page(moved)["folder"]["name"] == "Renamed"


def test_a_rolled_back_change_leaves_the_right_answers(store, shared):
    _, inner, file, _ = shared
    with pytest.raises(RuntimeError), store.metadata_batch():
        store.move(inner, "/")
        raise RuntimeError("undo")
    assert store.get_file(file)["path"] == inner


def test_reading_positions_are_never_remembered(store, shared):
    _, _, file, _ = shared
    identity = store.add_file("/", "movie.mkv", 9, 3)["id"]
    store.get_file("/" + identity)
    token = store.change_token
    for sequence in (1, 2):
        writer = store.begin_reader_progress(
            identity, store.reader_progress_generation(identity, "video"), kind="video"
        )["session_id"]
        values = (sequence * 10.0, 100.0)
        store.save_reader_progress(identity, writer, 1, values, kind="video")
        summary = store.reader_progress_summaries([identity], kind="video")[identity]
        assert summary["position_seconds"] == sequence * 10.0
    # They change nothing that access depends on, so delivery is not disturbed.
    assert store.change_token == token
    assert store.get_file(file)


# --------------------------------------------------------- the cache itself


def folder(identity, parent, **values):
    row = {"_id": identity, "parent_id": parent, "kind": "folder", "name": identity}
    return row | {"trashed": False} | values


def test_a_read_that_overlaps_a_commit_is_not_remembered():
    cache = CatalogCache()
    before = cache.version()
    cache.begin_commit()
    assert cache.version() is None
    cache.remember(before, [folder("root", None)])
    cache.remember(None, [folder("root", None)])
    cache.end_commit(["other"])
    cache.remember(before, [folder("root", None)])
    assert cache.chain("root") is None
    cache.remember(cache.version(), [folder("root", None)])
    assert cache.chain("root")


def test_only_changed_entries_are_forgotten_unless_the_outcome_is_unknown():
    cache = CatalogCache()
    rows = [folder("root", None), folder("a", "root"), folder("b", "root")]
    cache.remember(cache.version(), rows, deletions={"x": "pending"})
    cache.begin_commit()
    cache.end_commit(["a"], deletions=False)
    assert cache.chain("a") is None and cache.chain("b")
    assert cache.deletions() == {"x": "pending"}
    cache.suspend()
    assert cache.version() is None
    assert cache.chain("b") is None and cache.deletions() is None
    cache.remember(cache.version(), rows)
    assert cache.chain("b") is None
    cache.reset(7)
    assert cache.listing_revision == 7 and cache.version() is not None


def test_an_answer_can_be_limited_to_one_state():
    cache = CatalogCache()
    version = cache.version()
    cache.remember(version, [folder("root", None)], deletions={})
    assert cache.chain("root", version=version)
    cache.begin_commit()
    cache.end_commit([], deletions=False)
    assert cache.chain("root", version=version) is None
    assert cache.deletions(version=version) is None
    assert cache.chain("root", version=cache.version())


def test_answers_are_copies():
    cache = CatalogCache()
    cache.remember(cache.version(), [folder("root", None)], deletions={"x": "failed"})
    chain, deletions = cache.chain("root"), cache.deletions()
    assert chain is not None and deletions is not None
    chain[0]["trashed"] = True
    deletions.clear()
    assert cache.chain("root") == [
        folder("root", None)
        | dict.fromkeys(("size", "starred", "upload_date", "part_count"))
    ]
    assert cache.deletions() == {"x": "failed"}


def test_many_chains_are_the_same_as_each_one_alone():
    cache = CatalogCache()
    deep = [folder("root", None)]
    for level in range(6):
        deep.append(folder(f"level {level}", deep[-1]["_id"]))
    lost = folder("lost", "not remembered")
    file = folder("file", "level 5") | {"kind": "file"}
    cache.remember(cache.version(), [*deep, lost, folder("below", "lost")], file=file)
    names = [*(row["_id"] for row in reversed(deep)), "file", "lost", "below", "?"]
    together = cache.chains(names)
    assert together.keys() == set(names) - {"lost", "below", "?"}
    assert together == {name: cache.chain(name) for name in together}
    assert [row["_id"] for row in together["file"]] == [
        *(row["_id"] for row in deep),
        "file",
    ]
    # A change moves an item by editing its own row, which no other chain holds.
    together["level 2"][-1]["parent_id"] = "elsewhere"
    assert together["level 5"][3]["parent_id"] == "level 1"


def test_the_number_of_remembered_items_is_limited(monkeypatch):
    monkeypatch.setattr(catalog_cache, "MAX_FOLDERS", 3)
    monkeypatch.setattr(catalog_cache, "MAX_FILES", 2)
    cache = CatalogCache()
    version = cache.version()
    for index in range(9):
        file = folder(f"file {index}", "root") | {"kind": "file"}
        cache.remember(
            version, [folder("root", None), folder(f"{index}", "root")], file=file
        )
    assert len(cache._folders) == 3 and len(cache._files) == 2
    assert cache.chain("8") and cache.chain("file 8", full=True)
    assert cache.chain("1") is None  # MongoDB is asked again.


@pytest.fixture
def counting(store, monkeypatch):
    """Every time MongoDB counts the items of a folder."""
    asked = []
    aggregate = store.db.nodes.aggregate

    def observed(stages, **options):
        if "$group" in stages[-1]:
            asked.append(stages)
        return aggregate(stages, **options)

    monkeypatch.setattr(store.db.nodes, "aggregate", observed)
    return asked


def test_a_folder_is_counted_once_until_something_changes(store, counting):
    home = "/" + store.create_folder("/", "Home")["id"]
    for index in range(3):
        store.create_folder(home, f"folder {index}")
        store.add_file(home, f"file {index}.txt", 5, 3)
    expected = store.list_page(home, limit=4)
    for limit in (2, 3, 5, 10):  # Pages with folders only, with both, and with all.
        page = store.list_page(home, limit=limit)
        assert page["total"] == 6
        assert [row["id"] for row in page["items"]][:4] == [
            row["id"] for row in expected["items"]
        ][:limit]
    assert store.list_page(home, offset=4, limit=2)["total"] == 6
    assert len(counting) == 1
    assert store.list_page(home, group="docs")["total"] == 3  # Counted on its own.
    assert len(counting) == 2


@pytest.mark.parametrize(
    "change", ["file", "folder", "rename", "move in", "move out", "trash", "restore"]
)
def test_a_remembered_count_never_hides_a_change(store, change):
    home = "/" + store.create_folder("/", "Home")["id"]
    file = home + "/" + store.add_file(home, "file.txt", 5, 3)["id"]
    other = "/" + store.add_file("/", "other.mp4", 5, 4)["id"]
    trashed = home + "/" + store.add_file(home, "old.txt", 5, 5)["id"]
    store.set_trashed(trashed, True)
    empty = "/" + store.create_folder("/", "Empty")["id"]
    folders = {"/": None, home: None, empty: None}

    def shown():
        return {
            (folder, group): (page["total"], [row["name"] for row in page["items"]])
            for folder in folders
            for group in (None, "docs", "media", "folder")
            for page in [store.list_page(folder, group=group)]
        }

    before = shown()
    if change == "file":
        store.add_file(empty, "new.txt", 5, 6)
    elif change == "folder":
        store.create_folder(empty, "New")
    elif change == "rename":
        store.rename(file, "renamed.txt")
    elif change == "move in":
        store.move(other, home)
    elif change == "move out":
        store.move(file, empty)
    else:
        store.set_trashed(file if change == "trash" else trashed, change == "trash")
    after = shown()
    assert after != before
    assert after == shown()  # From memory.
    store._catalog_session._cache.reset(1)
    assert after == shown()


def test_an_opened_page_comes_from_memory_until_something_changes(store, monkeypatch):
    home = "/" + store.create_folder("/", "Home")["id"]
    for index in range(5):
        store.add_file(home, f"file {index}.txt", 5, 3)
    token = store.create_share(home)

    def read():
        first = store.list_page(home, limit=2)
        return (
            first,
            store.list_page(home, limit=2, after=first["next_cursor"]),
            store.list_page(home, limit=2, offset=3, sort="size"),
            store.list_page(home, limit=2, share_token=token),
        )

    expected = read()

    def unexpected(*_, **__):
        raise AssertionError("MongoDB was asked again")

    with monkeypatch.context() as patch:
        patch.setattr(store.db.nodes, "aggregate", unexpected)
        patch.setattr(store.db.nodes, "find", unexpected)
        again = read()
        again[0]["items"].clear()  # An answer belongs to its caller.
        assert read() == expected
    store.add_file(home, "another.txt", 5, 3)
    assert store.list_page(home, limit=2)["items"][0]["name"] == "another.txt"


def test_remembered_pages_stay_small(monkeypatch):
    monkeypatch.setattr(catalog_cache, "MAX_PAGE_ROWS", 10)
    monkeypatch.setattr(catalog_cache, "MAX_ROWS_IN_PAGE", 6)
    cache = CatalogCache()
    rows = tuple({"_id": str(index)} for index in range(7))
    for index in range(9):
        cache.remember(cache.version(), page=((index,), (rows[:4], (0, 4))))
    assert [index for index in range(9) if cache.page((index,))] == [7, 8]
    for index in range(20, 60):  # Many empty folders cannot fill the memory either.
        cache.remember(cache.version(), page=((index,), ((), (0, 0))))
    assert sum(cache.page((index,)) is not None for index in range(60)) == 10
    cache.remember(cache.version(), page=((99,), (rows, (0, 7))))
    assert cache.page((99,)) is None
