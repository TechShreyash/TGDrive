"""Permanent deletion intents, batched manifests, and staged subtree cleanup."""

from __future__ import annotations

import secrets
import time
from collections.abc import Callable, Sequence
from contextlib import closing
from datetime import UTC, datetime
from functools import partial
from itertools import batched, chain, islice
from typing import Any

from pymongo import InsertOne, UpdateOne

from tgdrive.core.errors import (
    CorruptStoreError,
    NotFoundError,
    RootMutationError,
    TrashedItemError,
    ValidationError,
)
from tgdrive.storage import deletion_batches
from tgdrive.storage import store as _store_mod
from tgdrive.storage.catalog_common import (
    RECORD_RETENTION,
    CatalogGraph,
    Resolved,
    ensure_visible,
    is_hidden,
    node_record,
)
from tgdrive.storage.catalog_session import CatalogSession, Statement
from tgdrive.storage.catalog_tree import CatalogTreeDomain
from tgdrive.storage.deletion_batches import (
    DeletionPlan,
    batch_id,
    batch_rows,
    bucket_messages,
    deletion_plan,
    is_request,
    node_messages,
)
from tgdrive.storage.portable_catalog import PortableCatalog
from tgdrive.storage.store import ROOT_ID, _strict_int, _validate_channel_id

# Companion rows sent together; each holds up to 512 Telegram message IDs.
_MANIFEST_ROWS = 500
# Accepting a deletion reads this many items below the selected folders while other
# changes wait. With more, each deletion's own job lists the messages first.
LISTED_AT_ONCE = 1_000
# Those deletions wait in the catalog document, which every change reads. With this
# many in it, all messages are listed at once after all.
_MAX_REQUESTS = 1_000

# In the ``error`` field of a pending intent that has removed a part. Such an item
# must never be shown again, even if the job that knew about it is lost.
_REMOVING = "Its contents are being removed"

# The field of the catalog document with the deletions that are not listed yet.
_REQUESTS = "deletion_requests"

_FILE_MESSAGES = {
    "_id": 1,
    "parent_id": 1,
    "kind": 1,
    "size": 1,
    "message_id": 1,
    "parts": 1,
    "poster": 1,
    "thumbnail": 1,
    "storyboard": 1,
}


class CatalogDeletionDomain:
    """Permanent deletion intents, batched message manifests, and cleanup."""

    def __init__(
        self,
        session: CatalogSession,
        graph: CatalogGraph,
        tree: CatalogTreeDomain,
    ):
        self._session = session
        self._graph = graph
        self._tree = tree

    def _requests(self) -> dict[str, dict[str, Any]]:
        return self._session.deletion_requests

    def _unfinished(self, intent_id: str) -> dict[str, Any] | None:
        """A deletion by its ID, wherever it is kept; it may also be completed."""
        # In this order: listing its messages moves a request to the deletions.
        return self._requests().get(intent_id) or self._session.find_one(
            "deletions", {"_id": intent_id}
        )

    def _update(self, row: dict[str, Any], changes: dict[str, Any]) -> None:
        """Save these fields of an intent together with a new revision."""
        identity = row["id"]
        if is_request(row):
            fields = {f"{_REQUESTS}.{identity}.{k}": v for k, v in changes.items()}
            self._session.bump()
            self._session.change_requests({"$set": fields})
            return
        self._session.change(
            "deletions", "update_one", {"_id": identity}, {"$set": changes}
        )
        self._session.bump()

    def _forget_requests(self, identities: Sequence[str]) -> None:
        fields = {f"{_REQUESTS}.{identity}": "" for identity in identities}
        self._session.change_requests({"$unset": fields})

    def iter_messages(self, identity: str):
        root = self._graph.get(identity, full=True)
        if root is None:
            raise NotFoundError("Catalog item is unavailable")
        rows = chain(
            (root,) if root["kind"] == "file" else (),
            self._graph.walk(identity, _FILE_MESSAGES),
        )
        for row in rows:
            yield from node_messages(row)

    def messages(self, identity: str) -> list[int]:
        return sorted(set(self.iter_messages(identity)))

    def message_ids(self, path: str, *, include_trashed: bool = False) -> list[int]:
        with self._session.transaction():
            node, _, chain_nodes = self._graph.resolve(path)
            ensure_visible(chain_nodes, include_trashed)
            return self.messages(node["_id"])

    def remove_subtree(self, identity: str) -> None:
        """Forget catalog rows in batches within the enclosing transaction."""
        batch_size = self._graph.batch_size
        identities = chain(
            (identity,), (row["_id"] for row in self._graph.walk(identity))
        )
        deadline = datetime.now(UTC) + RECORD_RETENTION
        for batch in batched(identities, batch_size, strict=False):
            self.remove_nodes(list(batch), deadline)

    def remove_nodes(self, identities: list[str], deadline: datetime) -> int:
        query = {"$in": identities}
        removed = self._session.change(
            "nodes", "delete_many", {"_id": query}, nodes=identities
        )
        self._session.change("shares", "delete_many", {"node_id": query})
        # Keep upload receipts as tombstones so replay cannot recreate media.
        self._session.change(
            "operations",
            "update_many",
            {"node_id": query},
            {"$set": {"expire_at": deadline}},
        )
        return removed.deleted_count

    def delete(self, path: str) -> list[Any]:
        def change() -> list[Any]:
            node, _, chain_nodes = self._graph.resolve(path, fresh=True)
            if node["_id"] == ROOT_ID:
                raise RootMutationError("The root folder cannot be deleted")
            self._graph.ensure_mutable(chain_nodes, descendants=True)
            if self.messages(node["_id"]):
                raise ValidationError("Files require a permanent deletion intent")
            folders = 0
            if not is_hidden(chain_nodes):
                counted = self._tree.totals([node], skip=lambda row: row["trashed"])
                assert counted is not None
                folders = counted[1]
            self.remove_subtree(node["_id"])
            self._session.bump(folders=-folders)
            return []

        return self._session.run(change)

    def _validate_targets(
        self, paths: Sequence[str]
    ) -> tuple[list[Resolved], dict[str, dict[str, Any]]]:
        """The selected items, and the unfinished deletions some already have."""
        selection = self._graph.resolve_all(paths)
        if any(node["_id"] == ROOT_ID for node, _, _ in selection):
            raise RootMutationError("The root folder cannot be deleted")
        self._graph.ensure_demo_mutable(
            *(row[2] for row in selection), descendants=True
        )
        # Requests first: one that is listed meanwhile is then found twice.
        requests = self._requests().values()
        prior = {row["root_id"]: row for row in requests} | {
            row["root_id"]: row
            for row in self._session.find(
                "deletions",
                {
                    "root_id": {"$in": [node["_id"] for node, _, _ in selection]},
                    "state": {"$ne": "completed"},
                },
            )
        }
        new = [row[2] for row in selection if row[0]["_id"] not in prior]
        if new:
            self._graph.ensure_mutable(*new, descendants=True)
        for chain_nodes in new:
            if not chain_nodes[-1]["trashed"] or is_hidden(chain_nodes[:-1]):
                raise TrashedItemError(
                    "Permanent deletion requires a top-level trash item"
                )
        return selection, prior

    def validate_deletion(self, path: str) -> dict[str, Any]:
        return self.validate_deletions([path])[0]

    def validate_deletions(self, paths: Sequence[str]) -> list[dict[str, Any]]:
        """Check that every item can be deleted permanently, changing nothing."""
        with self._session.transaction():
            selection, _ = self._validate_targets(paths)
            return [node_record(node, path) for node, path, _ in selection]

    def begin_deletion(
        self, path: str, *, channel_id: int | None = None
    ) -> dict[str, Any]:
        intent = self.begin_deletions([path], channel_id=channel_id)[0]
        intent.pop("new", None)
        return intent

    def begin_deletions(
        self, paths: Sequence[str], *, channel_id: int | None = None
    ) -> list[dict[str, Any]]:
        """Record the permanent deletion of a selection, all of it or nothing.

        ``new`` marks the intents that this call created.
        """
        if channel_id is not None:
            _validate_channel_id(channel_id)
        return self._session.run(lambda: self._begin(paths, channel_id))

    def _begin(
        self, paths: Sequence[str], channel_id: int | None
    ) -> list[dict[str, Any]]:
        selection, intents = self._validate_targets(paths)
        if channel_id is not None and any(
            row["channel_id"] != channel_id for row in intents.values()
        ):
            raise ValidationError("Deletion channel does not match")
        new = {
            node["_id"]: (node, path)
            for node, path, _ in selection
            if node["_id"] not in intents
        }
        if new:
            messages = self._messages([node for node, _ in new.values()])
            created = _store_mod._utc_now()
            headers = []
            requests = {}
            for identity, (_, path) in new.items():
                header, manifest = self._intent(messages[identity])
                header |= {
                    "root_id": identity,
                    "path": path,
                    "channel_id": channel_id,
                    "state": "pending",
                    "created_at": created,
                    "error": None,
                }
                intents[identity] = header
                if is_request(header):
                    requests[f"{_REQUESTS}.{header['id']}"] = header
                    continue
                if manifest:
                    self._session.change("deletions", "insert_many", manifest)
                headers.append(header | {"_id": header["id"]})
            namespace = self._session.namespace("deletions")
            statements: list[tuple[str, Statement]] = [
                ("deletions", InsertOne(row, namespace=namespace)) for row in headers
            ]
            revoked = self._tree.revoke_under([node for node, _ in new.values()])
            self._session.apply([*statements, *revoked], revisions=len(new))
            if requests:
                self._session.change_requests({"$set": requests})
        return [
            PortableCatalog.strip_deletion(intents[node["_id"]])
            | ({"new": True} if node["_id"] in new else {})
            for node, _, _ in selection
        ]

    def withdraw_deletions(self, intent_ids: Sequence[str]) -> None:
        """Take back new intents that nothing works on; their items stay in Trash."""
        # Failed, or already removing: neither has the error field empty.
        untouched = {"state": "pending", "error": None}

        def change() -> None:
            pending = [
                row["_id"]
                for row in self._session.find(
                    "deletions",
                    {"_id": {"$in": list(intent_ids)}, **untouched},
                    {"_id": 1},
                )
            ]
            for field in ("_id", "intent_id"):
                self._session.change(
                    "deletions", "delete_many", {field: {"$in": pending}}
                )
            requests = self._requests()
            unlisted = [
                identity
                for identity in intent_ids
                if (row := requests.get(identity)) is not None
                and untouched.items() <= row.items()
            ]
            self._session.bump()
            if unlisted:
                self._forget_requests(unlisted)

        self._session.run(change)

    def _messages(self, nodes: Sequence[dict[str, Any]]) -> dict[str, set[int] | None]:
        """Every Telegram message of each selected item and its contents.

        None stands for folders whose contents are too many to read right now.
        """
        messages: dict[str, set[int]] = {node["_id"]: set() for node in nodes}
        # The selected item that each folder belongs to.
        folders = [node["_id"] for node in nodes if node["kind"] == "folder"]
        owner = dict(zip(folders, folders, strict=True))
        files = [node["_id"] for node in nodes if node["kind"] == "file"]
        for batch in batched(files, self._graph.batch_size, strict=False):
            query = {"_id": {"$in": list(batch)}}
            for row in self._session.find("nodes", query, _FILE_MESSAGES):
                messages[row["_id"]] = node_messages(row)
        room = len(self._requests()) + len(folders) <= _MAX_REQUESTS
        for count, row in enumerate(self._graph.walk(folders, _FILE_MESSAGES)):
            if room and count == LISTED_AT_ONCE:
                return {**messages, **dict.fromkeys(folders)}
            root = owner[row["parent_id"]]
            if row["kind"] == "folder":
                owner[row["_id"]] = root
            else:
                messages[root] |= node_messages(row)
        return {**messages}

    @staticmethod
    def _intent(
        messages: set[int] | None,
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        """A new intent with its messages, or companion rows when they are many."""
        identity = secrets.token_urlsafe(16)
        header: dict[str, Any] = {
            "id": identity,
            "message_ids": [],
            "pending_message_ids": [],
        }
        if messages is None:
            header["message_count"] = 0  # See ``is_request``.
            return header, []
        if len(messages) <= deletion_batches.BUCKET_SIZE:
            header["message_ids"] = sorted(messages)
            header["pending_message_ids"] = sorted(messages)
            return header, []
        header["message_count"] = len(messages)
        return header, list(batch_rows(identity, sorted(messages)))

    def _deletion_batches(self, identity: str):
        cursor = self._session.find("deletions", {"intent_id": identity}).sort(
            "bucket", 1
        )
        try:
            yield from cursor
        finally:
            cursor.close()

    def deletion_intent(
        self, identity: str, *, include_completed: bool = False
    ) -> dict[str, Any] | None:
        with self._session.transaction():
            row = self._unfinished(identity)
        if row is None or (row["state"] == "completed" and not include_completed):
            return None
        return PortableCatalog.strip_deletion(row)

    def pending_deletions(self) -> list[dict[str, Any]]:
        with self._session.transaction():
            # Requests first: one that is listed meanwhile is then found twice.
            requests = self._requests()
            rows = self._session.find(
                "deletions", {"state": {"$in": ["pending", "failed"]}}
            )
            found = requests | {row["id"]: row for row in rows}
        return [PortableCatalog.strip_deletion(row) for row in found.values()]

    def confirm_deletion_messages(
        self, intent_id: str, message_ids: list[int] | set[int]
    ) -> None:
        validated = {_strict_int(value, "message_id", 1) for value in message_ids}

        def change() -> None:
            row = self._unfinished(intent_id)
            if row is None:
                raise NotFoundError("Deletion intent not found")
            if row["state"] == "completed":
                return
            changes: dict[str, Any] = {"state": "pending"}
            if row["error"] != _REMOVING:
                changes["error"] = None
            if is_request(row):
                if validated:
                    raise ValidationError("Confirmation contains unrelated messages")
            elif "message_count" in row:
                for bucket, messages in bucket_messages(validated).items():
                    identity = batch_id(intent_id, bucket)
                    batch = self._session.find_one("deletions", {"_id": identity})
                    if batch is None or not messages <= set(batch["message_ids"]):
                        raise ValidationError(
                            "Confirmation contains unrelated messages"
                        )
                    self._session.change(
                        "deletions",
                        "update_one",
                        {"_id": identity},
                        {"$pull": {"pending_message_ids": {"$in": sorted(messages)}}},
                    )
            else:
                if not validated <= set(row["message_ids"]):
                    raise ValidationError("Confirmation contains unrelated messages")
                changes["pending_message_ids"] = sorted(
                    set(row["pending_message_ids"]) - validated
                )
            self._update(row, changes)

        self._session.run(change)

    def fail_deletion(self, intent_id: str, error: object) -> None:
        """Show the item in Trash again with a reason, unless a part is gone."""

        def change() -> None:
            row = self._unfinished(intent_id)
            if row is None or row["state"] == "completed":
                raise NotFoundError("Active deletion intent not found")
            if row["error"] == _REMOVING:
                return
            self._update(row, {"state": "failed", "error": str(error)[:500]})

        self._session.run(change)

    def finish_deletion(
        self,
        intent_id: str,
        *,
        return_messages: bool = True,
        report: Callable[[int, int], object] = lambda _removed, _items: None,
    ) -> list[int]:
        """Forget a trashed subtree while retaining its Telegram documents.

        A large one goes in batches, each a complete change of its own. ``report``
        hears how many items are gone, and of how many. It may raise to stop; a
        later call goes on with what is left.
        """
        row = self._unfinished(intent_id)
        if row is None:
            raise NotFoundError("Deletion intent not found")
        # The pending intent excludes moves, restores and new uploads into its
        # subtree, so all reads and removals below see the same items.
        if row["state"] == "completed" or self._is_small(row["root_id"]):
            return self._finish_deletion_atomic(
                intent_id, return_messages=return_messages
            )
        # Check the root before pruning anything.
        root = self._deletion_chain(row)[-1]["_id"]
        with (
            self._session.backend.deletion_lock,
            deletion_plan(
                self._graph.walk(root, _FILE_MESSAGES), lambda found: report(0, found)
            ) as plan,
        ):
            messages = list(plan.messages()) if return_messages else []
            if is_request(row):
                self._list_messages(intent_id, plan, lambda: report(0, plan.items))
            removed = 0
            for batch in plan.batches(self._graph.batch_size):
                report(removed, plan.items)
                started = time.monotonic()
                self._session.run(partial(self._remove_batch, intent_id, *batch))
                removed += len(batch[0])
                # Other changes waited for this batch; leave them a gap.
                time.sleep(min((time.monotonic() - started) / 4, 0.25))
            report(removed, plan.items)
            self._finish_deletion_atomic(intent_id, return_messages=False)
            return messages

    def _is_small(self, root: str) -> bool:
        """Whether one transaction can remove everything below this item."""
        batch_size = self._graph.batch_size
        with closing(self._graph.walk(root)) as descendants:
            return sum(1 for _ in islice(descendants, batch_size + 1)) <= batch_size

    def _list_messages(
        self, intent_id: str, plan: DeletionPlan, check: Callable[[], object]
    ) -> None:
        """Save the messages of a large subtree before anything is removed.

        One transaction, so every saved state has all of them or none: a backup of
        it is complete, and an older version can finish the deletion. A million
        messages with consecutive numbers fit about 2,000 rows.
        """
        session = self._session

        def change() -> None:
            row = self._requests().get(intent_id)
            if row is None:
                raise CorruptStoreError("Deletion intent changed during cleanup")
            header = {"_id": intent_id} | row
            if count := plan.message_count():
                header["message_count"] = count
            else:
                del header["message_count"]
            for rows in batched(
                batch_rows(intent_id, plan.messages()), _MANIFEST_ROWS, strict=False
            ):
                check()
                session.change("deletions", "insert_many", list(rows))
            session.change("deletions", "insert_one", header)
            session.bump()
            self._forget_requests([intent_id])

        session.run(change)

    def _remove_batch(
        self,
        intent_id: str,
        identities: list[str],
        files: int,
        size: int,
        removed: list[int],
    ) -> None:
        row = self._session.find_one("deletions", {"_id": intent_id})
        if row is None or row["state"] == "completed":
            raise CorruptStoreError("Deletion intent changed during cleanup")
        deadline = datetime.now(UTC) + RECORD_RETENTION
        if self.remove_nodes(identities, deadline) != len(identities):
            raise CorruptStoreError("Deletion subtree changed during cleanup")
        if row["error"] != _REMOVING:
            self._session.change(
                "deletions",
                "update_one",
                {"_id": intent_id},
                {"$set": {"error": _REMOVING}},
            )
        self._forget_deletion_messages(row, removed)
        self._session.bump(trashed_files=-files, trashed_bytes=-size)

    def _forget_deletion_messages(
        self, row: dict[str, Any], removed: list[int]
    ) -> None:
        if not removed:
            return
        batch_size = self._graph.batch_size
        identity = row["id"]
        if "message_count" not in row:
            if not set(removed) <= set(row["message_ids"]):
                raise CorruptStoreError(
                    "Deletion messages do not match the retained subtree"
                )
            fields = {
                key: {"$in": removed} for key in ("message_ids", "pending_message_ids")
            }
            self._session.change(
                "deletions", "update_one", {"_id": identity}, {"$pull": fields}
            )
            return
        for batches in batched(
            bucket_messages(removed).items(), batch_size, strict=False
        ):
            requested = {batch_id(identity, bucket): ids for bucket, ids in batches}
            known = {
                manifest["_id"]: set(manifest["message_ids"])
                for manifest in self._session.find(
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
                self._session.change(
                    "deletions", "delete_many", {"_id": {"$in": empty}}
                )
            if updates:
                self._session.change("deletions", "bulk_write", updates, ordered=False)
        remaining = row["message_count"] - len(removed)
        if remaining < 0:
            raise CorruptStoreError("Invalid deletion message count")
        update = (
            {"$inc": {"message_count": -len(removed)}}
            if remaining
            else {"$unset": {"message_count": ""}}
        )
        self._session.change("deletions", "update_one", {"_id": identity}, update)

    def _deletion_chain(self, row: dict[str, Any]) -> list[dict[str, Any]]:
        # Nothing is removed on the word of a remembered answer.
        chain_nodes = self._graph.ancestors(row["root_id"], fresh=True)
        self._graph.ensure_demo_mutable(chain_nodes, descendants=True)
        if not chain_nodes[-1]["trashed"] or is_hidden(chain_nodes[:-1]):
            raise TrashedItemError("Permanent deletion requires a top-level trash item")
        return chain_nodes

    def _deletion_messages(self, row: dict[str, Any]) -> list[int]:
        if is_request(row):
            return self.messages(row["root_id"])
        if "message_count" not in row:
            return row["message_ids"].copy()
        return [
            message
            for batch in self._deletion_batches(row["id"])
            for message in sorted(batch["message_ids"])
        ]

    def _finish_deletion_atomic(
        self, intent_id: str, *, return_messages: bool
    ) -> list[int]:
        def change() -> list[int]:
            row = self._unfinished(intent_id)
            if row is None:
                raise NotFoundError("Deletion intent not found")
            messages = self._deletion_messages(row) if return_messages else []
            if row["state"] != "completed":
                self._deletion_chain(row)
                files, _folders, size = self._tree.subtree_totals(row["root_id"])
                self.remove_subtree(row["root_id"])
                completed = {
                    "state": "completed",
                    "error": None,
                    "message_ids": [],
                    "pending_message_ids": [],
                    "expire_at": datetime.now(UTC) + RECORD_RETENTION,
                }
                if is_request(row):
                    record = {"_id": intent_id} | row | completed
                    del record["message_count"]
                    self._session.change("deletions", "insert_one", record)
                else:
                    if "message_count" in row:
                        self._session.change(
                            "deletions", "delete_many", {"intent_id": intent_id}
                        )
                    self._session.change(
                        "deletions",
                        "update_one",
                        {"_id": intent_id},
                        {"$set": completed, "$unset": {"message_count": ""}},
                    )
                self._session.bump(trashed_files=-files, trashed_bytes=-size)
                if is_request(row):
                    self._forget_requests([intent_id])
            return messages

        return self._session.run(change)
