"""Permanent deletion intents, batched manifests, and staged subtree cleanup."""

from __future__ import annotations

import secrets
from contextlib import ExitStack, closing
from datetime import UTC, datetime
from itertools import batched, chain, islice
from typing import Any

from pymongo import UpdateOne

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
    ensure_visible,
    is_hidden,
    node_record,
)
from tgdrive.storage.catalog_session import CatalogSession
from tgdrive.storage.catalog_tree import CatalogTreeDomain
from tgdrive.storage.deletion_batches import (
    batch_id,
    bucket_messages,
    deletion_plan,
    node_messages,
)
from tgdrive.storage.portable_catalog import PortableCatalog
from tgdrive.storage.store import ROOT_ID, _strict_int, _validate_channel_id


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

    def iter_messages(self, identity: str):
        root = self._graph.get(identity, full=True)
        if root is None:
            raise NotFoundError("Catalog item is unavailable")
        rows = chain(
            (root,) if root["kind"] == "file" else (),
            self._graph.walk(
                identity,
                {
                    "_id": 1,
                    "kind": 1,
                    "message_id": 1,
                    "parts": 1,
                    "poster": 1,
                    "thumbnail": 1,
                    "storyboard": 1,
                },
            ),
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
        removed = self._session.db.nodes.delete_many(
            {"_id": query}, session=self._session.session
        )
        self._session.db.shares.delete_many(
            {"node_id": query}, session=self._session.session
        )
        # Keep upload receipts as tombstones so replay cannot recreate media.
        self._session.db.operations.update_many(
            {"node_id": query},
            {"$set": {"expire_at": deadline}},
            session=self._session.session,
        )
        return removed.deleted_count

    def delete(self, path: str) -> list[Any]:
        with self._session.transaction(write=True):
            node, _, chain_nodes = self._graph.resolve(path)
            if node["_id"] == ROOT_ID:
                raise RootMutationError("The root folder cannot be deleted")
            self._graph.ensure_mutable(chain_nodes, descendants=True)
            if self.messages(node["_id"]):
                raise ValidationError("Files require a permanent deletion intent")
            folders = self._tree.subtree_totals(node["_id"])[1]
            self.remove_subtree(node["_id"])
            self._session.bump(folders=0 if is_hidden(chain_nodes) else -folders)
            return []

    def _pending_for(self, identity: str) -> dict[str, Any] | None:
        return self._session.find_one(
            "deletions", {"root_id": identity, "state": {"$ne": "completed"}}
        )

    def _validate_target(
        self, path: str
    ) -> tuple[dict[str, Any], str, list[dict[str, Any]], dict[str, Any] | None]:
        node, resolved_path, chain_nodes = self._graph.resolve(path)
        if node["_id"] == ROOT_ID:
            raise RootMutationError("The root folder cannot be deleted")
        self._graph.ensure_demo_mutable(chain_nodes, descendants=True)
        prior = self._pending_for(node["_id"])
        if not prior:
            self._graph.ensure_mutable(chain_nodes, descendants=True)
            if not node["trashed"] or is_hidden(chain_nodes[:-1]):
                raise TrashedItemError(
                    "Permanent deletion requires a top-level trash item"
                )
        return node, resolved_path, chain_nodes, prior

    def validate_deletion(self, path: str) -> dict[str, Any]:
        with self._session.transaction():
            node, resolved_path, _, _ = self._validate_target(path)
            return node_record(node, resolved_path)

    def begin_deletion(
        self,
        path: str,
        *,
        channel_id: int | None = None,
    ) -> dict[str, Any]:
        if channel_id is not None:
            _validate_channel_id(channel_id)
        limit = deletion_batches.BUCKET_SIZE
        with self._session.transaction(write=True):
            node, resolved_path, _, prior = self._validate_target(path)
            if prior:
                if channel_id is not None and prior["channel_id"] != channel_id:
                    raise ValidationError("Deletion channel does not match")
                return PortableCatalog.strip_deletion(prior)
            identity = secrets.token_urlsafe(16)
            messages = self.iter_messages(node["_id"])
            initial = list(islice(messages, limit + 1))
            inline = sorted(set(initial)) if len(initial) <= limit else []
            row: dict[str, Any] = {
                "_id": identity,
                "id": identity,
                "root_id": node["_id"],
                "path": resolved_path,
                "channel_id": channel_id,
                "state": "pending",
                "created_at": _store_mod._utc_now(),
                "error": None,
                "message_ids": inline,
                "pending_message_ids": inline.copy(),
            }
            if len(initial) > limit:
                row["message_count"] = self._write_deletion_batches(
                    identity, initial, messages, bucket_size=limit
                )
            self._session.db.deletions.insert_one(row, session=self._session.session)
            self._tree.revoke_under(node["_id"])
            self._session.bump()
            return PortableCatalog.strip_deletion(row)

    def _write_deletion_batches(
        self, identity: str, initial: list[int], messages, *, bucket_size: int
    ) -> int:
        # Count distinct message IDs per bucket in memory as we write batches,
        # instead of re-reading every batch document right after bulk_write.
        seen_by_bucket: dict[int, set[int]] = {}
        for values in batched(chain(initial, messages), bucket_size, strict=False):
            operations = []
            for bucket, members in bucket_messages(values).items():
                seen_by_bucket.setdefault(bucket, set()).update(members)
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
            self._session.db.deletions.bulk_write(
                operations, ordered=False, session=self._session.session
            )
        return sum(len(members) for members in seen_by_bucket.values())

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
        query: dict[str, Any] = {"_id": identity}
        if not include_completed:
            query["state"] = {"$in": ["pending", "failed"]}
        with self._session.transaction():
            row = self._session.find_one("deletions", query)
            return PortableCatalog.strip_deletion(row) if row is not None else None

    def pending_deletions(self) -> list[dict[str, Any]]:
        with self._session.transaction():
            return [
                PortableCatalog.strip_deletion(row)
                for row in self._session.find(
                    "deletions", {"state": {"$in": ["pending", "failed"]}}
                )
            ]

    def confirm_deletion_messages(
        self, intent_id: str, message_ids: list[int] | set[int]
    ) -> None:
        validated = {_strict_int(value, "message_id", 1) for value in message_ids}
        with self._session.transaction(write=True):
            row = self._session.find_one("deletions", {"_id": intent_id})
            if row is None:
                raise NotFoundError("Deletion intent not found")
            if row["state"] == "completed":
                return
            changes: dict[str, Any] = {"state": "pending", "error": None}
            if "message_count" in row:
                for bucket, messages in bucket_messages(validated).items():
                    identity = batch_id(intent_id, bucket)
                    batch = self._session.find_one("deletions", {"_id": identity})
                    if batch is None or not messages <= set(batch["message_ids"]):
                        raise ValidationError(
                            "Confirmation contains unrelated messages"
                        )
                    self._session.db.deletions.update_one(
                        {"_id": identity},
                        {"$pull": {"pending_message_ids": {"$in": sorted(messages)}}},
                        session=self._session.session,
                    )
            else:
                if not validated <= set(row["message_ids"]):
                    raise ValidationError("Confirmation contains unrelated messages")
                changes["pending_message_ids"] = sorted(
                    set(row["pending_message_ids"]) - validated
                )
            self._session.db.deletions.update_one(
                {"_id": intent_id}, {"$set": changes}, session=self._session.session
            )
            self._session.bump()

    def fail_deletion(self, intent_id: str, error: object) -> None:
        with self._session.transaction(write=True):
            row = self._session.find_one("deletions", {"_id": intent_id})
            if row is None or row["state"] == "completed":
                raise NotFoundError("Active deletion intent not found")
            self._session.db.deletions.update_one(
                {"_id": intent_id},
                {"$set": {"state": "failed", "error": str(error)[:500]}},
                session=self._session.session,
            )
            self._session.bump()

    def finish_deletion(
        self, intent_id: str, *, return_messages: bool = True
    ) -> list[int]:
        """Forget a trashed subtree while retaining its Telegram documents."""
        batch_size = self._graph.batch_size
        with self._session.backend.deletion_lock, ExitStack() as scratch:
            plan = None
            messages: list[int] = []
            with self._session.transaction(snapshot=True):
                row = self._session.find_one("deletions", {"_id": intent_id})
                if row is None:
                    raise NotFoundError("Deletion intent not found")
                if row["state"] != "completed":
                    root = row["root_id"]
                    with closing(self._graph.walk(root)) as descendants:
                        count = sum(1 for _ in islice(descendants, batch_size + 1))
                    if count > batch_size:
                        # Check the root before pruning anything. The pending intent
                        # excludes moves, restores and new uploads into its subtree.
                        chain_nodes = self._deletion_chain(row)
                        fields = {
                            "_id": 1,
                            "kind": 1,
                            "size": 1,
                            "message_id": 1,
                            "parts": 1,
                            "poster": 1,
                            "thumbnail": 1,
                            "storyboard": 1,
                        }
                        plan = scratch.enter_context(
                            deletion_plan(
                                self._graph.walk(chain_nodes[-1]["_id"], fields),
                                batch_size,
                            )
                        )
                        if return_messages:
                            messages = self._deletion_messages(row)
            if plan is None:
                return self._finish_deletion_atomic(
                    intent_id, return_messages=return_messages
                )
            deadline = datetime.now(UTC) + RECORD_RETENTION
            for identities, files, size, removed in plan:
                with self._session.transaction(write=True):
                    row = self._session.find_one("deletions", {"_id": intent_id})
                    if row is None or row["state"] == "completed":
                        raise CorruptStoreError(
                            "Deletion intent changed during cleanup"
                        )
                    if self.remove_nodes(identities, deadline) != len(identities):
                        raise CorruptStoreError(
                            "Deletion subtree changed during cleanup"
                        )
                    self._forget_deletion_messages(row, removed)
                    self._session.bump(trashed_files=-files, trashed_bytes=-size)
            self._finish_deletion_atomic(intent_id, return_messages=False)
            return messages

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
            self._session.db.deletions.update_one(
                {"_id": identity}, {"$pull": fields}, session=self._session.session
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
                self._session.db.deletions.delete_many(
                    {"_id": {"$in": empty}}, session=self._session.session
                )
            if updates:
                self._session.db.deletions.bulk_write(
                    updates, ordered=False, session=self._session.session
                )
        remaining = row["message_count"] - len(removed)
        if remaining < 0:
            raise CorruptStoreError("Invalid deletion message count")
        update = (
            {"$inc": {"message_count": -len(removed)}}
            if remaining
            else {"$unset": {"message_count": ""}}
        )
        self._session.db.deletions.update_one(
            {"_id": identity}, update, session=self._session.session
        )

    def _deletion_chain(self, row: dict[str, Any]) -> list[dict[str, Any]]:
        chain_nodes = self._graph.ancestors(row["root_id"])
        self._graph.ensure_demo_mutable(chain_nodes, descendants=True)
        if not chain_nodes[-1]["trashed"] or is_hidden(chain_nodes[:-1]):
            raise TrashedItemError("Permanent deletion requires a top-level trash item")
        return chain_nodes

    def _deletion_messages(self, row: dict[str, Any]) -> list[int]:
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
        with self._session.transaction(write=True):
            row = self._session.find_one("deletions", {"_id": intent_id})
            if row is None:
                raise NotFoundError("Deletion intent not found")
            messages = self._deletion_messages(row) if return_messages else []
            if row["state"] != "completed":
                self._deletion_chain(row)
                files, _folders, size = self._tree.subtree_totals(row["root_id"])
                self.remove_subtree(row["root_id"])
                if "message_count" in row:
                    self._session.db.deletions.delete_many(
                        {"intent_id": intent_id}, session=self._session.session
                    )
                self._session.db.deletions.update_one(
                    {"_id": intent_id},
                    {
                        "$set": {
                            "state": "completed",
                            "error": None,
                            "message_ids": [],
                            "pending_message_ids": [],
                            "expire_at": datetime.now(UTC) + RECORD_RETENTION,
                        },
                        "$unset": {"message_count": ""},
                    },
                    session=self._session.session,
                )
                self._session.bump(trashed_files=-files, trashed_bytes=-size)
            return messages
