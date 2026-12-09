"""Native MongoDB catalog: every read and write is a MongoDB query.

No catalog copy lives in process memory; MongoDB caches what is used. Folder
listings, names, search and shares use indexes, ancestry is one ``$graphLookup``
and drive totals are counters updated inside each write transaction. TGDrive
imposes no item-count, depth or snapshot-size limit; MongoDB's storage is the
limit. Writes run in majority transactions fenced by the ownership lease.
"""

from __future__ import annotations

import base64
import copy
import hashlib
import hmac
import json
import mimetypes
import re
import secrets
import threading
import time
import unicodedata
from collections import Counter
from contextlib import ExitStack, closing, contextmanager
from datetime import UTC, datetime, timedelta
from itertools import batched, chain, islice
from typing import Any, Literal, TypedDict

from pymongo import ASCENDING, DESCENDING, UpdateOne

from tgdrive.core.errors import (
    CorruptStoreError,
    DriveError,
    DuplicateNameError,
    InvalidPathError,
    NotDirectoryError,
    NotFileError,
    NotFoundError,
    RootMutationError,
    TrashedItemError,
    UnsupportedSchemaError,
    ValidationError,
)
from tgdrive.storage.deletion_batches import (
    BUCKET_SIZE,
    batch_id,
    batched_count,
    bucket_messages,
    deletion_plan,
    node_messages,
    validate_batch,
)
from tgdrive.storage.demo_files import DEMO_FILES_ID, DEMO_FILES_NAME, check_ids
from tgdrive.storage.file_parts import validate_parts, validate_poster, validate_sha256
from tgdrive.storage.mongo import DatabaseUnavailable, MongoBackend
from tgdrive.storage.store import (
    _SHARE_UNSET,
    MAX_NAME_LENGTH,
    MAX_SEARCH_RESULTS,
    ROOT_ID,
    SCHEMA_VERSION,
    FolderTreeConflictError,
    FolderUploadDestinationError,
    _FileNode,
    _fold,
    _folder_manifest,
    _FolderNode,
    _join_path,
    _manifest_json,
    _name_key,
    _normalize_name,
    _normalize_path,
    _number,
    _parent_path,
    _parse_node,
    _share_label,
    _strict_int,
    _tokens,
    _utc_now,
    _validate_channel_id,
    _validate_file_rename,
    _validate_id,
    _validate_path,
    _validate_share_hashes,
    _validate_timestamp,
    _validate_tree,
)

_TABLES = ("nodes", "shares", "operations", "deletions", "preparations")
# Finished bookkeeping and expired links are removed by MongoDB TTL indexes.
_RECORD_RETENTION = timedelta(days=7)
_EXPIRED_SHARE_RETENTION = timedelta(days=30)
_SHARE_OPEN_RETRY_WINDOW = timedelta(days=1)
_COUNTERS = ("files", "folders", "total_bytes", "trashed_files", "trashed_bytes")
_BATCH = 1000
# File type groups for listing filters; the web UI's chips use the same
# extension lists (website/src/shared/components.tsx FILE_ICON_GROUPS).
_GROUP_EXTENSIONS = {
    "media": "mp4 mkv webm mov avi wmv m4v 3gp ts png jpg jpeg gif webp avif heic svg",
    "audio": "mp3 wav ogg flac m4a",
    "docs": "pdf epub cbz cbr txt md doc docx csv xlsx xls ods ppt pptx odp",
}
_EXTENSION_GROUP = {
    extension: group
    for group, extensions in _GROUP_EXTENSIONS.items()
    for extension in extensions.split()
}
GROUPS = ("folder", "media", "docs", "audio", "other")


def _group(name, kind):
    if kind == "folder":
        return "folder"
    return _EXTENSION_GROUP.get(name.rsplit(".", 1)[-1].lower(), "other")


_LIGHT = {"parts": 0, "poster": 0, "tokens": 0}
# Search ranks at most this many matches; broader queries are told to narrow.
MAX_SEARCH_MATCHES = 1000
# 255 characters, up to three case-folded characters each and JSON escapes.
MAX_CURSOR_LENGTH = 16384


def _ordered_words(name, patterns):
    position = 0
    for pattern in patterns:
        match = pattern.search(name, position)
        if match is None:
            return False
        position = match.end()
    return True


def _activity_now():
    # MongoDB keeps dates to the millisecond; match it so values round-trip.
    now = datetime.now(UTC)
    return now.replace(microsecond=now.microsecond // 1000 * 1000)


def _expiry_date(timestamp):
    return datetime.fromisoformat(timestamp.replace("Z", "+00:00"))


def mongo_nodes(catalog):
    """MongoDB node documents (with search keys) for a portable catalog."""
    stack = [(catalog["root"], None)]
    rows = []
    while stack:
        node, parent = stack.pop()
        values = {
            key: copy.deepcopy(node[key])
            for key in (
                "upload_date",
                "trashed",
                "starred",
                "message_id",
                "size",
                "parts",
                "sha256",
                "poster",
            )
            if key in node
        }
        values["part_count"] = len(node.get("parts") or [None])
        rows.append(
            MongoStore._node(node["id"], parent, node["name"], node["type"], **values)
        )
        if node["type"] == "folder":
            stack.extend((child, node["id"]) for child in node["children"].values())
    return rows


def catalog_counters(catalog):
    """Drive totals for a portable catalog: visible versus inside Trash."""
    totals = dict.fromkeys(_COUNTERS, 0)
    stack = [(catalog["root"], False)]
    while stack:
        node, hidden = stack.pop()
        hidden = hidden or node["trashed"]
        if node["type"] == "file":
            totals["trashed_files" if hidden else "files"] += 1
            totals["trashed_bytes" if hidden else "total_bytes"] += node["size"]
        else:
            if node["id"] != ROOT_ID and not hidden:
                totals["folders"] += 1
            stack.extend((child, hidden) for child in node["children"].values())
    return totals


MarkedView = Literal["starred", "trash"]
MarkedSort = Literal["name", "size", "date"]
MarkedOrder = Literal["asc", "desc"]
MarkedType = Literal["folder", "media", "docs", "audio", "other"]


class MarkedPage(TypedDict):
    contents: dict[str, dict[str, Any]]
    next_cursor: str | None
    revision: int


class MarkedCounts(TypedDict):
    total: int
    type_counts: dict[str, int]


class StaleMarkedCursor(DriveError):
    """The owner must begin a new sorted listing after a catalog change."""


_MARKED_SORT_FIELDS = {"name": "natural_name", "size": "size", "date": "upload_date"}


def _natural_name(name):
    # Give each digit run a length prefix so lexicographic index order is numeric.
    def number(match):
        digits = "".join(str(unicodedata.decimal(char)) for char in match[0])
        digits = digits.lstrip("0") or "0"
        return f"0{len(digits):04d}{digits}"

    return re.sub(r"\d+", number, _fold(name))


def _marked_order(sort, direction):
    if sort == "name":
        return [("natural_name", direction), ("_id", ASCENDING)]
    return [
        (_MARKED_SORT_FIELDS[sort], direction),
        ("natural_name", ASCENDING),
        ("_id", ASCENDING),
    ]


def _marked_after(ordering, key):
    terms = []
    equal = {}
    for (field, direction), value in zip(ordering, key, strict=True):
        operator = "$gt" if direction == ASCENDING else "$lt"
        terms.append(equal | {field: {operator: value}})
        equal[field] = value
    return {"$or": terms}


def _encode_cursor(sort, position):
    raw = json.dumps([sort, *position], separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _decode_cursor(value, sort):
    """Validate a client cursor; its values reach MongoDB queries."""
    try:
        if not isinstance(value, str) or len(value) > MAX_CURSOR_LENGTH:
            raise ValueError
        raw = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
        cursor_sort, kind, key, identity = json.loads(raw)
    except ValueError, TypeError:
        raise ValidationError("Invalid cursor") from None
    expected = int if sort == "size" else str
    if (
        cursor_sort != sort
        or type(kind) is not str
        or kind not in {"folder", "file"}
        or type(key) is not expected
        or type(identity) is not str
    ):
        raise ValidationError("Invalid cursor")
    _validate_id(identity)
    if isinstance(key, int):
        if not 0 <= key < 2**63:
            raise ValidationError("Invalid cursor size")
    else:
        if sort in {"name", "starred", "trash"} and len(key) > 3 * MAX_NAME_LENGTH:
            raise ValidationError("Invalid cursor name")
        if sort == "type":
            _validate_id(key)
        if sort in {"date", "shares"}:
            try:
                _validate_timestamp(key)
            except OverflowError:
                raise ValidationError("Invalid cursor date") from None
    return kind, key, identity


class ShareDenied(PermissionError):
    """A share token does not cover the requested folder."""


class SharePasswordRequired(PermissionError):
    """A valid, in-scope share needs a current password unlock."""


def _validate_share_password_hash(value):
    from argon2 import Type, extract_parameters
    from argon2.exceptions import InvalidHashError

    if not isinstance(value, str) or len(value) > 255:
        raise ValidationError("Invalid share password hash")
    try:
        parameters = extract_parameters(value)
    except (InvalidHashError, ValueError) as exc:
        raise ValidationError("Invalid share password hash") from exc
    if (
        parameters.type is not Type.ID
        or not 19456 <= parameters.memory_cost <= 65536
        or not 2 <= parameters.time_cost <= 4
        or not 1 <= parameters.parallelism <= 4
    ):
        raise ValidationError("Unsupported share password hash")


class MongoStore:
    backend_name = "mongodb"
    _DEFAULT_EXPIRY = object()

    def __init__(self, backend: MongoBackend):
        self.backend = backend
        self._lock = threading.RLock()
        self._local = threading.local()
        self._closed = False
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
        self._metadata = metadata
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
        root = cls._node(ROOT_ID, None, "/", "folder")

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
            nodes.update_many(old_fields, {"$unset": {"id": "", "fold": ""}})
        # Nodes written before the field existed get it once; later writes set it.
        missing = nodes.find({"group": {"$exists": False}}, {"name": 1, "kind": 1})
        batch = []
        for row in missing:
            group = _group(row["name"], row["kind"])
            batch.append(UpdateOne({"_id": row["_id"]}, {"$set": {"group": group}}))
            if len(batch) == _BATCH:
                nodes.bulk_write(batch, ordered=False)
                batch = []
        if batch:
            nodes.bulk_write(batch, ordered=False)
        # Search used to keep three-letter pieces ("grams") for mid-word matches;
        # they were most of each file's index space. Drop them once and rebuild
        # the word list, which now also holds numbers without leading zeros.
        old = nodes.find({"grams": {"$exists": True}}, {"name": 1, "parent_id": 1})
        batch = []
        for row in old:
            tokens = _tokens(row["name"]) if row.get("parent_id") is not None else []
            batch.append(
                UpdateOne(
                    {"_id": row["_id"]},
                    {"$set": {"tokens": tokens}, "$unset": {"grams": ""}},
                )
            )
            if len(batch) == _BATCH:
                nodes.bulk_write(batch, ordered=False)
                batch = []
        if batch:
            nodes.bulk_write(batch, ordered=False)
        if "grams_1" in nodes.index_information():
            nodes.drop_index("grams_1")
        backend.db.catalog.update_one(
            {"_id": "catalog"}, {"$set": {"node_fields_version": 1}}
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
        nodes.create_index(
            [("trashed", 1), ("name_key", 1)],
            partialFilterExpression={"trashed": True},
            name="trash_roots",
        )
        nodes.create_index(
            [("starred", 1), ("name_key", 1)],
            partialFilterExpression={"starred": True},
            name="starred_items",
        )
        for flag in ("trashed", "starred"):
            nodes.create_index(
                [(flag, 1), ("name_key", 1), ("_id", 1)],
                partialFilterExpression={flag: True},
            )
            for sort in _MARKED_SORT_FIELDS:
                for direction, suffix in ((ASCENDING, "asc"), (DESCENDING, "desc")):
                    nodes.create_index(
                        [(flag, 1), ("kind", 1), *_marked_order(sort, direction)],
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

    @staticmethod
    def _node(identity, parent, name, kind, **values):
        return {
            "_id": identity,
            "parent_id": parent,
            "name": name,
            "name_key": _name_key(name),
            "natural_name": _natural_name(name),
            "tokens": _tokens(name) if parent is not None else [],
            "kind": kind,
            "group": _group(name, kind),
            "trashed": False,
            "upload_date": _utc_now(),
            "size": 0,
            "message_id": None,
            "part_count": 1,
            "sha256": None,
            **values,
        }

    @staticmethod
    def _names(name, kind):
        return {
            "name": name,
            "name_key": _name_key(name),
            "natural_name": _natural_name(name),
            "tokens": _tokens(name),
            "group": _group(name, kind),
        }

    def close(self):
        self._closed = True

    # --------------------------------------------------------- transactions

    @property
    def _session(self):
        return getattr(self._local, "session", None)

    @contextmanager
    def _transaction(self, *, write=False, snapshot=False):
        if self._closed:
            raise DatabaseUnavailable("The catalog is closed")
        if self._session is not None:
            # Nested work joins the open transaction; a failure aborts all of it.
            yield self._session
            return
        if not write:
            if snapshot:
                with self.backend.client.start_session(snapshot=True) as session:
                    self._local.session = session
                    try:
                        yield session
                    finally:
                        self._local.session = None
            else:
                yield None
            return
        with self._lock:
            self.backend.check_owner()
            with self.backend.session_transaction() as session:
                self._local.session = session
                self._local.changed = False
                try:
                    yield session
                    if self._local.changed:
                        self.backend.fence(session)
                except BaseException:
                    self._local.metadata = None
                    raise
                finally:
                    self._local.session = None
            # Publish the committed counters only after MongoDB acknowledged them.
            if getattr(self._local, "metadata", None):
                self._metadata = self._local.metadata
            self._local.metadata = None

    @contextmanager
    def metadata_batch(self):
        with self._transaction(write=True):
            yield

    @property
    def db(self):
        return self.backend.db

    def _bump(self, **counters):
        changes = {"revision": 1, "backed_up_revision": 1}
        if not self._local.changed:
            changes["generation"] = 1  # Once per committing transaction.
        for name, value in counters.items():
            if value:
                changes[name] = value
        # One round trip updates the totals and returns them for publishing.
        self._local.metadata = self.db.catalog.find_one_and_update(
            {"_id": "catalog"},
            {"$inc": changes},
            session=self._session,
            return_document=True,
        )
        self._local.changed = True

    def _find(self, collection, query, projection=None, **options):
        return self.db[collection].find(
            query, projection, session=self._session, **options
        )

    def _one(self, collection, query, projection=None) -> dict[str, Any] | None:
        return self.db[collection].find_one(query, projection, session=self._session)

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

    def _current(self) -> dict[str, Any]:
        metadata = (
            self._one("catalog", {"_id": "catalog"})
            if self._session is not None
            else self._metadata
        )
        if metadata is None:
            raise CorruptStoreError("MongoDB catalog metadata is missing")
        return metadata

    @property
    def drive_id(self):
        return self._current()["drive_id"]

    @property
    def revision(self):
        return self._current()["revision"]

    @property
    def storage_channel_id(self):
        return self._current().get("storage_channel_id")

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
            self._bump()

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

    def _get(self, identity, *, full=False) -> dict[str, Any] | None:
        return self._one("nodes", {"_id": identity}, None if full else _LIGHT)

    def _ancestors(
        self, identity, *, full=False, share_hash=None
    ) -> list[dict[str, Any]]:
        """Root-first chain ending at ``identity`` in one MongoDB round trip."""
        stages = [
            {"$match": {"_id": identity}},
            {
                "$graphLookup": {
                    "from": "nodes",
                    "startWith": "$parent_id",
                    "connectFromField": "parent_id",
                    "connectToField": "_id",
                    "as": "up",
                    "depthField": "depth",
                }
            },
            {
                "$project": {
                    "tokens": 0,
                    "up.tokens": 0,
                    "up.parts": 0,
                    "up.poster": 0,
                    **({} if full else {"parts": 0, "poster": 0}),
                }
            },
        ]
        if share_hash is not None:
            stages.append(
                {
                    "$lookup": {
                        "from": "shares",
                        "pipeline": [
                            {"$match": {"token_hash": share_hash}},
                            {
                                "$project": {
                                    "_id": 0,
                                    "node_id": 1,
                                    "expires_at": 1,
                                    "password_hash": 1,  # nosec B105
                                }
                            },
                        ],
                        "as": "requested_share",
                    }
                }
            )
        rows = list(self.db.nodes.aggregate(stages, session=self._session))
        if not rows:
            raise NotFoundError("Item not found")
        node = rows[0]
        node["_full"] = full
        up = sorted(node.pop("up"), key=lambda row: -row["depth"])
        chain = [*up, node]
        if chain[0]["_id"] != ROOT_ID or any(
            chain[index]["parent_id"] != chain[index - 1]["_id"]
            for index in range(1, len(chain))
        ):
            raise CorruptStoreError("Invalid catalog ancestry")
        return chain

    @staticmethod
    def _chain_path(chain):
        return "/" + "/".join(row["_id"] for row in chain[1:])

    def _resolve(
        self, path, *, full=False, share_hash=None
    ) -> tuple[dict[str, Any], str, list[dict[str, Any]]]:
        parts, path = _normalize_path(path)
        if not parts:
            root = self._get(ROOT_ID, full=full)
            if root is None:
                raise CorruptStoreError("MongoDB catalog root is missing")
            return root, "/", [root]
        chain = self._ancestors(parts[-1], full=full, share_hash=share_hash)
        # "/<id>" addresses an item at any depth, so URLs stay short however
        # deep the folder is. A longer path must be the item's exact ID chain;
        # a stale prefix means it moved.
        if len(parts) > 1 and tuple(row["_id"] for row in chain[1:]) != parts:
            if any(row["kind"] != "folder" for row in chain[:-1]):
                raise NotDirectoryError("A path component is not a folder")
            raise NotFoundError("Item not found")
        return chain[-1], self._chain_path(chain), chain

    def _path(self, identity):
        if identity == ROOT_ID:
            return "/"
        return self._chain_path(self._ancestors(identity))

    def resolve_id(self, item_id):
        _validate_id(item_id, allow_root=True)
        with self._transaction():
            return self._path(item_id)

    def _children(self, parent_ids, projection=None):
        for start in range(0, len(parent_ids), _BATCH):
            yield from self._find(
                "nodes",
                {"parent_id": {"$in": parent_ids[start : start + _BATCH]}},
                projection or {"_id": 1, "kind": 1},
            )

    def _walk(self, identity, projection=None):
        """Every descendant in bounded batches; memory holds one level of folders."""
        level = [identity]
        while level:
            following = []
            for row in self._children(level, projection):
                yield row
                if row["kind"] == "folder":
                    following.append(row["_id"])
            level = following

    def _contains(self, ancestor, identity):
        """True when ``identity`` is ``ancestor`` or inside it (one lookup)."""
        if ancestor == identity:
            return True
        try:
            return any(row["_id"] == ancestor for row in self._ancestors(identity))
        except NotFoundError:
            return False

    def _active_deletion_roots(self):
        return [
            row["root_id"]
            for row in self._find(
                "deletions",
                {"state": {"$in": ["pending", "failed"]}},
                {"root_id": 1},
            )
        ]

    def _mutable(self, chain, *, descendants=False):
        self._demo_mutable(chain, descendants=descendants)
        roots = set(self._active_deletion_roots())
        if not roots:
            return
        if roots.intersection(row["_id"] for row in chain) or (
            descendants
            and any(self._contains(chain[-1]["_id"], root) for root in roots)
        ):
            raise ValidationError("Item is pending permanent deletion")

    def _demo_mutable(self, chain, *, descendants=False):
        from tgdrive.storage.demo_files import restricted_writes

        if not restricted_writes.get():
            return
        check_ids(row["_id"] for row in chain)
        if descendants and self._contains(chain[-1]["_id"], DEMO_FILES_ID):
            check_ids([DEMO_FILES_ID])

    def ensure_demo_files(self):
        with self._transaction(write=True):
            node = self._get(DEMO_FILES_ID)
            if node is not None:
                if node["kind"] != "folder":
                    raise ValidationError(
                        "The reserved Demo Files identity is not a folder"
                    )
                return self._record(node, self._path(DEMO_FILES_ID))
            if not self._unique(ROOT_ID, DEMO_FILES_NAME):
                raise DuplicateNameError(
                    "A different item named Demo Files already exists. "
                    "Disable demo mode and rename that item before enabling it again."
                )
            self._mutable(self._resolve("/")[2])
            node = self._node(DEMO_FILES_ID, ROOT_ID, DEMO_FILES_NAME, "folder")
            self.db.nodes.insert_one(node, session=self._session)
            self._bump(folders=1)
            return self._record(node, "/" + DEMO_FILES_ID)

    def _unique(self, parent, name, exclude=""):
        query = {
            "parent_id": parent,
            "name_key": _name_key(name),
            "trashed": False,
        }
        if exclude:
            query["_id"] = {"$ne": exclude}
        return self._one("nodes", query, {"_id": 1}) is None

    def _available(self, parent, name, kind, exclude=""):
        if self._unique(parent, name, exclude):
            return name
        from pathlib import Path

        suffix = Path(name).suffix if kind == "file" else ""
        stem = name[: -len(suffix)] if suffix else name
        # One indexed query for every "stem (n)" sibling instead of a probe per n.
        prefix = _name_key(stem[: MAX_NAME_LENGTH - 12])
        query = {
            "parent_id": parent,
            "trashed": False,
            "name_key": {"$regex": "^" + re.escape(prefix)},
        }
        if exclude:
            query["_id"] = {"$ne": exclude}
        taken = {row["name_key"] for row in self._find("nodes", query, {"name_key": 1})}
        index = 1
        while True:
            label = f" ({index})"
            # A cut extension may end in whitespace, which names cannot.
            ending = suffix[: MAX_NAME_LENGTH - len(label) - 1].rstrip()
            value = stem[: MAX_NAME_LENGTH - len(label) - len(ending)] + label + ending
            if _name_key(value) not in taken:
                return value
            index += 1

    def _file(self, node, path):
        # Light reads omit parts/poster; load them only when a file is returned.
        if "tokens" not in node and not node.get("_full"):
            node = self._get(node["_id"], full=True) or node
        result = self._record(node, path, message=True)
        if node.get("parts"):
            result["parts"] = copy.deepcopy(node["parts"])
        if node.get("poster"):
            result["poster"] = copy.deepcopy(node["poster"])
        return result

    def transfer_location(self, operation_id, destination="/", *, completed=False):
        """Resolve committed upload identities against current MongoDB state."""
        if operation_id is not None:
            _validate_id(operation_id)
        with self._transaction():
            operation = (
                self._one("operations", {"_id": operation_id})
                if operation_id is not None
                else None
            )
            if operation is not None:
                chain = self._ancestors(operation["node_id"])
            elif completed:
                raise NotFoundError("Uploaded item is unavailable")
            else:
                parts, _ = _normalize_path(destination)
                chain = self._ancestors(parts[-1] if parts else ROOT_ID)
            self._visible(chain)
            from tgdrive.transfers.transfer_locations import location_record

            return location_record(
                chain[-1], self._chain_path(chain), chain, stored=operation is not None
            )

    def transfer_locations(self, requests):
        """Resolve one response's locations from fresh, bounded catalog batches."""
        from tgdrive.transfers.transfer_locations import location_record

        result = []
        with self._transaction(snapshot=True):
            for start in range(0, len(requests), _BATCH):
                batch = requests[start : start + _BATCH]
                identities = {
                    identity for identity, _, _ in batch if identity is not None
                }
                for identity in identities:
                    _validate_id(identity)
                operations = (
                    {
                        row["_id"]: row["node_id"]
                        for row in self._find(
                            "operations",
                            {"_id": {"$in": sorted(identities)}},
                            {"_id": 1, "node_id": 1},
                        ).batch_size(_BATCH)
                    }
                    if identities
                    else {}
                )
                targets = []
                for identity, destination, completed in batch:
                    try:
                        stored = identity in operations
                        if stored:
                            target = operations[identity]
                        elif completed:
                            raise NotFoundError("Uploaded item is unavailable")
                        else:
                            parts, _ = _normalize_path(destination)
                            target = parts[-1] if parts else ROOT_ID
                        _validate_id(target, allow_root=True)
                        targets.append((target, stored))
                    except DriveError as error:
                        targets.append(error.with_traceback(None))
                chains = self._chains(
                    {target[0] for target in targets if isinstance(target, tuple)}
                )
                for target in targets:
                    if isinstance(target, DriveError):
                        result.append(target)
                        continue
                    identity, stored = target
                    try:
                        chain = chains.get(identity)
                        if chain is None:
                            raise NotFoundError("Item not found")
                        self._visible(chain)
                        result.append(
                            location_record(
                                chain[-1], self._chain_path(chain), chain, stored=stored
                            )
                        )
                    except DriveError as error:
                        result.append(error.with_traceback(None))
        return result

    def upload_destination(self, path, *, directory_id=None):
        with self._transaction():
            if directory_id is not None:
                _validate_id(directory_id, allow_root=True)
                path = "/" if directory_id == ROOT_ID else "/" + directory_id
            node, path, chain = self._resolve(path)
            if node["kind"] != "folder":
                raise NotDirectoryError("Upload destination must be a folder")
            self._visible(chain)
            self._mutable(chain)
            return {"id": node["_id"], "path": path}

    def _listing_folder(
        self, path, *, include_trashed=False, share_token=None, share_unlock=None
    ):
        node, path, chain = self._resolve(path)
        if node["kind"] != "folder":
            raise NotDirectoryError("Not a directory")
        self._visible(chain, include_trashed)
        home = None
        if share_token is not None:
            home = self._authorized(chain, share_token, share_unlock)
            if home is None:
                raise ShareDenied("Invalid share link")
        return node, path, chain, home

    def _listing_item(self, row, path, *, shared):
        item = self._record(row, path)
        if shared:
            item.pop("starred", None)
        return item

    def _listing_folder_record(self, node, path, chain, home):
        record = self._listing_item(node, path, shared=home is not None)
        trail = [
            {
                "id": row["_id"],
                "name": row["name"],
                "path": self._chain_path(chain[: i + 1]),
            }
            for i, row in enumerate(chain)
        ]
        if home is not None:
            home_id = home.rstrip("/").rsplit("/", 1)[-1] or ROOT_ID
            ids = [crumb["id"] for crumb in trail]
            trail = trail[ids.index(home_id) :] if home_id in ids else []
        record["breadcrumbs"] = trail
        return record

    def _whole_directory(
        self, path, *, include_trashed=False, share_token=None, share_unlock=None
    ):
        with self._transaction(snapshot=share_token is not None):
            node, path, chain, home = self._listing_folder(
                path,
                include_trashed=include_trashed,
                share_token=share_token,
                share_unlock=share_unlock,
            )
            result = self._listing_folder_record(node, path, chain, home)
            query = {"parent_id": node["_id"]}
            if not include_trashed:
                query["trashed"] = False
            result["contents"] = {
                row["_id"]: self._listing_item(
                    row, _join_path(path, row["_id"]), shared=home is not None
                )
                for row in self._find("nodes", query, _LIGHT).sort("name_key", 1)
            }
            return result, home

    def get_directory(self, path, *, include_trashed=False):
        directory, _ = self._whole_directory(path, include_trashed=include_trashed)
        return directory

    def get_shared_directory(self, path, token, *, share_unlock=None):
        """Read a legacy listing and its share home in one catalog snapshot."""
        return self._whole_directory(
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
        """One indexed page of a folder; folders first, then the sort field.

        ``after`` is the ``next_cursor`` of the previous page. It continues from
        the last item's index position, so deep pages cost the same as the
        first; ``offset`` still works but skips index entries one by one.
        ``group`` keeps one file type (see ``GROUPS``). With ``share_token`` the
        folder must be inside that share; ``share_home`` then names the shared
        folder so callers can hide everything above it.
        ``around`` is a child's ID: the page then starts at that child and
        ``index`` gives its position under this sort and filter. Pages that do
        not continue a cursor also return ``folder`` (the getDirectory record
        with breadcrumbs, trimmed to the share for shared listings).
        """
        fields = {
            "name": "name_key",
            "size": "size",
            "date": "upload_date",
            "type": "_id",
        }
        if sort not in fields or order not in {"asc", "desc"}:
            raise ValidationError("Invalid sort")
        if type(offset) is not int or offset < 0 or type(limit) is not int or limit < 1:
            raise ValidationError("Invalid pagination")
        if group is not None and group not in GROUPS:
            raise ValidationError("Invalid type filter")
        field = fields[sort]
        start = None if after is None else _decode_cursor(after, sort)
        if sum((start is not None, bool(offset), around is not None)) > 1:
            raise ValidationError("Use only one of offset, cursor or around")
        if around is not None:
            _validate_id(around)
        with self._transaction(snapshot=share_token is not None):
            node, path, chain, home = self._listing_folder(
                path, share_token=share_token, share_unlock=share_unlock
            )
            direction = ASCENDING if order == "asc" else DESCENDING
            beyond = "$gt" if order == "asc" else "$lt"
            # The tie-break follows the sort direction so one index serves both.
            ordering = [(field, direction)]
            if field != "_id":
                ordering.append(("_id", direction))
            query = {"parent_id": node["_id"], "trashed": False}
            if group is not None:
                # One group is one kind, so folders-first ordering still holds.
                query["group"] = group
            # Both counts in one round trip; the $match uses the listing index.
            counts = {
                row["_id"]: row["n"]
                for row in self.db.nodes.aggregate(
                    [
                        {"$match": query},
                        {"$group": {"_id": "$kind", "n": {"$sum": 1}}},
                    ],
                    session=self._session,
                )
            }
            folders = counts.get("folder", 0)
            total = sum(counts.values())

            before = "$lt" if beyond == "$gt" else "$gt"

            def after_row(kind, value, identity, *, earlier=False, inclusive=False):
                """Rows after (or ``earlier``: before) a position in page order."""
                operator = before if earlier else beyond
                id_operator = operator + "e" if inclusive else operator
                rest = dict(query, kind=kind)
                if field == "_id":
                    rest["_id"] = {id_operator: identity}
                else:
                    rest["$or"] = [
                        {field: {operator: value}},
                        {field: value, "_id": {id_operator: identity}},
                    ]
                return rest

            index = None
            if around is not None:
                target = self._one(
                    "nodes", dict(query, _id=around), {"kind": 1, field: 1}
                )
                if target is None:
                    raise NotFoundError("Item not found in this folder")
                start = (target["kind"], target[field], target["_id"])
                index = self.db.nodes.count_documents(
                    after_row(*start, earlier=True), session=self._session
                ) + (folders if target["kind"] == "file" else 0)

            items, last = [], None
            kinds = ("folder", "file")
            if start is not None:
                kinds = kinds[kinds.index(start[0]) :]
            for kind in kinds:
                if len(items) >= limit:
                    break
                if not counts.get(kind):
                    continue  # Known empty: skip the round trip.
                if start is not None and kind == start[0]:
                    # ``around`` starts at the target itself, a cursor after it.
                    selection = after_row(*start, inclusive=around is not None)
                    skip = 0
                else:
                    selection = dict(query, kind=kind)
                    skip = 0 if start is not None else offset
                    if kind == "file" and start is None:
                        skip = max(0, offset - folders)
                    elif kind == "folder" and offset >= folders:
                        continue
                cursor = (
                    self._find("nodes", selection, _LIGHT)
                    .sort(ordering)
                    .skip(skip)
                    .limit(limit - len(items))
                )
                for row in cursor:
                    items.append(
                        self._listing_item(
                            row, _join_path(path, row["_id"]), shared=home is not None
                        )
                    )
                    last = row
            following = None
            if last is not None and len(items) == limit:
                position = (last["kind"], last[field], last["_id"])
                if start is None:
                    # Offset paging knows its position, so no extra lookup.
                    more = offset + len(items) < total
                else:
                    more = self._one("nodes", after_row(*position), {"_id": 1}) or (
                        last["kind"] == "folder" and total > folders
                    )
                if more:
                    following = _encode_cursor(sort, position)
            result = {
                "items": items,
                "total": total,
                "offset": offset,
                "next_cursor": following,
            }
            if index is not None:
                result["index"] = index
            if after is None:
                result["folder"] = self._listing_folder_record(node, path, chain, home)
            if home is not None:
                result["share_home"] = home
            return result

    def get_file(
        self, path, *, include_trashed=False, share_token=None, share_unlock=None
    ):
        share_hash = self._share_hash(share_token)
        with self._transaction(snapshot=share_hash is not None):
            node, path, chain = self._resolve(path, full=True, share_hash=share_hash)
            if node["kind"] != "file":
                raise NotFileError("Not a file")
            if share_token is not None:
                matches = (
                    node.pop("requested_share", []) if share_hash is not None else []
                )
                share = self._unexpired_share(matches[0]) if len(matches) == 1 else None
                if (
                    self._hidden(chain)
                    or self._check_share_scope(chain, share, share_unlock) is None
                ):
                    raise ShareDenied("Invalid share link")
            self._visible(chain, include_trashed)
            return self._file(node, path)

    # -------------------------------------------------------------- writes

    def _subtree_totals(self, identity):
        """Files, folders and bytes under a node, including the node itself."""
        node = self._get(identity)
        if node is None:
            raise NotFoundError("Catalog item is unavailable")
        files = int(node["kind"] == "file")
        folders = int(node["kind"] == "folder")
        size = node["size"] if files else 0
        if folders:
            for row in self._walk(identity, {"_id": 1, "kind": 1, "size": 1}):
                if row["kind"] == "file":
                    files += 1
                    size += row["size"]
                else:
                    folders += 1
        return files, folders, size

    def _hidden(self, chain):
        return any(row["trashed"] for row in chain)

    def _add(
        self,
        parent_path,
        name,
        message_id,
        size=0,
        operation_id=None,
        keep_both=False,
        parts=None,
        sha256=None,
        poster=None,
    ):
        name = _normalize_name(name)
        if operation_id is not None:
            _validate_id(operation_id)
        with self._transaction(write=True):
            if operation_id is not None:
                previous = self._one("operations", {"_id": operation_id})
                if previous is not None:
                    node = self._get(previous["node_id"], full=True)
                    if node is None:
                        raise ValidationError(
                            "This operation's file was already deleted"
                        )
                    result = self._file(node, self._path(node["_id"]))
                    if (
                        node["message_id"] != message_id
                        or node["size"] != size
                        or result.get("parts") != parts
                        or result.get("sha256") != sha256
                        or result.get("poster") != poster
                    ):
                        raise ValidationError(
                            "Operation already committed different media"
                        )
                    return result
            parent, parent_path, chain = self._resolve(parent_path)
            if parent["kind"] != "folder":
                raise NotDirectoryError("Destination must be a folder")
            self._visible(chain)
            self._mutable(chain)
            kind = "folder" if message_id is None else "file"
            if keep_both:
                name = self._available(parent["_id"], name, kind)
            elif not self._unique(parent["_id"], name):
                raise DuplicateNameError("An item with this name already exists")
            identity = secrets.token_urlsafe(16)
            row = self._node(
                identity,
                parent["_id"],
                name,
                kind,
                message_id=message_id,
                size=size,
                sha256=sha256,
                part_count=len(parts) if parts else 1,
            )
            if parts:
                row["parts"] = copy.deepcopy(parts)
            if poster:
                row["poster"] = copy.deepcopy(poster)
            if kind == "file":
                row["active_at"] = _activity_now()  # Shows in Recent.
            self.db.nodes.insert_one(row, session=self._session)
            if operation_id is not None:
                self.db.operations.insert_one(
                    {
                        "_id": operation_id,
                        "operation_id": operation_id,
                        "node_id": identity,
                    },
                    session=self._session,
                )
            if kind == "file":
                self._bump(files=1, total_bytes=size)
            else:
                self._bump(folders=1)
            path = _join_path(parent_path, identity)
            return (
                self._file(row, path)
                if message_id is not None
                else self._record(row, path)
            )

    def prepare_folder_tree(self, destination, root_name, folders, client_request_id):
        manifest = _folder_manifest(destination, root_name, folders)
        request_id = _validate_id(client_request_id)
        if len(request_id) < 16:
            raise ValidationError(
                "Folder request id must contain at least 16 characters"
            )
        fingerprint = hashlib.sha256(_manifest_json(manifest).encode()).hexdigest()
        with self._transaction(write=True):
            prior = self._one("preparations", {"_id": request_id})
            if prior:
                if not hmac.compare_digest(prior["fingerprint"], fingerprint):
                    raise FolderTreeConflictError("Folder request id was already used")
                result = prior["result"]
                mapping = {}
                try:
                    for relative, path in result["folders"].items():
                        identity = path.rsplit("/", 1)[-1]
                        node, current_path, chain = self._resolve("/" + identity)
                        self._visible(chain)
                        self._mutable(chain)
                        parent_id = _parent_path(path).rsplit("/", 1)[-1] or ROOT_ID
                        expected = (
                            relative.rsplit("/", 1)[-1]
                            if relative
                            else result["root"]["name"]
                        )
                        if (
                            node["kind"] != "folder"
                            or node["name"] != expected
                            or node["parent_id"] != parent_id
                        ):
                            raise ValidationError("Prepared folder changed")
                        mapping[relative] = current_path
                except (
                    NotFoundError,
                    NotDirectoryError,
                    ValidationError,
                    TrashedItemError,
                ):
                    raise FolderTreeConflictError(
                        "The prepared folder tree changed"
                    ) from None
                return {
                    "root": result["root"] | {"path": _parent_path(mapping[""])},
                    "folders": mapping,
                }
            parent = self.upload_destination(manifest["destination"])
            root_name = self._available(parent["id"], manifest["root_name"], "folder")
            mapping, rows, root = {}, [], None
            for segments in [[], *manifest["folders"]]:
                parent_path = (
                    mapping["/".join(segments[:-1])] if segments else parent["path"]
                )
                parent_id = (
                    parent_path.rsplit("/", 1)[-1] if parent_path != "/" else ROOT_ID
                )
                identity = secrets.token_urlsafe(16)
                node = self._node(
                    identity,
                    parent_id,
                    segments[-1] if segments else root_name,
                    "folder",
                    folder_preparation_root_id=rows[0]["_id"] if rows else identity,
                )
                rows.append(node)
                mapping["/".join(segments)] = _join_path(parent_path, identity)
                if not segments:
                    root = self._record(node, mapping[""])
            for start in range(0, len(rows), _BATCH):
                self.db.nodes.insert_many(
                    rows[start : start + _BATCH], session=self._session
                )
            result = {"root": root, "folders": mapping}
            self.db.preparations.insert_one(
                {
                    "_id": request_id,
                    "request_id": request_id,
                    "fingerprint": fingerprint,
                    "manifest": manifest,
                    "result": result,
                    "created_at": _utc_now(),
                    "expire_at": datetime.now(UTC) + _RECORD_RETENTION,
                },
                session=self._session,
            )
            self._bump(folders=len(rows))
            return copy.deepcopy(result)

    def bind_folder_upload(
        self, parent_path: str, metadata: dict[str, Any]
    ) -> tuple[dict[str, str], dict[str, Any]]:
        """Bind a new file receipt to its prepared folder and current parent."""
        root_parts, root_path = _normalize_path(metadata["root_path"])
        if not root_parts:
            raise FolderUploadDestinationError(
                "A folder upload requires a non-root folder"
            )
        root_id = root_parts[-1]
        parent_parts, parent_path = _normalize_path(parent_path)
        with self._transaction(snapshot=True):
            prepared = self._one(
                "preparations", {"_id": metadata["id"]}, {"result.root": 1}
            )
            if prepared is not None:
                root = prepared["result"]["root"]
                if root["id"] != root_id:
                    raise FolderUploadDestinationError(
                        "The folder upload does not match its prepared root"
                    )
                metadata = metadata | {
                    "name": root["name"],
                    "created_at": datetime.fromisoformat(
                        root["upload_date"]
                    ).timestamp(),
                }

            # The browser may still hold paths from before an ancestor moved.
            current_root = self.upload_destination(root_path, directory_id=root_id)
            parent = self.upload_destination(
                parent_path,
                directory_id=parent_parts[-1] if parent_parts else ROOT_ID,
            )
            root_path, parent_path = current_root["path"], parent["path"]
            if parent_path != root_path and not parent_path.startswith(root_path + "/"):
                raise FolderUploadDestinationError(
                    "The file is outside its folder upload"
                )
            if prepared is not None and parent["id"] != root_id:
                member = self._one(
                    "nodes", {"_id": parent["id"]}, {"folder_preparation_root_id": 1}
                )
                if (member or {}).get("folder_preparation_root_id") != root_id:
                    # Older or imported catalog rows can lack the fast membership check.
                    saved = self._one(
                        "preparations",
                        {"_id": metadata["id"]},
                        {"result.folders": 1},
                    )
                    assert saved is not None  # Same snapshot as the preparation above.
                    if not any(
                        path.rsplit("/", 1)[-1] == parent["id"]
                        for path in saved["result"]["folders"].values()
                    ):
                        raise FolderUploadDestinationError(
                            "The file is outside its prepared folder upload"
                        )
            return parent, metadata | {"root_path": root_path}

    def rename(self, path, new_name):
        name = _normalize_name(new_name)
        with self._transaction(write=True):
            node, path, chain = self._resolve(path)
            if node["_id"] == ROOT_ID:
                raise RootMutationError("The root folder cannot be renamed")
            self._demo_mutable(chain, descendants=True)
            self._mutable(chain)
            if node["kind"] == "file":
                _validate_file_rename(node["name"], name)
            if not node["trashed"] and not self._unique(
                node["parent_id"], name, node["_id"]
            ):
                raise DuplicateNameError("An item with this name already exists")
            if node["name"] != name:
                self.db.nodes.update_one(
                    {"_id": node["_id"]},
                    {"$set": self._names(name, node["kind"])},
                    session=self._session,
                )
                node.update(self._names(name, node["kind"]))
                self._bump()
            return self._record(node, path)

    def _revoke_under(self, identity):
        """Revoke subtree links without scanning a large unrelated share catalog."""
        with closing(self._walk(identity)) as descendants:
            identities = chain((identity,), (row["_id"] for row in descendants))
            first = list(islice(identities, _BATCH + 1))
            if len(first) > _BATCH:
                with closing(
                    self._find("shares", {}, {"node_id": 1}).limit(_BATCH + 1)
                ) as cursor:
                    shares = list(cursor)
                if len(shares) <= _BATCH:
                    chains = self._chains({row["node_id"] for row in shares})
                    removed = [
                        row["_id"]
                        for row in shares
                        if any(
                            ancestor["_id"] == identity
                            for ancestor in chains.get(row["node_id"], ())
                        )
                    ]
                    if removed:
                        self.db.shares.delete_many(
                            {"_id": {"$in": removed}}, session=self._session
                        )
                    return
            for batch in batched(chain(first, identities), _BATCH, strict=False):
                self.db.shares.delete_many(
                    {"node_id": {"$in": list(batch)}}, session=self._session
                )

    def set_trashed(self, path, trashed):
        with self._transaction(write=True):
            return self._set_trashed(path, trashed)

    def set_trashed_many(self, paths, trashed):
        with self._transaction(write=True):
            return [self._set_trashed(path, trashed) for path in paths]

    def _set_trashed(self, path, trashed):
        if type(trashed) is not bool:
            raise ValidationError("trashed must be a boolean")
        node, path, chain = self._resolve(path)
        if node["_id"] == ROOT_ID:
            raise RootMutationError("The root folder cannot be trashed")
        self._mutable(chain, descendants=True)
        if not trashed:
            self._visible(chain[:-1])
        if node["trashed"] != trashed:
            name = (
                node["name"]
                if trashed
                else self._available(
                    node["parent_id"], node["name"], node["kind"], node["_id"]
                )
            )
            # Only the selected item changes; descendants are hidden through it.
            self.db.nodes.update_one(
                {"_id": node["_id"]},
                {"$set": {"trashed": trashed, **self._names(name, node["kind"])}},
                session=self._session,
            )
            node.update(trashed=trashed, **self._names(name, node["kind"]))
            counters = {}
            if not self._hidden(chain[:-1]):
                files, folders, size = self._subtree_totals(node["_id"])
                sign = 1 if trashed else -1
                counters = {
                    "files": -sign * files,
                    "total_bytes": -sign * size,
                    "folders": -sign * folders,
                    "trashed_files": sign * files,
                    "trashed_bytes": sign * size,
                }
            # Restoring an older catalog item must not revive any stale links.
            self._revoke_under(node["_id"])
            self._bump(**counters)
        return self._record(node, path)

    def _listed(self, node, chain):
        return self._record(node, self._chain_path(chain)) | {
            "parent_names": [item["name"] for item in chain[1:-1]]
        }

    def list_trash(self, query=""):
        return self.list_marked_page("trash", query)["contents"]

    @staticmethod
    def _listing_filter(query, field, view, after):
        if after is not None:
            _, key, identity = _decode_cursor(after, view)
            return query | {
                "$or": [
                    {field: {"$gt": key}},
                    {field: key, "_id": {"$gt": identity}},
                ]
            }
        return query

    def list_marked_page(self, view, query="", *, limit=None, after=None):
        flag = {"starred": "starred", "trash": "trashed"}[view]
        if not isinstance(query, str) or len(query) > MAX_NAME_LENGTH:
            raise ValidationError("Invalid listing search")
        if limit is not None and (type(limit) is not int or not 1 <= limit <= 500):
            raise ValidationError("Invalid listing page size")
        needle = _fold(query.strip())
        filters = self._listing_filter({flag: True}, "name_key", view, after)
        with self._transaction(snapshot=True):
            contents = {}
            last = None
            deleting = self._marked_deletions(view)
            with closing(
                self._marked_matches(
                    view, needle, filters, deleting, [("name_key", 1), ("_id", 1)]
                )
            ) as matches:
                for node, parents in matches:
                    if limit is not None and len(contents) == limit:
                        return {"contents": contents, "next_cursor": last}
                    contents[node["_id"]] = self._listed(node, [*parents, node])
                    last = _encode_cursor(view, ("file", node["name_key"], node["_id"]))
            return {"contents": contents, "next_cursor": None}

    def _marked_deletions(self, view):
        if view != "trash":
            return set()
        return {
            row["root_id"]
            for row in self._find("deletions", {"state": "pending"}, {"root_id": 1})
        }

    def _marked_matches(
        self, view, needle, filters, deleting, ordering=(), *, count=False
    ):
        projection = (
            {field: 1 for field in ("name", "parent_id", "trashed", "group")}
            if count
            else _LIGHT
        )
        cursor = self._find("nodes", filters, projection).batch_size(100)
        if ordering:
            cursor = cursor.sort(ordering)
        with closing(cursor):
            for batch in batched(cursor, 100, strict=False):
                matches = [
                    node
                    for node in batch
                    if node["_id"] != ROOT_ID
                    and node["_id"] not in deleting
                    and needle in _fold(node["name"])
                ]
                chains = self._chains({node["parent_id"] for node in matches})
                for node in matches:
                    parents = chains.get(node["parent_id"])
                    if parents is None:
                        raise CorruptStoreError("Invalid catalog ancestry")
                    if not self._hidden(parents) and not (
                        view == "starred" and node["trashed"]
                    ):
                        yield node, parents

    def marked_counts(
        self,
        view: MarkedView,
        query: str,
        group: MarkedType | None,
        *,
        revision: int | None = None,
    ) -> MarkedCounts:
        flag = "starred" if view == "starred" else "trashed"
        with self._transaction(snapshot=True):
            if revision is not None and self.revision != revision:
                raise StaleMarkedCursor
            deleting = self._marked_deletions(view)
            with closing(
                self._marked_matches(
                    view, _fold(query.strip()), {flag: True}, deleting, count=True
                )
            ) as matches:
                counts = Counter(node["group"] for node, _ in matches)
        return {
            "total": sum(counts.values()) if group is None else counts[group],
            "type_counts": dict(counts),
        }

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
        flag = "starred" if view == "starred" else "trashed"
        needle = _fold(query.strip())
        direction = ASCENDING if order == "asc" else DESCENDING
        ordering = _marked_order(sort, direction)
        scope = hashlib.sha256(
            json.dumps([view, needle, sort, order, group, limit]).encode()
        ).hexdigest()
        position = None
        cursor_revision = None
        if after is not None:
            kind, raw_key, identity = _decode_cursor(after, scope)
            try:
                if not isinstance(raw_key, str):
                    raise ValueError
                key = json.loads(raw_key)
                if type(key) is not list:
                    raise ValueError
                if len(key) == len(ordering) - 1:
                    # Sorted cursors issued before revision checks also need a refresh.
                    raise StaleMarkedCursor
                if len(key) != len(ordering) or type(key[0]) is not int:
                    raise ValueError
                cursor_revision = key.pop(0)
                if type(key[-1]) is not str:
                    raise ValueError
                key[-1] = _natural_name(_normalize_name(key[-1]))
                if sort == "size":
                    if type(key[0]) is not int or not 0 <= key[0] < 2**63:
                        raise ValueError
                elif sort == "date":
                    _validate_timestamp(key[0])
            except ValueError, OverflowError, RecursionError:
                raise ValidationError("Invalid cursor") from None
            position = (kind, [*key, identity])

        filters: dict[str, bool | MarkedType] = {flag: True}
        if group is not None:
            filters["group"] = group
        contents = {}
        last = None
        with self._transaction(snapshot=True):
            revision = self.revision
            if cursor_revision is not None and cursor_revision != revision:
                raise StaleMarkedCursor
            deleting = self._marked_deletions(view)
            kinds = (
                ("file",) if position and position[0] == "file" else ("folder", "file")
            )
            for kind in kinds:
                section = filters | {"kind": kind}
                if position and position[0] == kind:
                    section |= _marked_after(ordering, position[1])
                with closing(
                    self._marked_matches(view, needle, section, deleting, ordering)
                ) as matches:
                    for node, parents in matches:
                        if len(contents) == limit:
                            return {
                                "contents": contents,
                                "next_cursor": last,
                                "revision": revision,
                            }
                        identity = node["_id"]
                        contents[identity] = self._listed(node, [*parents, node])
                        # Use the source name to bound the cursor size.
                        key = [node["name"]]
                        if sort != "name":
                            key.insert(0, node[ordering[0][0]])
                        raw_key = json.dumps(
                            [revision, *key], ensure_ascii=False, separators=(",", ":")
                        )
                        last = _encode_cursor(scope, (kind, raw_key, identity))
            return {"contents": contents, "next_cursor": None, "revision": revision}

    def set_starred(self, path, starred):
        if type(starred) is not bool:
            raise ValidationError("starred must be a boolean")
        with self._transaction(write=True):
            node, path, chain = self._resolve(path)
            if node["_id"] == ROOT_ID:
                raise RootMutationError("the drive root cannot be starred")
            self._mutable(chain)
            self._visible(chain)
            if bool(node.get("starred", False)) != starred:
                change = (
                    {"$set": {"starred": True}}
                    if starred
                    else {"$unset": {"starred": ""}}
                )
                self.db.nodes.update_one(
                    {"_id": node["_id"]}, change, session=self._session
                )
                if starred:
                    node["starred"] = True
                else:
                    node.pop("starred", None)
                self._bump()
            return self._record(node, path)

    def list_starred(self, query=""):
        return self.list_marked_page("starred", query)["contents"]

    # ---------------------------------------------------- reading progress

    def _progress_node(self, item_id, *, pdf=False, write=False):
        from tgdrive.storage.pdf_progress import validate_pdf_state
        from tgdrive.storage.video_progress import validate_video_state

        _validate_id(item_id)
        node, _path, chain = self._resolve("/" + item_id)
        if node["kind"] != "file":
            raise NotFileError("Not a file")
        self._visible(chain)
        if write:
            self._mutable(chain)
        (validate_pdf_state if pdf else validate_video_state)(node)
        return node

    def video_progress(self, item_id):
        with self._transaction(snapshot=True):
            return copy.deepcopy(self._progress_node(item_id).get("video_progress"))

    def pdf_progress(self, item_id):
        with self._transaction(snapshot=True):
            return copy.deepcopy(
                self._progress_node(item_id, pdf=True).get("pdf_progress")
            )

    def video_progress_summaries(self, item_ids):
        from tgdrive.storage.video_progress import (
            MAX_SUMMARY_FILES,
            validate_video_state,
        )

        if not isinstance(item_ids, list) or len(item_ids) > MAX_SUMMARY_FILES:
            raise ValidationError("Request at most 128 video progress summaries")
        for identity in item_ids:
            _validate_id(identity, allow_root=True)
        if not item_ids:
            return {}
        with self._transaction(snapshot=True):
            nodes = [
                row
                for row in self._find(
                    "nodes",
                    {
                        "_id": {"$in": sorted(set(item_ids))},
                        "kind": "file",
                        "video_progress": {"$exists": True},
                    },
                    {"_id": 1, "kind": 1, "name": 1, "video_progress": 1},
                ).batch_size(MAX_SUMMARY_FILES)
                if (mimetypes.guess_type(row["name"])[0] or "").startswith("video/")
            ]
            chains = self._chains({row["_id"] for row in nodes})
            result = {}
            for node in nodes:
                chain = chains.get(node["_id"])
                if chain is None or self._hidden(chain):
                    continue
                validate_video_state(node)
                result[node["_id"]] = copy.deepcopy(node["video_progress"])
            return result

    @staticmethod
    def _writer_generation(writer):
        return (
            hashlib.sha256(writer["id"].encode("ascii")).hexdigest() if writer else None
        )

    def video_progress_generation(self, item_id):
        with self._transaction(snapshot=True):
            node = self._progress_node(item_id)
            return self._writer_generation(node.get("video_progress_session"))

    def pdf_progress_generation(self, item_id):
        with self._transaction(snapshot=True):
            node = self._progress_node(item_id, pdf=True)
            return self._writer_generation(node.get("pdf_progress_session"))

    def begin_video_progress(self, item_id, expected_generation):
        return self._begin_progress(item_id, expected_generation)

    def begin_pdf_progress(self, item_id, expected_generation):
        return self._begin_progress(item_id, expected_generation, pdf=True)

    def _begin_progress(self, item_id, expected_generation, *, pdf=False):
        from tgdrive.storage.pdf_progress import PdfProgressError, validate_pdf_state
        from tgdrive.storage.video_progress import (
            VideoProgressError,
            validate_video_state,
        )

        field = "pdf_progress" if pdf else "video_progress"
        session_field = field + "_session"
        label = "PDF" if pdf else "video"
        error_type = PdfProgressError if pdf else VideoProgressError
        with self._transaction(write=True):
            node = self._progress_node(item_id, pdf=pdf, write=True)
            previous = node.get(session_field)
            if self._writer_generation(previous) != expected_generation:
                raise error_type(
                    f"Another {label} reader took over progress. Reopen this file.",
                    code=f"{label.upper()}_PROGRESS_SESSION_CHANGED",
                )
            writer = {
                "id": secrets.token_urlsafe(24),
                "sequence": 0,
                "started_at": time.time(),
                "saved_at": None,
                "closed": False,
            }
            (validate_pdf_state if pdf else validate_video_state)(
                node | {session_field: writer}
            )
            self.backend.fence(self._session)
            result = self.db.nodes.update_one(
                {"_id": item_id, "kind": "file"},
                {"$set": {session_field: writer}},
                session=self._session,
            )
            if result.matched_count != 1:
                raise error_type(
                    f"The {label} file changed; reopen it.",
                    code=f"{label.upper()}_PROGRESS_SESSION_CHANGED",
                )
            return {
                "session_id": writer["id"],
                "generation": self._writer_generation(writer),
                "progress": copy.deepcopy(node.get(field)),
            }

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
        return self._save_progress(
            item_id,
            session_id,
            sequence,
            (position_seconds, duration_seconds),
            final=final,
        )

    def save_pdf_progress(
        self, item_id, session_id, sequence, page_number, page_count, *, final=False
    ):
        return self._save_progress(
            item_id,
            session_id,
            sequence,
            (page_number, page_count),
            pdf=True,
            final=final,
        )

    def _save_progress(
        self, item_id, session_id, sequence, values, *, pdf=False, final=False
    ):
        from tgdrive.storage.pdf_progress import PdfProgressError, page_record
        from tgdrive.storage.video_progress import (
            SAVE_INTERVAL_SECONDS,
            VideoProgressError,
            check_interval,
            check_writer,
            position_record,
        )

        field = "pdf_progress" if pdf else "video_progress"
        session_field = field + "_session"
        label = "PDF" if pdf else "video"
        activity = "reading" if pdf else "playback"
        error_type = PdfProgressError if pdf else VideoProgressError
        check_writer(session_id, sequence, final, label=label)
        with self._transaction(write=True):
            node = self._progress_node(item_id, pdf=pdf, write=True)
            writer = node.get(session_field)
            if writer is None or writer["id"] != session_id:
                raise error_type(
                    f"Another {activity} session is now the writer.",
                    code=f"{label.upper()}_PROGRESS_SESSION_CHANGED",
                )
            now = time.time()
            progress = (page_record if pdf else position_record)(
                values[0], values[1], now
            )
            previous = node.get(field)
            if sequence <= writer["sequence"]:
                if (
                    sequence == writer["sequence"]
                    and previous is not None
                    and all(
                        previous[key] == value
                        for key, value in progress.items()
                        if key != "updated_at"
                    )
                    and writer["closed"] == final
                ):
                    return copy.deepcopy(previous)
                raise error_type(
                    f"A newer {label} position is already saved.",
                    code=f"{label.upper()}_PROGRESS_SEQUENCE_STALE",
                )
            if writer["closed"]:
                raise error_type(
                    f"This {activity} writer is closed; start a new session.",
                    code=f"{label.upper()}_PROGRESS_SESSION_CHANGED",
                )
            if not final:
                check_interval(
                    writer["saved_at"],
                    now,
                    SAVE_INTERVAL_SECONDS,
                    error_type=error_type,
                    label=label,
                )
            self.backend.fence(self._session)
            result = self.db.nodes.update_one(
                {
                    "_id": item_id,
                    "kind": "file",
                    session_field + ".id": session_id,
                    session_field + ".sequence": writer["sequence"],
                },
                {
                    "$set": {
                        field: progress,
                        session_field: writer
                        | {"sequence": sequence, "saved_at": now, "closed": final},
                    }
                },
                session=self._session,
            )
            if result.matched_count != 1:
                raise error_type(
                    f"Another {activity} session is now the writer.",
                    code=f"{label.upper()}_PROGRESS_SESSION_CHANGED",
                )
            return progress

    # -------------------------------------------------------------- recent

    def mark_opened(self, item_id):
        """Record that the owner opened a file, for Recent.

        Not a catalog change: it never bumps the drive revision. Callers
        throttle it (see ``RECENT_WRITE_SECONDS`` in the web app).
        """
        _validate_id(item_id)
        if self._closed:
            raise DatabaseUnavailable("The catalog is closed")
        self.backend.check_owner()
        self.backend.write(
            self.db.nodes,
            "update_one",
            {"_id": item_id, "kind": "file"},
            {"$set": {"active_at": _activity_now()}},
        )

    def list_recent(self, *, limit=50, after=None, group=None):
        """Files by latest activity (opened or uploaded), one cursor page."""
        if type(limit) is not int or limit not in (25, 50, 100):
            raise ValidationError("Results per page must be 25, 50 or 100")
        if group is not None and group not in GROUPS:
            raise ValidationError("Invalid type filter")
        query = {"active_at": {"$exists": True}, "trashed": False, "kind": "file"}
        if group is not None:
            query["group"] = group
        if after is not None:
            try:
                if not isinstance(after, str) or len(after) > 256:
                    raise ValueError
                raw = base64.urlsafe_b64decode(after + "=" * (-len(after) % 4))
                stamp, identity = json.loads(raw)
                if type(stamp) is not str or type(identity) is not str:
                    raise ValueError
                moment = datetime.fromisoformat(stamp)
            except ValueError, TypeError:
                raise ValidationError("Invalid cursor") from None
            query["$or"] = [
                {"active_at": {"$lt": moment}},
                {"active_at": moment, "_id": {"$lt": identity}},
            ]
        items, last = [], None
        with self._transaction():
            cursor = iter(
                self._find("nodes", query, _LIGHT).sort(
                    [("active_at", -1), ("_id", -1)]
                )
            )
            # Files inside trashed folders are skipped, so read in batches until
            # the page is full; each batch's folder paths come from one query.
            while len(items) < limit:
                batch = []
                for row in cursor:
                    batch.append(row)
                    if len(batch) == limit:
                        break
                if not batch:
                    break
                chains = self._chains({node["parent_id"] for node in batch})
                for node in batch:
                    last = node
                    chain = chains.get(node["parent_id"])
                    if chain is None or any(item["trashed"] for item in chain):
                        continue
                    record = self._record(
                        node, _join_path(self._chain_path(chain), node["_id"])
                    )
                    record["parent_names"] = [item["name"] for item in chain[1:]]
                    record["active_at"] = (
                        node["active_at"].isoformat().replace("+00:00", "Z")
                    )
                    items.append(record)
                    if len(items) == limit:
                        break
                if len(batch) < limit:
                    break
            following = None
            if len(items) == limit and last is not None:
                position = [last["active_at"].isoformat(), last["_id"]]
                following = (
                    base64.urlsafe_b64encode(json.dumps(position).encode())
                    .decode()
                    .rstrip("=")
                )
                probe = dict(query)
                probe["$or"] = [
                    {"active_at": {"$lt": last["active_at"]}},
                    {"active_at": last["active_at"], "_id": {"$lt": last["_id"]}},
                ]
                if self._one("nodes", probe, {"_id": 1}) is None:
                    following = None
            return {"items": items, "next_cursor": following}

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
        if not isinstance(query, str):
            raise ValidationError("Search query must be a string")
        query = unicodedata.normalize("NFC", query).strip()
        if (
            not query
            or len(query) > MAX_NAME_LENGTH
            or any(unicodedata.category(c) in {"Cc", "Cs"} for c in query)
        ):
            raise ValidationError("Search query is empty, too long or invalid")
        if (
            type(offset) is not int
            or offset < 0
            or type(limit) is not int
            or not 1 <= limit <= MAX_SEARCH_RESULTS
            or type(include_trashed) is not bool
            or sort not in {"name", "date", "size"}
            or (
                order is not None
                and (not isinstance(order, str) or order not in {"asc", "desc"})
            )
        ):
            raise ValidationError("Invalid search pagination or sort")
        folded = _fold(query)
        words = [word for word in re.split(r"[\W_]+", folded) if word]
        clauses = []
        if not words:
            # Only punctuation (for example "%"): a literal match on the name.
            # No letters to fold, so a case-insensitive name match is exact.
            clauses.append({"name": {"$regex": re.escape(query), "$options": "i"}})
        for word in dict.fromkeys(words):
            # Words match the start of a word in the name; numbers also match
            # without leading zeros, so "3" finds "- 03" and "1080" finds "1080p".
            number = _number(word)
            if number is None:
                clauses.append({"tokens": {"$regex": "^" + re.escape(word)}})
            elif len(word) >= 3:
                options: list[dict[str, Any]] = [{"tokens": number}]
                options.append({"tokens": {"$regex": "^" + re.escape(word)}})
                clauses.append({"$or": options})
            else:
                clauses.append({"tokens": number})
        order_patterns = (
            [
                re.compile(
                    r"(?<!\d)0*" + re.escape(numeric_word)
                    if (numeric_word := _number(word))
                    else r"(?<![^\W_])" + re.escape(word)
                )
                for word in words
            ]
            if len(words) > 1
            else []
        )
        direction = order or ("asc" if sort == "name" else "desc")
        with self._transaction(snapshot=True):
            projection = {
                "_id": 1,
                "name_key": 1,
                "kind": 1,
                "size": 1,
                "upload_date": 1,
                "parent_id": 1,
                "name": 1,
                "trashed": 1,
                "tokens": 1,
            }
            # Deterministic bounded candidates; relevance is local to this set.
            candidate_query = {"$and": clauses, "_id": {"$ne": ROOT_ID}}
            if not include_trashed:
                candidate_query["trashed"] = False
            candidates = list(
                self._find("nodes", candidate_query, projection)
                .sort("_id", 1)
                .limit(MAX_SEARCH_MATCHES + 1)
            )
            capped = len(candidates) > MAX_SEARCH_MATCHES
            candidates = [
                node
                for node in candidates[:MAX_SEARCH_MATCHES]
                if node["_id"] != ROOT_ID
            ]
            # One query for every parent folder chain, however many folders match.
            chains = self._chains({node["parent_id"] for node in candidates})
            found = []
            for node in candidates:
                chain = chains.get(node["parent_id"])
                if chain is None:
                    continue
                if not include_trashed and (
                    node["trashed"] or any(row["trashed"] for row in chain)
                ):
                    continue
                fold, tokens = _fold(node["name"]), node["tokens"]
                stem = fold.rsplit(".", 1)[0] if node["kind"] == "file" else fold
                whole = all(
                    word in tokens or (_number(word) or word) in tokens
                    for word in words
                )
                ordered = _ordered_words(fold, order_patterns)
                rank = (
                    0
                    if folded in (fold, stem)
                    # A name starting with the query only outranks other
                    # whole-word matches when it starts with whole words too.
                    else 1
                    if whole and fold.startswith(folded)
                    else 2
                    if whole and ordered
                    else 3
                    if whole
                    else 4
                    if ordered
                    else 5
                )
                found.append(
                    (
                        node["kind"] != "folder",
                        rank,
                        node["name_key"],
                        node["_id"],
                        {"size": node["size"], "date": node["upload_date"]},
                    )
                )
            # Sorts are stable, so each key below breaks ties of the next one.
            found.sort(key=lambda item: (item[2], item[3]))
            if sort == "name" and order is None:
                # Relevance: best match first, newest first among equals.
                found.sort(key=lambda item: item[4]["date"], reverse=True)
                found.sort(key=lambda item: item[1])
            elif sort != "name":
                found.sort(key=lambda item: item[4][sort], reverse=direction == "desc")
            elif direction == "desc":
                found.sort(key=lambda item: item[2], reverse=True)
            found.sort(key=lambda item: item[0])  # Folders first.
            page = [item[3] for item in found[offset : offset + limit]]
            rows = {
                row["_id"]: row
                for row in self._find("nodes", {"_id": {"$in": page}}, _LIGHT)
            }
            items = []
            for identity in page:
                node = rows[identity]
                chain = chains[node["parent_id"]]
                row = self._record(node, _join_path(self._chain_path(chain), identity))
                row["parent_names"] = [item["name"] for item in chain[1:]]
                items.append(row)
            more = len(found) > offset + limit
            return {
                "items": items,
                "query": query,
                "has_more": more,
                "next_offset": offset + len(items) if more else None,
                "total": len(found),
                "capped": capped,
            }

    def _chains(self, identities):
        """Root-first ancestor chains (names, trash state) for many folders at once."""
        identities = sorted(identities)
        result = {}
        for start in range(0, len(identities), _BATCH):
            rows = self.db.nodes.aggregate(
                [
                    {"$match": {"_id": {"$in": identities[start : start + _BATCH]}}},
                    {
                        "$graphLookup": {
                            "from": "nodes",
                            "startWith": "$parent_id",
                            "connectFromField": "parent_id",
                            "connectToField": "_id",
                            "as": "up",
                            "depthField": "depth",
                        }
                    },
                    {
                        "$project": {
                            "_id": 1,
                            "parent_id": 1,
                            "name": 1,
                            "kind": 1,
                            "size": 1,
                            "trashed": 1,
                            "up._id": 1,
                            "up.parent_id": 1,
                            "up.name": 1,
                            "up.trashed": 1,
                            "up.depth": 1,
                        }
                    },
                ],
                session=self._session,
            )
            for node in rows:
                up = sorted(node.pop("up"), key=lambda row: -row["depth"])
                chain = [*up, node]
                if chain[0]["_id"] != ROOT_ID or any(
                    chain[index]["parent_id"] != chain[index - 1]["_id"]
                    for index in range(1, len(chain))
                ):
                    raise CorruptStoreError("Invalid catalog ancestry")
                result[node["_id"]] = chain
        return result

    # ------------------------------------------------------ messages/delete

    def _iter_messages(self, identity):
        root = self._get(identity, full=True)
        if root is None:
            raise NotFoundError("Catalog item is unavailable")
        rows = chain(
            (root,) if root["kind"] == "file" else (),
            self._walk(
                identity,
                {"_id": 1, "kind": 1, "message_id": 1, "parts": 1, "poster": 1},
            ),
        )
        for row in rows:
            yield from node_messages(row)

    def _messages(self, identity):
        return sorted(set(self._iter_messages(identity)))

    def message_ids(self, path, *, include_trashed=False):
        with self._transaction():
            node, _, chain = self._resolve(path)
            self._visible(chain, include_trashed)
            return self._messages(node["_id"])

    def _remove_subtree(self, identity):
        """Forget catalog rows in batches within the enclosing transaction."""
        # Child discovery uses parent IDs, so it can continue after their own
        # documents are deleted. Outside the transaction the tree is atomic.
        identities = chain((identity,), (row["_id"] for row in self._walk(identity)))
        deadline = datetime.now(UTC) + _RECORD_RETENTION
        for batch in batched(identities, _BATCH, strict=False):
            self._remove_nodes(list(batch), deadline)

    def _remove_nodes(self, identities, deadline):
        query = {"$in": identities}
        removed = self.db.nodes.delete_many({"_id": query}, session=self._session)
        self.db.shares.delete_many({"node_id": query}, session=self._session)
        # Keep upload receipts as tombstones so replay cannot recreate media.
        self.db.operations.update_many(
            {"node_id": query},
            {"$set": {"expire_at": deadline}},
            session=self._session,
        )

        return removed.deleted_count

    def delete(self, path):
        with self._transaction(write=True):
            node, _, chain = self._resolve(path)
            if node["_id"] == ROOT_ID:
                raise RootMutationError("The root folder cannot be deleted")
            self._mutable(chain, descendants=True)
            if self._messages(node["_id"]):
                raise ValidationError("Files require a permanent deletion intent")
            folders = self._subtree_totals(node["_id"])[1]
            self._remove_subtree(node["_id"])
            self._bump(folders=0 if self._hidden(chain) else -folders)
            return []

    def move(self, path, destination, *, conflict="keep_both"):
        with self._transaction(write=True):
            return self._move(path, destination, conflict=conflict)

    def move_many(self, paths, destination, *, conflict="keep_both"):
        with self._transaction(write=True):
            return [self._move(path, destination, conflict=conflict) for path in paths]

    def _move(self, path, destination, *, conflict="keep_both"):
        if conflict not in {"keep_both", "skip"}:
            raise ValidationError("Invalid conflict policy")
        node, path, chain = self._resolve(path)
        parent, destination, parent_chain = self._resolve(destination)
        if node["_id"] == ROOT_ID:
            raise RootMutationError("The root folder cannot be moved")
        if parent["kind"] != "folder":
            raise NotDirectoryError("Destination must be a folder")
        self._visible(chain)
        self._visible(parent_chain)
        self._mutable(chain, descendants=True)
        self._mutable(parent_chain)
        if node["_id"] in {row["_id"] for row in parent_chain}:
            raise InvalidPathError("A folder cannot move into its subtree")
        if node["parent_id"] == parent["_id"]:
            return self._record(node, path)
        name = node["name"]
        if not self._unique(parent["_id"], name):
            if conflict == "skip":
                return None
            name = self._available(parent["_id"], name, node["kind"])
        self.db.nodes.update_one(
            {"_id": node["_id"]},
            {"$set": {"parent_id": parent["_id"], **self._names(name, node["kind"])}},
            session=self._session,
        )
        node.update(parent_id=parent["_id"], **self._names(name, node["kind"]))
        self._bump()
        return self._record(node, _join_path(destination, node["_id"]))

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
        expiry = (
            self._default_share_expiry()
            if expires_at is self._DEFAULT_EXPIRY
            else _validate_timestamp(expires_at)
            if expires_at is not None
            else None
        )
        label = _share_label(label)
        if password_hash is not None:
            _validate_share_password_hash(password_hash)
        created = _utc_now()
        if expiry is not None and expiry <= created:
            raise ValidationError("Share expiry must be in the future")
        with self._transaction(write=True):
            node, _, chain = self._resolve(path)
            self._visible(chain)
            self._demo_mutable(chain, descendants=True)
            self._mutable(chain)
            if replace_existing:
                self.db.shares.delete_many(
                    {"node_id": node["_id"]}, session=self._session
                )
            identity = secrets.token_urlsafe(16)
            token = (
                token_factory(identity) if token_factory else secrets.token_urlsafe(32)
            )
            row = {
                "_id": identity,
                "id": identity,
                "node_id": node["_id"],
                "token_hash": hashlib.sha256(token.encode()).hexdigest(),
                "created_at": created,
                "expires_at": expiry,
                "open_count": 0,
                "opens_since": created,
                **({"label": label} if label else {}),
                **({"password_hash": password_hash} if password_hash else {}),
            }
            if expiry is not None:
                row["expire_at"] = _expiry_date(expiry) + _EXPIRED_SHARE_RETENTION
            self.db.shares.insert_one(row, session=self._session)
            self._bump()
            return token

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
        if limit is not None and (type(limit) is not int or not 1 <= limit <= 500):
            raise ValidationError("Invalid listing page size")
        with self._transaction(snapshot=True):
            query = {}
            if path is not None:
                query["node_id"] = self._resolve(path)[0]["_id"]
            query = self._listing_filter(query, "created_at", "shares", after)
            now = _utc_now()
            result = []
            last = None
            cursor = (
                self._find("shares", query)
                .sort([("created_at", 1), ("_id", 1)])
                .batch_size(100)
            )
            try:
                for batch in batched(cursor, 100, strict=False):
                    active = [
                        row
                        for row in batch
                        if include_expired
                        or row["expires_at"] is None
                        or row["expires_at"] > now
                    ]
                    chains = self._chains({row["node_id"] for row in active})
                    for row in active:
                        chain = chains.get(row["node_id"])
                        if chain is None:
                            raise NotFoundError("Item not found")
                        if self._hidden(chain):
                            continue
                        if limit is not None and len(result) == limit:
                            return {"shares": result, "next_cursor": last}
                        result.append(
                            {
                                "id": row["id"],
                                "label": row.get("label", ""),
                                "node_id": row["node_id"],
                                "path": self._chain_path(chain),
                                **self._share_details(row, chain, token_factory),
                                "created_at": row["created_at"],
                                "expires_at": row["expires_at"],
                            }
                        )
                        last = _encode_cursor(
                            "shares", ("file", row["created_at"], row["_id"])
                        )
            finally:
                cursor.close()
            return {"shares": result, "next_cursor": None}

    def _share_details(self, row, chain, factory):
        node, path = chain[-1], self._chain_path(chain)
        return {
            "name": node["name"],
            "type": node["kind"],
            "size": node.get("size"),
            "folder_path": path.rsplit("/", 1)[0] or "/",
            "folder_label": " / ".join(["My Files", *(n["name"] for n in chain[1:-1])]),
            "password_required": bool(row.get("password_hash")),
            "open_count": row.get("open_count", 0),
            "opens_since": row.get("opens_since"),
            "copyable": bool(
                factory
                and hmac.compare_digest(
                    row["token_hash"],
                    hashlib.sha256(factory(row["id"]).encode()).hexdigest(),
                )
            ),
        }

    def update_share(
        self,
        share_id,
        *,
        label=_SHARE_UNSET,
        expires_at=_SHARE_UNSET,
        password_hash=_SHARE_UNSET,
    ):
        if label is not _SHARE_UNSET:
            label = _share_label(label)
        expiry = expires_at
        if password_hash is not _SHARE_UNSET and password_hash is not None:
            _validate_share_password_hash(password_hash)
        if expires_at is not _SHARE_UNSET and expires_at is not None:
            expiry = _validate_timestamp(expires_at)
            if expiry <= _utc_now():
                raise ValidationError("Link expiry must be in the future")
        with self._transaction(write=True):
            row = self._one("shares", {"_id": share_id})
            if row is None:
                raise NotFoundError("Link not found")
            chain = self._ancestors(row["node_id"])
            self._visible(chain)
            self._demo_mutable(chain, descendants=True)
            self._mutable(chain)
            if label is expiry is password_hash is _SHARE_UNSET:
                return
            change, unset = {}, {}
            if expiry is not _SHARE_UNSET:
                change["expires_at"] = expiry
                if expiry is None:
                    unset["expire_at"] = ""
                else:
                    change["expire_at"] = (
                        _expiry_date(expiry) + _EXPIRED_SHARE_RETENTION
                    )
            if label is not _SHARE_UNSET:
                if label:
                    change["label"] = label
                else:
                    unset["label"] = ""
            if password_hash is not _SHARE_UNSET:
                if password_hash is None:
                    unset["password_hash"] = ""  # nosec B105 - MongoDB unset placeholder
                else:
                    change["password_hash"] = password_hash
            update = {"$set": change} if change else {}
            if unset:
                update["$unset"] = unset
            self.db.shares.update_one({"_id": share_id}, update, session=self._session)
            self._bump()

    def revoke_share(self, share_id):
        with self._transaction(write=True):
            if share_id.startswith("/"):
                node, _, chain = self._resolve(share_id)
                self._demo_mutable(chain, descendants=True)
                query = {"node_id": node["_id"]}
            else:
                row = self._one("shares", {"_id": share_id})
                if row is None:
                    return False
                self._demo_mutable(self._ancestors(row["node_id"]), descendants=True)
                query = {"_id": share_id}
            removed = self.db.shares.delete_many(
                query, session=self._session
            ).deleted_count
            if removed:
                self._bump()
            return bool(removed)

    @staticmethod
    def _share_hash(token):
        if not isinstance(token, str) or not token or len(token) > 1024:
            return None
        # The token's SHA-256 is the indexed lookup key.
        return hashlib.sha256(token.encode()).hexdigest()

    def _active_share(self, token):
        digest = self._share_hash(token)
        if digest is None:
            return None
        return self._unexpired_share(self._one("shares", {"token_hash": digest}))

    @staticmethod
    def _unexpired_share(row):
        return (
            None
            if (
                row is None
                or (row["expires_at"] is not None and row["expires_at"] <= _utc_now())
            )
            else row
        )

    def share_password_hash(self, token):
        with self._transaction():
            row = self._active_share(token)
            if row is None or self._hidden(self._ancestors(row["node_id"])):
                raise ShareDenied("Invalid share link")
            value = row.get("password_hash")
            if value is not None:
                _validate_share_password_hash(value)
            return value

    def _authorized_share(self, chain, token, unlock):
        if self._hidden(chain):
            return None
        return self._check_share_scope(chain, self._active_share(token), unlock)

    @staticmethod
    def _check_share_scope(chain, row, unlock):
        if row is None or not any(item["_id"] == row["node_id"] for item in chain):
            return None
        if "password_hash" in row and (
            unlock is None
            or not isinstance(row["password_hash"], str)
            or not unlock(row["password_hash"])
        ):
            raise SharePasswordRequired("This link requires a password.")
        return row

    def _authorized(self, chain, token, unlock=None):
        row = self._authorized_share(chain, token, unlock)
        if row is None:
            return None
        ids = [item["_id"] for item in chain]
        return self._chain_path(chain[: ids.index(row["node_id"]) + 1])

    def record_share_open(self, path, token, event_id, *, share_unlock=None):
        # Unknown tokens do not enter the write transaction.
        if self._active_share(token) is None:
            raise ShareDenied("Invalid share link")
        with self._transaction(write=True):
            _, _, chain = self._resolve(path)
            row = self._authorized_share(chain, token, share_unlock)
            if row is None:
                raise ShareDenied("Invalid share link")
            key = hashlib.sha256(f"{row['id']}:{event_id}".encode()).hexdigest()
            if self._one("share_open_events", {"_id": key}):
                return
            self.db.share_open_events.insert_one(
                {"_id": key, "expire_at": datetime.now(UTC) + _SHARE_OPEN_RETRY_WINDOW},
                session=self._session,
            )
            update: dict[str, Any] = {"$inc": {"open_count": 1}}
            if "opens_since" not in row:
                update["$set"] = {"opens_since": _utc_now()}
            self.db.shares.update_one({"_id": row["id"]}, update, session=self._session)
            # Keep normal catalog backup scheduling independent of public traffic.
            self._local.changed = True

    def authorize_directory(self, path, token, *, share_unlock=None):
        with self._transaction():
            node, _, chain = self._resolve(path)
            if node["kind"] != "folder":
                raise NotDirectoryError("Not a directory")
            return self._authorized(chain, token, share_unlock)

    def authorize_file(self, path, token, *, share_unlock=None):
        with self._transaction():
            node, _, chain = self._resolve(path)
            if node["kind"] != "file":
                raise NotFileError("Not a file")
            return self._authorized(chain, token, share_unlock) is not None

    # ----------------------------------------------------------- deletions

    def _pending_for(self, identity):
        return self._one(
            "deletions", {"root_id": identity, "state": {"$ne": "completed"}}
        )

    def validate_deletion(self, path):
        with self._transaction():
            node, path, chain = self._resolve(path)
            if node["_id"] == ROOT_ID:
                raise RootMutationError("The root folder cannot be deleted")
            self._demo_mutable(chain, descendants=True)
            if not self._pending_for(node["_id"]):
                self._mutable(chain, descendants=True)
                if not node["trashed"] or self._hidden(chain[:-1]):
                    raise TrashedItemError(
                        "Permanent deletion requires a top-level trash item"
                    )
            return self._record(node, path)

    def begin_deletion(self, path, *, channel_id=None):
        if channel_id is not None:
            _validate_channel_id(channel_id)
        with self._transaction(write=True):
            node, path, chain = self._resolve(path)
            self.validate_deletion(path)
            prior = self._pending_for(node["_id"])
            if prior:
                if channel_id is not None and prior["channel_id"] != channel_id:
                    raise ValidationError("Deletion channel does not match")
                return self._deletion(prior)
            self._mutable(chain, descendants=True)
            identity = secrets.token_urlsafe(16)
            messages = self._iter_messages(node["_id"])
            initial = list(islice(messages, BUCKET_SIZE + 1))
            inline = sorted(set(initial)) if len(initial) <= BUCKET_SIZE else []
            row = {
                "_id": identity,
                "id": identity,
                "root_id": node["_id"],
                "path": path,
                "channel_id": channel_id,
                "state": "pending",
                "created_at": _utc_now(),
                "error": None,
                "message_ids": inline,
                "pending_message_ids": inline.copy(),
            }
            if len(initial) > BUCKET_SIZE:
                self._write_deletion_batches(identity, initial, messages)
                row["message_count"] = sum(
                    len(batch["message_ids"])
                    for batch in self._deletion_batches(identity)
                )
            self.db.deletions.insert_one(row, session=self._session)
            self._revoke_under(node["_id"])
            self._bump()
            return self._deletion(row)

    def _write_deletion_batches(self, identity, initial, messages):
        for values in batched(chain(initial, messages), BUCKET_SIZE, strict=False):
            operations = []
            for bucket, members in bucket_messages(values).items():
                items = {"$each": sorted(members)}
                operations.append(
                    UpdateOne(
                        {"_id": batch_id(identity, bucket)},
                        {
                            "$setOnInsert": {"intent_id": identity, "bucket": bucket},
                            "$addToSet": {
                                "message_ids": items,
                                "pending_message_ids": items,
                            },
                        },
                        upsert=True,
                    )
                )
            self.db.deletions.bulk_write(
                operations, ordered=False, session=self._session
            )

    def _deletion_batches(self, identity):
        cursor = self._find("deletions", {"intent_id": identity}).sort("bucket", 1)
        try:
            yield from cursor
        finally:
            cursor.close()

    def deletion_intent(self, identity, *, include_completed=False):
        query = {"_id": identity}
        if not include_completed:
            query["state"] = {"$in": ["pending", "failed"]}
        with self._transaction():
            row = self._one("deletions", query)
            return self._deletion(row) if row is not None else None

    @staticmethod
    def _deletion(row):
        return copy.deepcopy(
            {k: v for k, v in row.items() if k not in {"_id", "expire_at"}}
        )

    def pending_deletions(self):
        with self._transaction():
            return [
                self._deletion(row)
                for row in self._find(
                    "deletions", {"state": {"$in": ["pending", "failed"]}}
                )
            ]

    def confirm_deletion_messages(self, intent_id, message_ids):
        validated = {_strict_int(value, "message_id", 1) for value in message_ids}
        with self._transaction(write=True):
            row = self._one("deletions", {"_id": intent_id})
            if row is None:
                raise NotFoundError("Deletion intent not found")
            if row["state"] == "completed":
                return
            changes: dict[str, Any] = {"state": "pending", "error": None}
            if "message_count" in row:
                for bucket, messages in bucket_messages(validated).items():
                    identity = batch_id(intent_id, bucket)
                    batch = self._one("deletions", {"_id": identity})
                    if batch is None or not messages <= set(batch["message_ids"]):
                        raise ValidationError(
                            "Confirmation contains unrelated messages"
                        )
                    self.db.deletions.update_one(
                        {"_id": identity},
                        {"$pull": {"pending_message_ids": {"$in": sorted(messages)}}},
                        session=self._session,
                    )
            else:
                if not validated <= set(row["message_ids"]):
                    raise ValidationError("Confirmation contains unrelated messages")
                changes["pending_message_ids"] = sorted(
                    set(row["pending_message_ids"]) - validated
                )
            self.db.deletions.update_one(
                {"_id": intent_id}, {"$set": changes}, session=self._session
            )
            self._bump()

    def fail_deletion(self, intent_id, error):
        with self._transaction(write=True):
            row = self._one("deletions", {"_id": intent_id})
            if row is None or row["state"] == "completed":
                raise NotFoundError("Active deletion intent not found")
            self.db.deletions.update_one(
                {"_id": intent_id},
                {"$set": {"state": "failed", "error": str(error)[:500]}},
                session=self._session,
            )
            self._bump()

    def finish_deletion(self, intent_id, *, return_messages=True):
        """Forget a trashed subtree while retaining its Telegram documents."""
        with self.backend.deletion_lock, ExitStack() as scratch:
            plan = None
            messages = []
            with self._transaction(snapshot=True):
                row = self._one("deletions", {"_id": intent_id})
                if row is None:
                    raise NotFoundError("Deletion intent not found")
                if row["state"] != "completed":
                    root = row["root_id"]
                    with closing(self._walk(root)) as descendants:
                        count = sum(1 for _ in islice(descendants, _BATCH + 1))
                    if count > _BATCH:
                        # Check the root before pruning anything. The pending intent
                        # excludes moves, restores and new uploads into its subtree.
                        chain = self._deletion_chain(row)
                        fields = {
                            "_id": 1,
                            "kind": 1,
                            "size": 1,
                            "message_id": 1,
                            "parts": 1,
                            "poster": 1,
                        }
                        plan = scratch.enter_context(
                            deletion_plan(self._walk(chain[-1]["_id"], fields), _BATCH)
                        )
                        if return_messages:
                            messages = self._deletion_messages(row)
            if plan is None:
                return self._finish_deletion_atomic(
                    intent_id, return_messages=return_messages
                )
            deadline = datetime.now(UTC) + _RECORD_RETENTION
            for identities, files, size, removed in plan:
                with self._transaction(write=True):
                    row = self._one("deletions", {"_id": intent_id})
                    if row is None or row["state"] == "completed":
                        raise CorruptStoreError(
                            "Deletion intent changed during cleanup"
                        )
                    if self._remove_nodes(identities, deadline) != len(identities):
                        raise CorruptStoreError(
                            "Deletion subtree changed during cleanup"
                        )
                    self._forget_deletion_messages(row, removed)
                    self._bump(trashed_files=-files, trashed_bytes=-size)
            self._finish_deletion_atomic(intent_id, return_messages=False)
            return messages

    def _forget_deletion_messages(self, row, removed):
        if not removed:
            return
        identity = row["id"]
        if "message_count" not in row:
            if not set(removed) <= set(row["message_ids"]):
                raise CorruptStoreError(
                    "Deletion messages do not match the retained subtree"
                )
            fields = {
                key: {"$in": removed} for key in ("message_ids", "pending_message_ids")
            }
            self.db.deletions.update_one(
                {"_id": identity}, {"$pull": fields}, session=self._session
            )
            return
        for batches in batched(bucket_messages(removed).items(), _BATCH, strict=False):
            requested = {batch_id(identity, bucket): ids for bucket, ids in batches}
            known = {
                manifest["_id"]: set(manifest["message_ids"])
                for manifest in self._find(
                    "deletions", {"_id": {"$in": list(requested)}}, {"message_ids": 1}
                )
            }
            empty = []
            updates = []
            for batch, members in requested.items():
                existing = known.get(batch, set())
                if not members <= existing:
                    raise CorruptStoreError(
                        "Deletion messages do not match the retained subtree"
                    )
                if members == existing:
                    empty.append(batch)
                else:
                    fields = {
                        key: {"$in": sorted(members)}
                        for key in ("message_ids", "pending_message_ids")
                    }
                    updates.append(UpdateOne({"_id": batch}, {"$pull": fields}))
            if empty:
                self.db.deletions.delete_many(
                    {"_id": {"$in": empty}}, session=self._session
                )
            if updates:
                self.db.deletions.bulk_write(
                    updates, ordered=False, session=self._session
                )
        remaining = row["message_count"] - len(removed)
        if remaining < 0:
            raise CorruptStoreError("Invalid deletion message count")
        update = (
            {"$inc": {"message_count": -len(removed)}}
            if remaining
            else {"$unset": {"message_count": ""}}
        )
        self.db.deletions.update_one({"_id": identity}, update, session=self._session)

    def _deletion_chain(self, row):
        chain = self._ancestors(row["root_id"])
        self._demo_mutable(chain, descendants=True)
        if not chain[-1]["trashed"] or self._hidden(chain[:-1]):
            raise TrashedItemError("Permanent deletion requires a top-level trash item")
        return chain

    def _deletion_messages(self, row):
        if "message_count" not in row:
            return row["message_ids"].copy()
        return [
            message
            for batch in self._deletion_batches(row["id"])
            for message in sorted(batch["message_ids"])
        ]

    def _finish_deletion_atomic(self, intent_id, *, return_messages):
        with self._transaction(write=True):
            row = self._one("deletions", {"_id": intent_id})
            if row is None:
                raise NotFoundError("Deletion intent not found")
            messages = self._deletion_messages(row) if return_messages else []
            if row["state"] != "completed":
                self._deletion_chain(row)
                files, _folders, size = self._subtree_totals(row["root_id"])
                self._remove_subtree(row["root_id"])
                if "message_count" in row:
                    self.db.deletions.delete_many(
                        {"intent_id": intent_id}, session=self._session
                    )
                self.db.deletions.update_one(
                    {"_id": intent_id},
                    {
                        "$set": {
                            "state": "completed",
                            "error": None,
                            "message_ids": [],
                            "pending_message_ids": [],
                            "expire_at": datetime.now(UTC) + _RECORD_RETENTION,
                        },
                        "$unset": {"message_count": ""},
                    },
                    session=self._session,
                )
                self._bump(trashed_files=-files, trashed_bytes=-size)
            return messages

    # ------------------------------------------------------ export / stats

    @classmethod
    def _portable_deletions(cls, rows):
        headers, batches = {}, {}
        for row in rows:
            if "intent_id" in row:
                batch = validate_batch(row)
                batches.setdefault(batch["intent_id"], []).append(batch)
            else:
                identity = row["id"]
                if row["_id"] != identity or identity in headers:
                    raise ValidationError("Invalid deletion identity")
                headers[identity] = cls._deletion(row)
        for identity, header in headers.items():
            count = batched_count(header)
            if count is None:
                continue
            del header["message_count"]
            parts = batches.pop(identity, [])
            for field in ("message_ids", "pending_message_ids"):
                header[field] = sorted(value for part in parts for value in part[field])
            if len(header["message_ids"]) != count:
                raise ValidationError("Deletion batch count does not match")
        if batches:
            raise ValidationError("Deletion batch has no matching intent")
        return list(headers.values())

    @staticmethod
    def _portable_node(row):
        """Derive one catalog node for bounded and disk-backed readers."""
        from tgdrive.storage.pdf_progress import validate_pdf_state
        from tgdrive.storage.video_progress import validate_video_state

        validate_video_state(row)
        validate_pdf_state(row)
        identity = row["_id"]
        if row.get("id", identity) != identity or row.get("name_key") != _name_key(
            row["name"]
        ):
            raise CorruptStoreError("Catalog node identity or index is invalid")
        starred = row.get("starred", False)
        if type(starred) is not bool:
            raise ValidationError("starred must be a boolean")
        value = {
            "id": identity,
            "name": row["name"],
            "type": row["kind"],
            "upload_date": row["upload_date"],
            "trashed": row["trashed"],
            "share_hashes": [],
        }
        if starred:
            value["starred"] = True
        if row["kind"] == "file":
            value.update(message_id=row["message_id"], size=row["size"])
            parts, checksum = row.get("parts"), row.get("sha256")
            if parts is not None:
                value["parts"] = parts
            if checksum is not None:
                value["sha256"] = checksum
            if row.get("poster") is not None:
                value["poster"] = row["poster"]
        else:
            value["children"] = {}
        return value

    @classmethod
    def _portable(cls, metadata, nodes, shares, operations, deletions, preparations):
        """Portable schema-5 catalog from raw rows; also validates their shape."""
        try:
            portable, parents = {}, {}
            for row in nodes:
                value = cls._portable_node(row)
                for field in ("parts", "poster"):
                    if field in value:
                        value[field] = copy.deepcopy(value[field])
                key = value["id"]
                portable[key] = value
                parents[key] = row["parent_id"]
            if ROOT_ID not in portable or parents[ROOT_ID] is not None:
                raise CorruptStoreError("MongoDB catalog root is missing")
            for row in shares:
                portable[row["node_id"]]["share_hashes"].append(row["token_hash"])
            for key, parent in parents.items():
                if parent is not None:
                    folder = portable.get(parent)
                    if folder is None or folder["type"] != "folder":
                        raise CorruptStoreError("Invalid catalog parent")
                    folder["children"][key] = portable[key]
            result = {
                "schema_version": SCHEMA_VERSION,
                "drive_id": metadata["drive_id"],
                "revision": metadata["revision"],
                "backed_up_revision": metadata["revision"],
                "root": portable[ROOT_ID],
                "shares": [
                    {k: v for k, v in row.items() if k not in {"_id", "expire_at"}}
                    for row in shares
                ],
                "operations": [
                    {k: v for k, v in row.items() if k not in {"_id", "expire_at"}}
                    for row in operations
                ],
                "deletions": cls._portable_deletions(deletions),
            }
            if metadata.get("storage_channel_id") is not None:
                result["storage_channel_id"] = metadata["storage_channel_id"]
            if preparations:
                result["folder_preparations"] = [
                    {
                        k: copy.deepcopy(v)
                        for k, v in row.items()
                        if k not in {"_id", "expire_at"}
                    }
                    for row in preparations
                ]
        except (KeyError, TypeError, AttributeError) as error:
            raise CorruptStoreError("Catalog contains a malformed record") from error
        cls._validate_payload(result)
        if cls._count(result["root"]) != len(portable):
            raise CorruptStoreError(
                "Catalog contains unreachable nodes or invalid roots"
            )
        return result

    @staticmethod
    def _count(root):
        total, pending = 0, [root]
        while pending:
            node = pending.pop()
            total += 1
            if node["type"] == "folder":
                pending.extend(node["children"].values())
        return total

    @staticmethod
    def _validate_snapshot_metadata(metadata):
        if (
            metadata.get("_id") != "catalog"
            or type(metadata.get("schema_version")) is not int
            or metadata["schema_version"] != SCHEMA_VERSION
            or type(metadata.get("generation")) is not int
            or metadata["generation"] < 0
            or type(metadata.get("revision")) is not int
        ):
            raise ValidationError("Archive catalog metadata is invalid")
        _validate_id(metadata["drive_id"])
        _strict_int(metadata["revision"], "revision", 1)

    @classmethod
    def validate_snapshot_records(cls, records):
        """Validate archived records and return their portable catalog without I/O."""
        catalogs = records["catalog"]
        if len(catalogs) != 1:
            raise CorruptStoreError("Archive catalog metadata is invalid")
        metadata = catalogs[0]
        try:
            cls._validate_snapshot_metadata(metadata)
        except ValidationError as error:
            raise CorruptStoreError("Archive catalog metadata is invalid") from error
        return cls._portable(metadata, *(records[name] for name in _TABLES))

    def export(self):
        """Whole portable catalog, read in one snapshot transaction."""

        def read(session):
            return self._portable(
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

    @staticmethod
    def _default_share_expiry() -> str:
        return (
            (datetime.now(UTC) + timedelta(days=7))
            .isoformat(timespec="seconds")
            .replace("+00:00", "Z")
        )

    @classmethod
    def _validate_payload(cls, payload: object) -> tuple[_FolderNode, dict[str, Any]]:
        try:
            if not isinstance(payload, dict):
                raise ValidationError("top-level metadata must be an object")
            required = {
                "backed_up_revision",
                "revision",
                "root",
                "schema_version",
                "drive_id",
                "shares",
            }
            optional = {
                "deletions",
                "operations",
                "folder_preparations",
                "storage_channel_id",
            }
            if not required <= set(payload) or set(payload) - required - optional:
                raise ValidationError(
                    "top-level metadata has missing or unknown fields"
                )
            version = payload["schema_version"]
            if type(version) is not int or version != SCHEMA_VERSION:
                raise UnsupportedSchemaError(f"unsupported metadata schema {version}")
            _validate_id(payload["drive_id"])
            if "storage_channel_id" in payload:
                _validate_channel_id(payload["storage_channel_id"])
            revision = _strict_int(payload["revision"], "revision", 1)
            backed_up = _strict_int(payload["backed_up_revision"], "backed_up_revision")
            if backed_up > revision:
                raise ValidationError("backed_up_revision cannot exceed revision")
            root = _parse_node(payload["root"])
            if not isinstance(root, _FolderNode):
                raise ValidationError("root node must be a folder")
            _validate_tree(root)
            cls._validate_records(root, payload)
            return root, payload
        except UnsupportedSchemaError:
            raise
        except (ValidationError, TypeError) as exc:
            raise CorruptStoreError(f"metadata validation failed: {exc}") from exc

    @classmethod
    def _validate_records(cls, root: _FolderNode, payload: dict[str, Any]) -> None:
        """Check recovery records against the tree without opening a database."""
        nodes, parents, expected_hashes = {}, {}, {}
        stack: list[tuple[_FileNode | _FolderNode, str | None]] = [(root, None)]
        while stack:
            node, parent = stack.pop()
            nodes[node.id], parents[node.id] = node, parent
            expected_hashes.update((value, node.id) for value in node.share_hashes)
            if isinstance(node, _FolderNode):
                stack.extend((child, node.id) for child in node.children.values())

        shares = payload["shares"]
        if not isinstance(shares, list):
            raise ValidationError("shares must be a list")
        actual_hashes, share_ids = {}, set()
        for raw in shares:
            share = cls._validate_share_record(raw)
            if share["id"] in share_ids or share["token_hash"] in actual_hashes:
                raise ValidationError("duplicate share identity or credential")
            share_ids.add(share["id"])
            actual_hashes[share["token_hash"]] = share["node_id"]
        if actual_hashes != expected_hashes:
            raise ValidationError("share records do not match node credentials")

        operations = payload.get("operations", [])
        if not isinstance(operations, list):
            raise ValidationError("operations must be a list")
        operation_ids, operation_nodes = set(), set()
        for operation in operations:
            if not isinstance(operation, dict) or set(operation) != {
                "operation_id",
                "node_id",
            }:
                raise ValidationError("invalid file operation")
            identity = _validate_id(operation["operation_id"])
            node_id = _validate_id(operation["node_id"])
            if identity in operation_ids or node_id in operation_nodes:
                raise ValidationError("duplicate file operation")
            operation_ids.add(identity)
            operation_nodes.add(node_id)
            if node_id in nodes and not isinstance(nodes[node_id], _FileNode):
                raise ValidationError("file operation must reference a file")

        deletions = payload.get("deletions", [])
        if not isinstance(deletions, list):
            raise ValidationError("deletions must be a list")
        deletion_ids, active_roots = set(), set()
        for raw in deletions:
            intent = cls._validate_deletion_record(raw)
            if intent["id"] in deletion_ids:
                raise ValidationError("duplicate deletion identity")
            deletion_ids.add(intent["id"])
            node = nodes.get(intent["root_id"])
            if intent["state"] == "completed":
                if node is not None:
                    raise ValidationError("completed deletion still has a live root")
                continue
            if node is None or not node.trashed or node.id in active_roots:
                raise ValidationError("invalid active deletion root")
            active_roots.add(node.id)
            ancestry, parent = [node.id], parents[node.id]
            while parent != ROOT_ID:
                if parent is None or nodes[parent].trashed:
                    raise ValidationError("deletion root has invalid ancestry")
                ancestry.append(parent)
                parent = parents[parent]
            if "/" + "/".join(reversed(ancestry)) != intent["path"]:
                raise ValidationError("deletion root has invalid ancestry")
            messages, pending = set(), [node]
            while pending:
                current = pending.pop()
                if isinstance(current, _FolderNode):
                    pending.extend(current.children.values())
                else:
                    messages.add(current.message_id)
                    messages.update(part["message_id"] for part in current.parts or [])
                    if current.poster:
                        messages.add(current.poster["message_id"])
            if messages != set(intent["message_ids"]):
                raise ValidationError(
                    "deletion references do not match retained subtree"
                )
        for identity in active_roots:
            parent = parents[identity]
            while parent is not None:
                if parent in active_roots:
                    raise ValidationError("overlapping active deletion roots")
                parent = parents[parent]

        preparations = payload.get("folder_preparations", [])
        if not isinstance(preparations, list):
            raise ValidationError("folder_preparations must be a list")
        preparation_ids = set()
        for preparation in preparations:
            cls._validate_folder_preparation(preparation)
            if preparation["request_id"] in preparation_ids:
                raise ValidationError("duplicate folder preparation")
            preparation_ids.add(preparation["request_id"])

    @staticmethod
    def _validate_share_record(share: object) -> dict[str, Any]:
        if not isinstance(share, dict) or set(share) - {
            "label",
            "password_hash",
            "open_count",
            "opens_since",
        } != {
            "id",
            "node_id",
            "token_hash",
            "created_at",
            "expires_at",
        }:
            raise ValidationError("invalid share record")
        _validate_id(share["id"])
        _validate_id(share["node_id"], allow_root=True)
        _validate_share_hashes([share["token_hash"]])
        if "password_hash" in share:
            _validate_share_password_hash(share["password_hash"])
        if "open_count" in share:
            _strict_int(share["open_count"], "share open count")
        if "opens_since" in share:
            _validate_timestamp(share["opens_since"])
        created = _validate_timestamp(share["created_at"])
        expiry = (
            _validate_timestamp(share["expires_at"])
            if share["expires_at"] is not None
            else None
        )
        if expiry is not None and expiry <= created:
            raise ValidationError("invalid share expiry")
        return dict(
            share,
            created_at=created,
            expires_at=expiry,
            label=_share_label(share.get("label", "")),
        )

    @staticmethod
    def _validate_deletion_record(intent: object) -> dict[str, Any]:
        keys = {
            "id",
            "root_id",
            "path",
            "channel_id",
            "state",
            "created_at",
            "error",
            "message_ids",
            "pending_message_ids",
        }
        if not isinstance(intent, dict) or set(intent) != keys:
            raise ValidationError("invalid deletion intent")
        _validate_id(intent["id"])
        _validate_id(intent["root_id"])
        _validate_path(intent["path"])
        created = _validate_timestamp(intent["created_at"])
        if intent["state"] not in {"pending", "failed", "completed"}:
            raise ValidationError("invalid deletion state")
        if intent["channel_id"] is not None and (
            type(intent["channel_id"]) is not int or intent["channel_id"] == 0
        ):
            raise ValidationError("invalid deletion channel")
        if intent["error"] is not None and (
            not isinstance(intent["error"], str) or len(intent["error"]) > 500
        ):
            raise ValidationError("invalid deletion error")
        if not isinstance(intent["message_ids"], list) or not isinstance(
            intent["pending_message_ids"], list
        ):
            raise ValidationError("invalid deletion message list")
        messages = {
            _strict_int(value, "message_id", 1) for value in intent["message_ids"]
        }
        pending = {
            _strict_int(value, "message_id", 1)
            for value in intent["pending_message_ids"]
        }
        if not pending <= messages or len(messages) != len(intent["message_ids"]):
            raise ValidationError("invalid deletion confirmations")
        if intent["state"] == "completed" and pending:
            raise ValidationError("completed deletion has pending messages")
        return dict(intent, created_at=created)

    @staticmethod
    def _validate_folder_preparation(record: object) -> dict[str, Any]:
        if not isinstance(record, dict) or set(record) != {
            "request_id",
            "fingerprint",
            "manifest",
            "result",
            "created_at",
        }:
            raise ValidationError("invalid folder preparation")
        request_id = _validate_id(record["request_id"])
        if len(request_id) < 16:
            raise ValidationError(
                "folder request id must contain at least 16 characters"
            )
        manifest = record["manifest"]
        if not isinstance(manifest, dict) or set(manifest) != {
            "destination",
            "root_name",
            "folders",
        }:
            raise ValidationError("invalid folder preparation manifest")
        normalized = _folder_manifest(**manifest)
        if normalized != manifest:
            raise ValidationError("folder preparation manifest is not canonical")
        encoded = _manifest_json(normalized)
        fingerprint = hashlib.sha256(encoded.encode()).hexdigest()
        if record["fingerprint"] != fingerprint:
            raise ValidationError("folder preparation fingerprint does not match")
        result = record["result"]
        if not isinstance(result, dict) or set(result) != {"root", "folders"}:
            raise ValidationError("invalid folder preparation result")
        root = result["root"]
        if not isinstance(root, dict) or set(root) != {
            "id",
            "name",
            "path",
            "size",
            "type",
            "upload_date",
        }:
            raise ValidationError("invalid prepared root")
        _validate_id(root["id"])
        parent = _validate_path(root["path"])
        if (
            _normalize_name(root["name"]) != root["name"]
            or parent != root["path"]
            or normalized["destination"]
            not in {parent, "/" + parent.rsplit("/", 1)[-1]}
            or type(root["size"]) is not int
            or root["size"] != 0
            or root["type"] != "folder"
        ):
            raise ValidationError("invalid prepared root fields")
        _validate_timestamp(root["upload_date"])
        mapping = result["folders"]
        expected = {"", *("/".join(path) for path in normalized["folders"])}
        if not isinstance(mapping, dict) or set(mapping) != expected:
            raise ValidationError("prepared folder map does not match manifest")
        if mapping[""] != _join_path(root["path"], root["id"]):
            raise ValidationError("prepared root path does not match")
        ids = {root["id"]}
        for segments in normalized["folders"]:
            relative = "/".join(segments)
            full_path = _validate_path(mapping[relative])
            parent = mapping["/".join(segments[:-1])]
            separator = full_path.rfind("/")
            identity = full_path[separator + 1 :]
            if (
                not identity
                or full_path != mapping[relative]
                or separator != (0 if parent == "/" else len(parent))
                or not full_path.startswith(parent)
                or identity in ids
            ):
                raise ValidationError("invalid prepared folder ancestry")
            ids.add(identity)
        _validate_timestamp(record["created_at"])
        return record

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
        return self._add(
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
        return self._add(parent_path, name, None)

    @staticmethod
    def _record(
        row: dict[str, Any], full_path: str, *, message: bool = False
    ) -> dict[str, Any]:
        result = dict(
            id=row["_id"],
            name=row["name"],
            path=_parent_path(full_path),
            size=row["size"],
            type=row["kind"],
            upload_date=row["upload_date"],
        )
        if row.get("starred"):
            result["starred"] = True
        if row["kind"] == "file":
            result["part_count"] = row["part_count"]
        if message:
            result["message_id"] = row["message_id"]
            if row.get("sha256") is not None:
                result["sha256"] = row["sha256"]
        return result

    @staticmethod
    def _visible(chain: list[dict[str, Any]], include_trashed: bool = False) -> None:
        if not include_trashed and any(row["trashed"] for row in chain):
            raise TrashedItemError("item or one of its ancestors is trashed")
