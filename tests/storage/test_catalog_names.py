"""Finding, placing and replacing items by name, as WebDAV clients need it."""

from __future__ import annotations

import pytest

from tests.support.mongo_fixtures import new_store
from tgdrive.core.errors import DuplicateNameError, InvalidPathError, RootMutationError


@pytest.fixture
def store(tmp_path):
    return new_store(tmp_path / "drive")


def folder(store, name, parent="/"):
    return "/" + store.create_folder(parent, name)["id"]


def queries(store, monkeypatch):
    """The names that were looked up in the database."""
    asked = []
    nodes = store.db.nodes
    find_one = nodes.find_one

    def record(query=None, *args, **kwargs):
        if query and "name_key" in query:
            asked.append(query["name_key"])
        return find_one(query, *args, **kwargs)

    monkeypatch.setattr(nodes, "find_one", record)
    return asked


def test_a_known_folder_is_not_looked_up_again(store, monkeypatch):
    inner = folder(store, "Inner", folder(store, "Outer"))
    store.add_file(inner, "a.txt", 1, 3)
    asked = queries(store, monkeypatch)
    found = store.find_named(["Outer", "Inner", "a.txt"])
    assert (found.parent_id, found.item["name"]) == (inner[1:], "a.txt")
    assert asked == ["outer", "inner", "a.txt"]
    asked.clear()
    assert store.find_named(["Outer", "Inner", "b.txt"]).item is None
    assert store.find_named(["Outer", "Inner"]).item["type"] == "folder"
    assert asked == ["b.txt"]


def test_a_changed_folder_is_never_answered_from_memory(store):
    outer = folder(store, "Outer")
    folder(store, "Inner", outer)
    other = folder(store, "Other")
    names = ["Outer", "Inner"]
    assert store.find_named(names).item
    store.rename(outer, "Renamed")
    assert store.find_named(names).parent_id is None
    assert store.find_named(["Renamed", "Inner"]).item
    store.move(outer, other)
    assert store.find_named(["Renamed", "Inner"]).parent_id is None
    assert store.find_named(["Other", "Renamed", "Inner"]).item
    store.set_trashed(other, True)
    assert store.find_named(["Other", "Renamed", "Inner"]).parent_id is None
    assert store.find_named(["Other"]).item is None


def test_names_match_exactly_apart_from_their_unicode_form(store):
    store.add_file("/", "Caf\u00e9.txt", 1, 3)
    assert store.find_named(["Cafe\u0301.txt"]).item["name"] == "Caf\u00e9.txt"
    other = store.find_named(["CAF\u00c9.TXT"])
    assert (other.item, other.other_spelling) == (None, "Caf\u00e9.txt")
    assert store.find_named(["Caf\u00e9.txt", "inside"]).parent_id is None


def test_place_moves_renames_and_replaces_in_one_change(store):
    target = folder(store, "Docs")
    old = store.add_file(target, "report.docx", 1, 3)
    new = store.add_file("/", "~tmp123", 2, 5)
    path = "/" + new["id"]
    with pytest.raises(DuplicateNameError):
        store.place(path, target, "Report.docx")
    revision = store.revision
    placed = store.place(path, target, "report.docx", replace=True)
    assert (placed["id"], placed["name"]) == (new["id"], "report.docx")
    assert store.find_named(["Docs", "report.docx"]).item["id"] == new["id"]
    assert list(store.list_trash()) == [old["id"]]
    assert store.revision > revision
    totals = store.statistics()
    assert (totals["total_bytes"], totals["trashed_bytes"]) == (5, 3)
    # The search finds the file by its new name.
    assert store.search_page("report")["total"] == 1


def test_place_refuses_what_would_lose_a_folder(store):
    outer = folder(store, "Outer")
    inner = folder(store, "Inner", outer)
    with pytest.raises(InvalidPathError):
        store.place(outer, inner, "x")
    with pytest.raises(InvalidPathError):
        store.place(inner, "/", "Outer", replace=True)
    with pytest.raises(RootMutationError):
        store.place("/", outer, "x")
    assert store.find_named(["Outer", "Inner"]).item


def test_a_new_file_replaces_only_the_version_that_is_still_there(store):
    def add(message_id, replaces, **options):
        return store.add_file(
            "/",
            "a.txt",
            message_id,
            message_id,
            operation_id=f"operation-{message_id}",
            keep_both=True,
            replaces=replaces,
            **options,
        )

    first = add(1, [], identity="first")
    assert first["id"] == "first"
    second = add(2, ["first"])
    assert second["name"] == "a.txt" and list(store.list_trash()) == ["first"]
    # Repeating the change after a lost answer does nothing.
    assert add(2, ["first"])["id"] == second["id"]
    store.rename("/" + second["id"], "kept.txt")
    third = add(3, [second["id"]])
    assert third["name"] == "a.txt" and list(store.list_trash()) == ["first"]
    fourth = add(4, [third["id"]], trashed=True)
    assert sorted(store.list_trash()) == sorted(["first", fourth["id"]])
    totals = store.statistics()
    assert (totals["files"], totals["total_bytes"]) == (2, 5)
    assert (totals["trashed_files"], totals["trashed_bytes"]) == (2, 5)
