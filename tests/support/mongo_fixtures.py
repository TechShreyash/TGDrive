"""Explicit, isolated MongoDB doubles for settings and application unit tests."""

from __future__ import annotations

import copy
import re
import threading
from contextlib import contextmanager, nullcontext
from functools import wraps
from types import SimpleNamespace
from typing import Any, cast

from pymongo import (
    DeleteMany,
    DeleteOne,
    InsertOne,
    ReplaceOne,
    UpdateMany,
    UpdateOne,
)
from pymongo.errors import CollectionInvalid, DuplicateKeyError, OperationFailure

from tests.support import loop_guard
from tgdrive.storage.mongo import MongoBackend


def _value(document, key):
    for index, part in enumerate(key.split(".")):
        if isinstance(document, list):
            # MongoDB matches a field inside any array element.
            rest = ".".join(key.split(".")[index:])
            found = [_value(row, rest) for row in document]
            return next((value for value in found if value is not None), None)
        if not isinstance(document, dict) or part not in document:
            return None
        document = document[part]
    return document


_FIELD_OPERATORS = {
    "$in",
    "$nin",
    "$ne",
    "$exists",
    "$gt",
    "$gte",
    "$lt",
    "$lte",
    "$regex",
    "$options",
    "$all",
    "$elemMatch",
}
_UPDATE_OPERATORS = {
    "$set",
    "$setOnInsert",
    "$unset",
    "$inc",
    "$max",
    "$min",
    "$push",
    "$addToSet",
    "$pull",
}


def _check_query(query):
    for key, expected in query.items():
        if key in {"$or", "$and"}:
            for clause in expected:
                _check_query(clause)
        elif key.startswith("$"):
            raise AssertionError(f"Unsupported fixture query: {key}")
        elif isinstance(expected, dict):
            unknown = expected.keys() - _FIELD_OPERATORS
            if unknown:
                raise AssertionError(f"Unsupported fixture query: {sorted(unknown)}")
            if "$options" in expected and (
                "$regex" not in expected or expected["$options"] not in ("", "i")
            ):
                raise AssertionError("Unsupported fixture query: $options")
            if "$elemMatch" in expected:
                _check_query({"value": expected["$elemMatch"]})


def _check_update(update):
    unknown = update.keys() - _UPDATE_OPERATORS
    if unknown:
        raise AssertionError(f"Unsupported fixture update: {sorted(unknown)}")
    for field, value in update.get("$pull", {}).items():
        if "." in field or (
            isinstance(value, dict)
            and (value.keys() != {"$in"} or not isinstance(value["$in"], list))
        ):
            raise AssertionError(f"Unsupported fixture update: $pull on {field}")


def _matches(document, query):
    for key, expected in query.items():
        if key == "$or":
            if not any(_matches(document, item) for item in expected):
                return False
            continue
        if key == "$and":
            if not all(_matches(document, item) for item in expected):
                return False
            continue
        actual = _value(document, key)
        if isinstance(expected, dict):
            for operator, value in expected.items():
                if operator == "$in" and not (
                    any(item in value for item in actual)
                    if isinstance(actual, list)
                    else actual in value
                ):
                    return False
                if operator == "$nin" and actual in value:
                    return False
                if operator == "$ne" and actual == value:
                    return False
                if operator == "$exists" and (actual is not None) != value:
                    return False
                if operator == "$gt" and not (actual is not None and actual > value):
                    return False
                if operator == "$gte" and not (actual is not None and actual >= value):
                    return False
                if operator == "$lt" and not (actual is not None and actual < value):
                    return False
                if operator == "$lte" and not (actual is not None and actual <= value):
                    return False
                if operator == "$regex":
                    flags = re.IGNORECASE if expected.get("$options") == "i" else 0
                    pattern = re.compile(value, flags)
                    candidates = actual if isinstance(actual, list) else [actual or ""]
                    if not any(pattern.search(str(item)) for item in candidates):
                        return False
                if operator == "$all" and not (
                    isinstance(actual, list) and all(item in actual for item in value)
                ):
                    return False
                if operator == "$elemMatch" and not (
                    isinstance(actual, list)
                    and any(_matches({"v": item}, {"v": value}) for item in actual)
                ):
                    return False
        elif isinstance(actual, list) and not isinstance(expected, list):
            if expected not in actual:
                return False
        elif actual != expected:
            return False
    return True


def _sort_key(value):
    # MongoDB orders null before numbers before strings.
    if value is None:
        return (0, 0)
    if isinstance(value, bool):
        return (3, value)
    if isinstance(value, int | float):
        return (1, value)
    return (2, str(value))


def _project(row, projection):
    if not projection:
        return row
    include = {k.split(".")[0] for k, v in projection.items() if v}
    if include:
        return {k: v for k, v in row.items() if k in include or k == "_id"}
    return {k: v for k, v in row.items() if k not in projection}


def _apply(row, update):
    for field, value in update.get("$set", {}).items():
        *parents, leaf = field.split(".")
        target = row
        for part in parents:
            target = target.setdefault(part, {})
        target[leaf] = copy.deepcopy(value)
    for field in update.get("$unset", {}):
        *parents, leaf = field.split(".")
        target = row
        for part in parents:
            target = target.get(part) if isinstance(target, dict) else None
        if isinstance(target, dict):
            target.pop(leaf, None)
    for field, value in update.get("$inc", {}).items():
        row[field] = row.get(field, 0) + value
    for field, value in update.get("$max", {}).items():
        row[field] = max(row.get(field, value), value)
    for field, value in update.get("$min", {}).items():
        row[field] = min(row.get(field, value), value)
    for field, value in update.get("$push", {}).items():
        *parents, leaf = field.split(".")
        target = row
        for part in parents:
            target = target.setdefault(part, {})
        target.setdefault(leaf, []).append(copy.deepcopy(value))
    for field, value in update.get("$addToSet", {}).items():
        values = value["$each"] if isinstance(value, dict) else [value]
        current = row.setdefault(field, [])
        current.extend(copy.deepcopy(item) for item in values if item not in current)
    for field, value in update.get("$pull", {}).items():
        values = value["$in"] if isinstance(value, dict) else [value]
        row[field] = [item for item in row.get(field, []) if item not in values]


class Cursor:
    def __init__(self, rows=()):
        self.rows = list(rows)

    def __iter__(self):
        return iter(self.rows)

    def __len__(self):
        return len(self.rows)

    def __getitem__(self, index):
        return self.rows[index]

    def sort(self, fields, direction=None):
        if isinstance(fields, str):
            fields = [(fields, direction or 1)]
        for key, direction in reversed(fields):
            self.rows.sort(
                key=lambda row, key=key: _sort_key(_value(row, key)),
                reverse=direction < 0,
            )
        return self

    def skip(self, count):
        return Cursor(self[count:])

    def limit(self, count):
        return Cursor(self[:count] if count else self)

    def batch_size(self, _count):
        return self

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *_error):
        self.close()


def _locked(method):
    @wraps(method)
    def call(self, *args, **kwargs):
        if method.__name__ not in {"__getattr__", "__getitem__"}:
            loop_guard.check()  # Naming a collection sends nothing to MongoDB.
        lock = self.__dict__.get("_lock")
        with lock if lock is not None else nullcontext():
            return method(self, *args, **kwargs)

    return call


class Collection:
    database: Database

    def __init__(self, lock=None):
        self.rows = []
        self._lock = lock if lock is not None else threading.RLock()

    @_locked
    def find(self, query=None, projection=None, **_kwargs):
        query = query or {}
        _check_query(query)
        return Cursor(
            copy.deepcopy(
                [_project(r, projection) for r in self.rows if _matches(r, query)]
            )
        )

    @_locked
    def find_one(self, query=None, projection=None, *, sort=None, **_kwargs):
        rows = self.find(query)
        if sort:
            rows.sort(sort)
        row = next(iter(rows), None)
        return None if row is None else _project(row, projection)

    @_locked
    def aggregate(self, pipeline, *, session=None, **_kwargs):
        """Evaluate the aggregation shapes used by the catalog tests."""
        if isinstance(session, TransactionSession) and any(
            "$unionWith" in stage for stage in pipeline
        ):
            raise OperationFailure("Not supported in a transaction: $unionWith", 263)
        rows: list[Any] = list(self.rows)
        for stage in pipeline:
            if "$match" in stage:
                _check_query(stage["$match"])
                rows = [row for row in rows if _matches(row, stage["$match"])]
            elif "$graphLookup" in stage:
                spec = stage["$graphLookup"]
                by_key = {}
                source = self.database[spec["from"]].rows
                for row in source:
                    by_key.setdefault(row.get(spec["connectToField"]), []).append(row)
                result = []
                for row in rows:
                    found, seen, depth = [], set(), 0
                    start = spec["startWith"]
                    frontier = (
                        list(start["$literal"])
                        if isinstance(start, dict)
                        else [row.get(start.removeprefix("$"))]
                    )
                    while frontier:
                        following = []
                        for key in frontier:
                            for match in by_key.get(key, []):
                                if match["_id"] in seen:
                                    continue
                                seen.add(match["_id"])
                                item = copy.deepcopy(match)
                                if "depthField" in spec:
                                    item[spec["depthField"]] = depth
                                found.append(item)
                                following.append(match.get(spec["connectFromField"]))
                        frontier, depth = following, depth + 1
                    result.append(dict(copy.deepcopy(row), **{spec["as"]: found}))
                rows = result
            elif "$unwind" in stage:
                field = stage["$unwind"].removeprefix("$")
                rows = [
                    dict(row, **{field: item}) for row in rows for item in row[field]
                ]
            elif "$replaceRoot" in stage:
                field = stage["$replaceRoot"]["newRoot"].removeprefix("$")
                rows = [row[field] for row in rows]
            elif "$lookup" in stage:
                spec = stage["$lookup"]
                match, project = spec["pipeline"]
                _check_query(match["$match"])
                joined = [
                    _project(candidate, project["$project"])
                    for candidate in self.database[spec["from"]].rows
                    if _matches(candidate, match["$match"])
                ]
                rows = [dict(row, **{spec["as"]: joined}) for row in rows]
            elif "$sort" in stage:
                rows = Cursor(rows).sort(list(stage["$sort"].items())).rows
            elif "$skip" in stage:
                rows = rows[stage["$skip"] :]
            elif "$limit" in stage:
                rows = rows[: stage["$limit"]]
            elif "$unionWith" in stage:
                spec = stage["$unionWith"]
                rows += self.database[spec["coll"]].aggregate(spec["pipeline"])
            elif "$group" in stage:
                spec = dict(stage["$group"])
                key = spec.pop("_id")

                def read(row, value):
                    if isinstance(value, dict):
                        return {k: read(row, v) for k, v in value.items()}
                    if isinstance(value, str):
                        return row.get(value.removeprefix("$"))
                    return value

                grouped = {}
                for row in rows:
                    identity = read(row, key)
                    total = grouped.setdefault(
                        repr(identity), {"_id": identity, **dict.fromkeys(spec, 0)}
                    )
                    for name, accumulator in spec.items():
                        ((operator, value),) = accumulator.items()
                        if operator != "$sum":
                            raise AssertionError(f"Unsupported sum: {operator}")
                        total[name] += read(row, value) or 0
                rows = list(grouped.values())
            elif "$project" in stage:
                rows = [_project(row, stage["$project"]) for row in rows]
            else:
                raise AssertionError(f"Unsupported synthetic stage: {stage}")
        return iter(copy.deepcopy(rows))

    def estimated_document_count(self, **_kwargs):
        return len(self.rows)

    @_locked
    def count_documents(self, query, **_kwargs):
        return len(self.find(query))

    @_locked
    def create_index(self, keys, **kwargs):
        if isinstance(keys, str):
            keys = [(keys, 1)]
        name = kwargs.get("name") or "_".join(f"{k}_{d}" for k, d in keys)
        self.__dict__.setdefault("indexes", {"_id_": {}})[name] = kwargs
        return name

    def create_indexes(self, indexes, **_kwargs):
        return [
            self.create_index(list(options.pop("key").items()), **options)
            for options in (dict(index.document) for index in indexes)
        ]

    @_locked
    def index_information(self):
        return dict(self.__dict__.setdefault("indexes", {"_id_": {}}))

    @_locked
    def drop_index(self, name):
        self.__dict__.setdefault("indexes", {"_id_": {}}).pop(name)

    @_locked
    def insert_one(self, document, **_kwargs):
        if self.find_one({"_id": document["_id"]}) is not None:
            raise DuplicateKeyError("Synthetic duplicate document")
        self.rows.append(copy.deepcopy(document))
        return SimpleNamespace(inserted_id=document["_id"])

    @_locked
    def insert_many(self, documents, **kwargs):
        for document in documents:
            self.insert_one(document, **kwargs)

    @_locked
    def replace_one(self, query, document, *, upsert=False, **_kwargs):
        _check_query(query)
        document = copy.deepcopy(document)
        if "_id" not in document and "_id" in query:
            document["_id"] = query["_id"]
        for index, current in enumerate(self.rows):
            if _matches(current, query):
                self.rows[index] = copy.deepcopy(document)
                return SimpleNamespace(matched_count=1)
        if upsert:
            self.insert_one(document)
        return SimpleNamespace(matched_count=0)

    @_locked
    def delete_many(self, query, **_kwargs):
        _check_query(query)
        before = len(self.rows)
        self.rows[:] = [row for row in self.rows if not _matches(row, query)]
        return SimpleNamespace(deleted_count=before - len(self.rows))

    @_locked
    def delete_one(self, query, **_kwargs):
        _check_query(query)
        row = next((r for r in self.rows if _matches(r, query)), None)
        if row is not None:
            self.rows.remove(row)
        return SimpleNamespace(deleted_count=int(row is not None))

    @_locked
    def update_many(self, query, update, **_kwargs):
        _check_query(query)
        _check_update(update)
        count = 0
        for row in self.rows:
            if _matches(row, query):
                _apply(row, update)
                count += 1
        return SimpleNamespace(matched_count=count, modified_count=count)

    @_locked
    def update_one(self, query, update, *, upsert=False, **_kwargs):
        _check_query(query)
        _check_update(update)
        for row in self.rows:
            if _matches(row, query):
                _apply(row, update)
                return SimpleNamespace(matched_count=1, modified_count=1)
        if not upsert:
            return SimpleNamespace(matched_count=0, modified_count=0)
        row = {k: v for k, v in copy.deepcopy(query).items() if not k.startswith("$")}
        row.update(copy.deepcopy(update.get("$setOnInsert", {})))
        _apply(row, update)
        self.insert_one(row)
        return SimpleNamespace(
            matched_count=0, modified_count=0, upserted_id=row["_id"]
        )

    @_locked
    def find_one_and_update(self, query, update, *, return_document=False, **_kwargs):
        _check_query(query)
        _check_update(update)
        for row in self.rows:
            if _matches(row, query):
                before = copy.deepcopy(row)
                _apply(row, update)
                return copy.deepcopy(row) if return_document else before
        return None

    @_locked
    def drop(self):
        names = self.database.collections
        for name in [key for key, value in names.items() if value is self]:
            del names[name]
        self.rows = []

    @_locked
    def rename(self, name, *, dropTarget=False):
        if dropTarget is not True:
            raise AssertionError("Unsupported synthetic rename")
        if self not in self.database.collections.values():
            raise OperationFailure("source namespace does not exist", code=26)
        # Callers keep a reference to the target, so only its rows are replaced.
        rows = self.rows
        self.drop()
        self.database[name].rows = rows

    @_locked
    def bulk_write(self, requests, **_kwargs):
        upserted = 0
        for request in requests:
            if isinstance(request, ReplaceOne):
                self.replace_one(
                    request._filter, request._doc, upsert=bool(request._upsert)
                )
            elif isinstance(request, DeleteOne):
                self.delete_one(request._filter)
            elif isinstance(request, UpdateOne):
                result = self.update_one(
                    request._filter, request._doc, upsert=bool(request._upsert)
                )
                upserted += hasattr(result, "upserted_id")
            elif isinstance(request, UpdateMany):
                self.update_many(request._filter, request._doc)
            elif isinstance(request, DeleteMany):
                self.delete_many(request._filter)
            elif isinstance(request, InsertOne):
                self.insert_one(request._doc)
            else:
                raise AssertionError("Unsupported synthetic database operation")
        return SimpleNamespace(upserted_count=upserted)


class Database:
    def __init__(self, lock=None):
        self.collections = {}
        self._lock = lock if lock is not None else threading.RLock()

    @_locked
    def __getitem__(self, name):
        if name not in self.collections:
            self.collections[name] = Collection(self._lock)
            self.collections[name].database = self
        return self.collections[name]

    def __getattr__(self, name):
        return self[name]

    @_locked
    def list_collection_names(self):
        return list(self.collections)

    @_locked
    def create_collection(self, name):
        if name in self.collections:
            raise CollectionInvalid(f"collection {name} already exists")
        return self[name]


class TransactionSession:
    """Marks work inside a transaction, where MongoDB refuses some stages."""


class FakeMongoBackend:
    def __init__(self):
        self._lock = threading.RLock()
        self.db = Database(self._lock)
        # Snapshot-isolation interleavings are exercised against disposable MongoDB.
        self.client = SimpleNamespace(
            start_session=lambda **_kwargs: nullcontext(object())
        )
        self.single_commands = False
        self._settings_lock = threading.RLock()
        self.deletion_lock = threading.Lock()
        self._settings_cached = False
        self._settings_document = None

    def ping(self):
        pass

    def fence(self, _session):
        pass

    def check_owner(self):
        pass

    def write(self, collection, method, *args, **kwargs):
        return getattr(collection, method)(*args, **kwargs)

    @contextmanager
    def session_transaction(self):
        with self._lock:
            before = {
                name: copy.deepcopy(value.rows)
                for name, value in self.db.collections.items()
            }
            try:
                yield TransactionSession()
            except BaseException:
                for name, collection in self.db.collections.items():
                    collection.rows = before.get(name, [])
                raise

    def transaction(self, operation):
        with self.session_transaction() as session:
            return operation(session)


def register_test_backend(monkeypatch, settings_or_directory, backend=None):
    """Opt a fixture into a fake backend without changing production selection."""
    from tgdrive.storage import mongo

    directory = getattr(
        settings_or_directory, "resolved_data_dir", settings_or_directory
    )
    backend = backend or FakeMongoBackend()
    monkeypatch.setitem(mongo._directories, directory.resolve(), backend)

    def configured(data_dir, _uri, _database="tgdrive"):
        result = mongo.for_directory(data_dir)
        if result is None:
            raise AssertionError(
                "Register an isolated MongoDB backend for this fixture"
            )
        return result

    monkeypatch.setattr(mongo, "configure", configured)
    return backend


_STORE_BACKENDS = {}


def new_store(path=None, backend=None):
    """Create an isolated MongoStore; ``path`` only names it for reopen_store."""
    from tgdrive.storage.mongo_store import MongoStore

    backend = backend or FakeMongoBackend()
    store = MongoStore.create(cast(MongoBackend, backend))
    if path is not None:
        _STORE_BACKENDS[str(path)] = backend
    return store


def commit_unseen_change(store):
    """Commit a change like any catalog write, for tests that patch its rows."""
    with store._transaction(write=True):
        store._catalog_session._pending.note("nodes", None, listed=True)
        store._catalog_session.bump()


def reopen_store(path):
    """Open a new MongoStore over the database created by ``new_store(path)``."""
    from tgdrive.storage.mongo_store import MongoStore

    return MongoStore(cast(MongoBackend, _STORE_BACKENDS[str(path)]))


def catalog_counters(payload):
    from tgdrive.storage.portable_catalog import PortableCatalog

    return PortableCatalog.counters(payload)


def store_from_payload(payload, *, revoke_shares=False):
    """Load a validated portable catalog into a fresh synthetic database."""
    from tgdrive.storage.mongo_store import MongoStore
    from tgdrive.storage.portable_catalog import PortableCatalog
    from tgdrive.storage.store import SCHEMA_VERSION

    PortableCatalog.validate_payload(payload)
    backend = FakeMongoBackend()
    db = backend.db
    revision = payload["revision"] + (1 if revoke_shares and payload["shares"] else 0)
    db.catalog.insert_one(
        {
            "_id": "catalog",
            "schema_version": SCHEMA_VERSION,
            "drive_id": payload["drive_id"],
            "revision": revision,
            "backed_up_revision": payload["backed_up_revision"],
            "generation": 0,
            "storage_channel_id": payload.get("storage_channel_id"),
            **catalog_counters(payload),
        }
    )
    db.nodes.insert_many(PortableCatalog.mongo_nodes(payload))
    if not revoke_shares:
        db.shares.insert_many([dict(row, _id=row["id"]) for row in payload["shares"]])
    db.operations.insert_many(
        [dict(row, _id=row["operation_id"]) for row in payload.get("operations", [])]
    )
    db.deletions.insert_many(
        [dict(row, _id=row["id"]) for row in payload.get("deletions", [])]
    )
    db.preparations.insert_many(
        [
            dict(row, _id=row["request_id"])
            for row in payload.get("folder_preparations", [])
        ]
    )
    return MongoStore(cast(MongoBackend, backend))
