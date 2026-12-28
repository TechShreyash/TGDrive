"""Catalog initialization, node field migrations, and MongoDB index setup."""

from __future__ import annotations

import copy
import logging
import secrets
from collections.abc import Callable
from contextlib import closing
from itertools import islice
from typing import Any

import pymongo
from pymongo import ASCENDING, DESCENDING, IndexModel, UpdateOne
from pymongo.errors import OperationFailure, PyMongoError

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

logger = logging.getLogger(__name__)

# Building an index over a large existing collection takes much longer than any
# other command. Startup waits for it, so it must not stop at the usual limit.
INDEX_BUILD_SECONDS = 3600
# Reading the first batch may scan the whole collection.
SCAN_SECONDS = 600
# Catalogs below this version still carry totals from before the counting of
# separately trashed items was corrected.
TOTALS_VERSION = 1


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
        "totals_version": TOTALS_VERSION,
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
    """Update matching nodes in small transactions; an interrupted run resumes."""
    nodes = backend.db.nodes
    with closing(nodes.find(query, projection)) as cursor:
        rows = iter(cursor)
        while True:
            with pymongo.timeout(SCAN_SECONDS):
                batch = list(islice(rows, BATCH_SIZE))
            if not batch:
                return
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
    _bulk_update(
        backend,
        {"$or": [{"id": {"$exists": True}}, {"fold": {"$exists": True}}]},
        {"_id": 1},
        lambda row: UpdateOne({"_id": row["_id"]}, {"$unset": {"id": "", "fold": ""}}),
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


def recount_totals(backend: MongoBackend, *, session: Any = None) -> dict[str, int]:
    """Drive totals counted from the nodes; memory holds only the folders.

    An item that no folder path reaches is in no listing either, so it is left out.
    """
    totals: dict[str, int] = dict.fromkeys(COUNTER_FIELDS, 0)
    nodes = backend.db.nodes
    # Only the root has no parent. Naming the parent lets MongoDB answer both
    # questions from an index, which is far smaller than the items themselves.
    inside: dict[str, Any] = {"parent_id": {"$gt": ""}}
    fields = {"_id": 1, "parent_id": 1, "trashed": 1}
    with pymongo.timeout(SCAN_SECONDS):
        folders = {
            row["_id"]: (row["parent_id"], bool(row.get("trashed")))
            for row in nodes.find(inside | {"kind": "folder"}, fields, session=session)
        }
    # Whether the contents of each folder are hidden; None if it is unreachable.
    hidden: dict[str | None, bool | None] = {ROOT_ID: False}
    for identity in folders:
        path: list[str] = []
        current: str | None = identity
        while current is not None and current in folders and current not in hidden:
            path.append(current)
            hidden[current] = None  # Ends a loop of folders inside each other.
            current = folders[current][0]
        state = hidden.get(current)
        for folder in reversed(path):
            if state is not None:
                state = state or folders[folder][1]
            hidden[folder] = state
    totals["folders"] = sum(hidden[identity] is False for identity in folders)
    # One row for each folder that holds files, and one more for its trashed ones.
    files = [
        {"$match": inside | {"kind": "file"}},
        {
            "$group": {
                "_id": {"parent_id": "$parent_id", "trashed": "$trashed"},
                "files": {"$sum": 1},
                "bytes": {"$sum": "$size"},
            }
        },
    ]
    with pymongo.timeout(SCAN_SECONDS):
        for row in nodes.aggregate(files, session=session, allowDiskUse=True):
            state = hidden.get(row["_id"]["parent_id"])
            if state is None:
                continue
            trashed = state or bool(row["_id"].get("trashed"))
            totals["trashed_files" if trashed else "files"] += row["files"]
            totals["trashed_bytes" if trashed else "total_bytes"] += row["bytes"]
    return totals


def repair_totals(backend: MongoBackend) -> None:
    """Correct totals that older versions counted wrong, once per drive.

    Only the owner's statistics use them, so a failure never keeps a drive closed.
    """
    try:
        totals = recount_totals(backend)
    except PyMongoError:
        logger.warning("Could not count the drive totals; the next start tries again")
        return
    backend.write(
        backend.db.catalog,
        "update_one",
        {"_id": "catalog"},
        {"$set": {**totals, "totals_version": TOTALS_VERSION}},
    )


def drop_stale_requests(backend: MongoBackend, metadata: dict[str, Any]) -> None:
    """Keep items whose deletion had not begun when an older version took over.

    For that version they were ordinary items in Trash. Once it has changed anything
    they can be in use again, so they must not disappear.
    """
    if not metadata.get("deletion_requests") or (
        metadata.get("deletion_requests_revision") == metadata["revision"]
    ):
        return
    backend.write(
        backend.db.catalog,
        "update_one",
        {"_id": "catalog"},
        {"$unset": {"deletion_requests": "", "deletion_requests_revision": ""}},
    )


def _expiring(field: str = "expire_at") -> IndexModel:
    return IndexModel(field, expireAfterSeconds=0)


def _indexes() -> dict[str, list[IndexModel]]:
    nodes = [
        IndexModel(
            [("parent_id", 1), ("name_key", 1)],
            unique=True,
            partialFilterExpression={"trashed": False},
            name="active_sibling_names",
        ),
        # Listing and every sort order of a folder page; children of a parent.
        *(
            IndexModel(
                [("parent_id", 1), ("trashed", 1), ("kind", 1), (field, 1), ("_id", 1)]
            )
            for field in ("name_key", "size", "upload_date")
        ),
        # Type-filtered pages ("Photos & videos" and so on). Only the default
        # name order gets its own index: size and date filters reuse the kind
        # indexes and skip other types, which keeps free-tier index space down.
        IndexModel(
            [
                ("parent_id", 1),
                ("trashed", 1),
                ("group", 1),
                ("name_key", 1),
                ("_id", 1),
            ]
        ),
        # Recent: files the owner opened or uploaded, newest activity first.
        IndexModel(
            [("active_at", -1), ("_id", -1)],
            partialFilterExpression={"active_at": {"$exists": True}},
            name="recent_activity",
        ),
        IndexModel("tokens"),
        # Names that start with the search text, however common its words are.
        IndexModel("natural_name"),
    ]
    for flag in ("trashed", "starred"):
        nodes.append(
            IndexModel(
                [(flag, 1), ("name_key", 1), ("_id", 1)],
                partialFilterExpression={flag: True},
            )
        )
        nodes.extend(
            IndexModel(
                [(flag, 1), ("kind", 1), *marked_order(sort, direction)],
                partialFilterExpression={flag: True},
                name=f"marked_{flag}_{sort}_{suffix}",
            )
            for sort in MARKED_SORT_FIELDS
            for direction, suffix in ((ASCENDING, "asc"), (DESCENDING, "desc"))
        )
    return {
        "nodes": nodes,
        "shares": [
            IndexModel([("created_at", 1), ("_id", 1)]),
            IndexModel("token_hash", unique=True),
            IndexModel("node_id"),
            _expiring(),
        ],
        "share_open_events": [_expiring()],
        "operations": [IndexModel("node_id"), _expiring()],
        "deletions": [
            IndexModel("root_id"),
            IndexModel([("intent_id", 1), ("bucket", 1)]),
            IndexModel("state"),
            _expiring(),
        ],
        "preparations": [_expiring()],
        "receipts": [_expiring("purge_at")],
        "replica_copies": [IndexModel("message_id")],
    }


def ensure_indexes(backend: MongoBackend) -> None:
    """Create missing indexes, normally with one command for each collection.

    An index that existing rows do not allow is reported and left out. The drive
    works without it: names and links are also checked before every change.
    """
    for name, indexes in _indexes().items():
        collection = backend.db[name]
        try:
            with pymongo.timeout(INDEX_BUILD_SECONDS):
                collection.create_indexes(indexes)
        except OperationFailure:
            for index in indexes:
                try:
                    with pymongo.timeout(INDEX_BUILD_SECONDS):
                        collection.create_indexes([index])
                except OperationFailure as error:
                    logger.error(
                        "Could not build the database index %s.%s (error %s); "
                        "the drive opens without it",
                        name,
                        index.document["name"],
                        error.code,
                    )
