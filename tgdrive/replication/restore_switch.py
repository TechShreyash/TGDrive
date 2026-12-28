"""Load a restored drive next to the live one, then switch to it in small steps.

One transaction cannot hold a large catalog, because MongoDB ends it after about
a minute. The restored rows are therefore loaded into separate collections in
fenced batches while the live drive stays untouched. One small transaction then
saves everything the switch still needs, and from there each step can be
repeated, so a crash at any point continues from MongoDB alone.

The marker in ``runtime`` has two phases. While it says ``loading``, the live
drive is complete and the separate collections may be thrown away. Once it says
``switching``, they may hold the only copy: they are never filled or dropped
again, only renamed. The same transaction that writes ``switching`` removes the
catalog document, and the one that ends the switch writes the new one, so a
catalog beside a ``switching`` marker means that another version took over.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from itertools import islice
from typing import Any

from bson import BSON
from pymongo.errors import PyMongoError

from tgdrive.recovery.stopping import check_stop
from tgdrive.storage.mongo import DatabaseUnavailable

logger = logging.getLogger(__name__)

MARKER = "restore"
# Everything a restore replaces. Collections without restored rows become empty.
COLLECTIONS = (
    "nodes",
    "shares",
    "operations",
    "deletions",
    "preparations",
    "jobs",
    "receipts",
    "bot_folders",
    "backups",
    "settings",
    "sessions",
    "identities",
)
_SIDE_NAME = re.compile(r"restore_[0-9a-f]{12}_[a-z_]+")
_BATCH_ROWS = 1000
_BATCH_BYTES = 8 * 1024**2


@contextmanager
def _confirmed():
    """Report a failed command without its text, which can name the server."""
    try:
        yield
    except PyMongoError:
        raise DatabaseUnavailable(
            "MongoDB could not confirm a step of the restore."
        ) from None


def side_name(identity: str, name: str) -> str:
    return f"restore_{identity[:12]}_{name}"


def _batches(rows: Iterator[dict[str, Any]]) -> Iterator[list[dict[str, Any]]]:
    batch: list[dict[str, Any]] = []
    size = 0
    for row in rows:
        encoded = len(BSON.encode(row))
        if batch and (len(batch) >= _BATCH_ROWS or size + encoded > _BATCH_BYTES):
            yield batch
            batch, size = [], 0
        batch.append(row)
        size += encoded
    if batch:
        yield batch


def _switching(marker) -> bool:
    return marker is not None and marker["phase"] == "switching"


def _refuse_switching(marker) -> None:
    if _switching(marker):
        raise DatabaseUnavailable("A restore that has begun must be finished first.")


def begin_loading(backend, identity: str) -> None:
    """Create the separate collections, or keep those this restore began."""
    with _confirmed():
        marker = backend.db.runtime.find_one({"_id": MARKER})
        _refuse_switching(marker)
        if marker is None or marker["id"] != identity:
            discard_loading(backend)
            backend.write(
                backend.db.runtime,
                "replace_one",
                {"_id": MARKER},
                {"_id": MARKER, "id": identity, "phase": "loading"},
                upsert=True,
            )
        present = set(backend.db.list_collection_names())
        for name in COLLECTIONS:
            if (side := side_name(identity, name)) not in present:
                backend.check_owner()
                backend.db.create_collection(side)


def load_rows(backend, identity: str, name: str, rows: Iterable) -> int:
    """Append rows in fenced batches, continuing after those already saved.

    ``rows`` must always come in the same order. The final count proves that
    nothing else touched the collection meanwhile, and is returned.
    """
    target = backend.db[side_name(identity, name)]
    iterator = iter(rows)
    try:
        with _confirmed():
            saved = target.count_documents({})
        expected = sum(1 for _ in islice(iterator, saved))
        for batch in _batches(iterator):
            # The next start continues after the rows that are saved by then.
            check_stop()

            def insert(session, batch=batch):
                backend.fence(session)
                marker = backend.db.runtime.find_one({"_id": MARKER}, session=session)
                if marker is None or marker["id"] != identity:
                    raise DatabaseUnavailable("This restore is no longer prepared.")
                _refuse_switching(marker)
                target.insert_many(batch, session=session)

            backend.transaction(insert)
            expected += len(batch)
        with _confirmed():
            if target.count_documents({}) != expected or expected < saved:
                discard_loading(backend)
                raise DatabaseUnavailable(
                    "The loaded rows do not match the backup and were removed."
                )
        return expected
    finally:
        close = getattr(iterator, "close", None)
        if close is not None:
            close()


def discard_loading(backend) -> None:
    """Remove rows of a restore that never switched; the live drive is intact."""
    with _confirmed():
        _refuse_switching(backend.db.runtime.find_one({"_id": MARKER}))
        _discard(backend, "loading")


def _discard(backend, phase: str) -> None:
    """Drop the separate collections first, so a stop in between repeats this."""
    for name in backend.db.list_collection_names():
        if _SIDE_NAME.fullmatch(name):
            backend.check_owner()
            backend.db[name].drop()
    backend.write(backend.db.runtime, "delete_one", {"_id": MARKER, "phase": phase})


def begin_switch(
    backend, identity: str, settings_rows, metadata, rows: dict[str, int], session
) -> None:
    """Hide the old catalog and save the new one's record, in one transaction.

    ``rows`` has the number of rows that were loaded into each collection.
    """
    side = backend.db[side_name(identity, "settings")]
    side.delete_many({}, session=session)
    side.insert_many(settings_rows, session=session)
    backend.db.catalog.delete_one({"_id": "catalog"}, session=session)
    backend.db.runtime.replace_one(
        {"_id": MARKER},
        {
            "_id": MARKER,
            "id": identity,
            "phase": "switching",
            "collections": list(COLLECTIONS),
            "rows": dict.fromkeys(COLLECTIONS, 0)
            | rows
            | {"settings": len(settings_rows)},
            "catalog": metadata,
        },
        upsert=True,
        session=session,
    )


def pending_restore(backend) -> dict[str, Any] | None:
    """Return the saved step of an unfinished restore, if there is one."""
    with _confirmed():
        return backend.db.runtime.find_one({"_id": MARKER})


def _check_rows(backend, collection: str, expected: int | None) -> None:
    """Never let a collection that lacks rows become part of the drive."""
    if expected is None or backend.db[collection].count_documents({}) == expected:
        return
    from tgdrive.replication.replica_activation import ActivationError

    raise ActivationError(
        "The restored rows in MongoDB are not complete, so the restore was stopped. "
        "The backup in Telegram is not changed. Restore it again into a new, empty "
        "database."
    )


def finish_switch(backend) -> str | None:
    """Complete a switch that has begun, and return the ID of its restore.

    Needs MongoDB only, and every step can repeat.
    """
    from tgdrive.transfers.task_history_index import HISTORY_INDEX

    marker = pending_restore(backend)
    if marker is None or not _switching(marker):
        return None
    rows = marker.get("rows", {})

    def replaced() -> bool:
        return backend.db.catalog.find_one({"_id": "catalog"}) is not None

    with _confirmed():
        if replaced():
            logger.warning(
                "An unfinished restore was removed, because this database was used "
                "with another version of TGDrive since then"
            )
            _discard(backend, "switching")
            return None
        present = set(backend.db.list_collection_names())
        # A finished rename leaves nothing to rename.
        waiting = {
            name: side
            for name in marker["collections"]
            if (side := side_name(marker["id"], name)) in present
        }
        for name, side in waiting.items():
            _check_rows(backend, side, rows.get(name))
        for name, side in waiting.items():
            # A rename cannot be fenced. Look once more right before each one.
            backend.check_owner()
            if replaced():
                raise DatabaseUnavailable("Another TGDrive uses this database now.")
            backend.db[side].rename(name, dropTarget=True)
        # Nothing writes files while the catalog is hidden.
        _check_rows(backend, "nodes", rows.get("nodes"))

    def commit(session):
        backend.fence(session)
        removed = backend.db.runtime.delete_one(
            {"_id": MARKER, "id": marker["id"], "phase": "switching"}, session=session
        )
        if not removed.deleted_count:
            return
        backend.db.runtime.delete_one({"_id": HISTORY_INDEX}, session=session)
        backend.db.catalog.replace_one(
            {"_id": "catalog"}, marker["catalog"], upsert=True, session=session
        )

    backend.transaction(commit)
    with backend._settings_lock:
        backend._settings_cached = False
        backend._settings_document = None
    return marker["id"]
