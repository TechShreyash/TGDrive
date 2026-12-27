"""Listed items say whether an active link covers them."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import cast

import pytest

from tests.support.mongo_fixtures import FakeMongoBackend
from tgdrive.storage import catalog_shares
from tgdrive.storage import store as store_module
from tgdrive.storage.mongo import MongoBackend
from tgdrive.storage.mongo_store import MongoStore


@pytest.fixture
def store():
    value = MongoStore.create(cast(MongoBackend, FakeMongoBackend()))
    yield value
    value.close()


@pytest.fixture
def reads(store, monkeypatch):
    """Every question about links that MongoDB is asked."""
    asked = []
    find = store.db.shares.find

    def counted(query=None, projection=None, **options):
        asked.append(query)
        return find(query, projection, **options)

    monkeypatch.setattr(store.db.shares, "find", counted)
    return asked


def marks(store, folder="/"):
    items = store.list_page(folder)["items"]
    store.mark_shared(items)
    return {item["name"]: item.get("shared") for item in items}


def soon(**when):
    end = datetime.now(UTC) + timedelta(**when)
    return end.isoformat(timespec="seconds").replace("+00:00", "Z")


@pytest.mark.parametrize("remembered", [10_000, 0])
def test_items_show_their_own_link_or_the_one_of_a_folder(
    store, monkeypatch, remembered
):
    monkeypatch.setattr(catalog_shares, "MAX_REMEMBERED_LINKS", remembered)
    folder = "/" + store.create_folder("/", "Folder")["id"]
    file = "/" + store.add_file("/", "file.txt", 5, 3)["id"]
    inner = folder + "/" + store.create_folder(folder, "Inner")["id"]
    store.add_file(inner, "deep.txt", 5, 4)
    assert marks(store) == {"Folder": None, "file.txt": None}
    end = soon(days=1)
    store.create_share(folder, expires_at=end)
    store.create_share(file, expires_at=end)
    store.create_share(file, expires_at=None)
    assert marks(store) == {
        "Folder": {"by": "link", "expires_at": end},
        "file.txt": {"by": "link", "expires_at": None},
    }
    assert marks(store, folder) == {"Inner": {"by": "folder", "expires_at": end}}
    assert marks(store, inner) == {"deep.txt": {"by": "folder", "expires_at": end}}
    # The label may not end before the last link that covers the item.
    later = soon(days=2)
    store.create_share(inner, expires_at=later)
    assert marks(store, inner) == {"deep.txt": {"by": "folder", "expires_at": later}}
    store.revoke_share(file)
    store.create_share("/", expires_at=None)
    assert marks(store)["file.txt"] == {"by": "folder", "expires_at": None}


def test_links_are_read_again_only_after_they_changed(store, reads, monkeypatch):
    folder = "/" + store.create_folder("/", "Folder")["id"]
    created, record = store.create_share_record(folder, expires_at=soon(hours=1))
    reads.clear()
    for index in range(3):
        assert marks(store)["Folder"]
        store.add_file(folder, f"{index}.txt", 5, index)
        store.record_share_open(folder, created, f"{index:032x}")
        store.save_share_opens()
    assert reads.count({}) == 1
    store.update_share(record["id"], expires_at=None)
    assert marks(store)["Folder"] == {"by": "link", "expires_at": None}
    store.set_trashed(folder, True)
    store.set_trashed(folder, False)
    assert marks(store)["Folder"] is None
    store.create_share(folder, expires_at=soon(hours=1))
    assert marks(store)["Folder"]
    # A remembered link still ends on time.
    monkeypatch.setattr(store_module, "_utc_now", lambda: soon(hours=2))
    assert marks(store)["Folder"] is None
