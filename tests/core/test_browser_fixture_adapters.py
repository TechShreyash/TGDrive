"""Isolated fixture transaction regressions; no browser/service dependency."""

import pytest

from tests.support.memory_mongo import FixtureMongoBackend
from tests.support.mongo_fixtures import new_store


def test_catalog_and_fixture_services_share_one_persistence_adapter():
    backend = FixtureMongoBackend()
    store = new_store(backend=backend)

    folder = store.create_folder("/", "Shared catalog")
    backend.db.settings.insert_one({"_id": "telegram", "source": "fixture"})

    assert backend.db.nodes.find_one({"_id": folder["id"]})["name"] == "Shared catalog"
    settings = store.backend.db.settings.find_one({"_id": "telegram"})
    assert settings is not None and settings["source"] == "fixture"


def test_fixture_transaction_commits_and_fences_only_its_current_token():
    backend = FixtureMongoBackend()
    tokens = []

    def write(session):
        tokens.append(session)
        backend.fence(session)
        backend.db.telemetry_state.replace_one(
            {"_id": "lifetime"},
            {"_id": "lifetime", "bytes": 3},
            upsert=True,
            session=session,
        )

    backend.transaction(write)
    row = backend.db.telemetry_state.find_one({"_id": "lifetime"})
    assert row is not None and row["bytes"] == 3
    with pytest.raises(AssertionError, match="active transaction"):
        backend.fence(tokens[0])


def test_fixture_transaction_rolls_back_existing_and_new_collections():
    backend = FixtureMongoBackend()
    backend.db.telemetry_state.insert_one({"_id": "lifetime", "bytes": 1})

    def fail(session):
        backend.fence(session)
        backend.db.telemetry_state.replace_one(
            {"_id": "lifetime"},
            {"_id": "lifetime", "bytes": 2},
            session=session,
        )
        backend.db.telemetry_minutes.insert_one(
            {"_id": 60, "bytes": 2}, session=session
        )
        raise ValueError("Checkpoint failed")

    with pytest.raises(ValueError, match="Checkpoint failed"):
        backend.transaction(fail)
    row = backend.db.telemetry_state.find_one({"_id": "lifetime"})
    assert row is not None and row["bytes"] == 1
    assert list(backend.db.telemetry_minutes.find({})) == []
    backend.transaction(lambda session: backend.fence(session))


@pytest.mark.parametrize(
    "query",
    [
        {"name": {"$unknown": 1}},
        {"$or": [{"name": "sample"}, {"$unknown": 1}]},
        {"name": {"$in": [], "$unknown": 1}},
    ],
)
def test_fixture_collection_rejects_unknown_query_operators(query):
    rows = FixtureMongoBackend().db.samples
    with pytest.raises(AssertionError, match=r"Unsupported fixture query.*unknown"):
        rows.find(query)


def test_fixture_collection_rejects_unknown_update_before_writing():
    rows = FixtureMongoBackend().db.samples
    rows.insert_one({"_id": 1, "name": "before"})

    with pytest.raises(AssertionError, match=r"Unsupported fixture update.*unknown"):
        rows.update_one({"_id": 1}, {"$set": {"name": "after"}, "$unknown": {}})

    assert rows.find_one({"_id": 1}) == {"_id": 1, "name": "before"}


@pytest.mark.parametrize(
    "condition",
    [{"$options": "i"}, {"$regex": "sample", "$options": "m"}],
)
def test_fixture_collection_rejects_unsupported_regex_options(condition):
    rows = FixtureMongoBackend().db.samples
    with pytest.raises(AssertionError, match=r"Unsupported fixture query.*\$options"):
        rows.find({"name": condition})


@pytest.mark.parametrize("condition", [{"$gt": 1}, {"count": 2}, {"$in": 1}])
def test_fixture_collection_rejects_unsupported_pull_before_writing(condition):
    rows = FixtureMongoBackend().db.samples
    original = {"_id": 1, "name": "before", "values": [1, 2]}
    rows.insert_one(original)

    with pytest.raises(AssertionError, match=r"Unsupported fixture update.*\$pull"):
        rows.update_one(
            {"_id": 1}, {"$set": {"name": "after"}, "$pull": {"values": condition}}
        )

    assert rows.find_one({"_id": 1}) == original
