"""Listings stay complete and in order while they ask MongoDB for less."""

from __future__ import annotations

import base64
import json
from typing import Any, cast

import pytest

from tests.support.mongo_fixtures import FakeMongoBackend
from tgdrive.core.errors import ValidationError
from tgdrive.storage import catalog_listings, catalog_shares
from tgdrive.storage.catalog_common import encode_cursor
from tgdrive.storage.catalog_listings import StaleMarkedCursor
from tgdrive.storage.mongo import DatabaseUnavailable, MongoBackend
from tgdrive.storage.mongo_store import MongoStore


@pytest.fixture
def store():
    value = MongoStore.create(cast(MongoBackend, FakeMongoBackend()))
    yield value
    value.close()


def pages(store, folder="/", **options):
    after = None
    while True:
        page = store.list_page(folder, after=after, **options)
        yield page
        if (after := page["next_cursor"]) is None:
            return


@pytest.mark.parametrize("order", ["asc", "desc"])
@pytest.mark.parametrize("sort", ["name", "size", "date", "type"])
def test_every_page_size_lists_each_item_once_folders_first(store, sort, order):
    for index in range(5):
        store.create_folder("/", f"folder {index % 3}{index}")
    for index in range(7):
        store.add_file("/", f"file {index}.txt", 10 + index, index % 3)
    whole = store.list_page("/", limit=50, sort=sort, order=order)
    expected = [row["id"] for row in whole["items"]]
    assert len(set(expected)) == whole["total"] == 12
    assert [row["type"] for row in whole["items"]] == ["folder"] * 5 + ["file"] * 7
    for limit in (1, 2, 4, 5, 6, 11, 12):
        found = list(pages(store, limit=limit, sort=sort, order=order))
        assert [row["id"] for page in found for row in page["items"]] == expected
        assert {page["total"] for page in found} == {12}
        for offset in (1, 4, 5, 8, 11):
            page = store.list_page(
                "/", limit=limit, sort=sort, order=order, offset=offset
            )
            assert [row["id"] for row in page["items"]] == expected[
                offset : offset + limit
            ]
            assert page["total"] == 12


@pytest.mark.parametrize("order", ["asc", "desc"])
@pytest.mark.parametrize("sort", ["name", "size", "date", "type"])
def test_a_jump_reads_only_its_own_page(store, monkeypatch, sort, order):
    """The last page of a large folder once read every item before it."""
    for index in range(5):
        store.create_folder("/", f"folder {index}")
    for index in range(30):
        name = f"file {index}." + ("mp4" if index % 3 else "txt")
        store.add_file("/", name, 10 + index, index % 7)
    options = {"sort": sort, "order": order}
    nodes, skipped = store.db.nodes, []
    find = nodes.find

    def observed(query, projection=None, **kwargs):
        cursor = find(query, projection, **kwargs)
        if "parent_id" in query:
            # Only fields of one index, so MongoDB does not read the items.
            assert projection
            assert projection.keys() <= {"_id", "name_key", "size", "upload_date"}
            assert ("kind" in query) != ("group" in query and sort in {"name", "type"})
            skip = cursor.skip

            def skipping(count):
                skipped.append(count)
                return skip(count)

            cursor.skip = skipping
        return cursor

    for group, count in ((None, 35), ("media", 20), ("folder", 5)):
        whole = store.list_page("/", limit=50, group=group, **options)
        expected = [row["id"] for row in whole["items"]]
        assert whole["total"] == len(expected) == count
        with monkeypatch.context() as patched:
            patched.setattr(nodes, "find", observed)
            for offset in range(1, count + 2):
                page = store.list_page(
                    "/", limit=4, offset=offset, group=group, **options
                )
                found = [row["id"] for row in page["items"]]
                assert found == expected[offset : offset + 4]
                assert (page["total"], page["offset"]) == (count, offset)
                following = page["next_cursor"]
                assert (following is not None) == (offset + 4 < count)
                if following:
                    rest = store.list_page(
                        "/", limit=50, after=following, group=group, **options
                    )
                    assert [row["id"] for row in rest["items"]] == expected[
                        offset + 4 :
                    ]
    # From the nearer end, so never over more than half of the 30 files.
    assert skipped and max(skipped) <= 15


def test_only_the_first_page_counts_the_folder(store, monkeypatch):
    folders = [store.create_folder("/", f"{index}")["id"] for index in range(4)]
    counted = []
    rows = store._listings._page_rows

    def observed(selections, ordering, limit, count, projection):
        counted.append(count is not None)
        return rows(selections, ordering, limit, count, projection)

    monkeypatch.setattr(store._listings, "_page_rows", observed)
    found = list(pages(store, limit=2))
    assert counted == [True, False]
    assert [page["total"] for page in found] == [4, 4]
    # A cursor from before the counts were added still continues, and counts.
    old = encode_cursor("name", ("folder", "1", folders[1]))
    page = store.list_page("/", limit=2, after=old)
    assert [row["name"] for row in page["items"]] == ["2", "3"]
    assert page["total"] == 4 and not counted[-1]  # Nothing changed since.
    store.create_folder("/", "4")
    assert store.list_page("/", limit=2, after=old)["total"] == 5 and counted[-1]


@pytest.mark.parametrize("counts", [[-1, 3], [5, 3], [1, 2**63], ["1", 3], [None, 3]])
def test_counts_in_a_cursor_are_checked(store, counts):
    identity = store.create_folder("/", "a")["id"]
    raw = json.dumps(["name", "folder", "a", identity, *counts]).encode()
    cursor = base64.urlsafe_b64encode(raw).decode()
    with pytest.raises(ValidationError, match="Invalid cursor"):
        store.list_page("/", after=cursor)


def test_recent_skips_files_in_trashed_folders_in_large_steps(store, monkeypatch):
    hidden = "/" + store.create_folder("/", "Hidden")["id"]
    shown = [store.add_file("/", f"{n}.txt", 5000 + n, 1)["id"] for n in range(30)]
    for index in range(400):
        store.add_file(hidden, f"{index}.txt", 1000 + index, 1)
    store.set_trashed(hidden, True)
    finds = []
    find = store._catalog_session.find

    def observed(collection, *args, **options):
        finds.append(collection)
        return find(collection, *args, **options)

    monkeypatch.setattr(store._catalog_session, "find", observed)
    first = store.list_recent(limit=25)
    assert finds == ["nodes", "nodes"]  # It was one more query per 25 files.
    second = store.list_recent(limit=25, after=first["next_cursor"])
    found = [*first["items"], *second["items"]]
    assert sorted(row["id"] for row in found) == sorted(shown)
    times = [row["active_at"] for row in found]
    assert times == sorted(times, reverse=True) and second["next_cursor"] is None


def test_search_ranks_the_exact_name_first_even_when_it_is_capped(store, monkeypatch):
    monkeypatch.setattr(catalog_listings, "MAX_SEARCH_MATCHES", 20)
    for index in range(90):
        store.add_file("/", f"Holiday photo {index}.jpg", 1000 + index, 1)
    exact = store.create_folder("/", "Photo")["id"]
    page = store.search_page("photo", limit=25)
    assert page["capped"] and page["total"] == 20
    assert page["items"][0]["id"] == exact


def test_a_common_word_is_not_read_to_its_last_match(store, monkeypatch):
    """Sorting made MongoDB read every match before the first page."""
    monkeypatch.setattr(catalog_listings, "MAX_SEARCH_MATCHES", 20)
    folder = "/" + store.create_folder("/", "Photos of Rome")["id"]
    for index in range(60):
        store.add_file(folder, f"Rome photo {index}.jpg", 1000 + index, 1)
    nodes, reads = store.db.nodes, []
    find = nodes.find

    def observed(query, projection=None, **options):
        cursor = find(query, projection, **options)
        if "$and" in query:
            read: dict[str, Any] = {"sort": None, "limit": None}
            reads.append(read)
            for name in read:
                original = getattr(cursor, name)

                def call(*args, _name=name, _original=original):
                    read[_name] = args
                    result = _original(*args)
                    if _name == "sort":
                        return cursor
                    return result

                setattr(cursor, name, call)
        return cursor

    monkeypatch.setattr(nodes, "find", observed)
    page = store.search_page("photo", limit=25)
    assert page["capped"] and page["items"][0]["id"] == folder[1:]
    # Any match will do, then the names in the order of their own index.
    assert reads == [
        {"sort": None, "limit": (21,)},
        {"sort": ("natural_name", 1), "limit": (21,)},
    ]
    assert "natural_name_1" in nodes.index_information()
    # The rest of a capped search comes from the same matches.
    rest = store.search_page("photo", limit=25, offset=5)
    assert rest["items"] == page["items"][5:]


def test_a_search_for_a_slash_does_not_find_the_drive_itself(store):
    store.create_folder("/", "Plus + minus")
    assert store.search_page("/")["items"] == []
    assert [row["name"] for row in store.search_page("+")["items"]] == ["Plus + minus"]


def test_matches_in_a_trashed_folder_do_not_push_out_visible_ones(store, monkeypatch):
    monkeypatch.setattr(catalog_listings, "MAX_SEARCH_MATCHES", 20)
    hidden = "/" + store.create_folder("/", "Old")["id"]
    for index in range(90):
        store.add_file(hidden, f"photo {index}.jpg", 1000 + index, 1)
    visible = {
        store.add_file("/", f"photo {index}.png", 5000 + index, 1)["id"]
        for index in range(5)
    }
    store.set_trashed(hidden, True)
    page = store.search_page("photo", limit=25)
    assert {row["id"] for row in page["items"]} == visible
    assert not page["capped"] and page["total"] == 5


def test_an_upload_does_not_restart_starred_and_trash_pages(store):
    rows = [store.add_file("/", f"{n}.txt", 100 + n, 1)["id"] for n in range(4)]
    for identity in rows:
        store.set_starred("/" + identity, True)
    options = {"sort": "name", "order": "asc", "group": None, "limit": 2}

    def page(after=None):
        return store.sorted_marked_page("starred", "", after=after, **options)

    first = page()
    store.add_file("/", "upload.bin", 900, 1)
    store.create_folder("/", "Other")
    second = page(first["next_cursor"])
    assert [*first["contents"], *second["contents"]] == rows
    counts = store.marked_counts("starred", "", None, revision=first["revision"])
    assert counts["total"] == 4
    # Anything that can change the listing still restarts it.
    for change in (
        lambda: store.set_starred("/" + rows[0], False),
        lambda: store.rename("/" + rows[1], "renamed.txt"),
        lambda: store.set_trashed("/" + rows[2], True),
        lambda: store.begin_deletion("/" + rows[2]),
    ):
        cursor = page()
        change()
        with pytest.raises(StaleMarkedCursor):
            page(first["next_cursor"])
        with pytest.raises(StaleMarkedCursor):
            store.marked_counts("starred", "", None, revision=cursor["revision"])


# ------------------------------------------------------------- link visits


@pytest.fixture
def link(store, monkeypatch):
    # The timer never fires here; a test saves the visits itself.
    monkeypatch.setattr(catalog_shares, "SHARE_OPEN_SAVE_SECONDS", 3600)
    path = "/" + store.create_folder("/", "Shared")["id"]
    return path, store.create_share(path)


def opened(store) -> int:
    return store.list_shares()[0]["open_count"]


def test_link_visits_are_counted_at_once_and_saved_together(store, link, monkeypatch):
    path, token = link
    commits = []
    transaction = store.backend.session_transaction

    def counted():
        commits.append(True)
        return transaction()

    monkeypatch.setattr(store.backend, "session_transaction", counted)
    for event in ("a", "b", "a", "c"):
        store.record_share_open(path, token, event * 32)
    assert opened(store) == 3 and commits == []
    store.save_share_opens()
    assert opened(store) == 3 and commits == [True]
    # A repeated request after the save is still one visit.
    store.record_share_open(path, token, "a" * 32)
    store.save_share_opens()
    assert opened(store) == 3
    assert store.db.shares.rows[0]["open_count"] == 3


def test_link_visits_survive_a_database_outage_and_a_normal_stop(store, link):
    path, token = link
    store.record_share_open(path, token, "a" * 32)
    session = store.backend.session_transaction

    def unreachable():
        raise DatabaseUnavailable("down")

    store.backend.session_transaction = unreachable
    with pytest.raises(DatabaseUnavailable):
        store.save_share_opens()
    store.backend.session_transaction = session
    assert opened(store) == 1
    store.close()
    assert store.db.shares.rows[0]["open_count"] == 1


def test_unsaved_link_visits_are_limited(store, link, monkeypatch):
    path, token = link
    monkeypatch.setattr(catalog_shares, "MAX_UNSAVED_OPENS", 5)
    for index in range(20):
        store.record_share_open(path, token, f"{index:032x}")
    assert opened(store) == 5
