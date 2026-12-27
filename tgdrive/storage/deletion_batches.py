"""Bounded companion rows for large deletion intents."""

import json
import sqlite3
from collections import Counter, defaultdict
from collections.abc import Callable
from contextlib import closing, contextmanager
from itertools import groupby
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from tgdrive.core.errors import ValidationError
from tgdrive.storage.store import _strict_int, _validate_id

# Each bucket can hold at most this many distinct Telegram message IDs.
BUCKET_SIZE = 512


def node_messages(row):
    if row["kind"] != "file":
        return set()
    messages = {row["message_id"]}
    messages.update(part["message_id"] for part in row.get("parts") or ())
    if row.get("poster"):
        messages.add(row["poster"]["message_id"])
    if row.get("thumbnail"):
        messages.add(row["thumbnail"]["message_id"])
    if row.get("storyboard"):
        messages.add(row["storyboard"]["message_id"])
    return messages


class DeletionPlan:
    """The items of a subtree on disk, with how often each message is used."""

    def __init__(self, database: sqlite3.Connection):
        self._database = database
        database.executescript(
            """
            PRAGMA journal_mode=OFF;
            CREATE TABLE nodes (
                position INTEGER PRIMARY KEY, node TEXT NOT NULL,
                is_file INTEGER NOT NULL, size INTEGER NOT NULL,
                messages TEXT NOT NULL
            );
            CREATE TABLE refs (
                message INTEGER PRIMARY KEY, remaining INTEGER NOT NULL
            );
            """
        )
        self.items = 0

    def add(self, row: dict[str, Any]) -> None:
        messages = node_messages(row)
        self._database.execute(
            "INSERT INTO nodes VALUES(?,?,?,?,?)",
            (
                self.items,
                row["_id"],
                row["kind"] == "file",
                row["size"],
                json.dumps(sorted(messages)),
            ),
        )
        self._database.executemany(
            "INSERT INTO refs VALUES(?,1) "
            "ON CONFLICT(message) DO UPDATE SET remaining=remaining+1",
            ((message,) for message in messages),
        )
        self.items += 1

    def messages(self):
        """Every message in the subtree, in order."""
        for (message,) in self._database.execute(
            "SELECT message FROM refs ORDER BY message"
        ):
            yield message

    def batches(self, batch_size: int):
        """Removes the plan's items from the end, so read ``messages`` first."""
        # Catalog traversal was breadth-first, so reversing it removes children
        # before their parents and keeps every committed snapshot connected.
        database = self._database
        database.execute("CREATE INDEX refs_remaining ON refs(remaining)")
        cursor = database.execute(
            "SELECT node, is_file, size, messages FROM nodes ORDER BY position DESC"
        )
        while rows := cursor.fetchmany(batch_size):
            references = Counter(
                message for _, _, _, ids in rows for message in json.loads(ids)
            )
            database.executemany(
                "UPDATE refs SET remaining=remaining-? WHERE message=?",
                ((count, message) for message, count in references.items()),
            )
            removed = [
                message
                for (message,) in database.execute(
                    "SELECT message FROM refs WHERE remaining=0"
                )
            ]
            database.execute("DELETE FROM refs WHERE remaining=0")
            yield (
                [node for node, _, _, _ in rows],
                sum(is_file for _, is_file, _, _ in rows),
                sum(size for _, is_file, size, _ in rows if is_file),
                removed,
            )


@contextmanager
def deletion_plan(descendants, found: Callable[[int], object] = lambda _items: None):
    """Disk-backed leaf-first plan; ``found`` hears now and then how many items."""
    with (
        TemporaryDirectory(prefix="tgdrive-deletion-") as directory,
        closing(sqlite3.connect(Path(directory) / "plan.sqlite")) as database,
    ):
        plan = DeletionPlan(database)
        for row in descendants:
            plan.add(row)
            if plan.items % 1000 == 0:
                found(plan.items)
        yield plan


def bucket_messages(messages):
    buckets = defaultdict(set)
    for message in messages:
        buckets[(message - 1) // BUCKET_SIZE].add(message)
    return buckets


def batch_id(intent_id, bucket):
    return f"{intent_id}:{bucket}"


def batch_rows(intent_id, messages):
    """Companion rows for these messages, which must come in order."""
    for bucket, members in groupby(messages, lambda item: (item - 1) // BUCKET_SIZE):
        listed = list(members)
        yield {
            "_id": batch_id(intent_id, bucket),
            "intent_id": intent_id,
            "bucket": bucket,
            "message_ids": listed,
            "pending_message_ids": listed.copy(),
        }


def is_unlisted(header: dict[str, Any]) -> bool:
    """Accepted at once; its job still has to list the messages.

    Nothing is removed before that, so the item is still whole.
    """
    return header.get("message_count") == 0


def validate_batch(row):
    if set(row) != {"_id", "intent_id", "bucket", "message_ids", "pending_message_ids"}:
        raise ValidationError("Invalid deletion batch")
    intent_id = _validate_id(row["intent_id"])
    bucket = _strict_int(row["bucket"], "deletion bucket")
    if row["_id"] != batch_id(intent_id, bucket):
        raise ValidationError("Invalid deletion batch identity")
    messages, pending = row["message_ids"], row["pending_message_ids"]
    if (
        not isinstance(messages, list)
        or not isinstance(pending, list)
        or not 1 <= len(messages) <= BUCKET_SIZE
        or len(pending) > len(messages)
    ):
        raise ValidationError("Invalid deletion batch size")
    known = {_strict_int(value, "message_id", 1) for value in messages}
    remaining = {_strict_int(value, "message_id", 1) for value in pending}
    if (
        len(known) != len(messages)
        or len(remaining) != len(pending)
        or not remaining <= known
        or any((value - 1) // BUCKET_SIZE != bucket for value in known)
    ):
        raise ValidationError("Invalid deletion batch messages")
    return row


def batched_count(header):
    if "message_count" not in header:
        return None
    count = _strict_int(header["message_count"], "deletion message count", 1)
    if (
        header["state"] == "completed"
        or header["message_ids"] != []
        or header["pending_message_ids"] != []
    ):
        raise ValidationError("Invalid batched deletion header")
    return count


def listed_deletions(db, session) -> dict[str, Any]:
    """A query for the deletions that a backup can hold.

    One whose messages are not all listed yet has removed nothing. The backup then
    holds its whole item in Trash, like a backup from just before the deletion.
    """
    unlisted = [
        row["_id"]
        for row in db.deletions.find({"message_count": 0}, {"_id": 1}, session=session)
    ]
    if not unlisted:
        return {}
    return {"_id": {"$nin": unlisted}, "intent_id": {"$nin": unlisted}}
