"""Catalog initialization, node field migrations, and MongoDB index setup."""

from __future__ import annotations

import copy
import secrets
from collections.abc import Callable
from contextlib import closing
from itertools import batched
from typing import Any

from pymongo import ASCENDING, DESCENDING, UpdateOne

from tgdrive.core.errors import CorruptStoreError
from tgdrive.storage.catalog_common import BATCH_SIZE
from tgdrive.storage.catalog_listings import MARKED_SORT_FIELDS, marked_order
from tgdrive.storage.mongo import MongoBackend, database_is_empty
from tgdrive.storage.portable_catalog import (
    CATALOG_TABLES,
    COUNTER_FIELDS,
    PortableCatalog,
    natural_name,
    node_group,
)
from tgdrive.storage.store import ROOT_ID, SCHEMA_VERSION, _tokens, _validate_channel_id


def initialize_catalog(
    backend: MongoBackend,
    *,
    storage_channel: int | None = None,
    initial_settings: list[dict[str, Any]] | None = None,
) -> None:
    """Commit a new catalog. Opening the store ensures its indexes."""
    backend.ping()
    if storage_channel is not None:
        storage_channel = _validate_channel_id(storage_channel)
    bound = storage_channel is not None
    metadata = {
        "_id": "catalog",
        "schema_version": SCHEMA_VERSION,
        "node_fields_version": 2,
        "drive_id": secrets.token_urlsafe(16),
        "revision": 2 if bound else 1,
        "backed_up_revision": 2 if bound else 1,
        "generation": 1 if bound else 0,
        "storage_channel_id": storage_channel,
        **dict.fromkeys(COUNTER_FIELDS, 0),
    }
    root = PortableCatalog.node_document(ROOT_ID, None, "/", "folder")

    def initialize(session):
        if initial_settings is not None:
            backend.fence(session)
        if backend.db.catalog.find_one({"_id": "catalog"}, session=session):
            raise FileExistsError("MongoDB already contains a TGDrive catalog")
        clean = (
            database_is_empty(backend, session=session)
            if initial_settings is not None
            else not any(
                backend.db[name].find_one({}, session=session)
                for name in CATALOG_TABLES
            )
        )
        if not clean:
            raise CorruptStoreError("MongoDB contains incomplete catalog state")
        backend.db.catalog.insert_one(metadata, session=session)
        backend.db.nodes.insert_one(root, session=session)
        if initial_settings:
            backend.db.settings.insert_many(
                copy.deepcopy(initial_settings), session=session
            )

    backend.transaction(initialize)
    if initial_settings is not None:
        with backend._settings_lock:
            backend._settings_cached = False
            backend._settings_document = None


def _bulk_update(
    backend: MongoBackend,
    query: dict[str, Any],
    projection: dict[str, int],
    build_update: Callable[[dict[str, Any]], UpdateOne],
) -> None:
    nodes = backend.db.nodes
    with closing(nodes.find(query, projection)) as cursor:
        for batch in batched(cursor, BATCH_SIZE, strict=False):
            backend.write(
                nodes,
                "bulk_write",
                [build_update(row) for row in batch],
                ordered=False,
            )


def migrate_node_fields(backend: MongoBackend) -> None:
    nodes = backend.db.nodes
    # Every node used to repeat its ID in "id" and a folded name in "fold";
    # both are derived on read now. Drop them once to save space.
    old_fields = {"$or": [{"id": {"$exists": True}}, {"fold": {"$exists": True}}]}
    if nodes.find_one(old_fields, {"_id": 1}):
        backend.write(
            nodes, "update_many", old_fields, {"$unset": {"id": "", "fold": ""}}
        )
    # Nodes written before the field existed get it once; later writes set it.
    _bulk_update(
        backend,
        {"group": {"$exists": False}},
        {"name": 1, "kind": 1},
        lambda row: UpdateOne(
            {"_id": row["_id"]},
            {"$set": {"group": node_group(row["name"], row["kind"])}},
        ),
    )
    # Search used to keep three-letter pieces ("grams") for mid-word matches;
    # they were most of each file's index space. Drop them once and rebuild
    # the word list, which now also holds numbers without leading zeros.
    _bulk_update(
        backend,
        {"grams": {"$exists": True}},
        {"name": 1, "parent_id": 1},
        lambda row: UpdateOne(
            {"_id": row["_id"]},
            {
                "$set": {
                    "tokens": (
                        _tokens(row["name"]) if row.get("parent_id") is not None else []
                    )
                },
                "$unset": {"grams": ""},
            },
        ),
    )
    if "grams_1" in nodes.index_information():
        nodes.drop_index("grams_1")
    backend.write(
        backend.db.catalog,
        "update_one",
        {"_id": "catalog"},
        {"$set": {"node_fields_version": 1}},
    )


def backfill_natural_names(backend: MongoBackend) -> None:
    _bulk_update(
        backend,
        {"natural_name": {"$exists": False}},
        {"name": 1},
        lambda row: UpdateOne(
            {"_id": row["_id"], "name": row["name"]},
            {"$set": {"natural_name": natural_name(row["name"])}},
        ),
    )
    backend.write(
        backend.db.catalog,
        "update_one",
        {"_id": "catalog"},
        {"$set": {"node_fields_version": 2}},
    )


def ensure_indexes(backend: MongoBackend) -> None:
    nodes = backend.db.nodes
    nodes.create_index(
        [("parent_id", 1), ("name_key", 1)],
        unique=True,
        partialFilterExpression={"trashed": False},
        name="active_sibling_names",
    )
    # Listing and every sort order of a folder page; children of a parent.
    for field in ("name_key", "size", "upload_date"):
        nodes.create_index(
            [("parent_id", 1), ("trashed", 1), ("kind", 1), (field, 1), ("_id", 1)]
        )
    # Type-filtered pages ("Photos & videos" and so on). Only the default
    # name order gets its own index: size and date filters reuse the kind
    # indexes and skip other types, which keeps free-tier index space down.
    nodes.create_index(
        [
            ("parent_id", 1),
            ("trashed", 1),
            ("group", 1),
            ("name_key", 1),
            ("_id", 1),
        ]
    )
    # Recent: files the owner opened or uploaded, newest activity first.
    nodes.create_index(
        [("active_at", -1), ("_id", -1)],
        partialFilterExpression={"active_at": {"$exists": True}},
        name="recent_activity",
    )
    nodes.create_index("tokens")
    for flag in ("trashed", "starred"):
        nodes.create_index(
            [(flag, 1), ("name_key", 1), ("_id", 1)],
            partialFilterExpression={flag: True},
        )
        for sort in MARKED_SORT_FIELDS:
            for direction, suffix in ((ASCENDING, "asc"), (DESCENDING, "desc")):
                nodes.create_index(
                    [(flag, 1), ("kind", 1), *marked_order(sort, direction)],
                    partialFilterExpression={flag: True},
                    name=f"marked_{flag}_{sort}_{suffix}",
                )
    backend.db.shares.create_index([("created_at", 1), ("_id", 1)])
    backend.db.shares.create_index("token_hash", unique=True)
    backend.db.shares.create_index("node_id")
    backend.db.shares.create_index("expire_at", expireAfterSeconds=0)
    backend.db.share_open_events.create_index("expire_at", expireAfterSeconds=0)
    backend.db.operations.create_index("node_id")
    backend.db.operations.create_index("expire_at", expireAfterSeconds=0)
    backend.db.deletions.create_index("root_id")
    backend.db.deletions.create_index([("intent_id", 1), ("bucket", 1)])
    backend.db.deletions.create_index("state")
    backend.db.deletions.create_index("expire_at", expireAfterSeconds=0)
    backend.db.preparations.create_index("expire_at", expireAfterSeconds=0)
    backend.db.receipts.create_index("purge_at", expireAfterSeconds=0)
