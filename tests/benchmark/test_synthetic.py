"""Synthetic rows only ever enter a separate, stopped and empty test database."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from scripts.benchmark import synthetic
from tests.support.app_fixtures import make_settings
from tests.support.mongo_fixtures import new_store


@pytest.fixture
def store(monkeypatch):
    monkeypatch.setattr(synthetic, "BATCH", 40)
    return new_store()


def counters(database):
    row = database.catalog.find_one({"_id": "catalog"})
    return row["files"], row["folders"], row["total_bytes"]


def identities(database):
    return {row["_id"] for row in database.nodes.find({})}


def test_a_real_drive_is_refused(store):
    database = store.backend.db
    synthetic.check_test_database(database)
    with pytest.raises(SystemExit, match="tgdrive_benchmark"):
        synthetic.open_test_database("mongodb://synthetic.invalid", "tgdrive")
    database.runtime.insert_one(
        {"_id": "owner", "expires_at": datetime.now(UTC) + timedelta(seconds=30)}
    )
    with pytest.raises(SystemExit, match="stop TGDrive"):
        synthetic.check_test_database(database)
    database.runtime.delete_one({"_id": "owner"})
    database.nodes.insert_one({"_id": "zz-real", "kind": "file", "parent_id": "root"})
    with pytest.raises(SystemExit, match="not synthetic"):
        synthetic.check_test_database(database)


def test_growing_and_shrinking_keep_the_counters_right(store):
    database = store.backend.db
    before = counters(database)
    rows = identities(database)
    assert synthetic.grow(database, 200) == 200 + synthetic.DEPTH + 1
    files, folders, size = counters(database)
    added = [row for row in database.nodes.find({}) if row["_id"] not in rows]
    assert files - before[0] == sum(row["kind"] == "file" for row in added)
    assert folders - before[1] == sum(row["kind"] == "folder" for row in added)
    assert size - before[2] == sum(row["size"] for row in added)
    # A second run replaces the rows and does not add to them.
    synthetic.grow(database, 100)
    assert len(identities(database) - rows) == 100 + synthetic.DEPTH + 1
    synthetic.shrink(database)
    assert identities(database) == rows
    assert counters(database) == before


def test_the_app_can_list_and_search_the_rows(store):
    synthetic.grow(store.backend.db, 200)
    page = store.list_page("/" + synthetic.LARGE_FOLDER, limit=100)
    inside = {"parent_id": synthetic.LARGE_FOLDER}
    assert page["total"] == store.backend.db.nodes.count_documents(inside) > 40
    assert store.search_page("report", limit=100)["items"]


def test_the_settings_are_those_of_the_app(monkeypatch, tmp_path):
    settings = make_settings(tmp_path)
    monkeypatch.setattr(synthetic, "get_settings", lambda: settings)
    uri, name = synthetic.connection_settings()
    assert uri == settings.mongodb_uri.get_secret_value()
    # The usual database name is refused before anything connects.
    with pytest.raises(SystemExit, match="Refused"):
        synthetic.open_test_database(uri, name)
