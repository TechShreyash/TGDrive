"""Native MongoDB catalog facade over decomposed internal domains.

No catalog copy lives in process memory; MongoDB caches what is used. Folder
listings, names, search and shares use indexes, ancestry is one ``$graphLookup``
and drive totals are counters updated inside each write transaction. TGDrive
imposes no item-count, depth or snapshot-size limit; MongoDB's storage is the
limit. Writes run in majority transactions fenced by the ownership lease.
"""

from __future__ import annotations

import copy
import secrets
import time
from contextlib import closing, contextmanager
from itertools import batched
from typing import Any

from pymongo import ASCENDING, DESCENDING, UpdateOne

from tgdrive.core.errors import CorruptStoreError, ValidationError
from tgdrive.storage import deletion_batches
from tgdrive.storage.catalog_common import (
    LIGHT_NODE_PROJECTION as _LIGHT,
)
from tgdrive.storage.catalog_common import (
    MAX_CURSOR_LENGTH as MAX_CURSOR_LENGTH,
)
from tgdrive.storage.catalog_common import (
    CatalogGraph,
    decode_cursor,
    encode_cursor,
    expiry_date,
)
from tgdrive.storage.catalog_deletions import CatalogDeletionDomain
from tgdrive.storage.catalog_listings import (
    MARKED_SORT_FIELDS as _MARKED_SORT_FIELDS,
)
from tgdrive.storage.catalog_listings import (
    MAX_SEARCH_MATCHES as MAX_SEARCH_MATCHES,
)
from tgdrive.storage.catalog_listings import (
    CatalogListingsDomain,
    MarkedCounts,
    MarkedOrder,
    MarkedPage,
    MarkedSort,
    MarkedType,
    MarkedView,
    marked_order,
)
from tgdrive.storage.catalog_listings import (
    StaleMarkedCursor as StaleMarkedCursor,
)
from tgdrive.storage.catalog_progress import CatalogProgressDomain
from tgdrive.storage.catalog_session import CatalogSession
from tgdrive.storage.catalog_shares import (
    EXPIRED_SHARE_RETENTION as _EXPIRED_SHARE_RETENTION,
)
from tgdrive.storage.catalog_shares import (
    CatalogShareDomain,
)
from tgdrive.storage.catalog_shares import (
    ShareDenied as ShareDenied,
)
from tgdrive.storage.catalog_shares import (
    SharePasswordRequired as SharePasswordRequired,
)
from tgdrive.storage.catalog_tree import RECORD_RETENTION as _RECORD_RETENTION
from tgdrive.storage.catalog_tree import CatalogTreeDomain
from tgdrive.storage.file_parts import validate_parts, validate_poster, validate_sha256
from tgdrive.storage.mongo import MongoBackend
from tgdrive.storage.portable_catalog import (
    CATALOG_TABLES as _TABLES,
)
from tgdrive.storage.portable_catalog import (
    COUNTER_FIELDS as _COUNTERS,
)
from tgdrive.storage.portable_catalog import (
    GROUPS as GROUPS,
)
from tgdrive.storage.portable_catalog import (
    PortableCatalog,
)
from tgdrive.storage.portable_catalog import (
    catalog_counters as catalog_counters,
)
from tgdrive.storage.portable_catalog import (
    mongo_nodes as mongo_nodes,
)
from tgdrive.storage.portable_catalog import (
    natural_name as _natural_name,
)
from tgdrive.storage.portable_catalog import (
    node_group as _group,
)
from tgdrive.storage.store import (
    _SHARE_UNSET,
    MAX_NAME_LENGTH,
    ROOT_ID,
    SCHEMA_VERSION,
    _strict_int,
    _tokens,
    _validate_channel_id,
    _validate_id,
)

__all__ = [
    "BUCKET_SIZE",
    "GROUPS",
    "MAX_CURSOR_LENGTH",
    "MAX_SEARCH_MATCHES",
    "_EXPIRED_SHARE_RETENTION",
    "_RECORD_RETENTION",
    "MarkedCounts",
    "MarkedOrder",
    "MarkedPage",
    "MarkedSort",
    "MarkedType",
    "MarkedView",
    "MongoStore",
    "ShareDenied",
    "SharePasswordRequired",
    "StaleMarkedCursor",
    "_decode_cursor",
    "_encode_cursor",
    "_expiry_date",
    "_marked_order",
    "catalog_counters",
    "mongo_nodes",
]

_BATCH = 1000
BUCKET_SIZE = deletion_batches.BUCKET_SIZE
_encode_cursor = encode_cursor
_decode_cursor = decode_cursor
_expiry_date = expiry_date
_marked_order = marked_order


class MongoStore:
    backend_name = "mongodb"
    _DEFAULT_EXPIRY = CatalogShareDomain._DEFAULT_EXPIRY

    def __init__(self, backend: MongoBackend):
        self.backend = backend
        metadata = backend.db.catalog.find_one({"_id": "catalog"})
        if metadata is None:
            raise CorruptStoreError(
                "MongoDB has no TGDrive catalog. Open owner recovery to "
                "restore a confirmed backup."
            )
        if metadata.get("schema_version") != SCHEMA_VERSION:
            raise CorruptStoreError(
                "This database uses an unsupported TGDrive catalog version. "
                "TGDrive upgrades 2.0-2.2 drives automatically at startup; "
                "check the startup log for the upgrade error."
            )
        self._catalog_session = CatalogSession(backend, metadata)
        self._catalog_session.find = lambda *args, **kwargs: self._find(*args, **kwargs)
        self._catalog_session.find_one = lambda *args, **kwargs: self._one(
            *args, **kwargs
        )
        self._graph = CatalogGraph(self._catalog_session, batch_size=_BATCH)
        self._graph.chains = lambda *args, **kwargs: self._chains(*args, **kwargs)
        self._shares = CatalogShareDomain(self._catalog_session, self._graph)
        self._shares.authorized_home = lambda *args, **kwargs: self._authorized(
            *args, **kwargs
        )
        self._shares.active_share = lambda *args, **kwargs: self._active_share(
            *args, **kwargs
        )
        self._tree = CatalogTreeDomain(self._catalog_session, self._graph)
        self._listings = CatalogListingsDomain(
            self._catalog_session, self._graph, self._shares
        )
        self._progress = CatalogProgressDomain(self._catalog_session, self._graph)
        self._deletions = CatalogDeletionDomain(
            self._catalog_session, self._graph, self._tree
        )
        try:
            root = backend.db.nodes.find_one({"_id": ROOT_ID}, _LIGHT)
            if (
                root is None
                or root.get("parent_id") is not None
                or root.get("kind") != "folder"
            ):
                raise CorruptStoreError("MongoDB catalog root is missing")
        except (KeyError, TypeError, AttributeError) as error:
            raise CorruptStoreError("Catalog contains a malformed record") from error
        if metadata.get("node_fields_version", 0) < 1:
            self._migrate_node_fields(backend)
        if metadata.get("node_fields_version", 0) < 2:
            self._backfill_natural_names(backend)
        self._indexes(backend)

    def _sync_batch_size(self) -> None:
        self._graph.batch_size = _BATCH

    # ----------------------------------------------------------- lifecycle

    @classmethod
    def create(
        cls,
        backend: MongoBackend,
        *,
        storage_channel: int | None = None,
        initial_settings: list[dict[str, Any]] | None = None,
    ) -> MongoStore:
        cls.initialize_catalog(
            backend,
            storage_channel=storage_channel,
            initial_settings=initial_settings,
        )
        return cls(backend)

    @classmethod
    def initialize_catalog(
        cls,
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
            **dict.fromkeys(_COUNTERS, 0),
        }
        root = PortableCatalog.node_document(ROOT_ID, None, "/", "folder")

        def initialize(session):
            from tgdrive.storage.mongo import database_is_empty

            if initial_settings is not None:
                backend.fence(session)
            if backend.db.catalog.find_one({"_id": "catalog"}, session=session):
                raise FileExistsError("MongoDB already contains a TGDrive catalog")
            clean = (
                database_is_empty(backend, session=session)
                if initial_settings is not None
                else not any(
                    backend.db[name].find_one({}, session=session) for name in _TABLES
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

    @staticmethod
    def _migrate_node_fields(backend):
        nodes = backend.db.nodes
        # Every node used to repeat its ID in "id" and a folded name in "fold";
        # both are derived on read now. Drop them once to save space.
        old_fields = {"$or": [{"id": {"$exists": True}}, {"fold": {"$exists": True}}]}
        if nodes.find_one(old_fields, {"_id": 1}):
            backend.write(
                nodes, "update_many", old_fields, {"$unset": {"id": "", "fold": ""}}
            )
        # Nodes written before the field existed get it once; later writes set it.
        missing = nodes.find({"group": {"$exists": False}}, {"name": 1, "kind": 1})
        with closing(missing):
            for batch in batched(missing, _BATCH, strict=False):
                backend.write(
                    nodes,
                    "bulk_write",
                    [
                        UpdateOne(
                            {"_id": row["_id"]},
                            {"$set": {"group": _group(row["name"], row["kind"])}},
                        )
                        for row in batch
                    ],
                    ordered=False,
                )
        # Search used to keep three-letter pieces ("grams") for mid-word matches;
        # they were most of each file's index space. Drop them once and rebuild
        # the word list, which now also holds numbers without leading zeros.
        old = nodes.find({"grams": {"$exists": True}}, {"name": 1, "parent_id": 1})
        with closing(old):
            for batch in batched(old, _BATCH, strict=False):
                backend.write(
                    nodes,
                    "bulk_write",
                    [
                        UpdateOne(
                            {"_id": row["_id"]},
                            {
                                "$set": {
                                    "tokens": (
                                        _tokens(row["name"])
                                        if row.get("parent_id") is not None
                                        else []
                                    )
                                },
                                "$unset": {"grams": ""},
                            },
                        )
                        for row in batch
                    ],
                    ordered=False,
                )
        if "grams_1" in nodes.index_information():
            nodes.drop_index("grams_1")
        backend.write(
            backend.db.catalog,
            "update_one",
            {"_id": "catalog"},
            {"$set": {"node_fields_version": 1}},
        )

    @staticmethod
    def _backfill_natural_names(backend):
        nodes = backend.db.nodes
        missing = nodes.find({"natural_name": {"$exists": False}}, {"name": 1})
        with closing(missing):
            for batch in batched(missing, _BATCH, strict=False):
                backend.write(
                    nodes,
                    "bulk_write",
                    [
                        UpdateOne(
                            {"_id": row["_id"], "name": row["name"]},
                            {"$set": {"natural_name": _natural_name(row["name"])}},
                        )
                        for row in batch
                    ],
                    ordered=False,
                )
        backend.write(
            backend.db.catalog,
            "update_one",
            {"_id": "catalog"},
            {"$set": {"node_fields_version": 2}},
        )

    @staticmethod
    def _indexes(backend):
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
            for sort in _MARKED_SORT_FIELDS:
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

    def close(self):
        self._catalog_session.close()

    # --------------------------------------------------------- transactions

    @property
    def _session(self):
        return self._catalog_session.session

    @contextmanager
    def _transaction(self, *, write=False, snapshot=False):
        with self._catalog_session.transaction(
            write=write, snapshot=snapshot
        ) as session:
            yield session

    @contextmanager
    def metadata_batch(self):
        with self._transaction(write=True):
            yield

    @property
    def db(self):
        return self.backend.db

    def _find(self, collection, query, projection=None, **options):
        return CatalogSession.find(
            self._catalog_session, collection, query, projection, **options
        )

    def _one(self, collection, query, projection=None) -> dict[str, Any] | None:
        return CatalogSession.find_one(
            self._catalog_session, collection, query, projection
        )

    def _chains(self, identities):
        self._sync_batch_size()
        return CatalogGraph.chains(self._graph, identities)

    def _active_share(self, token):
        return CatalogShareDomain.active_share(self._shares, token)

    def _authorized(self, chain, token, unlock=None):
        return CatalogShareDomain.authorized_home(self._shares, chain, token, unlock)

    def _remove_nodes(self, identities, deadline):
        return self._deletions.remove_nodes(identities, deadline)

    def _active_deletion_roots(self):
        return self._graph.active_deletion_roots()

    # --------------------------------------------------------------- reads

    def cache_metadata_page(self, after_id, source_keys):
        """One small catalog page; return display labels, never access grants."""
        if after_id is not None:
            _validate_id(after_id, allow_root=True)
        wanted = {
            (_strict_int(message_id, "message_id", 1), _strict_int(size, "size", 0))
            for message_id, size in source_keys
        }
        if not wanted:
            return None, {}
        message_ids = sorted({message_id for message_id, _ in wanted})
        projection = {
            "_id": 1,
            "kind": 1,
            "name": 1,
            "message_id": 1,
            "size": 1,
            "poster.message_id": 1,
            "poster.size": 1,
            "parts": {
                "$map": {
                    "input": {
                        "$filter": {
                            "input": {"$ifNull": ["$parts", []]},
                            "as": "part",
                            "cond": {"$in": ["$$part.message_id", message_ids]},
                        }
                    },
                    "as": "part",
                    "in": {"message_id": "$$part.message_id", "size": "$$part.size"},
                }
            },
        }
        matches = {}

        def add(message_id, size, name, purpose):
            if type(message_id) is not int or type(size) is not int:
                return
            key, label = (message_id, size), (name, purpose)
            if key not in wanted:
                return
            matches[key] = (
                label if key not in matches or matches[key] == label else None
            )

        last_id = None
        with self._transaction():
            cursor = (
                self._find(
                    "nodes",
                    {"_id": {"$gt": after_id}} if after_id is not None else {},
                    projection,
                    max_time_ms=2000,
                )
                .sort("_id", ASCENDING)
                .limit(64)
                .batch_size(1)
            )
            try:
                for row in cursor:
                    last_id = row["_id"]
                    name = row.get("name")
                    if (
                        row.get("kind") != "file"
                        or not isinstance(name, str)
                        or not 0 < len(name) <= MAX_NAME_LENGTH
                    ):
                        continue
                    add(row.get("message_id"), row.get("size"), name, "original")
                    for part in row.get("parts") or []:
                        add(part.get("message_id"), part.get("size"), name, "original")
                    if poster := row.get("poster"):
                        add(
                            poster.get("message_id"), poster.get("size"), name, "poster"
                        )
            finally:
                cursor.close()
        return last_id, matches

    @property
    def drive_id(self):
        return self._catalog_session.current_metadata()["drive_id"]

    @property
    def revision(self):
        return self._catalog_session.current_metadata()["revision"]

    @property
    def storage_channel_id(self):
        return self._catalog_session.current_metadata().get("storage_channel_id")

    def bind_storage_channel(self, channel_id):
        channel_id = _validate_channel_id(channel_id)
        with self._transaction(write=True):
            current = self.storage_channel_id
            if current == channel_id:
                return
            if current is not None:
                raise ValidationError(
                    "The drive belongs to a different storage channel"
                )
            self.db.catalog.update_one(
                {"_id": "catalog"},
                {"$set": {"storage_channel_id": channel_id}},
                session=self._session,
            )
            self._catalog_session.bump()

    def has_file_operation(self, operation_id, *, message_id=None):
        _validate_id(operation_id)
        if message_id is not None:
            message_id = _strict_int(message_id, "message_id", 1)
        with self._transaction():
            operation = self._one("operations", {"_id": operation_id})
            if operation is None:
                return False
            if message_id is None:
                return True
            node = self._one("nodes", {"_id": operation["node_id"]}, {"message_id": 1})
            return node is not None and node.get("message_id") == message_id

    def resolve_id(self, item_id):
        _validate_id(item_id, allow_root=True)
        with self._transaction():
            return self._graph.path(item_id)

    def ensure_demo_files(self):
        return self._tree.ensure_demo_files()

    def transfer_location(self, operation_id, destination="/", *, completed=False):
        self._sync_batch_size()
        return self._tree.transfer_location(
            operation_id, destination, completed=completed
        )

    def transfer_locations(self, requests):
        self._sync_batch_size()
        return self._tree.transfer_locations(requests)

    def upload_destination(self, path, *, directory_id=None):
        return self._tree.upload_destination(path, directory_id=directory_id)

    def get_directory(self, path, *, include_trashed=False):
        directory, _ = self._listings.whole_directory(
            path, include_trashed=include_trashed
        )
        return directory

    def get_shared_directory(self, path, token, *, share_unlock=None):
        """Read a legacy listing and its share home in one catalog snapshot."""
        return self._listings.whole_directory(
            path, share_token=token or "", share_unlock=share_unlock
        )

    def list_directory(self, path, *, include_trashed=False):
        return self.get_directory(path, include_trashed=include_trashed)["contents"]

    def list_page(
        self,
        path,
        *,
        offset=0,
        limit=100,
        sort="name",
        order="asc",
        after=None,
        group=None,
        share_token=None,
        share_unlock=None,
        around=None,
    ):
        """One indexed page of a folder; folders first, then the sort field."""
        return self._listings.list_page(
            path,
            offset=offset,
            limit=limit,
            sort=sort,
            order=order,
            after=after,
            group=group,
            share_token=share_token,
            share_unlock=share_unlock,
            around=around,
        )

    def get_file(
        self, path, *, include_trashed=False, share_token=None, share_unlock=None
    ):
        return self._listings.get_file(
            path,
            include_trashed=include_trashed,
            share_token=share_token,
            share_unlock=share_unlock,
        )

    # -------------------------------------------------------------- writes

    def prepare_folder_tree(self, destination, root_name, folders, client_request_id):
        self._sync_batch_size()
        return self._tree.prepare_folder_tree(
            destination, root_name, folders, client_request_id
        )

    def bind_folder_upload(
        self, parent_path: str, metadata: dict[str, Any]
    ) -> tuple[dict[str, str], dict[str, Any]]:
        """Bind a new file receipt to its prepared folder and current parent."""
        return self._tree.bind_folder_upload(parent_path, metadata)

    def rename(self, path, new_name):
        return self._tree.rename(path, new_name)

    def set_trashed(self, path, trashed):
        self._sync_batch_size()
        return self._tree.set_trashed(path, trashed)

    def set_trashed_many(self, paths, trashed):
        self._sync_batch_size()
        return self._tree.set_trashed_many(paths, trashed)

    def list_trash(self, query=""):
        return self.list_marked_page("trash", query)["contents"]

    def list_marked_page(self, view, query="", *, limit=None, after=None):
        return self._listings.list_marked_page(view, query, limit=limit, after=after)

    def marked_counts(
        self,
        view: MarkedView,
        query: str,
        group: MarkedType | None,
        *,
        revision: int | None = None,
    ) -> MarkedCounts:
        return self._listings.marked_counts(view, query, group, revision=revision)

    def sorted_marked_page(
        self,
        view: MarkedView,
        query: str,
        *,
        sort: MarkedSort,
        order: MarkedOrder,
        group: MarkedType | None,
        limit: int,
        after: str | None,
    ) -> MarkedPage:
        return self._listings.sorted_marked_page(
            view,
            query,
            sort=sort,
            order=order,
            group=group,
            limit=limit,
            after=after,
        )

    def set_starred(self, path, starred):
        return self._listings.set_starred(path, starred)

    def list_starred(self, query=""):
        return self.list_marked_page("starred", query)["contents"]

    # ---------------------------------------------------- reading progress

    def video_progress(self, item_id):
        return self._progress.video_progress(item_id)

    def pdf_progress(self, item_id):
        return self._progress.pdf_progress(item_id)

    def video_progress_summaries(self, item_ids):
        return self._progress.video_progress_summaries(item_ids)

    def video_progress_generation(self, item_id):
        return self._progress.generation(item_id)

    def pdf_progress_generation(self, item_id):
        return self._progress.generation(item_id, pdf=True)

    def begin_video_progress(self, item_id, expected_generation):
        return self._progress.begin(item_id, expected_generation, now=time.time)

    def begin_pdf_progress(self, item_id, expected_generation):
        return self._progress.begin(
            item_id, expected_generation, pdf=True, now=time.time
        )

    def save_video_progress(
        self,
        item_id,
        session_id,
        sequence,
        position_seconds,
        duration_seconds,
        *,
        final=False,
    ):
        return self._progress.save(
            item_id,
            session_id,
            sequence,
            (position_seconds, duration_seconds),
            final=final,
            now=time.time,
        )

    def save_pdf_progress(
        self, item_id, session_id, sequence, page_number, page_count, *, final=False
    ):
        return self._progress.save(
            item_id,
            session_id,
            sequence,
            (page_number, page_count),
            pdf=True,
            final=final,
            now=time.time,
        )

    # -------------------------------------------------------------- recent

    def mark_opened(self, item_id):
        """Record that the owner opened a file, for Recent."""
        self._listings.mark_opened(item_id)

    def list_recent(self, *, limit=50, after=None, group=None):
        """Files by latest activity (opened or uploaded), one cursor page."""
        return self._listings.list_recent(limit=limit, after=after, group=group)

    # -------------------------------------------------------------- search

    def search_page(
        self,
        query,
        *,
        offset=0,
        limit=100,
        sort="name",
        order=None,
        include_trashed=False,
    ):
        return self._listings.search_page(
            query,
            offset=offset,
            limit=limit,
            sort=sort,
            order=order,
            include_trashed=include_trashed,
        )

    # ------------------------------------------------------ messages/delete

    def message_ids(self, path, *, include_trashed=False):
        self._sync_batch_size()
        return self._deletions.message_ids(path, include_trashed=include_trashed)

    def delete(self, path):
        self._sync_batch_size()
        return self._deletions.delete(path)

    def move(self, path, destination, *, conflict="keep_both"):
        return self._tree.move(path, destination, conflict=conflict)

    def move_many(self, paths, destination, *, conflict="keep_both"):
        return self._tree.move_many(paths, destination, conflict=conflict)

    # -------------------------------------------------------------- shares

    def create_share(
        self,
        path,
        *,
        expires_at=_DEFAULT_EXPIRY,
        token_factory=None,
        label="",
        replace_existing=False,
        password_hash=None,
    ):
        return self._shares.create_share(
            path,
            expires_at=expires_at,
            token_factory=token_factory,
            label=label,
            replace_existing=replace_existing,
            password_hash=password_hash,
        )

    def list_shares(self, path=None, *, include_expired=False, token_factory=None):
        return self.list_shares_page(
            path, include_expired=include_expired, token_factory=token_factory
        )["shares"]

    def list_shares_page(
        self,
        path=None,
        *,
        include_expired=False,
        token_factory=None,
        limit=None,
        after=None,
    ):
        return self._shares.list_shares_page(
            path,
            include_expired=include_expired,
            token_factory=token_factory,
            limit=limit,
            after=after,
        )

    def update_share(
        self,
        share_id,
        *,
        label=_SHARE_UNSET,
        expires_at=_SHARE_UNSET,
        password_hash=_SHARE_UNSET,
    ):
        return self._shares.update_share(
            share_id,
            label=label,
            expires_at=expires_at,
            password_hash=password_hash,
        )

    def revoke_share(self, share_id):
        return self._shares.revoke_share(share_id)

    def share_password_hash(self, token):
        return self._shares.share_password_hash(token)

    def record_share_open(self, path, token, event_id, *, share_unlock=None):
        return self._shares.record_share_open(
            path, token, event_id, share_unlock=share_unlock
        )

    def authorize_directory(self, path, token, *, share_unlock=None):
        return self._shares.authorize_directory(path, token, share_unlock=share_unlock)

    def authorize_file(self, path, token, *, share_unlock=None):
        return self._shares.authorize_file(path, token, share_unlock=share_unlock)

    # ----------------------------------------------------------- deletions

    def validate_deletion(self, path):
        return self._deletions.validate_deletion(path)

    def begin_deletion(self, path, *, channel_id=None):
        self._sync_batch_size()
        return self._deletions.begin_deletion(
            path, channel_id=channel_id, bucket_size=BUCKET_SIZE
        )

    def deletion_intent(self, identity, *, include_completed=False):
        return self._deletions.deletion_intent(
            identity, include_completed=include_completed
        )

    def pending_deletions(self):
        return self._deletions.pending_deletions()

    def confirm_deletion_messages(self, intent_id, message_ids):
        return self._deletions.confirm_deletion_messages(intent_id, message_ids)

    def fail_deletion(self, intent_id, error):
        return self._deletions.fail_deletion(intent_id, error)

    def finish_deletion(self, intent_id, *, return_messages=True):
        """Forget a trashed subtree while retaining its Telegram documents."""
        self._sync_batch_size()
        return self._deletions.finish_deletion(
            intent_id,
            return_messages=return_messages,
            remove_nodes=self._remove_nodes,
        )

    # ------------------------------------------------------ export / stats

    def export(self):
        """Whole portable catalog, read in one snapshot transaction."""

        def read(session):
            return PortableCatalog.from_records(
                self.db.catalog.find_one({"_id": "catalog"}, session=session),
                *(list(self.db[name].find({}, session=session)) for name in _TABLES),
            )

        if self._session is not None:
            return read(self._session)
        return self.backend.transaction(read)

    def statistics(self):
        metadata = (
            self._one("catalog", {"_id": "catalog"})
            if self._session is not None
            else self.db.catalog.find_one({"_id": "catalog"})
        )
        if metadata is None:
            raise CorruptStoreError("MongoDB catalog metadata is missing")
        return {name: metadata.get(name, 0) for name in _COUNTERS}

    def add_file(
        self,
        parent_path: str,
        name: str,
        message_id: int,
        size: int,
        *,
        operation_id: str | None = None,
        keep_both: bool = False,
        parts: list[dict[str, Any]] | None = None,
        sha256: str | None = None,
        poster: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if type(keep_both) is not bool:
            raise ValidationError("keep_both must be a boolean")
        message_id = _strict_int(message_id, "message_id", 1)
        size = _strict_int(size, "size")
        sha256 = validate_sha256(sha256)
        if parts is not None:
            parts = validate_parts(parts, size=size, message_id=message_id)
        poster = validate_poster(poster, message_id=message_id, parts=parts)
        return self._tree.add(
            parent_path,
            name,
            message_id,
            size,
            operation_id,
            keep_both,
            parts,
            sha256,
            poster,
        )

    def create_folder(self, parent_path: str, name: str) -> dict[str, Any]:
        return self._tree.add(parent_path, name, None)
